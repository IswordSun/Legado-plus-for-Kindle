//! Native login bridge. Form data travels as JS bindings, never script text.
//! Only the source's own button at a checked index may execute.
use super::{eval_js_with_bindings, with_js_http_backoff, with_js_source};
use crate::{kindle_source_session as session, model::book_source::BookSource};
use base64::Engine;
use rquickjs::{function::Rest, Ctx, Exception, Value as JsValue};
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, Ordering};
use std::{
    cell::Cell,
    collections::HashMap,
    io::{Read, Write},
    os::fd::FromRawFd,
    os::unix::net::UnixStream,
    path::Path,
    time::{Duration, Instant},
};

#[path = "kindle_web_auth.rs"]
mod web_auth;
#[path = "kindle_source_phone.rs"]
pub(crate) mod phone;

thread_local! {
    static SUBMITTING: Cell<bool> = const { Cell::new(false) };
    static ACTIVE: Cell<bool> = const { Cell::new(false) };
    static PROMPTS: Cell<u8> = const { Cell::new(0) };
}
pub(super) fn active() -> bool {
    ACTIVE.with(Cell::get)
}
static INTERACTIVE: AtomicBool = AtomicBool::new(false);
pub fn enable_interactive() {
    INTERACTIVE.store(true, Ordering::Relaxed);
}

pub(super) fn check_url(url: &reqwest::Url) -> anyhow::Result<()> {
    let local = matches!(url.host_str(), Some("127.0.0.1" | "[::1]" | "localhost"));
    anyhow::ensure!(
        url.scheme() == "https" || (url.scheme() == "http" && local),
        "insecure source login"
    );
    Ok(())
}

fn side_channel(seconds: u64) -> anyhow::Result<UnixStream> {
    let fd = unsafe { libc::dup(3) };
    anyhow::ensure!(fd >= 0);
    // SAFETY: dup just returned a new descriptor, owned solely by this stream.
    let channel = unsafe { UnixStream::from_raw_fd(fd) };
    channel.set_read_timeout(Some(Duration::from_secs(seconds)))?;
    channel.set_write_timeout(Some(Duration::from_secs(8)))?;
    Ok(channel)
}

// Separate duplex socket, never stdin (JSON) or stdout (the final reply).
// Pausing in the original invocation avoids re-sending earlier POST requests.
fn prompt(site: &str) -> anyhow::Result<String> {
    const LIMIT: usize = 192 * 1024;
    anyhow::ensure!(
        PROMPTS.with(|n| n.replace(n.get().saturating_add(1))) < 3,
        "too many challenges"
    );
    let image = if site.starts_with("data:image/") {
        let (_, raw) = site
            .split_once(";base64,")
            .ok_or_else(|| anyhow::anyhow!("image"))?;
        anyhow::ensure!(raw.len() <= 4 * LIMIT / 3);
        base64::engine::general_purpose::STANDARD.decode(raw)?
    } else if site.starts_with("https://") || site.starts_with("http://") {
        let url = reqwest::Url::parse(site)?;
        check_url(&url)?;
        super::js_http_wait_for_rate(site);
        let response = super::send_scoped_response(
            super::js_client("javascript", true).get(url),
            None,
            super::BodyFormat {
                charset: None,
                binary: true,
            },
            None,
        )?;
        anyhow::ensure!(response.code == 200 && response.body.len() <= LIMIT * 2);
        hex::decode(response.body)?
    } else {
        Vec::new()
    };
    anyhow::ensure!(image.len() <= LIMIT);
    let mut channel = side_channel(120)?;
    channel.write_all(&(image.len() as u32).to_be_bytes())?;
    channel.write_all(&image)?;
    let start = Instant::now();
    let mut answer = Vec::new();
    for _ in 0..=96 {
        let mut byte = [0];
        channel.read_exact(&mut byte)?;
        if byte[0] == b'\n' {
            break;
        }
        answer.push(byte[0]);
    }
    super::JS_EVAL_DEADLINE.with(|cell| cell.set(cell.get().map(|end| end + start.elapsed())));
    anyhow::ensure!(!answer.is_empty() && answer.len() <= 96);
    Ok(String::from_utf8(answer)?)
}
pub(super) fn verification<'js>(
    ctx: Ctx<'js>,
    args: Rest<JsValue<'js>>,
) -> rquickjs::Result<String> {
    if !INTERACTIVE.load(Ordering::Relaxed) {
        super::unavailable_verification(ctx, args)?;
        unreachable!()
    }
    let site = args
        .0
        .into_iter()
        .next()
        .map(super::js_callback_arg_to_string)
        .unwrap_or_default();
    prompt(&site).map_err(|_| Exception::throw_message(&ctx, "verification unavailable"))
}
#[path = "kindle_login_form.rs"]
mod login_form;
use login_form::{code, collect_input, is_v2, rejected, render, Action, MAX_FRAME, MAX_STEPS};

pub fn kind(ui: Option<&str>, url: Option<&str>, check: Option<&str>) -> Option<&'static str> {
    let url = url.unwrap_or_default().trim();
    if ui.is_some_and(|v| !v.trim().is_empty()) {
        Some("loginForm")
    } else if url.starts_with("https://") || url.starts_with("http://") || url.starts_with("/") && !url.starts_with("//") || url.starts_with("./") {
        Some("loginWeb")
    } else if !url.is_empty() {
        Some("loginForm")
    } else if check.is_some_and(|v| !v.trim().is_empty()) {
        Some("loginCheck")
    } else {
        None
    }
}
pub fn status(source: &str) -> &'static str {
    session::login_state(source)
}

// Capabilities are computed when listing sources. Never execute exploreUrl
// at that point: it can fetch user data or run arbitrary source scripts.
const SHELF_NAMES: &[&str] = &["我的书架", "我的書架", "个人书架", "個人書架", "我的藏书", "我的藏書"];

pub fn declares_shelf(explore: Option<&str>) -> bool {
    let Some(text) = explore.map(str::trim) else { return false };
    let named = SHELF_NAMES.iter().any(|name| text.contains(name));
    if text.starts_with("@js:") || text.starts_with("<js>") {
        return named;
    }
    if !named && !text.contains("\\u") {
        return false;
    }
    crate::service::book_service::parse_explore_menu(text.to_owned())
        .is_ok_and(|entries| shelf_target(&entries).is_ok())
}

#[derive(Debug, thiserror::Error)]
pub enum ShelfIssue {
    #[error("personal shelf requires login")]
    Login,
    #[error("no unique personal shelf in discovery")]
    Missing,
    #[error("personal shelf requires third-party session forwarding")]
    Delegation,
}

// Only use a named, navigable personal entry. A heading or a public
// recommendation must never be interpreted as the reader's own library.
pub fn shelf_target(kinds: &[crate::model::book_source::ExploreKind]) -> Result<&str, ShelfIssue> {
    let mut entries = kinds.iter().filter_map(|item| {
        let title = item.title.trim_start_matches(|c: char| c.is_whitespace() ||
            matches!(c, '📚' | '📖' | '📁' | '🗂' | '👤' | '\u{fe0f}')).trim_end();
        let personal = SHELF_NAMES.iter().any(|name| title.strip_prefix(name).is_some_and(|suffix|
            matches!(suffix.trim(), "" | "（全部）" | "(全部)")));
        item.url.as_deref().map(str::trim).filter(|url| personal && !url.is_empty())
    });
    let url = entries.next().ok_or(ShelfIssue::Missing)?;
    if entries.any(|other| other != url) {
        return Err(ShelfIssue::Missing);
    }
    if session::site_cookie::has_reference(url.as_bytes()) {
        return Err(ShelfIssue::Delegation);
    }
    Ok(url)
}

pub fn has_personal_shelf(ui: Option<&Value>) -> bool {
    let parsed: Value;
    let buttons = match ui {
        Some(Value::String(text)) if text.contains("personalShelf") => {
            let Ok(value) = serde_json::from_str(text) else {
                return false;
            };
            parsed = value;
            parsed.as_array()
        }
        Some(value) => value.as_array(),
        None => None,
    };
    buttons.is_some_and(|list| {
        list.iter()
            .any(|b| b["personalShelf"] == true && b["deviceAuthorization"].is_object())
    })
}

// The legacy search convention has no separate identity check. It is
// unsafe to treat ordinary, public search results as the user's own books.
pub fn check_shelf_grant(source: &BookSource) -> bool {
    let Some(ui) = source.login_ui.as_deref() else { return false };
    let Ok(items) = serde_json::from_str::<Vec<Value>>(ui) else { return false };
    let grants = items.iter().filter(|b| b["deviceAuthorization"].is_object());
    let count = grants.clone().count();
    let mut shelves = grants.filter(|b| b["personalShelf"] == true);
    let Some(button) = shelves.next() else { return false };
    let origin = button["deviceProgress"]["origin"].as_str();
    shelves.next().is_none() && (count == 1 || origin.is_some())
        && session::site_cookie::has_device_grant(&source.book_source_url, origin)
}

/// Called on a blocking worker only. No script-supplied headers, redirects,
/// phone credentials or fallback to anonymous requests on an expired grant.
pub fn device_request(
    source: &str,
    origin: &str,
    url: reqwest::Url,
    progress: Option<(&str, &str)>,
    limit: usize,
    timeout: Duration,
) -> anyhow::Result<Vec<u8>> {
    use session::site_cookie;
    anyhow::ensure!(
        url.scheme() == "https"
            && url.origin().ascii_serialization() == origin
            && url.username().is_empty()
            && url.password().is_none()
            && url.fragment().is_none()
    );
    let client = site_cookie::client().timeout(timeout).build()?;
    let mut request = match progress {
        None => client.get(url),
        Some((book, chapter)) => client
            .post(url)
            .header("Content-Type", "application/json")
            .body(json!({"bookId":book, "chapterId":chapter}).to_string()),
    }
    .build()?;
    let bound = site_cookie::bind(source, &mut request, Some(origin))?
        .filter(|b| b.device)
        .ok_or_else(|| anyhow::anyhow!("device authorization required"))?;
    let response = client.execute(request)?;
    anyhow::ensure!(response.status().is_success());
    let mut bytes = Vec::new();
    response.take(limit as u64 + 1).read_to_end(&mut bytes)?;
    anyhow::ensure!(bytes.len() <= limit && !bound.reflected(std::str::from_utf8(&bytes)?));
    Ok(bytes)
}

fn evaluate(
    source: &BookSource,
    path: &Path,
    script: &str,
    form: &Value,
    state: &Value,
) -> anyhow::Result<String> {
    let bindings = HashMap::from([
        ("__loginFields".to_owned(), form.clone()),
        ("__loginState".to_owned(), state.clone()),
    ]);
    let key = &source.book_source_url;
    let backoff = path.join("source-backoff").join(super::md5_hex(key));
    let url = source
        .login_url
        .as_deref()
        .map(code)
        .filter(|s| !s.starts_with("https://") && !s.starts_with("http://"));
    super::take_js_webview_requirement();
    super::take_js_timeout();
    ACTIVE.with(|flag| flag.set(true));
    let value = with_js_http_backoff(backoff, source.enabled_cookie_jar != Some(false), || {
        with_js_source(
            source.js_lib.as_deref(),
            url,
            Some(&source.book_source_name),
            Some(key),
            None,
            None,
            None,
            None,
            || eval_js_with_bindings(script, "", key, &bindings),
        )
    });
    ACTIVE.with(|flag| flag.set(false));
    value?
}


// The UI only sees display fields and a layout id. Keep state, scripts,
// provisional cookies and authentication headers in this single worker.
fn ask_form(form: Value, revision: &str, layout: &str) -> anyhow::Result<(usize, Value)> {
    let bytes = serde_json::to_vec(&json!({"result":form}))?;
    anyhow::ensure!(bytes.len() <= MAX_FRAME);
    let mut socket = side_channel(180)?;
    socket.write_all(&(0x8000_0000 | bytes.len() as u32).to_be_bytes())?;
    socket.write_all(&bytes)?;
    let mut size = [0; 4];
    socket.read_exact(&mut size)?;
    let size = u32::from_be_bytes(size) as usize;
    anyhow::ensure!((1..=MAX_FRAME).contains(&size));
    let mut bytes = vec![0; size];
    socket.read_exact(&mut bytes)?;
    let mut response: Value = serde_json::from_slice(&bytes)?;
    anyhow::ensure!(
        response["action"] == "submit"
            && response["layout"] == layout
            && response["revision"] == revision
            && response["form"].is_object()
    );
    let index = response["index"]
        .as_u64()
        .filter(|&n| n < 96)
        .ok_or_else(|| anyhow::anyhow!("no button"))?;
    Ok((index as usize, response["form"].take()))
}

fn perform(
    source: &BookSource,
    path: &Path,
    command: &str,
    fields: &Value,
    state: &Value,
) -> anyhow::Result<String> {
    let script = login_form::submit_script(command);
    SUBMITTING.with(|flag| flag.set(true));
    let result = evaluate(source, path, &script, fields, state);
    SUBMITTING.with(|flag| flag.set(false));
    result
}

#[derive(Debug, thiserror::Error)]
#[error("source login status unavailable")]
pub struct StatusUnavailable;

pub(crate) async fn recover_read(
    source: &BookSource, read: session::LoginRead, landed: String, backoff: std::path::PathBuf,
) -> anyhow::Result<bool> {
    let site = source.book_source_url.clone();
    let entry = source.login_url.clone().unwrap_or_default();
    let config = source.login_web_auth.clone();
    tokio::task::spawn_blocking(move || {
        read.recover(&landed, |requested, jar| {
            let Some(config) = config else { return Ok(None) };
            let Ok(plan) = web_auth::Plan::new(&site, entry.trim(), &config, false) else { return Ok(None) };
            if [&plan.check, &plan.start, &plan.callback].iter().any(|u| u.path() == requested.path()) {
                return Ok(None);
            }
            phone::recheck(&plan, jar)
        })
    }).await?.map_err(|error| {
        if let Some(limit) = error.downcast_ref::<crate::crawler::fetcher::SourceHttpRateLimited>() {
            limit.store(&backoff);
            error
        } else {
            StatusUnavailable.into()
        }
    })
}

pub fn run(
    source: &BookSource,
    path: &Path,
    action: &str,
    index: Option<usize>,
    form: &Value,
    expected: Option<&str>,
    revision: &str,
) -> anyhow::Result<Value> {
    let key = &source.book_source_url;
    let mode = kind(
        source.login_ui.as_deref(),
        source.login_url.as_deref(),
        source.login_check_js.as_deref(),
    );
    let web = mode == Some("loginWeb") && source.login_web_auth.is_some();
    let reply = |outcome: &str| json!({"kind":mode, "status":status(key), "outcome":outcome, "webAuth":web});
    if action == "logout" {
        session::forget(key);
        return Ok(reply("logout"));
    }
    if mode == Some("loginWeb") && action == "open" {
        let entry = source.login_url.as_deref().unwrap_or_default().trim();
        if let Some(config) = &source.login_web_auth {
            let Ok(plan) = web_auth::Plan::new(key, entry, config, false) else {
                return Ok(reply("invalidAuth"));
            };
            if source.enabled_cookie_jar == Some(false) { return Ok(reply("invalidAuth")); }
            let attempt = session::LoginAttempt::begin(key)?;
            match phone::authorize(plan) {
                Ok(store) => {
                    attempt.commit_web(&store)?;
                    return Ok(reply("success"));
                }
                Err(outcome) => return Ok(reply(outcome)),
            }
        }
        let target = url::Url::parse(key).and_then(|base| base.join(entry));
        return Ok(reply(phone::link(target.as_ref().map(|u| u.as_str()).unwrap_or(entry))));
    }
    if mode != Some("loginForm") || action == "status" {
        return Ok(reply("info"));
    }
    anyhow::ensure!(matches!(action, "open" | "submit"));
    let ui = source.login_ui.as_deref().unwrap_or_default().trim();
    let v2 = is_v2(ui);
    let interactive = v2 && action == "open" && INTERACTIVE.load(Ordering::Relaxed);
    // loginUi itself may call scripts that issue requests or set credentials.
    let attempt = session::LoginAttempt::begin(key)?;
    let mut state = json!({});
    let mut retry = false;
    let controls = |state: &Value| {
        login_form::controls(ui, v2, |script| evaluate(source, path, script, &json!({}), state))
    };
    let mut items = controls(&state)?;
    for step in 0..MAX_STEPS {
        let hash = super::md5_hex(&serde_json::to_string(&(step, &items))?);
        let safe = render(&items, v2)?;
        let (index, input) = if action == "open" {
            let mut result = reply("form");
            result["items"] = json!(safe);
            result["layout"] = json!(hash);
            if !interactive {
                return Ok(result);
            }
            result["revision"] = json!(revision);
            result["retry"] = json!(retry);
            ask_form(result, revision, &hash)?
        } else {
            anyhow::ensure!(expected == Some(hash.as_str()));
            (
                index.ok_or_else(|| anyhow::anyhow!("no button"))?,
                form.clone(),
            )
        };
        let command = match login_form::action(&items, &safe, index, v2)? {
            Action::Link(name) => return Ok(reply(phone::link(name))),
            Action::Script(command) => command,
        };
        let button = &items[index];
        let fields = collect_input(&items, &safe, &input, v2, ui.is_empty())?;
        let prior = attempt.snapshot();
        phone::take();
        let output =
            phone::with_button(button, || perform(source, path, &command, &fields, &state));
        if super::take_js_webview_requirement() {
            return Ok(reply("browser"));
        }
        if let Some(outcome) = phone::failure() {
            return Ok(reply(outcome));
        }
        let value = output?;
        let mut result = login_form::parse_result(&value, v2)?;
        if rejected(&result) {
            if phone::used() {
                return Ok(reply(phone::take().unverified()));
            }
            if !interactive || !result["error"].is_object() {
                return Ok(reply("rejected"));
            }
            // Do not repeat a code request, leak server messages or retain
            // headers from a failed attempt when the user corrects a field.
            attempt.restore(prior);
            retry = true;
            continue;
        }
        if !v2
            && matches!(
                command.trim_end_matches(';').trim(),
                "logout()" | "source.removeLoginHeader()"
            )
        {
            drop(attempt);
            session::forget(key);
            return Ok(reply("logout"));
        }
        if v2 && result["login"].is_object() {
            let login = perform(source, path, "login()", &result["login"], &state);
            if super::take_js_webview_requirement() {
                return Ok(reply("browser"));
            }
            result = serde_json::from_str(&login?).unwrap_or_default();
            if rejected(&result) {
                return Ok(reply("rejected"));
            }
        } else if v2
            && result["close"] == true
            && result["login"] != true
            && result["success"] != true
        {
            return Ok(reply("close"));
        } else if v2
            && result["state"].is_object()
            && result["login"] != true
            && result["success"] != true
        {
            if phone::used() {
                return Ok(reply(phone::take().unverified()));
            }
            if !interactive {
                return Ok(reply("interactiveRequired"));
            }
            state = result["state"].take();
            items = controls(&state)?;
            retry = false;
            continue;
        }
        let confirmed = login_form::confirmed(&result);
        let outcome = match phone::take() {
            phone::Handoff::None => attempt.commit(confirmed, &prior, !v2)?,
            phone::Handoff::Opened => "opened",
            phone::Handoff::Pending {
                checked: true,
                site,
                before,
                token,
                ..
            } => attempt.commit_phone(confirmed, &before, site.as_deref(), token.as_deref())?,
            handoff => handoff.unverified(),
        };
        return Ok(reply(outcome));
    }
    anyhow::bail!("too many login steps")
}
