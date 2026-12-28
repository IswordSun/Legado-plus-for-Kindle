//! Single-use form builder or isolated display panel. Only the built-in QuickJS image
//! is a Wasm module. Website content is data, never host code or a WASI guest.
use std::io::{self, Read, Write};
mod machine;
#[cfg(not(feature = "aot"))]
mod vm;
use machine::Machine;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const FORM_DOM: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/form.qbc"));
const PANEL_DOM: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/panel.qbc"));
const MAX_JSON: usize = 16 * 1024;
const MAX_REQUESTS: usize = 3;
const MAX_INPUT: usize = 768 * 1024;
const MAX_SOURCES: usize = 2 * 1024 * 1024;
const MAX_INIT: usize = 64 * 1024;
const MAX_STATIC: usize = 16;
// Reuse up to six unspent static slots without increasing total work.
const MAX_SCRIPTS: usize = 18;
const MAX_LATE: usize = 8;
// Wasmi and the AOT reactor count different units. AOT counts every
// original Wasm instruction, plus bytes copied/filled and pages grown.
#[cfg(not(feature = "aot"))]
mod fuel {
    pub const BOOT_FUEL: u64 = 120_000_000;
    pub const BASE_FUEL: u64 = 100_000_000;
    pub const SCRIPT_DOM_FUEL: u64 = 100_000_000;
    // Nested module and storage checks cost more interpreter instructions.
    // Reassign only unspent bootstrap fuel, never reset it per resource.
    pub const PAGE_CARRY: u64 = 32_000_000;
    pub const PARSE_FUEL_PER_BYTE: u64 = 2800;
    pub const SINGLE_PARSE_FUEL: u64 = MAX_PARSE_FUEL;
    pub const MAX_PARSE_FUEL: u64 = 232_000_000;
}
#[cfg(feature = "aot")]
mod fuel {
    pub const BOOT_FUEL: u64 = 120_000_000;
    pub const BASE_FUEL: u64 = 100_000_000;
    pub const SCRIPT_DOM_FUEL: u64 = 115_000_000;
    pub const PAGE_CARRY: u64 = 20_000_000;
    pub const PARSE_FUEL_PER_BYTE: u64 = 2400;
    pub const SINGLE_PARSE_FUEL: u64 = 950_000_000;
    pub const MAX_PARSE_FUEL: u64 = 1_650_000_000;
}
use fuel::*;
const MAX_OUTPUT: usize = 32 * 1024;
// Two 16K UTF-16 areas even if each code unit needs a JSON escape.
const MAX_STORAGE: usize = 200 * 1024;

#[cfg(target_os = "linux")]
fn isolate() -> Result<()> {
    // No inherited worker descriptors or supplementary groups. Dropping
    // credentials clears PDEATHSIG, so arm it again and recheck the parent.
    unsafe {
        let parent = libc::getppid();
        for fd in 3..1024 {
            libc::close(fd);
        }
        if libc::geteuid() == 0
            && (libc::setgroups(0, std::ptr::null()) != 0
                || libc::setgid(65534) != 0
                || libc::setuid(65534) != 0)
        {
            return Err("uid".into());
        }
        if parent <= 1
            || libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL, 0, 0, 0) != 0
            || libc::getppid() != parent
        {
            return Err("parent".into());
        }
        for (resource, limit) in [
            (libc::RLIMIT_CORE, 0),
            (libc::RLIMIT_CPU, 5),
            (libc::RLIMIT_AS, 48 * 1024 * 1024),
        ] {
            let r = libc::rlimit {
                rlim_cur: limit,
                rlim_max: limit,
            };
            if libc::setrlimit(resource, &r) != 0 {
                return Err("limit".into());
            }
        }
    }
    Ok(())
}

fn read_frame(input: &mut impl Read, limit: usize) -> Result<Vec<u8>> {
    let mut header = [0; 4];
    input.read_exact(&mut header)?;
    let len = u32::from_be_bytes(header) as usize;
    if !(1..=limit).contains(&len) {
        return Err("frame".into());
    }
    let mut data = vec![0; len];
    input.read_exact(&mut data)?;
    Ok(data)
}

fn write_frame(output: &mut impl Write, data: &[u8]) -> Result<()> {
    output.write_all(&(data.len() as u32).to_be_bytes())?;
    output.write_all(data)?;
    output.flush()?;
    Ok(())
}

fn evaluate(
    mut remaining: usize,
    storage: Option<Vec<u8>>,
    save_local: bool,
    input: &mut impl Read,
    output: &mut impl Write,
) -> Result<Vec<u8>> {
    let mut store = Machine::start(BOOT_FUEL)?;
    let seeded = storage.is_some();
    if let Some(seed) = storage {
        std::str::from_utf8(&seed)?;
        store.write(&seed)?;
        if store.invoke("seed_storage", seed.len() as i32)? != 0 {
            return Err("storage seed".into());
        }
    }
    let mut parse_credit = MAX_PARSE_FUEL;
    let mut execute = |store: &mut Machine, len: usize, leave: bool, metered: bool| -> Result<()> {
        let extra = if metered {
            parse_credit.min(len as u64 * PARSE_FUEL_PER_BYTE)
        } else {
            0
        };
        let before = store.get_fuel()?;
        // A single dense script must not spend the entire page's
        // evaluation budget while still compiling. On older CPUs that
        // can trigger RLIMIT_CPU before Wasmi reports a parser error.
        // Reserve the excess outside the store, not in the guest VM.
        let available = (before + extra).min(SINGLE_PARSE_FUEL);
        store.set_fuel(available)?;
        if store.invoke("compile_js", len as i32)? != 0 {
            return Err("compile".into());
        }
        // Debit only actual parser work. Any unused grant disappears from
        // this call before execution, including before the first microtask.
        let used = available - store.get_fuel()?;
        let charged = extra.min(used);
        parse_credit -= charged;
        store.set_fuel(before - (used - charged))?;
        if store.invoke("run_js", i32::from(leave))? != 0 {
            return Err("evaluation".into());
        }
        Ok(())
    };
    // All entry points are fixed Wasm exports. Replies and events cross as
    // length-delimited strings, never by compiling quoted JavaScript.
    let invoke =
        |store: &mut Machine, name: &'static str, arg: i32, output: bool| -> Result<Vec<u8>> {
            let n = store.invoke(name, arg)?;
            let limit = if name == "__formStorage" {
                MAX_STORAGE
            } else {
                MAX_OUTPUT
            };
            if (!output && n != 0) || (output && !(1..=limit as i32).contains(&n)) {
                return Err("DOM callback".into());
            }
            if output {
                Ok(store.scratch(n as usize)?.to_vec())
            } else {
                Ok(Vec::new())
            }
        };
    let json =
        |store: &mut Machine, name: &'static str, data: &[u8], output: bool| -> Result<Vec<u8>> {
            std::str::from_utf8(data)?;
            store.write(data)?;
            invoke(store, name, data.len() as i32, output)
        };
    let mut count = 0;
    let mut source_bytes = 0usize;
    let mut deferred = false;
    let mut panel = false;
    let mut metadata = false;
    while remaining != 0 {
        if count > MAX_STATIC || remaining < 4 {
            return Err("count".into());
        }
        let mut header = [0u8; 4];
        input.read_exact(&mut header)?;
        let size = u32::from_be_bytes(header);
        let len = (size & 0x7fff_ffff) as usize;
        if len == 0 || len > remaining - 4 || len > MAX_INPUT || (count == 0 && len > MAX_INIT) {
            return Err("segment".into());
        }
        remaining -= 4 + len;
        // The worker marks the first deferred script in the length prefix.
        // This is a separate evaluation to preserve script directive prologues.
        if size & (1 << 31) != 0 {
            if count == 0 || deferred {
                return Err("defer".into());
            }
            deferred = true;
            invoke(&mut store, "__beginDeferred", 0, false)?;
        }
        if count > 0 {
            source_bytes += len;
            if source_bytes > MAX_SOURCES {
                return Err("source budget".into());
            }
            if metadata {
                invoke(&mut store, "__enterScript", (count - 1) as i32, false)?;
            }
        }
        // Never allocate the whole 2 MiB graph in the helper. The worker
        // has already verified each resource, including any integrity hash.
        let script = store.scratch(len)?;
        input.read_exact(script)?;
        if script.contains(&0) {
            return Err("script".into());
        }
        std::str::from_utf8(script)?;
        if count == 0 {
            panel = script.starts_with(b"globalThis.__loginPanel=true;");
            metadata = script.starts_with(b"globalThis.__loginScripts=");
            if seeded && !metadata {
                return Err("storage outside main document".into());
            }
        }
        let page_script = count > 0 && metadata;
        execute(&mut store, len, page_script, page_script)?;
        if count == 0 {
            let dom = if panel { PANEL_DOM } else { FORM_DOM };
            // Bytecode is exclusively the immutable, build-time DOM. The
            // packet format has no way to pass bytecode to this function.
            store.write(dom)?;
            if store.invoke("install_dom", dom.len() as i32)? != 0 {
                return Err("DOM initialization".into());
            }
            // A dynamic login form can use a small part of the unused
            // bootstrap budget. Persistent panels keep their original cap.
            let spare = if panel {
                0
            } else {
                store
                    .get_fuel()?
                    .min(if metadata { PAGE_CARRY } else { 20_000_000 })
            };
            let script_dom = if metadata { SCRIPT_DOM_FUEL } else { 0 };
            store.set_fuel(BASE_FUEL + spare + script_dom)?;
        }
        count += 1;
    }
    if count < 2 {
        return Err("empty".into());
    }
    invoke(&mut store, "__finishForm", 0, false)?;
    let mut writes = 0;
    let limit = if panel { 2 } else { MAX_REQUESTS };
    let mut scripts = 0;
    let mut requests = 0;
    loop {
        let path = invoke(&mut store, "__nextJSON", 0, true)?;
        // Commit only pre-input writes, before each GET and before emitting
        // the final form. The worker validates each assignment independently.
        let cookies = if panel {
            false
        } else {
            loop {
                let item = invoke(&mut store, "__cookieWrite", 0, true)?;
                if item == b"-" || item == b"!" {
                    break item == b"-";
                }
                writes += 1;
                if writes > 8 || item.len() > 4096 || !item.contains(&b'=') {
                    return Err("cookie budget".into());
                }
                write_frame(output, &[b"KLCW", item.as_slice()].concat())?;
            }
        };
        if path == b"-" {
            if panel {
                break;
            }
            let result = invoke(&mut store, "__formHTML", 0, true)?;
            if save_local || result.starts_with(b"KLN1") {
                if !seeded {
                    return Err("unexpected navigation".into());
                }
                // KLW2 adds a private final localStorage frame. The DOM
                // omits sessionStorage unless moving to another document.
                // Finish serializing before exposing even the first frame.
                let snapshot = invoke(&mut store, "__formStorage", 0, true)?;
                write_frame(output, &result)?;
                return Ok(snapshot);
            }
            return Ok(result);
        }
        if let Some(spec) = path.strip_prefix(b"!") {
            if panel
                || scripts >= MAX_LATE
                || count > MAX_SCRIPTS // count includes the initial metadata frame
                || !(1..=8192).contains(&spec.len())
            {
                return Err("dynamic script limit".into());
            }
            scripts += 1;
            count += 1;
            write_frame(output, &[b"KLS1", spec].concat())?;
            // Only the worker selects an anonymous HTTPS resource. As with
            // static scripts, evaluate text in its own global script, never
            // splice it into a callback or pass it to the bytecode loader.
            let text = read_frame(input, 64 * 1024)?;
            source_bytes += text.len();
            if source_bytes > MAX_SOURCES || text.contains(&0) {
                return Err("source budget".into());
            }
            std::str::from_utf8(&text)?;
            store.write(&text)?;
            // Approved late resources draw from the same unspent parser
            // allowance as static tags. Never reset credit per request.
            execute(&mut store, text.len(), true, metadata)?;
            invoke(&mut store, "__loadedScript", 0, false)?;
            continue;
        }
        if requests == limit {
            return Err("request limit".into());
        }
        requests += 1;
        let path = std::str::from_utf8(&path)?;
        if path.len() > 1024
            || !path.starts_with('/')
            || path.contains("//")
            || path.contains(['\\', '#', ' '])
            || path.chars().any(char::is_control)
        {
            return Err("path".into());
        }
        let opcode = if panel { b"KLJ1" } else { b"KLF1" };
        write_frame(output, &[opcode, path.as_bytes()].concat())?;
        let reply = read_frame(input, MAX_JSON)?;
        if cookies {
            write_frame(output, b"KLCR")?;
            let update = read_frame(input, MAX_JSON)?;
            json(&mut store, "__cookieRefresh", &update, false)?;
        }
        json(&mut store, "__replyJSON", &reply, false)?;
    }
    if panel {
        // One batch of display images may be declared before interaction.
        // JS receives dimensions only. It cannot issue later requests or
        // inspect image bytes, the cookie jar or decoded pixels.
        let paths = invoke(&mut store, "__panelAssets", 0, true)?;
        if paths != b"-" {
            if paths.len() > 4096 || !paths.starts_with(b"[") {
                return Err("image list".into());
            }
            write_frame(output, &[b"KLI1", paths.as_slice()].concat())?;
            let sizes = read_frame(input, 128)?;
            json(&mut store, "__panelLoaded", &sizes, false)?;
        }
        let first = invoke(&mut store, "__formHTML", 0, true)?;
        if !first.starts_with(b"KLR1") {
            return Ok(first);
        }
        write_frame(output, &first)?;
        // The owner selects the event and value. Messages are JSON data,
        // never executable code. Bound both each callback and the session.
        for _ in 0..=256 {
            let message = read_frame(input, 256)?;
            if message == b"KLEND" {
                return Ok(b"KLEND".to_vec());
            }
            store.set_fuel(BASE_FUEL * 4 / 5)?;
            let frame = json(&mut store, "__panelEvent", &message, true)?;
            if !frame.starts_with(b"KLD1") || frame.len() > 8192 {
                return Err("panel".into());
            }
            write_frame(output, &frame)?;
        }
        return Err("event limit".into());
    }
    Err("request limit".into())
}

fn serve() -> Result<()> {
    #[cfg(target_os = "linux")]
    isolate()?;
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    let mut size = [0; 4];
    input.read_exact(&mut size)?;
    let save_local = &size == b"KLW2";
    let storage = if save_local || &size == b"KLW1" {
        let seed = read_frame(&mut input, MAX_STORAGE)?;
        input.read_exact(&mut size)?;
        Some(seed)
    } else {
        None
    };
    let len = u32::from_be_bytes(size) as usize;
    if !(1..=MAX_SOURCES + MAX_INIT + 4 * (MAX_STATIC + 1)).contains(&len) {
        return Err("packet".into());
    }
    let html = evaluate(len, storage, save_local, &mut input, &mut output)?;
    write_frame(&mut output, &html)
}

fn main() {
    // A failure closes the private channel without emitting an HTML form.
    if serve().is_err() {
        std::process::exit(1);
    }
}
