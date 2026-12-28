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
    collections::{HashMap, HashSet},
    io::{Read, Write},
    os::fd::FromRawFd,
    os::unix::net::UnixStream,
    path::Path,
    time::{Duration, Instant},
};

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
fn code(s: &str) -> &str {
    let s = s.trim();
    s.strip_prefix("@js:")
        .or_else(|| s.strip_prefix("<js>")?.strip_suffix("</js>"))
        .unwrap_or(s)
}
pub fn kind(ui: Option<&str>, url: Option<&str>, check: Option<&str>) -> Option<&'static str> {
    let url = url.unwrap_or_default().trim();
    if ui.is_some_and(|v| !v.trim().is_empty()) {
        Some("loginForm")
    } else if url.starts_with("https://") || url.starts_with("http://") {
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

fn is_v2(ui: &str) -> bool {
    ui.starts_with('{')
        && serde_json::from_str::<Value>(ui)
            .ok()
            .is_some_and(|v| v["version"] == 2)
}

fn controls(
    source: &BookSource,
    path: &Path,
    state: &Value,
    v2: bool,
) -> anyhow::Result<Vec<Value>> {
    let ui = source.login_ui.as_deref().unwrap_or_default().trim();
    let mut rows = if ui.is_empty() {
        vec![
            json!({"name":"账号","type":"text"}),
            json!({"name":"密码","type":"password"}),
        ]
    } else if let Ok(items) = serde_json::from_str::<Vec<Value>>(ui) {
        items
    } else {
        let body = if ui.starts_with('[') {
            format!("({})", ui.trim_end_matches(';'))
        } else if v2 {
            "loginUi(__loginState)".to_owned()
        } else {
            code(ui).to_owned()
        };
        let raw = evaluate(
            source,
            path,
            &format!("eval(String(source.loginUrl));\n{body}"),
            &json!({}),
            state,
        )?;
        anyhow::ensure!(raw.len() <= MAX_FRAME);
        let mut value: Value = serde_json::from_str(&raw)?;
        if value.is_object() {
            value = if value["rows"].is_array() {
                value["rows"].take()
            } else {
                value["items"].take()
            };
        }
        serde_json::from_value(value)?
    };
    anyhow::ensure!(rows.len() <= 95);
    if v2 {
        validate_rows(&rows)?;
    } else if !rows.iter().any(|i| i["type"] == "button") {
        rows.push(json!({"type":"button","name":"登录","action":"login()"}));
    }
    Ok(rows)
}

// Display names identify native inputs, while keys identify the same
// inputs in loginAction. Neither mapping may be ambiguous.
fn validate_rows(rows: &[Value]) -> anyhow::Result<()> {
    let (mut keys, mut actions, mut names) = (HashSet::new(), HashSet::new(), HashSet::new());
    for item in rows {
        let ty = item["type"].as_str().unwrap_or_default();
        match ty {
            "label" => continue,
            "button" => (),
            "text" | "password" | "select" | "toggle" => {
                let key = item["key"].as_str().unwrap_or_default();
                anyhow::ensure!(!key.trim().is_empty() && key.len() <= 180 && keys.insert(key));
                anyhow::ensure!(names.insert(item["name"].as_str()));
                if ty == "select" {
                    anyhow::ensure!(item["options"].as_array().is_some_and(|opts| {
                        (1..=24).contains(&opts.len())
                            && opts
                                .iter()
                                .all(|v| v.as_str().is_some_and(|s| s.len() <= 96))
                    }));
                }
            }
            _ => anyhow::bail!("unknown login control"),
        }
        if ty == "button" || (matches!(ty, "toggle" | "select") && !item["action"].is_null()) {
            let action = item["action"].as_str().unwrap_or_default();
            anyhow::ensure!(!action.trim().is_empty() && actions.insert(action));
        }
    }
    anyhow::ensure!(!actions.is_empty());
    Ok(())
}

fn render(items: &[Value], v2: bool) -> anyhow::Result<Vec<Value>> {
    items
        .iter()
        .map(|item| {
            let name = item["name"].as_str().unwrap_or_default();
            anyhow::ensure!(
                !name.trim().is_empty() && name.len() <= 180 && !name.chars().any(char::is_control)
            );
            let options: Vec<_> = item["options"]
                .as_array()
                .or_else(|| item["chars"].as_array())
                .into_iter()
                .flatten()
                .take(24)
                .filter_map(Value::as_str)
                .filter(|v| v.len() <= 96)
                .collect();
            let field = match item["type"].as_str().unwrap_or("text") {
                "toggle" if !v2 && !options.is_empty() => "select",
                "button" => "button",
                "password" => "password",
                "toggle" | "switch" => "toggle",
                "label" | "textView" => "label",
                "select" => "select",
                _ if name.contains("密码") || name.to_ascii_lowercase().contains("token") => {
                    "password"
                }
                _ => "text",
            };
            let default = if field == "password" {
                ""
            } else {
                item["default"]
                    .as_str()
                    .or_else(|| item["value"].as_str())
                    .or_else(|| options.first().copied())
                    .unwrap_or(if field == "toggle" { "false" } else { "" })
            };
            let trigger = v2 && matches!(field, "select" | "toggle") && item["action"].is_string();
            // The phone is only a keyboard. Never let it choose a script,
            // register a new account, or answer a later verification step.
            let account_login = !v2 && field == "button" && matches!(
                code(item["action"].as_str().unwrap_or("login()")).trim().trim_end_matches(';').trim(),
                "login()" | "login(true)"
            );
            Ok(
                json!({"name":name,"type":field,"options":options, "trigger":trigger,"accountLogin":account_login,
            "value": if default.len() <= 512 { default } else { "" }}),
            )
        })
        .collect()
}

const MAX_FRAME: usize = 192 * 1024;
const MAX_STEPS: usize = 16;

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

fn collect_input(
    items: &[Value],
    safe: &[Value],
    form: &Value,
    v2: bool,
    plain: bool,
) -> anyhow::Result<Value> {
    let mut fields = serde_json::Map::new();
    for (item, original) in safe.iter().zip(items) {
        if item["type"] == "button" || item["type"] == "label" {
            continue;
        }
        let name = item["name"].as_str().unwrap();
        let value = form.get(name).and_then(Value::as_str).unwrap_or_default();
        anyhow::ensure!(value.len() <= 1024);
        if v2 && item["type"] == "toggle" {
            anyhow::ensure!(matches!(value, "true" | "false"));
        }
        if v2 && item["type"] == "select" {
            anyhow::ensure!(item["options"]
                .as_array()
                .is_some_and(|opts| opts.iter().any(|opt| opt == value)));
        }
        let key = if v2 {
            original["key"].as_str().unwrap_or(name)
        } else {
            name
        };
        fields.insert(key.to_owned(), json!(value));
    }
    if plain {
        fields.insert("username".into(), fields["账号"].clone());
        fields.insert("password".into(), fields["密码"].clone());
    }
    Ok(Value::Object(fields))
}

fn perform(
    source: &BookSource,
    path: &Path,
    command: &str,
    fields: &Value,
    state: &Value,
) -> anyhow::Result<String> {
    let script = format!(
        r#"
        source.removeLoginInfo();
        source.putLoginInfo(__loginFields);
        var result = source.getLoginInfoMap();
        result.put = function(k,v) {{ source.putLoginInfo(String(k),String(v)); }};
        result.containsKey = function(k) {{ return result.get(k) != null; }};
        eval(String(source.loginUrl));
        source.login = function() {{ return login(); }};
        {command}
    "#
    );
    SUBMITTING.with(|flag| flag.set(true));
    let result = evaluate(source, path, &script, fields, state);
    SUBMITTING.with(|flag| flag.set(false));
    result
}

fn rejected(value: &Value) -> bool {
    value == false
        || !value["error"].is_null()
        || value["success"] == false
        || value["login"] == false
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
    let reply = |outcome: &str| json!({"kind":mode, "status":status(key), "outcome":outcome});
    if action == "logout" {
        session::forget(key);
        return Ok(reply("logout"));
    }
    if mode == Some("loginWeb") && action == "open" {
        return Ok(reply(phone::link(
            source.login_url.as_deref().unwrap_or_default().trim(),
        )));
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
    let mut items = controls(source, path, &state, v2)?;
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
        let button = items
            .get(index)
            .filter(|b| b["type"] == "button" || safe[index]["trigger"] == true)
            .ok_or_else(|| anyhow::anyhow!("unknown button"))?;
        let name = button["action"].as_str().unwrap_or("login()");
        if name.starts_with("https://") || name.starts_with("http://") {
            return Ok(reply(phone::link(name)));
        }
        let command = if v2 {
            format!(
                "loginAction({}, __loginState, __loginFields)",
                serde_json::to_string(name)?
            )
        } else {
            code(name).to_owned()
        };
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
        anyhow::ensure!(value.len() <= MAX_FRAME);
        let mut result = serde_json::from_str::<Value>(&value).unwrap_or_default();
        if v2 {
            anyhow::ensure!(result.is_boolean() || result.is_object() || value.trim().is_empty());
            anyhow::ensure!(result["state"].is_null() || result["state"].is_object());
            anyhow::ensure!(result["close"].is_null() || result["close"].is_boolean());
            anyhow::ensure!(
                result["login"].is_null()
                    || result["login"].is_object()
                    || result["login"].is_boolean()
            );
        }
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
            items = controls(source, path, &state, true)?;
            retry = false;
            continue;
        }
        let confirmed = result == true || result["success"] == true || result["login"] == true;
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
