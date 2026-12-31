//! One browser process per explicit on-device login. The source cannot choose
//! the executable, request a profile or access this private channel.
use super::{
    session::site_cookie::{valid_area, LocalStorage},
    Cookie, CookieStore, Unsupported, Url,
};
use anyhow::{ensure, Context};
use std::{
    fs,
    io::{self, Read, Write},
    os::{
        fd::{AsRawFd, OwnedFd},
        unix::{fs::MetadataExt, net::UnixStream, process::CommandExt},
    },
    path::Path,
    process::{Child, Command, Stdio},
    time::{Duration, Instant},
};

const LAUNCH: &str = "/var/run/kindle-legado-browser/launch";
const FORM_JS: &str = "/var/run/kindle-legado-browser/form-js";
const WIDTH: usize = 600;
const HEIGHT: usize = 720;
const MAX_FRAME: usize = 8 + WIDTH * HEIGHT;
const MAX_SESSION: usize = 64 * 1024;

struct Browser(Child);
impl Drop for Browser {
    fn drop(&mut self) {
        // The child was placed in its own process group. Keep its PID reserved
        // until signalling all remaining processes on every return path.
        unsafe {
            libc::kill(-(self.0.id() as i32), libc::SIGKILL);
        }
        let _ = self.0.wait();
    }
}

fn metadata(path: &Path) -> io::Result<fs::Metadata> {
    for attempt in 0..3 {
        match fs::symlink_metadata(path) {
            Err(e)
                if attempt < 2
                    && matches!(
                        e.kind(),
                        io::ErrorKind::Interrupted
                            | io::ErrorKind::WouldBlock
                            | io::ErrorKind::OutOfMemory
                    ) =>
            {
                super::diagnostic("retry-stat", attempt + 1);
                std::thread::sleep(Duration::from_millis(20));
            }
            result => return result,
        }
    }
    unreachable!()
}

fn trust_failure(uid: u32, mode: u32, directory: bool) -> Option<&'static str> {
    let kind = mode & libc::S_IFMT as u32;
    if uid != 0 {
        Some("owner")
    } else if (directory && kind != libc::S_IFDIR as u32)
        || (!directory && kind != libc::S_IFREG as u32)
    {
        Some("type")
    } else if mode & 0o022 != 0 {
        Some("writable")
    } else if !directory && mode & 0o111 == 0 {
        Some("not-executable")
    } else {
        None
    }
}

fn trusted(path: &Path, directory: bool) -> bool {
    let m = match metadata(path) {
        Ok(m) => m,
        Err(e) => {
            super::diagnostic(
                if directory { "stat-dir" } else { "stat-file" },
                e.raw_os_error().unwrap_or_default() as usize,
            );
            return false;
        }
    };
    if let Some(reason) = trust_failure(m.uid(), m.mode(), directory) {
        // Keep the rejected snapshot. A second stat can race a boot-time
        // permissions change. Never log paths, arguments, or page data.
        if option_env!("KL_FORM_DIAGNOSTICS") == Some("1") {
            let part = if directory { "dir" } else { "file" };
            eprintln!(
                "login-resource stage=untrusted-{part} reason={reason} uid={} gid={} mode={:06o}",
                m.uid(),
                m.gid(),
                m.mode()
            );
        }
        return false;
    }
    true
}

#[test]
fn component_permissions_reject_writable_and_substituted_entries() {
    // A setgid parent such as /var/run may propagate its group and SGID.
    assert_eq!(trust_failure(0, 0o042755, true), None);
    assert_eq!(trust_failure(0, 0o042775, true), Some("writable"));
    assert_eq!(trust_failure(0, 0o040757, true), Some("writable"));
    assert_eq!(trust_failure(1, 0o040755, true), Some("owner"));
    assert_eq!(trust_failure(0, 0o120755, true), Some("type"));
    assert_eq!(trust_failure(0, 0o100755, false), None);
    assert_eq!(trust_failure(0, 0o100775, false), Some("writable"));
    assert_eq!(trust_failure(0, 0o100644, false), Some("not-executable"));
    assert_eq!(trust_failure(0, 0o120755, false), Some("type"));
    assert_eq!(trust_failure(0, 0o040755, false), Some("type"));
}

fn launch(ui: &UnixStream, executable: &str) -> anyhow::Result<(Browser, UnixStream)> {
    let path = Path::new(executable);
    if !trusted(path.parent().unwrap(), true) || !trusted(path, false) {
        return Err(Unsupported.into());
    }
    let (socket, child) = UnixStream::pair()?;
    let mut cmd = Command::new(path);
    cmd.env_clear()
        .current_dir("/")
        .process_group(0)
        .stdin(Stdio::from(OwnedFd::from(child.try_clone()?)))
        .stdout(Stdio::from(OwnedFd::from(child)))
        .stderr(Stdio::null());
    let ui_fd = ui.as_raw_fd();
    #[cfg(target_os = "linux")]
    let parent = std::process::id() as libc::pid_t;
    // SAFETY: only async-signal-safe operations in the forked child.
    unsafe {
        cmd.pre_exec(move || {
            #[cfg(target_os = "linux")]
            {
                if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL, 0, 0, 0) != 0 {
                    return Err(io::Error::last_os_error());
                }
                if libc::getppid() != parent {
                    return Err(io::Error::from_raw_os_error(libc::ESRCH));
                }
            }
            for fd in [3, 9, ui_fd] {
                if libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) < 0 {
                    let error = io::Error::last_os_error();
                    if error.raw_os_error() != Some(libc::EBADF) {
                        return Err(error);
                    }
                }
            }
            Ok(())
        });
    }
    Ok((Browser(cmd.spawn()?), socket))
}

fn ipc_diagnostic(stage: &'static str, event: &'static str, errno: i32, until: Instant) {
    // No frame sizes, URLs, payloads or error strings in the diagnostic log.
    super::diagnostic(stage, errno as usize);
    super::diagnostic(
        event,
        until.saturating_duration_since(Instant::now()).as_millis() as usize,
    );
}

// A socket timeout can fire before the monotonic deadline. Resume only the
// outstanding suffix of this transfer, never a whole frame or a request.
fn transfer(
    stage: &'static str,
    len: usize,
    until: Instant,
    mut operation: impl FnMut(usize, Duration) -> io::Result<usize>,
) -> anyhow::Result<()> {
    let mut offset = 0;
    let mut retry = false;
    while offset < len {
        let remaining = until.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            ipc_diagnostic(stage, "ipc-expired-ms", 0, until);
            return Err(io::Error::from(io::ErrorKind::TimedOut).into());
        }
        match operation(offset, remaining) {
            Ok(0) => {
                ipc_diagnostic(stage, "ipc-closed-ms", 0, until);
                anyhow::bail!("browser disconnected");
            }
            Ok(count) => offset += count,
            Err(error) => {
                let left = until.saturating_duration_since(Instant::now());
                let errno = error.raw_os_error().unwrap_or_default();
                if !matches!(
                    error.kind(),
                    io::ErrorKind::Interrupted
                        | io::ErrorKind::WouldBlock
                        | io::ErrorKind::TimedOut
                ) {
                    ipc_diagnostic(stage, "ipc-error-ms", errno, until);
                    return Err(error.into());
                }
                if left.is_zero() {
                    ipc_diagnostic(stage, "ipc-expired-ms", errno, until);
                    return Err(io::Error::from(io::ErrorKind::TimedOut).into());
                }
                if !retry {
                    ipc_diagnostic(stage, "ipc-retry-ms", errno, until);
                    retry = true;
                }
                std::thread::sleep(left.min(Duration::from_millis(2)));
            }
        }
    }
    Ok(())
}

fn receive(stream: &mut UnixStream, limit: usize, until: Instant) -> anyhow::Result<Vec<u8>> {
    let mut read = |stage, bytes: &mut [u8]| {
        transfer(stage, bytes.len(), until, |offset, remaining| {
            stream.set_read_timeout(Some(remaining))?;
            stream.read(&mut bytes[offset..])
        })
    };
    let mut size = [0; 4];
    read("ipc-read-header", &mut size)?;
    let len = u32::from_be_bytes(size) as usize;
    if !(1..=limit).contains(&len) {
        ipc_diagnostic("ipc-read-header", "ipc-invalid-ms", 0, until);
        anyhow::bail!("invalid browser frame length");
    }
    let mut data = vec![0; len];
    read("ipc-read-body", &mut data)?;
    Ok(data)
}

fn send(stream: &mut UnixStream, data: &[u8], frame: bool, until: Instant) -> anyhow::Result<()> {
    let size = data.len() as u32 | if frame { 0xc0000000 } else { 0 };
    for (stage, bytes) in [
        ("ipc-write-header", &size.to_be_bytes()[..]),
        ("ipc-write-body", data),
    ] {
        transfer(stage, bytes.len(), until, |offset, remaining| {
            stream.set_write_timeout(Some(remaining))?;
            stream.write(&bytes[offset..])
        })?;
    }
    Ok(())
}

#[cfg(test)]
mod ipc_tests {
    use super::*;

    #[test]
    fn only_local_storage_may_survive_a_window() {
        let one = br#"[[["key","value"]],[]]"#;
        assert_eq!(
            final_storage(one).unwrap(),
            vec![("key".into(), "value".into())]
        );
        assert!(final_storage(br#"[[],[["key","private"]]]"#).is_err());
        assert!(final_storage(br#"[[["x","a"],["x","b"]],[]]"#).is_err());
    }

    #[test]
    fn storage_checks_both_areas_before_handoff() {
        assert!(validate_storage(br#"[[["x","1"]],[["x","2"]]]"#).is_ok());
        for value in [
            r#"[[],[["x",5]]]"#,
            r#"[[["x","1"],["x","2"]],[]]"#,
            r#"[[],[],"extra"]"#,
            r#"[[],[["x","\ud800"]]]"#,
        ] {
            assert!(validate_storage(value.as_bytes()).is_err());
        }
        let values = (0..65).map(|i| (i.to_string(), "")).collect::<Vec<_>>();
        assert!(validate_storage(&serde_json::to_vec(&(values, [] as [u8; 0])).unwrap()).is_err());
        let pairs = |n| serde_json::to_vec(&([("📖", "x".repeat(n))], [] as [u8; 0])).unwrap();
        assert!(validate_storage(&pairs(16382)).is_ok());
        assert!(validate_storage(&pairs(16383)).is_err());
    }

    #[test]
    fn interrupted_partial_transfer_resumes_at_first_unsent_byte() {
        let end = Instant::now() + Duration::from_secs(1);
        let mut sequence = [
            Ok(2),
            Err(io::Error::from(io::ErrorKind::Interrupted)),
            Err(io::ErrorKind::WouldBlock.into()),
            Ok(1),
            Err(io::ErrorKind::TimedOut.into()),
            Ok(1),
        ]
        .into_iter();
        let mut written = Vec::new();
        let mut budget = Duration::from_secs(1);
        transfer("test", 4, end, |offset, remaining| {
            assert!(remaining <= budget);
            budget = remaining;
            let count = sequence.next().unwrap()?;
            written.extend_from_slice(&b"abcd"[offset..offset + count]);
            Ok(count)
        })
        .unwrap();
        assert_eq!(written, b"abcd");
    }

    #[test]
    fn ipc_rejects_partial_or_invalid_frames_without_restarting() {
        let end = Instant::now() + Duration::from_secs(1);
        for frame in [
            &[0_u8, 0][..],
            &[0, 0, 0, 2, 1],
            &[0, 0, 0, 0],
            &[0, 0, 0, 9],
        ] {
            let (mut rx, mut tx) = UnixStream::pair().unwrap();
            tx.write_all(frame).unwrap();
            drop(tx);
            assert!(receive(&mut rx, 8, end).is_err());
        }
        let (rx, mut tx) = UnixStream::pair().unwrap();
        drop(rx);
        assert!(send(&mut tx, b"x", false, end).is_err());
    }

    #[test]
    fn ipc_waits_only_until_shared_deadline() {
        let (mut rx, mut tx) = UnixStream::pair().unwrap();
        rx.set_nonblocking(true).unwrap();
        tx.write_all(&[0, 0, 0, 2, 1]).unwrap();
        let end = Instant::now() + Duration::from_millis(15);
        let error = receive(&mut rx, 8, end).unwrap_err();
        assert_eq!(
            error.downcast_ref::<io::Error>().unwrap().kind(),
            io::ErrorKind::TimedOut
        );
        assert!(Instant::now() >= end);
        assert!(send(&mut tx, b"x", false, end).is_err());
        let mut data = [0; 8];
        assert_eq!(
            rx.read(&mut data).unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
    }
}

// A page gets one coarse UTC time sample and a finite supply of independent
// values for Math.random. The Wasm VM has no clock, RNG or WASI capabilities.
fn page_runtime() -> Option<(u64, Vec<u64>)> {
    use rand::RngCore;
    use std::time::{SystemTime, UNIX_EPOCH};

    let seconds = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs();
    let mut bytes = [0u8; 64 * 8];
    rand::rngs::OsRng.try_fill_bytes(&mut bytes).ok()?;
    let values = bytes
        .chunks_exact(8)
        .map(|chunk| u64::from_le_bytes(chunk.try_into().unwrap()) >> 11)
        .collect();
    Some((seconds.checked_mul(1000)?, values))
}

// The optional classic runtime sees only the pre-input page's scoped cookie
// view. Never pass stored sessions or user input, or downgrade a full browser.
pub(super) fn has_form_js() -> bool {
    let path = Path::new(FORM_JS);
    match metadata(Path::new(LAUNCH)) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            trusted(path.parent().unwrap(), true) && trusted(path, false)
        }
        Err(e) => {
            super::diagnostic("stat-launch", e.raw_os_error().unwrap_or_default() as usize);
            false
        }
        Ok(_) => {
            super::diagnostic("launcher-present", 0);
            false
        }
    }
}

// Only the main document can hand storage to the worker, before input.
// A navigation may transfer both areas. A final form returns only local.
const MAX_STORAGE: usize = 200 * 1024;

pub(super) enum Document<T> {
    Content(T, LocalStorage),
    Next(Url, Vec<u8>),
}

pub(super) fn validate_storage(bytes: &[u8]) -> anyhow::Result<[LocalStorage; 2]> {
    ensure!(bytes.len() <= MAX_STORAGE);
    let areas: [LocalStorage; 2] = serde_json::from_slice(bytes)?;
    ensure!(areas.iter().all(valid_area));
    Ok(areas)
}

fn final_storage(bytes: &[u8]) -> anyhow::Result<LocalStorage> {
    let [local, session] = validate_storage(bytes)?;
    ensure!(session.is_empty());
    Ok(local)
}

pub(super) fn render_form(
    ui: &UnixStream,
    mounts: &[String],
    data: &[(String, String)],
    descriptors: &[super::ScriptInfo],
    viewport: Option<&str>,
    scripts: &[String],
    first_deferred: Option<usize>,
    storage: &[u8],
    mut resources: super::LoginResources<'_>,
) -> anyhow::Result<Document<String>> {
    ensure!(descriptors.len() == scripts.len());
    let init = format!(
        "globalThis.__loginScripts={};globalThis.__mounts={};globalThis.__loginCookies={};globalThis.__loginLocation={};globalThis.__loginData={};globalThis.__loginViewport={};globalThis.__loginRuntime={};",
        serde_json::to_string(descriptors)?,
        serde_json::to_string(mounts)?,
        resources.view()?,
        resources.location(),
        serde_json::to_string(data)?,
        serde_json::to_string(&(WIDTH, HEIGHT, viewport))?,
        serde_json::to_string(&page_runtime())?
    );
    let until = Instant::now() + Duration::from_secs(8);
    let (child, mut socket) =
        start_scripts(ui, &init, scripts, first_deferred, Some(storage), until)?;
    receive_form(&child, &mut socket, until, &mut resources)
}

pub(super) enum PanelOutput {
    Images(String),
    Interactive(Canvas),
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Painting {
    width: u16,
    height: u16,
    ops: Vec<PaintOp>,
}

#[derive(serde::Deserialize)]
#[serde(untagged)]
enum PaintOp {
    Fill([u16; 5]),
    Image([i32; 9]),
}

struct Bitmap {
    width: i32,
    height: i32,
    pixels: Vec<[u8; 2]>,
}

impl Bitmap {
    fn decode(data: &[u8]) -> anyhow::Result<Self> {
        let (width, height) = super::image_dimensions(data).context("image dimensions")?;
        let (width, height) = (width as i32, height as i32);
        // stb accepts short reads. Require the end marker and check the
        // decoder's dimensions independently before allocating or copying.
        ensure!(if data.starts_with(b"\x89PNG") {
            data.ends_with(b"\0\0\0\0IEND\xae\x42\x60\x82")
        } else {
            data.ends_with(b"\xff\xd9")
        });
        unsafe extern "C" {
            fn stbi_info_from_memory(
                buf: *const u8,
                n: i32,
                w: *mut i32,
                h: *mut i32,
                c: *mut i32,
            ) -> i32;
            fn stbi_load_from_memory(
                buf: *const u8,
                n: i32,
                w: *mut i32,
                h: *mut i32,
                c: *mut i32,
                channels: i32,
            ) -> *mut u8;
            fn stbi_image_free(ptr: *mut std::ffi::c_void);
        }
        let (mut w, mut h, mut c) = (0, 0, 0);
        let len = i32::try_from(data.len())?;
        // SAFETY: input remains live for both calls. The requested channel
        // count is always two, and we copy only a checked 512x256 or smaller image.
        let pixels = unsafe {
            ensure!(
                stbi_info_from_memory(data.as_ptr(), len, &mut w, &mut h, &mut c) != 0
                    && (w, h) == (width, height)
            );
            let ptr = stbi_load_from_memory(data.as_ptr(), len, &mut w, &mut h, &mut c, 2);
            ensure!(!ptr.is_null());
            let copy = ((w, h) == (width, height)).then(|| {
                std::slice::from_raw_parts(ptr.cast::<[u8; 2]>(), (width * height) as usize)
                    .to_vec()
            });
            stbi_image_free(ptr.cast());
            copy.context("unexpected bitmap")?
        };
        Ok(Self {
            width,
            height,
            pixels,
        })
    }
}

fn image_paths(page: &Url, payload: &[u8]) -> anyhow::Result<Vec<Url>> {
    let paths: Vec<String> = serde_json::from_slice(payload)?;
    ensure!((1..=2).contains(&paths.len()));
    paths
        .iter()
        .map(|path| {
            ensure!(
                path.len() <= 1024
                    && path.starts_with('/')
                    && !path.starts_with("//")
                    && !path.contains(['\\', '#'])
                    && !path.chars().any(|c| c.is_control() || c.is_whitespace())
            );
            super::target(page, path).context("image origin")
        })
        .collect()
}

#[derive(Default)]
struct Surface {
    width: u16,
    height: u16,
    pixels: Vec<u8>,
    images: Vec<Bitmap>,
}

impl Surface {
    // Treat the VM as untrusted. Check the complete command buffer before
    // applying any operation. Pixels and HTTP headers never cross into JS.
    fn apply(&mut self, frame: &[u8]) -> anyhow::Result<()> {
        let paint: Painting =
            serde_json::from_slice(frame.strip_prefix(b"KLD1").context("paint")?)?;
        let (w, h) = (paint.width, paint.height);
        ensure!((1..=512).contains(&w) && (1..=256).contains(&h) && paint.ops.len() <= 128);
        let area = w as usize * h as usize;
        let mut budget = area * 8;
        for op in &paint.ops {
            let cost = match *op {
                PaintOp::Fill([x, y, width, height, gray]) => {
                    ensure!(
                        x < w
                            && y < h
                            && width > 0
                            && height > 0
                            && width <= w - x
                            && height <= h - y
                            && gray <= 255
                    );
                    width as usize * height as usize
                }
                PaintOp::Image([id, sx, sy, sw, sh, x, y, dw, dh]) => {
                    let bitmap = self.images.get(id as usize).context("bitmap")?;
                    ensure!(
                        sx >= 0
                            && sy >= 0
                            && sw > 0
                            && sh > 0
                            && sw <= bitmap.width - sx
                            && sh <= bitmap.height - sy
                            && (-65536..=65536).contains(&x)
                            && (-65536..=65536).contains(&y)
                            && (1..=65536).contains(&dw)
                            && (1..=65536).contains(&dh)
                    );
                    let clipped_w = (x + dw).min(w as i32) - x.max(0);
                    let clipped_h = (y + dh).min(h as i32) - y.max(0);
                    ensure!(clipped_w > 0 && clipped_h > 0);
                    (clipped_w * clipped_h) as usize
                }
            };
            budget = budget.checked_sub(cost).context("paint cost")?;
        }
        if self.pixels.is_empty() {
            ensure!(!paint.ops.is_empty());
            self.width = w;
            self.height = h;
            self.pixels = vec![255; area];
        }
        ensure!((self.width, self.height) == (w, h));
        for op in paint.ops {
            match op {
                PaintOp::Fill([x, y, width, height, gray]) => {
                    for row in y..y + height {
                        let offset = row as usize * w as usize + x as usize;
                        self.pixels[offset..offset + width as usize].fill(gray as u8);
                    }
                }
                PaintOp::Image([id, sx, sy, sw, sh, x, y, dw, dh]) => {
                    let src = &self.images[id as usize];
                    for row in y.max(0)..(y + dh).min(h as i32) {
                        let sample_y = sy + ((row - y) * sh + sh / 2) / dh;
                        for col in x.max(0)..(x + dw).min(w as i32) {
                            let sample_x = sx + ((col - x) * sw + sw / 2) / dw;
                            let [gray, alpha] =
                                src.pixels[(sample_y * src.width + sample_x) as usize];
                            let dst = &mut self.pixels[(row * w as i32 + col) as usize];
                            let a = alpha as u32;
                            *dst = ((gray as u32 * a + *dst as u32 * (255 - a) + 127) / 255) as u8;
                        }
                    }
                }
            }
        }
        Ok(())
    }
}

struct Gesture {
    range: super::Slider,
    start: Option<i32>,
}

impl Gesture {
    fn advance(&mut self, bytes: &[u8]) -> anyhow::Result<serde_json::Value> {
        let (kind, raw) = std::str::from_utf8(bytes)?
            .split_once(' ')
            .context("gesture")?;
        ensure!(self.range.accepts(raw));
        let value = raw.parse::<i32>()?;
        match (kind, self.start) {
            ("input", None) => (),
            ("pointerdown", None) => self.start = Some(self.range.value),
            ("pointermove", Some(_)) => (),
            ("pointerup", Some(_)) => self.start = None,
            ("pointercancel", Some(original)) if value == original => self.start = None,
            _ => anyhow::bail!("gesture order"),
        }
        self.range.value = value;
        Ok(serde_json::json!({"type":kind,"value":value}))
    }
}

pub(super) struct Canvas {
    child: Browser,
    socket: UnixStream,
    surface: Surface,
    gesture: Gesture,
    events: usize,
}

impl Canvas {
    fn draw(&mut self, data: serde_json::Value, until: Instant) -> anyhow::Result<()> {
        send(&mut self.socket, &serde_json::to_vec(&data)?, false, until)?;
        let bytes = receive(&mut self.socket, 8192, until)
            .inspect_err(|_| self.child.report_exit(until))?;
        self.surface.apply(&bytes)
    }

    pub(super) fn event(&mut self, bytes: &[u8]) -> anyhow::Result<()> {
        ensure!(self.events < 256 && bytes.len() <= 32);
        self.events += 1;
        let data = self.gesture.advance(bytes)?;
        self.draw(data, Instant::now() + Duration::from_secs(3))
    }

    pub(super) fn can_confirm(&self, value: &str) -> bool {
        self.gesture.start.is_none() && self.gesture.range.value.to_string() == value
    }

    pub(super) fn size(&self) -> (u16, u16) {
        (self.surface.width, self.surface.height)
    }

    pub(super) fn pixels(&self) -> &[u8] {
        &self.surface.pixels
    }
}

// The fixed parent endpoint only understands a ready notification for this
// exact origin. It sends the slider's public attributes, never a session,
// form, screen coordinates or clock. No image requests after the handshake.
pub(super) fn render_panel(
    ui: &UnixStream,
    page: &Url,
    net: &mut super::PanelClient,
    program: &super::PanelProgram,
    range: super::Slider,
) -> anyhow::Result<PanelOutput> {
    let until = net.deadline;
    let init = format!(
        "globalThis.__loginPanel=true;globalThis.__panelConfig={};globalThis.__parentOrigin={};globalThis.__mounts={};globalThis.__loginLocation={};globalThis.__loginData={};",
        net.session.is_some(),
        serde_json::to_string(&net.origin)?,
        serde_json::to_string(&program.mounts)?,
        super::public_location(page),
        serde_json::to_string(&program.data)?
    );
    let (child, mut socket) = start_scripts(
        ui,
        &init,
        &program.scripts,
        program.first_deferred,
        None,
        until,
    )?;
    // Configuration is fetched before any pixels or user interaction. This
    // channel never accepts the main form's request or cookie opcodes.
    let mut remaining = 2;
    let mut bytes = loop {
        let packet = receive(&mut socket, 8192, until).inspect_err(|_| {
            super::diagnostic("panel-first-frame", 2 - remaining);
            child.report_exit(until)
        })?;
        let Some(path) = packet.strip_prefix(b"KLJ1") else {
            break packet;
        };
        ensure!(remaining > 0 && (1..=1024).contains(&path.len()));
        remaining -= 1;
        let data = net.config(std::str::from_utf8(path)?)?;
        send(&mut socket, &data, false, until)?;
    };
    let mut surface = Surface::default();
    if let Some(payload) = bytes.strip_prefix(b"KLI1") {
        let mut dimensions = Vec::new();
        for url in image_paths(page, payload)? {
            let response = net.get(&url).map_err(anyhow::Error::msg)?;
            let data = super::panel_image(response).map_err(anyhow::Error::msg)?;
            let image = Bitmap::decode(&data)?;
            dimensions.push([image.width, image.height]);
            surface.images.push(image);
        }
        send(&mut socket, &serde_json::to_vec(&dimensions)?, false, until)?;
        bytes = receive(&mut socket, 8192, until).inspect_err(|_| {
            super::diagnostic("panel-image-frame", 0);
            child.report_exit(until)
        })?;
    }
    if let Some(target) = bytes.strip_prefix(b"KLR1") {
        ensure!(target == net.origin.as_bytes());
        let mut canvas = Canvas {
            child,
            socket,
            surface,
            gesture: Gesture { range, start: None },
            events: 0,
        };
        canvas.draw(
            serde_json::json!({"type":"init","min":range.min,"max":range.max,
            "step":range.step,"value":range.value}),
            until,
        )?;
        return Ok(PanelOutput::Interactive(canvas));
    }
    ensure!(surface.images.is_empty() && bytes.starts_with(b"<img ") && !bytes.contains(&0));
    Ok(PanelOutput::Images(String::from_utf8(bytes)?))
}

#[cfg(test)]
mod canvas_tests {
    use super::*;

    #[test]
    fn panel_paths_are_bounded_and_origin_relative() {
        let page = Url::parse("https://images.example.invalid/panel").unwrap();
        let images = image_paths(&page, br#"["/a.png","/b.jpeg?v=1"]"#).unwrap();
        assert_eq!(
            images[1].as_str(),
            "https://images.example.invalid/b.jpeg?v=1"
        );
        for bad in [
            r#"[]"#,
            r#"["/a","/b","/c"]"#,
            r#"["https://other.invalid/file"]"#,
            r#"["//other.invalid"]"#,
            r#"["/a\\file"]"#,
            r#"["/a#frag"]"#,
            r#"["/a b"]"#,
        ] {
            assert!(image_paths(&page, bad.as_bytes()).is_err());
        }
    }

    #[test]
    fn image_crop_scaling_clipping_and_alpha_are_atomic() {
        let mut surface = Surface::default();
        surface.images.push(Bitmap {
            width: 3,
            height: 1,
            pixels: vec![[255, 255], [0, 128], [99, 0]],
        });
        surface
            .apply(br#"KLD1{"width":4,"height":1,"ops":[[0,0,4,1,200],[0,1,0,2,1,-1,0,4,1]]}"#)
            .unwrap();
        assert_eq!(surface.pixels, [100, 200, 200, 200]);
        for bad in [
            "1,0,0,1,1,0,0,1,1",
            "0,1,0,3,1,0,0,1,1",
            "0,-1,0,1,1,0,0,1,1",
            "0,0,0,1,1,0,0,0,1",
            "0,0,0,1,1,2147483647,0,1,1",
            "0,0,0,1,1,0,0,65537,1",
        ] {
            let frame = format!(r#"KLD1{{"width":4,"height":1,"ops":[[0,0,4,1,5],[{bad}]]}}"#);
            assert!(surface.apply(frame.as_bytes()).is_err());
            assert_eq!(surface.pixels, [100, 200, 200, 200]);
        }
        surface
            .apply(br#"KLD1{"width":4,"height":1,"ops":[[0,0,0,1,1,2,0,3,1]]}"#)
            .unwrap();
        assert_eq!(surface.pixels, [100, 200, 255, 255]);
    }

    #[test]
    fn bounded_incremental_paint_is_atomic() {
        let mut surface = Surface::default();
        surface
            .apply(br#"KLD1{"width":3,"height":2,"ops":[[0,0,2,2,10],[1,1,2,1,0]]}"#)
            .unwrap();
        assert_eq!(surface.pixels, [10, 10, 255, 10, 0, 0]);
        surface
            .apply(br#"KLD1{"width":3,"height":2,"ops":[[1,1,1,1,44]]}"#)
            .unwrap();
        for frame in [
            r#"KLD1{"width":3,"height":2,"ops":[[0,0,3,2,0],[1,1,3,1,0]]}"#,
            r#"KLD1{"width":3,"height":2,"ops":[[0,0,3,2,256]]}"#,
            r#"KLD1{"width":3,"height":2,"ops":[[0,0,65535,2,0]]}"#,
            r#"KLD1{"width":3,"height":2,"ops":[],"post":true}"#,
            r#"KLD1{"width":4,"height":2,"ops":[]}"#,
            r#"KLD1{"width":513,"height":256,"ops":[]}"#,
            "KLF1/private",
        ] {
            assert!(surface.apply(frame.as_bytes()).is_err());
        }
        assert_eq!(surface.pixels, [10, 10, 255, 10, 44, 0]);
    }

    #[test]
    fn gesture_sequence_only_accepts_the_slider_grid() {
        let mut gesture = Gesture {
            range: super::super::Slider {
                min: -10,
                max: 30,
                step: 5,
                value: 5,
            },
            start: None,
        };
        for cmd in [
            "input 6",
            "input -15",
            "input 35",
            "input +5",
            "pointerup 5",
            "pointermove 10",
            "submit 5",
            "input 5 0",
        ] {
            assert!(gesture.advance(cmd.as_bytes()).is_err());
        }
        gesture.advance(b"input -5").unwrap();
        gesture.advance(b"pointerdown 0").unwrap();
        assert!(gesture.advance(b"input 0").is_err());
        assert!(gesture.advance(b"pointerdown 0").is_err());
        gesture.advance(b"pointermove 15").unwrap();
        assert!(gesture.advance(b"pointercancel 0").is_err());
        gesture.advance(b"pointercancel -5").unwrap();
        assert_eq!(gesture.range.value, -5);
        assert!(gesture.start.is_none());
    }
}

impl Browser {
    fn report_exit(&self, until: Instant) {
        if option_env!("KL_FORM_DIAGNOSTICS") != Some("1") {
            return;
        }
        if Instant::now() >= until {
            super::diagnostic("helper-deadline", 0);
        }
        #[cfg(target_os = "linux")]
        unsafe {
            // Observe without reaping. Drop still needs the reserved process
            // group ID for cleanup. No script text or IPC payload is logged.
            let mut info: libc::siginfo_t = std::mem::zeroed();
            // The socket can close just before the task becomes waitable.
            // Only diagnostic builds spend up to 10 ms observing that race.
            for attempt in 0..=5 {
                if libc::waitid(
                    libc::P_PID,
                    self.0.id(),
                    &mut info,
                    libc::WEXITED | libc::WNOHANG | libc::WNOWAIT,
                ) != 0
                {
                    super::diagnostic(
                        "helper-wait",
                        io::Error::last_os_error()
                            .raw_os_error()
                            .unwrap_or_default() as usize,
                    );
                    return;
                }
                if info.si_pid() > 0 {
                    super::diagnostic(
                        if info.si_code == libc::CLD_EXITED {
                            "helper-exit"
                        } else {
                            "helper-signal"
                        },
                        info.si_status() as usize,
                    );
                    return;
                }
                if attempt < 5 && Instant::now() < until {
                    std::thread::sleep(Duration::from_millis(2));
                }
            }
            super::diagnostic("helper-still-running", 0);
        }
    }
}

fn start_scripts(
    ui: &UnixStream,
    init: &str,
    scripts: &[String],
    first_deferred: Option<usize>,
    storage: Option<&[u8]>,
    until: Instant,
) -> anyhow::Result<(Browser, UnixStream)> {
    ensure!(init.len() <= 64 * 1024 && (1..=super::STATIC_COUNT).contains(&scripts.len()));
    let bytes: usize = scripts.iter().map(String::len).sum();
    ensure!(
        bytes <= super::SCRIPT_BUDGET && scripts.iter().all(|s| s.len() <= super::STATIC_SCRIPT)
    );
    let packet_len = (bytes + init.len() + 4 * (1 + scripts.len())) as u32;
    ensure!(Instant::now() < until);
    let (child, mut socket) = launch(ui, FORM_JS).inspect_err(|e| {
        let errno = e
            .downcast_ref::<io::Error>()
            .and_then(|io| io.raw_os_error());
        super::diagnostic("helper-launch", errno.unwrap_or_default() as usize);
    })?;
    // Send the original length-delimited packet segment by segment.
    // Avoid copying the entire source graph into another buffer on PW2.
    let mut write = |data: &[u8]| {
        transfer("script-packet-write", data.len(), until, |offset, left| {
            socket.set_write_timeout(Some(left))?;
            socket.write(&data[offset..])
        })
    };
    let mut deliver = || -> anyhow::Result<()> {
        // Snapshot is a separate data frame, never spliced into JS source.
        if let Some(seed) = storage {
            ensure!((1..=MAX_STORAGE).contains(&seed.len()));
            write(b"KLW2")?;
            write(&(seed.len() as u32).to_be_bytes())?;
            write(seed)?;
        }
        write(&packet_len.to_be_bytes())?;
        for (index, script) in std::iter::once(init)
            .chain(scripts.iter().map(String::as_str))
            .enumerate()
        {
            let mut size = script.len() as u32;
            if index > 0 && first_deferred == Some(index - 1) {
                size |= 1 << 31;
            }
            write(&size.to_be_bytes())?;
            write(script.as_bytes())?;
        }
        Ok(())
    };
    deliver().inspect_err(|_| {
        super::diagnostic("helper-send", 0);
        child.report_exit(until);
    })?;
    Ok((child, socket))
}

fn receive_form(
    child: &Browser,
    socket: &mut UnixStream,
    until: Instant,
    resources: &mut super::LoginResources<'_>,
) -> anyhow::Result<Document<String>> {
    // The Wasm helper has no network access. Before returning the form it
    // may request same-origin JSON or a preapproved, anonymous JS resource.
    // Neither requests nor responses can extend this operation's deadline.
    let mut remaining = 3;
    let mut writes = 8;
    let mut refresh = false;
    let bytes = loop {
        let frame = receive(socket, 32 * 1024, until).inspect_err(|e| {
            child.report_exit(until);
            let stage = if Instant::now() >= until {
                "helper-timeout"
            } else if e.downcast_ref::<io::Error>().is_some() {
                "helper-io"
            } else {
                "helper-frame-or-eof"
            };
            super::diagnostic(stage, 3 - remaining);
        })?;
        if let Some(raw) = frame.strip_prefix(b"KLCW") {
            ensure!(writes > 0 && (1..=4096).contains(&raw.len()));
            writes -= 1;
            resources
                .write(std::str::from_utf8(raw)?)
                .inspect_err(|_| super::diagnostic("form-write", 8 - writes))?;
            continue;
        }
        if frame == b"KLCR" {
            ensure!(refresh);
            refresh = false;
            let view = resources
                .view()
                .inspect_err(|_| super::diagnostic("form-view", 3 - remaining))?;
            send(socket, view.as_bytes(), false, until)
                .inspect_err(|_| super::diagnostic("form-refresh-send", 3 - remaining))?;
            continue;
        }
        if let Some(raw) = frame.strip_prefix(b"KLS1") {
            ensure!(!refresh && (1..=8192).contains(&raw.len()));
            let code = resources.script(raw, until)?;
            send(socket, &code, false, until)
                .inspect_err(|_| super::diagnostic("form-script-send", 3 - remaining))?;
            continue;
        }
        let Some(path) = frame.strip_prefix(b"KLF1") else {
            break frame;
        };
        ensure!(remaining > 0 && (1..=1024).contains(&path.len()));
        remaining -= 1;
        let json = resources
            .fetch(std::str::from_utf8(path)?, until)
            .inspect_err(|_| {
                super::diagnostic("form-json", 3 - remaining);
                super::diagnostic(
                    "form-json-left-ms",
                    until.saturating_duration_since(Instant::now()).as_millis() as usize,
                );
            })?;
        refresh = true;
        ensure!((1..=16 * 1024).contains(&json.len()));
        send(socket, &json, false, until)
            .inspect_err(|_| super::diagnostic("form-json-send", 3 - remaining))?;
    };
    ensure!(!bytes.contains(&0) && bytes.iter().filter(|&&b| b == b'<').count() <= 256);
    if let Some(path) = bytes.strip_prefix(b"KLN1") {
        let path = std::str::from_utf8(path)?;
        let next = super::json_url(resources.page, path).ok_or(Unsupported)?;
        ensure!(!refresh && next.query().is_none() && next.path() != resources.page.path());
        let seed = receive(socket, MAX_STORAGE, until)?;
        validate_storage(&seed)?;
        return Ok(Document::Next(next, seed));
    }
    let local = final_storage(&receive(socket, MAX_STORAGE, until)?)?;
    Ok(Document::Content(String::from_utf8(bytes)?, local))
}

fn valid(command: &str) -> bool {
    match command {
        "poll" | "done" | "scroll 320" | "scroll -320" => true,
        _ if command.starts_with("text ") => {
            let text = &command[5..];
            !text.is_empty() && !text.chars().any(char::is_control)
        }
        _ => {
            let mut words = command.split(' ');
            let coord = |v: &str, max: usize| {
                v.bytes().all(|c| c.is_ascii_digit()) && v.parse::<usize>().is_ok_and(|i| i < max)
            };
            words.next() == Some("tap")
                && words.next().is_some_and(|v| coord(v, WIDTH))
                && words.next().is_some_and(|v| coord(v, HEIGHT))
                && words.next().is_none()
        }
    }
}

fn session(packet: &[u8], origin: &Url) -> anyhow::Result<Vec<Cookie<'static>>> {
    let mut jar = CookieStore::default();
    let body = packet
        .strip_prefix(b"KLC1")
        .context("missing browser confirmation")?;
    for (index, line) in std::str::from_utf8(body)?
        .lines()
        .filter(|s| !s.is_empty())
        .enumerate()
    {
        ensure!(index < 64 && line.len() <= 4096 && !line.chars().any(char::is_control));
        ensure!(jar.parse(line, origin).is_ok(), "invalid site session");
    }
    let mut entries: Vec<_> = jar
        .iter_unexpired()
        .filter(|c| !c.value().is_empty())
        .cloned()
        .collect();
    // An intact, empty KLC1 is a failed authorization, not a broken link.
    // stage_web checks for live credentials before staging any changes.
    ensure!(serde_json::to_vec(&entries)?.len() <= MAX_SESSION);
    entries.sort_by_key(|c| std::cmp::Reverse(c.path.as_ref().len()));
    Ok(entries)
}

#[cfg(target_os = "linux")]
fn assist_socket(expected: u64) -> anyhow::Result<UnixStream> {
    use std::os::unix::fs::FileTypeExt;
    let path = Path::new("/var/run/kindle-legado-assist/ready.sock");
    let dir = fs::symlink_metadata(path.parent().unwrap())?;
    ensure!(dir.is_dir() && dir.uid() == 0 && dir.mode() & 0o777 == 0o700);
    let socket = fs::symlink_metadata(path)?;
    ensure!(socket.file_type().is_socket() && socket.uid() == 0 && socket.mode() & 0o777 == 0o600);
    ensure!(socket.ino() == expected);
    let mut stream = UnixStream::connect(path)?;
    // Check the connected SSH relay, not just the pathname. Do this before
    // sending even the initial URL, which may contain a one-use challenge.
    let mut cred = libc::ucred {
        pid: 0,
        uid: !0,
        gid: !0,
    };
    let mut len = std::mem::size_of_val(&cred) as libc::socklen_t;
    // SAFETY: cred is a writable ucred and len is its exact size.
    let rc = unsafe {
        libc::getsockopt(
            stream.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_PEERCRED,
            (&mut cred as *mut libc::ucred).cast(),
            &mut len,
        )
    };
    ensure!(
        rc == 0 && len as usize == std::mem::size_of_val(&cred) && cred.uid == 0 && cred.pid > 0
    );
    // The relay unlinks its endpoint on accept. Check its own inode too,
    // in case another SSH session replaced the path just before connect.
    let mut accepted = [0; 8];
    stream.set_read_timeout(Some(Duration::from_secs(3)))?;
    stream.read_exact(&mut accepted)?;
    ensure!(u64::from_ne_bytes(accepted) == expected);
    Ok(stream)
}

#[cfg(not(target_os = "linux"))]
fn assist_socket(_expected: u64) -> anyhow::Result<UnixStream> {
    Err(Unsupported.into())
}

pub(super) fn assisted(
    ui: &mut UnixStream,
    raw: &str,
    endpoint: u64,
) -> anyhow::Result<Vec<Cookie<'static>>> {
    interact(ui, raw, assist_socket(endpoint)?)
}

pub(super) fn run(ui: &mut UnixStream, raw: &str) -> anyhow::Result<Vec<Cookie<'static>>> {
    let (_browser, socket) = launch(ui, LAUNCH)?;
    interact(ui, raw, socket)
}

fn interact(
    ui: &mut UnixStream,
    raw: &str,
    mut socket: UnixStream,
) -> anyhow::Result<Vec<Cookie<'static>>> {
    let origin = Url::parse(raw)?;
    ensure!(
        origin.scheme() == "https"
            && origin.username().is_empty()
            && origin.password().is_none()
            && origin.host_str().is_some()
            && raw.len() <= 1024
    );
    let end = Instant::now() + Duration::from_secs(300);
    let deadline = |seconds| end.min(Instant::now() + Duration::from_secs(seconds));
    send(&mut socket, raw.as_bytes(), false, deadline(8))?;
    let mut first = true;
    loop {
        let frame = receive(
            &mut socket,
            MAX_FRAME,
            deadline(if first { 65 } else { 23 }),
        )?;
        if first {
            match frame.as_slice() {
                b"KLUN" => return Err(Unsupported.into()),
                b"KLOM" => return Err(super::LowMemory.into()),
                _ => (),
            }
        }
        ensure!(frame.len() >= 8 && frame.starts_with(b"KLB1"));
        let width = u16::from_be_bytes([frame[4], frame[5]]) as usize;
        let height = u16::from_be_bytes([frame[6], frame[7]]) as usize;
        ensure!(
            (width == WIDTH && height == HEIGHT && frame.len() == MAX_FRAME)
                || (!first && width == 0 && height == 0 && frame.len() == 8)
        );
        first = false;
        send(ui, &frame, true, deadline(8))?;
        drop(frame);
        let command = receive(ui, 1029, deadline(180))?;
        ensure!(
            valid(std::str::from_utf8(&command)?),
            "invalid browser input"
        );
        send(&mut socket, &command, false, deadline(8))?;
        if command == b"done" {
            let packet = receive(&mut socket, MAX_SESSION + 4, deadline(23))?;
            return session(&packet, &origin);
        }
    }
}
