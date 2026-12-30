//! Browser actions are installed only during interactive source login.
#[path = "kindle_script_library_fetch.rs"]
pub(crate) mod library_fetch;
#[path = "kindle_source_grant.rs"]
mod grant;
#[path = "kindle_source_web.rs"]
mod web;
pub(super) use web::authorization::recheck;
use super::{session, side_channel};
use base64::Engine;
use reqwest::Url;
use rquickjs::{
    function::{Func, Rest},
    Ctx, Exception, Object, Value,
};
use scraper::{Html, Selector};
use serde_json::json;
use std::{
    cell::RefCell,
    io::{Read, Write},
    time::Instant,
};

#[derive(Default)]
pub(crate) enum Handoff {
    #[default]
    None,
    Opened,
    Failed,
    GrantFailed(grant::Failure),
    Unsupported,
    AssistUnavailable,
    LowMemory,
    Pending {
        checked: bool,
        site: Option<String>,
        browser_origin: Option<url::Origin>,
        missing_cookie: bool,
        scan: bool,
        token: Option<String>,
        before: Vec<Vec<u8>>,
    },
}

impl Handoff {
    pub(super) fn unverified(self) -> &'static str {
        match self {
            Self::Pending {
                missing_cookie: true,
                checked: false,
                ..
            } => "siteSessionRequired",
            _ => "unverified",
        }
    }
}

thread_local! {
    static HANDOFF: RefCell<Handoff> = const { RefCell::new(Handoff::None) };
    static DEVICE: RefCell<Option<serde_json::Value>> = const { RefCell::new(None) };
}

// The setting belongs to the selected, revision-checked source action. Never
// accept grant endpoints from the handset, the user input or a previous step.
pub(super) fn with_button<T>(button: &serde_json::Value, run: impl FnOnce() -> T) -> T {
    DEVICE.with(|slot| {
        let previous = slot.replace(button.get("deviceAuthorization").cloned());
        let result = run();
        slot.replace(previous);
        result
    })
}

pub(super) fn used() -> bool {
    HANDOFF.with(|slot| !matches!(*slot.borrow(), Handoff::None))
}

pub(super) fn failure() -> Option<&'static str> {
    HANDOFF.with(|slot| match &*slot.borrow() {
        Handoff::Unsupported => Some("deviceUnsupported"),
        Handoff::AssistUnavailable => Some("assistUnavailable"),
        Handoff::LowMemory => Some("deviceLowMemory"),
        Handoff::GrantFailed(reason) => Some(reason.outcome()),
        Handoff::Failed => Some("unverified"),
        _ => None,
    })
}

pub(super) fn take() -> Handoff {
    HANDOFF.with(|slot| slot.take())
}

// A separate browser cannot provide cookies to a rule. Diagnose only a
// missing read from the exact login origin, never an unrelated site or a
// scan/code exchange. This flag cannot authorize or change a session.
pub(crate) fn missing_cookie(url: &Url) {
    HANDOFF.with(|slot| {
        if let Handoff::Pending {
            browser_origin: Some(origin),
            missing_cookie,
            ..
        } = &mut *slot.borrow_mut()
        {
            if *origin == url.origin() {
                *missing_cookie = true;
            }
        }
    });
}

// A tap only resumes the rule. It must then contact the site and obtain
// credentials before changes made by the action can be published.
pub(crate) fn pending_site() -> Option<String> {
    HANDOFF.with(|slot| match &*slot.borrow() {
        Handoff::Pending { site, .. } => site.clone(),
        _ => None,
    })
}

pub(crate) fn response(bound: Option<&str>, ok: bool, body: &str) {
    HANDOFF.with(|slot| {
        if let Handoff::Pending {
            checked,
            site,
            scan,
            token,
            ..
        } = &mut *slot.borrow_mut()
        {
            // An unrelated successful request cannot validate a site cookie.
            if site.as_deref() != bound {
                return;
            }
            *checked = ok;
            // Older scan scripts may save a token without returning a bool.
            if *scan {
                *token = serde_json::from_str::<serde_json::Value>(body)
                    .ok()
                    .and_then(|v| {
                        let value = v["data"]["token"]
                            .as_str()
                            .or_else(|| v["token"].as_str())?;
                        (4..=4096).contains(&value.len()).then(|| value.to_owned())
                    });
            }
        }
    });
}

fn destination(raw: &str) -> Option<(String, String)> {
    if raw.len() > 1024
        || !raw.starts_with("https://")
        || raw.contains('\\')
        || raw.chars().any(|c| c.is_control() || c.is_whitespace())
    {
        return None;
    }
    let parsed = Url::parse(raw).ok()?;
    let authority = raw[8..].split(['/', '?', '#']).next()?;
    let mut host = parsed.host_str()?.to_owned();
    if !host.contains('.')
        || host.ends_with(".local")
        || host.ends_with(".localhost")
        || host.parse::<std::net::IpAddr>().is_ok()
        || host.starts_with('[')
    {
        return None;
    }
    if let Some(port) = parsed.port() {
        host.push_str(&format!(":{port}"));
    }
    if host.len() > 48
        || !authority.eq_ignore_ascii_case(&host)
        || !parsed.username().is_empty()
        || parsed.password().is_some()
        || parsed
            .fragment()
            .is_some_and(|s| s.contains('=') || s.contains('?'))
        || parsed.query_pairs().any(|(key, _)| {
            matches!(
                key.to_ascii_lowercase().as_str(),
                "password" | "passwd" | "cookie" | "sessionid" | "access_token" | "refresh_token"
            )
        })
    {
        return None;
    }
    // Keep signed paths, query order, escaping and a missing "/" intact.
    let tail = &raw[8 + authority.len()..];
    let url = if tail.is_ascii() {
        format!("https://{host}{tail}")
    } else {
        parsed.to_string()
    };
    (url.len() <= 1024).then_some((host, url))
}

// Some sources wrap their pairing URL in a static HTML page containing
// a single QR-service image. Extract just the nested URL, once, offline.
fn embedded(raw: &str) -> Option<String> {
    let (mime, encoded) = raw.split_once(',')?;
    if encoded.len() > 64 * 1024
        || !matches!(
            mime.to_ascii_lowercase().as_str(),
            "data:text/html;base64" | "data:text/html;charset=utf-8;base64"
        )
    {
        return None;
    }
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(encoded)
        .ok()?;
    let doc = Html::parse_document(std::str::from_utf8(&bytes).ok()?);
    let all = Selector::parse("*").ok()?;
    let mut target = None;
    for el in doc.select(&all) {
        let tag = el.value();
        if tag
            .attrs()
            .any(|(k, _)| k.starts_with("on") || k == "http-equiv")
        {
            return None;
        }
        match tag.name() {
            "html" | "head" | "body" | "title" | "meta" | "style" | "div" | "section" | "h1"
            | "h2" | "h3" | "p" | "span" | "b" | "strong" | "small" | "br" | "ul" | "ol" | "li"
            | "center" => (),
            "img" if target.is_none() => {
                let src = Url::parse(tag.attr("src")?).ok()?;
                if src.scheme() != "https" {
                    return None;
                }
                let mut urls = src
                    .query_pairs()
                    .filter(|(k, _)| matches!(k.as_ref(), "text" | "data" | "url"));
                target = Some(urls.next()?.1.into_owned());
                if urls.next().is_some() {
                    return None;
                }
            }
            _ => return None,
        }
    }
    target
}

fn prompt(raw: &str, mode: &str) -> anyhow::Result<String> {
    let (host, url) = destination(raw).ok_or_else(|| anyhow::anyhow!("unsupported target"))?;
    let packet = if mode == "grant" {
        json!({"mode":"web","host":host,"url":url,"deviceGrant":true})
    } else {
        json!({"mode":mode,"host":host,"url":url})
    };
    let packet = serde_json::to_vec(&packet)?;
    anyhow::ensure!(packet.len() <= 1536);
    let mut socket = side_channel(180)?;
    let start = Instant::now();
    socket.write_all(&(0x4000_0000 | packet.len() as u32).to_be_bytes())?;
    socket.write_all(&packet)?;
    let mut answer = Vec::new();
    loop {
        let mut byte = [0];
        socket.read_exact(&mut byte)?;
        if byte[0] == b'\n' {
            break;
        }
        let space = mode == "web" && answer == b"cookie" && byte[0] == b' ';
        anyhow::ensure!(
            answer.len() < (if mode == "web" { 519 } else { 96 })
                && (byte[0].is_ascii_graphic() || space)
        );
        answer.push(byte[0]);
    }
    super::super::JS_EVAL_DEADLINE
        .with(|cell| cell.set(cell.get().map(|end| end + start.elapsed())));
    anyhow::ensure!(
        !answer.is_empty()
            && (mode == "code"
                || answer == b"confirmed"
                || (mode == "web"
                    && (answer == b"device"
                        || answer.starts_with(b"assist:")
                        || answer.starts_with(b"cookie "))))
    );
    Ok(String::from_utf8(answer)?)
}

pub(super) fn authorize(plan: super::web_auth::Plan) -> Result<cookie_store::CookieStore, &'static str> {
    let result = std::thread::Builder::new()
        .spawn(move || web::authorization::run(plan)).map_err(|_| "webAuthFailed")?
        .join().map_err(|_| "webAuthFailed")?;
    result.map_err(|e| if e.is::<web::Unsupported>() { "webUnsupported" } else { "webAuthFailed" })
}

pub(super) fn link(raw: &str) -> &'static str {
    if !super::INTERACTIVE.load(std::sync::atomic::Ordering::Relaxed) || destination(raw).is_none()
    {
        return "browser";
    }
    if prompt(raw, "link").is_ok() {
        "opened"
    } else {
        "close"
    }
}

fn browser<'js>(
    ctx: Ctx<'js>,
    args: Rest<Value<'js>>,
    wait: bool,
) -> rquickjs::Result<Object<'js>> {
    let mut args = args.0.into_iter();
    let raw = args
        .next()
        .map(super::super::js_callback_arg_to_string)
        .unwrap_or_default();
    let title = args
        .next()
        .map(super::super::js_callback_arg_to_string)
        .unwrap_or_default();
    let mode = args
        .nth(1)
        .and_then(|v| v.into_string())
        .and_then(|s| s.to_string().ok());
    let (target, kind) = if raw.starts_with("data:") {
        (embedded(&raw).unwrap_or_default(), "scan")
    } else if !wait {
        (raw, "link")
    } else if mode.as_deref() == Some("code") || title.contains("授权码") {
        (raw, "code")
    } else if title.contains("扫码") {
        (raw, "scan")
    } else {
        (raw, "web")
    };
    if destination(&target).is_none() || !matches!(take(), Handoff::None) {
        HANDOFF.with(|slot| slot.replace(Handoff::Failed));
        super::super::JS_REQUIRES_WEBVIEW.with(|flag| flag.set(true));
        return Err(Exception::throw_message(&ctx, "unsupported browser action"));
    }
    HANDOFF.with(|slot| slot.replace(Handoff::Failed));
    let before = session::login_snapshot();
    let mut granted = None;
    let answer = if let Some(config) = DEVICE.with(|slot| slot.take()) {
        if kind != "web" {
            return Err(Exception::throw_message(
                &ctx,
                "device grant requires a web login",
            ));
        }
        granted = Some(grant::authorize(&target, config).map_err(|reason| {
            HANDOFF.with(|slot| slot.replace(Handoff::GrantFailed(reason)));
            Exception::throw_message(&ctx, "device not authorized")
        })?);
        String::from("confirmed")
    } else {
        prompt(&target, kind)
            .map_err(|_| Exception::throw_message(&ctx, "phone confirmation cancelled"))?
    };
    let endpoint = if kind == "web" {
        answer
            .strip_prefix("assist:")
            .map(|id| {
                id.parse::<u64>()
                    .ok()
                    .filter(|id| *id != 0)
                    .ok_or_else(|| Exception::throw_message(&ctx, "invalid browser connection"))
            })
            .transpose()?
    } else {
        None
    };
    let (site, answer) = match answer.strip_prefix("cookie ") {
        None if kind == "web" && (answer == "device" || endpoint.is_some()) => {
            // This option comes only from the interactive UI channel. An
            // unsupported form or an installed helper never opts a user in.
            let (host, url) = destination(&target)
                .ok_or_else(|| Exception::throw_message(&ctx, "invalid web target"))?;
            // Keep the blocking client outside the JS worker's Tokio runtime.
            // Publishing the isolated jar belongs to this login transaction.
            let local = if endpoint.is_none() {
                session::site_cookie::window_local(&url).unwrap_or_default()
            } else {
                Vec::new()
            };
            let start = Instant::now();
            let result = std::thread::Builder::new()
                .spawn(move || {
                    if let Some(id) = endpoint {
                        web::assisted_login(&url, id).map(|cookies| (cookies, Vec::new()))
                    } else {
                        web::browse(&url, &host, local)
                    }
                })
                .ok()
                .and_then(|thread| thread.join().ok());
            super::super::JS_EVAL_DEADLINE
                .with(|cell| cell.set(cell.get().map(|end| end + start.elapsed())));
            let (cookies, local) = match result {
                Some(Ok(cookies)) => cookies,
                other => {
                    if matches!(other, Some(Err(ref e)) if e.is::<web::LowMemory>()) {
                        HANDOFF.with(|slot| slot.replace(Handoff::LowMemory));
                    } else if endpoint.is_some() {
                        HANDOFF.with(|slot| slot.replace(Handoff::AssistUnavailable));
                    } else if matches!(other, Some(Err(ref e)) if e.is::<web::Unsupported>()) {
                        HANDOFF.with(|slot| slot.replace(Handoff::Unsupported));
                    }
                    return Err(Exception::throw_message(&ctx, "web login incomplete"));
                }
            };
            let site = session::site_cookie::stage_web(&target, cookies, local)
                .ok_or_else(|| Exception::throw_message(&ctx, "invalid web session"))?;
            (Some(site), String::from("confirmed"))
        }
        Some(pair) if kind == "web" => {
            let site = session::site_cookie::stage(&target, pair)
                .ok_or_else(|| Exception::throw_message(&ctx, "invalid site session"))?;
            (Some(site), String::from("confirmed"))
        }
        _ => (granted, answer),
    };
    HANDOFF.with(|slot| {
        slot.replace(if kind == "link" {
            Handoff::Opened
        } else {
            Handoff::Pending {
                checked: false,
                browser_origin: if kind == "web" && site.is_none() {
                    Url::parse(&target).ok().map(|url| url.origin())
                } else {
                    None
                },
                missing_cookie: false,
                site,
                before,
                scan: kind == "scan",
                token: None,
            }
        })
    });
    let reply = Object::new(ctx)?;
    reply.set("body", Func::new(move || answer.clone()))?;
    Ok(reply)
}

fn await_browser<'js>(ctx: Ctx<'js>, args: Rest<Value<'js>>) -> rquickjs::Result<Object<'js>> {
    browser(ctx, args, true)
}
fn open_browser<'js>(ctx: Ctx<'js>, args: Rest<Value<'js>>) -> rquickjs::Result<()> {
    browser(ctx, args, false).map(|_| ())
}
pub(crate) fn install(java: &Object<'_>) -> rquickjs::Result<()> {
    if super::INTERACTIVE.load(std::sync::atomic::Ordering::Relaxed)
        && super::SUBMITTING.with(|flag| flag.get())
    {
        java.set("startBrowserAwait", Func::new(await_browser))?;
        java.set("startBrowser", Func::new(open_browser))?;
    }
    Ok(())
}
