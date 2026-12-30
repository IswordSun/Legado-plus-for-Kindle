use super::{local_books, state_lock};
use axum::extract::{Query, Request, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{Html, IntoResponse};
use axum::routing::{get, post};
use axum::{Json, Router};
use futures::StreamExt;
use rand::{rngs::OsRng, Rng};
use files::{Kind, Upload, STORAGE};
use serde_json::{json, Value};
use std::error::Error;
use std::fs;
use std::io::{self, Write};
use std::net::Ipv4Addr;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use tokio::io::AsyncWriteExt;
use tokio::net::TcpListener;
use tokio::signal::unix::{signal, SignalKind};
use tokio::sync::{watch, Mutex};
use tokio::time::{sleep, timeout, Duration};

#[path = "kindle_phone_reading.rs"]
mod phone_reading;
#[path = "kindle_upload_files.rs"]
mod files;

const SESSION_LIMIT: Duration = Duration::from_secs(15 * 60);
const BODY_IDLE_LIMIT: Duration = Duration::from_secs(30);
type UploadError = (StatusCode, &'static str);

struct Transfer {
    code: String,
    state: PathBuf,
    incoming: PathBuf,
    closed: watch::Sender<bool>,
    transferring: Arc<Mutex<()>>,
    review_sources: bool,
    added: AtomicUsize,
    sources: AtomicUsize,
    fonts: AtomicUsize,
    dictionaries: AtomicUsize,
    wallpapers: AtomicUsize,
}

struct Firewall(PathBuf);

impl Firewall {
    fn open(script: PathBuf, address: Ipv4Addr, mask: Ipv4Addr, port: u16) -> io::Result<Self> {
        let mask = u32::from(mask);
        let prefix = mask.leading_ones();
        if prefix == 0 || mask != u32::MAX << (32 - prefix) {
            return Err(io::Error::other("invalid Wi-Fi subnet mask"));
        }
        let network = Ipv4Addr::from(u32::from(address) & mask);
        if !Command::new("/bin/sh").arg(&script)
            .args(["open", &format!("{network}/{prefix}"), &address.to_string(), &port.to_string()])
            .status()?.success() {
            return Err(io::Error::other("cannot open the local transfer port"));
        }
        Ok(Self(script))
    }
}

impl Drop for Firewall {
    fn drop(&mut self) {
        let _ = Command::new("/bin/sh").arg(&self.0).arg("close").status();
    }
}

impl Transfer {
    fn authorize(&self, headers: &HeaderMap) -> Result<(), UploadError> {
        if *self.closed.borrow() {
            return Err((StatusCode::GONE, "传书已结束"));
        }
        (headers.get("x-kindle-code").and_then(|code| code.to_str().ok()) == Some(self.code.as_str()))
            .then_some(()).ok_or((StatusCode::FORBIDDEN, "访问码不正确"))
    }
}

fn page() -> impl IntoResponse {
    ([(header::CACHE_CONTROL, "no-store"),
      (header::CONTENT_SECURITY_POLICY, "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")],
     Html(include_str!("upload.html")))
}

// One upload holds the transfer slot until this local decision. The browser
// cannot grant permission, change the batch after preview, or reuse a reply.
async fn review_sources(transfer: &Transfer, name: &str, sources: &Value) -> Result<(), UploadError> {
    let (count, first) = match sources {
        Value::Array(items) if !items.is_empty() => (items.len(), &items[0]),
        Value::Object(_) => (1, sources),
        _ => return Err((StatusCode::UNPROCESSABLE_ENTITY, "文件中没有书源")),
    };
    let title: String = first["bookSourceName"].as_str().unwrap_or_default()
        .chars().filter(|c| !c.is_control()).take(48).collect();
    let frame = json!({"reviewSources":count, "name":name, "title":title});
    let declined = (StatusCode::UNPROCESSABLE_ENTITY, "Kindle 未确认，已保留原有书源");
    {
        let mut out = io::stdout().lock();
        writeln!(out, "{frame}").and_then(|_| out.flush()).map_err(|_| declined)?;
    }
    let mut closed = transfer.closed.subscribe();
    tokio::select! {
        _ = closed.wait_for(|ended| *ended) => Err((StatusCode::GONE, "传书已结束")),
        result = reader_verdict(false) => match result {
            Ok(b'Y') if !*transfer.closed.borrow() => Ok(()),
            _ => Err(declined),
        }
    }
}

async fn receive(State(transfer): State<Arc<Transfer>>, Query(upload): Query<Upload>,
                 request: Request) -> Result<Json<Value>, UploadError> {
    transfer.authorize(request.headers())?;
    let slot = transfer.transferring.clone().try_lock_owned()
        .map_err(|_| (StatusCode::CONFLICT, "已有文件正在传输"))?;
    let length = request.headers().get(header::CONTENT_LENGTH).and_then(|value| value.to_str().ok())
        .and_then(|value| value.parse::<u64>().ok()).ok_or((StatusCode::LENGTH_REQUIRED, "缺少文件大小"))?;
    if length == 0 { return Err((StatusCode::BAD_REQUEST, "文件为空")); }
    let kind = upload.classify(length)?;
    let budget = match kind {
        Kind::Book => local_books::transfer_budget(&transfer.incoming, Path::new(&upload.name), 0),
        Kind::Dictionary => local_books::transfer_space(&transfer.incoming, 0, 3),
        _ => local_books::transfer_space(&transfer.incoming, 0, 1),
    }.map_err(|_| STORAGE)?;
    if length > budget { return Err(STORAGE); }
    let (staged, mut outputs) = upload.stage(&transfer.incoming, length)?;
    let mut index = 0;
    let mut body = request.into_body().into_data_stream();
    let mut closed = transfer.closed.subscribe();
    let disconnected = (StatusCode::BAD_REQUEST, "传输中断，请重试");
    let mut written = 0;
    loop {
        let next = tokio::select! {
            _ = closed.wait_for(|closed| *closed) => return Err((StatusCode::GONE, "传书已结束")),
            next = timeout(BODY_IDLE_LIMIT, body.next()) => next.map_err(|_| disconnected)?
        };
        let Some(bytes) = next else { break; };
        let bytes = bytes.map_err(|_| disconnected)?;
        if bytes.len() as u64 > length - written { return Err((StatusCode::PAYLOAD_TOO_LARGE, "文件大小有误")); }
        let mut chunk = bytes.as_ref();
        while !chunk.is_empty() {
            let (file, remaining) = outputs.get_mut(index).ok_or(disconnected)?;
            let n = (*remaining).min(chunk.len() as u64) as usize;
            file.write_all(&chunk[..n]).await.map_err(|_| STORAGE)?;
            *remaining -= n as u64;
            if *remaining == 0 {
                file.flush().await.map_err(|_| STORAGE)?;
                index += 1;
            }
            chunk = &chunk[n..];
        }
        written += bytes.len() as u64;
    }
    if written != length || index != outputs.len() { return Err(disconnected); }
    drop(outputs);
    if *closed.borrow() {
        return Err((StatusCode::GONE, "传书已结束"));
    }
    // Keep the uploaded file and transfer slot alive until the import finishes,
    // even if the browser drops its connection while waiting for the response.
    tokio::task::spawn_blocking(move || {
        let _slot = slot;
        let temporary = staged.path();
        let name = upload.name;
        if *transfer.closed.borrow() { return Err((StatusCode::GONE, "传书已结束")); }
        match kind {
            Kind::Font => {
                files::font(&transfer.state, &name, &temporary)?;
                transfer.fonts.fetch_add(1, Ordering::Relaxed);
                return Ok(Json(json!({"fonts": 1})));
            }
            Kind::Wallpaper => {
                files::wallpaper(&transfer.state, &name, &temporary)?;
                transfer.wallpapers.fetch_add(1, Ordering::Relaxed);
                return Ok(Json(json!({"wallpapers": 1})));
            }
            Kind::Dictionary => {
                let (count, skipped) = files::dictionary(&transfer.state, &name, &temporary,
                    || *transfer.closed.borrow())?;
                transfer.dictionaries.fetch_add(1, Ordering::Relaxed);
                return Ok(Json(json!({"dictionaries": 1, "entries": count, "skipped": skipped})));
            }
            Kind::Book | Kind::Sources => (),
        }
        if kind == Kind::Sources {
            // Import from the private temporary file. Never overwrite inbox/sources.json.
            let payload = fs::read(&temporary).map_err(|_| STORAGE)?;
            let sources = super::parse_source_import(&payload)
                .map_err(|_| (StatusCode::UNPROCESSABLE_ENTITY, "书源 JSON 解析失败"))?;
            drop(payload);
            if transfer.review_sources {
                tokio::runtime::Handle::current().block_on(review_sources(&transfer, &name, &sources))?;
            }
            if *transfer.closed.borrow() { return Err((StatusCode::GONE, "传书已结束")); }
            let result = tokio::runtime::Handle::current().block_on(async {
                let core = super::init_core(&transfer.state).await?;
                super::import_sources(&core, &transfer.state, sources).await
            }).map_err(|_| (StatusCode::UNPROCESSABLE_ENTITY, "导入失败，请检查书源规则和存储空间"))?;
            let count = result["imported"].as_u64().unwrap_or_default();
            transfer.sources.fetch_add(count as usize, Ordering::Relaxed);
            return Ok(Json(json!({"sources":count,"added":result["added"],"updated":result["updated"],
                                  "unchanged":result["unchanged"],"skipped":result["skipped"]})));
        }
        let added = match local_books::import_upload(&transfer.state, &temporary, Path::new(&name),
                                                    || *transfer.closed.borrow()) {
            Ok(Some(added)) => added,
            Ok(None) => return Err((StatusCode::GONE, "传书已结束")),
            Err(error) if error.downcast_ref::<io::Error>().is_some_and(|e| e.kind() == io::ErrorKind::StorageFull) => {
                return Err(STORAGE);
            }
            Err(error) => {
                eprintln!("Wi-Fi book import failed: {error}");
                let message = error.downcast_ref::<local_books::TxtContentError>()
                    .map_or("导入失败，请检查文件格式", |error| error.0);
                return Err((StatusCode::UNPROCESSABLE_ENTITY, message));
            }
        };
        if added { transfer.added.fetch_add(1, Ordering::Relaxed); }
        Ok(Json(json!({"added": added})))
    }).await.map_err(|error| {
        eprintln!("Wi-Fi book import task failed: {error}");
        (StatusCode::INTERNAL_SERVER_ERROR, "导入失败")
    })?
}

async fn finish(State(transfer): State<Arc<Transfer>>, headers: HeaderMap) -> Result<StatusCode, UploadError> {
    transfer.authorize(&headers)?;
    transfer.closed.send_replace(true);
    Ok(StatusCode::NO_CONTENT)
}

pub(super) async fn serve(state: &Path, address: Ipv4Addr, netmask: Option<Ipv4Addr>, interactive: bool)
    -> Result<Value, Box<dyn Error>>
{
    if !interactive && !address.is_loopback() {
        return Err("a local confirmation channel is required for Wi-Fi transfer".into());
    }
    if address.is_unspecified() || address.is_broadcast() || address.is_multicast() {
        return Err("expected one local interface address".into());
    }
    let _lock = state_lock(state, "wifi-upload.lock")?;
    let incoming = local_books::library(state).join(".wifi-upload");
    match fs::remove_dir_all(&incoming) {
        Ok(()) => (),
        Err(error) if error.kind() == io::ErrorKind::NotFound => (),
        Err(error) => return Err(error.into()),
    }
    let listener = TcpListener::bind((address, 0)).await?;
    let endpoint = listener.local_addr()?;
    let mut signal = signal(SignalKind::terminate())?;
    let firewall = if let Some(script) = std::env::var_os("KL_UPLOAD_FIREWALL") {
        Some(Firewall::open(script.into(), address, netmask.ok_or("missing Wi-Fi subnet mask")?, endpoint.port())?)
    } else { None };
    fs::create_dir_all(&incoming)?;
    let code = format!("{:08}", OsRng.gen_range(0..100_000_000_u32));
    let (closed, mut stopped) = watch::channel(false);
    let transfer = Arc::new(Transfer {
        code, state: state.to_owned(), incoming, closed, transferring: Arc::new(Mutex::new(())),
        // Headless loopback clients are used for local import regression tests.
        review_sources: interactive,
        added: AtomicUsize::new(0), sources: AtomicUsize::new(0), fonts: AtomicUsize::new(0),
        dictionaries: AtomicUsize::new(0), wallpapers: AtomicUsize::new(0),
    });
    let router = Router::new().route("/", get(|| async { page() })).route("/upload", post(receive))
        .route("/finish", post(finish)).with_state(transfer.clone());
    println!("{}", json!({"address": format!("http://{endpoint}"), "code": transfer.code}));
    io::stdout().flush()?;
    let closed = transfer.closed.clone();
    let result = axum::serve(listener, router).with_graceful_shutdown(async move {
        tokio::select! {
            _ = stopped.wait_for(|closed| *closed) => {}
            _ = signal.recv() => {}
            _ = sleep(SESSION_LIMIT) => {}
        }
        closed.send_replace(true);
        drop(firewall);
    }).await;
    let _ = fs::remove_dir(&transfer.incoming);
    result?;
    let mut reply = json!({"added": transfer.added.load(Ordering::Relaxed)});
    for (key, counter) in [("sources", &transfer.sources), ("fonts", &transfer.fonts),
                           ("dictionaries", &transfer.dictionaries), ("wallpapers", &transfer.wallpapers)] {
        let count = counter.load(Ordering::Relaxed);
        if count != 0 { reply[key] = json!(count); }
    }
    Ok(reply)
}

// A single browser may resume an existing login, never authenticate it.
// This router deliberately exposes neither the file endpoints nor a way to
// submit a password, site cookie or authorization code over plaintext Wi-Fi.
#[derive(Clone, Copy)]
enum PortalEnd { Cancel, Confirm, Receipt }

struct Authorization {
    endpoint: std::net::SocketAddr,
    network: u32,
    mask: u32,
    code: String,
    challenge: Value,
    failures: AtomicUsize,
    client: std::sync::OnceLock<std::net::IpAddr>,
    can_reply: bool,
    done: watch::Sender<Option<PortalEnd>>,
}

impl Authorization {
    fn accept(&self, remote: std::net::SocketAddr, headers: &HeaderMap) -> Result<(), StatusCode> {
        use std::net::IpAddr;
        let authority = self.endpoint.to_string();
        if !matches!(remote.ip(), IpAddr::V4(ip) if u32::from(ip) & self.mask == self.network)
            || !headers.get(header::HOST).is_some_and(|v| v.as_bytes() == authority.as_bytes())
            || headers.get(header::ORIGIN).is_some_and(|v| v.as_bytes() != format!("http://{authority}").as_bytes())
            || headers.get("sec-fetch-site").is_some_and(|v| v != "same-origin")
            || headers.contains_key(header::TRANSFER_ENCODING)
            || headers.get(header::CONTENT_LENGTH).is_some_and(|v| v != "0")
            || self.client.get().is_some_and(|ip| *ip != remote.ip()) {
            return Err(StatusCode::FORBIDDEN);
        }
        if self.done.borrow().is_some() { return Err(StatusCode::GONE); }
        if !headers.get("x-kindle-code").is_some_and(|v| v.as_bytes() == self.code.as_bytes()) {
            if self.failures.fetch_add(1, Ordering::Relaxed) >= 4 {
                self.done.send_if_modified(|result| {
                    if result.is_some() { return false; }
                    *result = Some(PortalEnd::Cancel);
                    true
                });
            }
            return Err(StatusCode::FORBIDDEN);
        }
        Ok(())
    }
}

async fn challenge(State(auth): State<Arc<Authorization>>,
                   axum::extract::ConnectInfo(peer): axum::extract::ConnectInfo<std::net::SocketAddr>,
                   headers: HeaderMap) -> Result<impl IntoResponse, StatusCode> {
    auth.accept(peer, &headers)?;
    if *auth.client.get_or_init(|| peer.ip()) != peer.ip() { return Err(StatusCode::FORBIDDEN); }
    Ok(([(header::CACHE_CONTROL, "no-store")], Json(auth.challenge.clone())))
}

async fn confirm(State(auth): State<Arc<Authorization>>,
                 axum::extract::ConnectInfo(peer): axum::extract::ConnectInfo<std::net::SocketAddr>,
                 headers: HeaderMap) -> Result<axum::response::Response, StatusCode> {
    auth.accept(peer, &headers)?;
    if auth.client.get() != Some(&peer.ip()) { return Err(StatusCode::FORBIDDEN); }
    let receipt = auth.can_reply && headers.get("x-kindle-receipt").is_some_and(|v| v == "1");
    if !auth.done.send_if_modified(|result| {
        if result.is_some() { return false; }
        *result = Some(if receipt { PortalEnd::Receipt } else { PortalEnd::Confirm });
        true
    }) { return Err(StatusCode::GONE); }
    if !receipt { return Ok(StatusCode::NO_CONTENT.into_response()); }
    // A notification is never an authorization. Only report the reader's
    // verdict for this request, never the credentials or previous account.
    let verdict = match timeout(Duration::from_secs(15), reader_verdict(true)).await {
        Ok(Ok(b'Y')) => "verified",
        Ok(Ok(b'P')) => "siteSessionRequired",
        Ok(Ok(b'N')) => "unverified",
        _ => "unknown",
    };
    Ok(([(header::CACHE_CONTROL, "no-store")], Json(json!({"result":verdict}))).into_response())
}

pub(super) async fn reader_verdict(notify: bool) -> io::Result<u8> {
    use std::os::fd::FromRawFd;
    use tokio::io::AsyncReadExt;
    // Same private --interactive socket as the source worker, owned here
    // only through the duplicated descriptor. Never read from the network.
    let fd = unsafe { libc::dup(3) };
    if fd < 0 { return Err(io::Error::last_os_error()); }
    let socket = unsafe { std::os::unix::net::UnixStream::from_raw_fd(fd) };
    socket.set_nonblocking(true)?;
    let mut socket = tokio::net::UnixStream::from_std(socket)?;
    if notify { socket.write_all(b"?").await?; }
    socket.read_u8().await
}

async fn open_portal(state: &Path, address: Ipv4Addr, netmask: Ipv4Addr)
    -> Result<(fs::File, Option<Firewall>, TcpListener, tokio::signal::unix::Signal), Box<dyn Error>> {
    let mask = u32::from(netmask);
    if mask == 0 || mask != u32::MAX << mask.trailing_zeros()
        || address.is_unspecified() || address.is_broadcast() || address.is_multicast() {
        return Err("invalid Wi-Fi address".into());
    }
    let lock = super::open_state_lock(state, "wifi-upload.lock")?;
    lock.try_lock()?;
    let stop = signal(SignalKind::terminate())?;
    let listener = TcpListener::bind((address, 0)).await?;
    let endpoint = listener.local_addr()?;
    let firewall = std::env::var_os("KL_UPLOAD_FIREWALL")
        .map(|script| Firewall::open(script.into(), address, netmask, endpoint.port())).transpose()?;
    Ok((lock, firewall, listener, stop))
}

pub(super) async fn phone_input(state: &Path, address: Ipv4Addr, netmask: Ipv4Addr,
                                source: String, revision: String, login: bool) -> Result<Value, Box<dyn Error>> {
    if source.trim().is_empty() || source.len() > 255 || source.chars().any(char::is_control)
        || revision.len() != 8 || !revision.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("invalid source label".into());
    }
    let (_lock, _firewall, listener, stop) = open_portal(state, address, netmask).await?;
    let mode = phone_reading::Mode::Input { source, revision, login };
    phone_reading::serve(listener, address, netmask.into(), mode, stop).await
}

pub(super) async fn authorize(state: &Path, address: Ipv4Addr, netmask: Ipv4Addr,
                              mode: &str, url: &str, qr: Option<String>, interactive: bool) -> Result<Value, Box<dyn Error>> {
    use base64::Engine;
    if !matches!(mode, "web" | "scan" | "code" | "reading") || url.len() > 1024 {
        return Err("invalid browser request".into());
    }
    // Use the exact target and QR matrix validated by the interactive worker.
    let target = reqwest::Url::parse(url)?;
    if target.scheme() != "https" || !target.username().is_empty() || target.password().is_some()
        || !target.domain().is_some_and(|host| host.contains('.')) {
        return Err("invalid authorization site".into());
    }
    let host = &target.as_str()["https://".len()..];
    let host = host.split(['/', '?', '#']).next().unwrap_or_default();
    let mut payload = json!({"mode":mode, "host":host, "url":url});
    if mode == "scan" {
        let bits = qr.ok_or("missing QR matrix")?;
        let size = (21..=177).step_by(4).find(|n| n*n == bits.len()).ok_or("invalid QR size")?;
        if !bits.bytes().all(|v| matches!(v, b'0' | b'1')) { return Err("invalid QR data".into()); }
        let modules = bits.bytes().map(|v| v - b'0').collect::<Vec<_>>();
        payload["size"] = json!(size);
        payload["qr"] = json!(base64::engine::general_purpose::STANDARD.encode(modules));
    } else if qr.is_some() { return Err("unexpected QR matrix".into()); }

    let (_lock, firewall, listener, mut stop) = open_portal(state, address, netmask).await?;
    let endpoint = listener.local_addr()?;
    let mask = u32::from(netmask);
    if mode == "reading" {
        let mode = phone_reading::Mode::Reading { host: host.to_owned(), url: target.to_string() };
        return phone_reading::serve(listener, address, mask, mode, stop).await;
    }
    let (done, mut ended) = watch::channel(None);
    let auth = Arc::new(Authorization {
        endpoint, network: u32::from(address) & mask, mask, challenge: payload,
        can_reply: interactive && mode != "code",
        code: format!("{:08}", OsRng.gen_range(0..100_000_000_u32)),
        failures: AtomicUsize::new(0), client: std::sync::OnceLock::new(), done,
    });
    let router = Router::new().route("/", get(|| async {
        ([(header::CACHE_CONTROL, "no-store"), (header::REFERRER_POLICY, "same-origin"),
          (header::CONTENT_SECURITY_POLICY, "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")],
         Html(include_str!("authorize.html")))
    })).route("/challenge", post(challenge)).route("/confirm", post(confirm)).with_state(auth.clone());
    println!("{}", json!({"address":format!("http://{endpoint}"),"code":auth.code}));
    io::stdout().flush()?;
    let service = router.into_make_service_with_connect_info::<std::net::SocketAddr>();
    let (shutdown, closing) = tokio::sync::oneshot::channel();
    let task = tokio::spawn(async move {
        axum::serve(listener, service).with_graceful_shutdown(async { let _ = closing.await; }).await
    });
    tokio::select! {
        _ = ended.wait_for(Option::is_some) => {}
        _ = stop.recv() => {}
        _ = sleep(Duration::from_secs(165)) => {}
    }
    let end = auth.done.send_replace(Some(PortalEnd::Cancel));
    let confirmed = matches!(end, Some(PortalEnd::Confirm | PortalEnd::Receipt));
    let _ = shutdown.send(());
    drop(firewall);
    // A client holding a connection open must not hold the login hostage.
    let grace = if matches!(end, Some(PortalEnd::Receipt)) { 15400 } else { 400 };
    let _ = timeout(Duration::from_millis(grace), task).await;
    Ok(json!({"confirmed":confirmed}))
}
