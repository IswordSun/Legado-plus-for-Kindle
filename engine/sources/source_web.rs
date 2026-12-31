//! HTTPS form login, with an isolated browser for script-rendered pages.
//! The source script never sees the website's input fields.
#[path = "kindle_source_web_auth.rs"]
pub(super) mod authorization;
#[path = "kindle_source_browser.rs"]
mod browser;
use super::{session, side_channel};
use anyhow::{ensure, Context};
use base64::{engine::general_purpose::STANDARD, Engine as _};
use cookie_store::{Cookie, CookieStore};
use reqwest::blocking::{Client, RequestBuilder, Response};
use reqwest::header::{HeaderMap, HeaderValue, COOKIE, LOCATION, ORIGIN, SET_COOKIE};
use reqwest::Url;
use scraper::{ElementRef, Html, Selector};
use serde::Deserialize;
use serde_json::json;
use session::site_cookie::LocalStorage;
use sha2::{Digest, Sha256};
use std::{
    io::{Read, Write},
    net::{IpAddr, SocketAddr, ToSocketAddrs},
    os::unix::net::UnixStream,
    time::{Duration, Instant},
};

const MAX_FRAME: usize = 16 * 1024;
const MAX_BODY: u64 = 512 * 1024;
const MAX_ITEMS: usize = 16;
const MAX_IMAGE: usize = 64 * 1024;

#[derive(Debug)]
pub(super) struct Unsupported;
impl std::fmt::Display for Unsupported {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("interactive browser required")
    }
}
impl std::error::Error for Unsupported {}

#[derive(Debug)]
pub(super) struct LowMemory;
impl std::fmt::Display for LowMemory {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("insufficient memory for a browser session")
    }
}
impl std::error::Error for LowMemory {}

struct Item {
    name: String,
    kind: &'static str,
    // The wire name, button value and URL never come from native input.
    key: String,
    value: String,
    target: Option<Url>,
    range: Option<Slider>,
}

#[derive(Clone, Copy)]
struct Slider {
    min: i32,
    max: i32,
    step: i32,
    value: i32,
}

impl Slider {
    // Only represent integer ranges the device can render faithfully.
    fn parse(input: ElementRef<'_>) -> Option<Self> {
        let number = |key, default| match input.attr(key) {
            Some(raw) => raw.parse::<i32>().ok(),
            None => Some(default),
        };
        let min = number("min", 0)?;
        let max = number("max", 100)?;
        let step = number("step", 1)?;
        if min < -1_000_000
            || max > 1_000_000
            || max <= min
            || !(1..=max - min).contains(&step)
            || ["list", "oninput", "onchange", "ontouchend", "onpointerup"]
                .iter()
                .any(|key| input.attr(key).is_some())
        {
            return None;
        }
        // Round a tie toward the higher reachable tick, including for
        // negative minima and midpoints between two integers.
        let twice_offset = match input.attr("value") {
            Some(raw) => 2 * (raw.parse::<i32>().ok()?.clamp(min, max) - min),
            None => max - min,
        };
        let tick = ((twice_offset + step) / (2 * step)).min((max - min) / step);
        Some(Self {
            min,
            max,
            step,
            value: min + tick * step,
        })
    }

    fn accepts(&self, raw: &str) -> bool {
        raw.parse::<i32>().is_ok_and(|v| {
            (self.min..=self.max).contains(&v)
                && (v - self.min) % self.step == 0
                && v.to_string() == raw
        })
    }
}

struct Form {
    hidden: Vec<(String, String)>,
    items: Vec<Item>,
    challenge: Option<String>,
    widget: Option<Panel>,
}
#[derive(Deserialize)]
struct Answer {
    index: usize,
    values: Vec<String>,
    x: Option<u32>,
    y: Option<u32>,
}

fn caption(raw: &str, limit: usize) -> String {
    raw.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .filter(|c| {
            !c.is_control() && !matches!(*c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}')
        })
        .scan(0, |n, c| {
            *n += c.len_utf8();
            (*n <= limit).then_some(c)
        })
        .collect()
}

fn target(page: &Url, path: &str) -> Option<Url> {
    let mut url = page.join(path).ok()?;
    if url.scheme() != "https"
        || page.origin() != url.origin()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.as_str().len() > 4096
    {
        return None;
    }
    url.set_fragment(None);
    Some(url)
}

// This jar belongs to one explicit login in one HTTPS origin. It starts
// empty and is never shared with the anonymous CDN client or the JS helper.
fn with_cookies(
    request: RequestBuilder,
    jar: &CookieStore,
    url: &Url,
) -> anyhow::Result<RequestBuilder> {
    let mut matching = jar.matches(url);
    matching.sort_by_key(|cookie| std::cmp::Reverse(cookie.path.as_ref().len()));
    let cookies = matching
        .into_iter()
        .map(|c| format!("{}={}", c.name(), c.value()))
        .collect::<Vec<_>>()
        .join("; ");
    ensure!(cookies.len() <= 16 * 1024);
    if cookies.is_empty() {
        return Ok(request);
    }
    let mut value = HeaderValue::from_str(&cookies)?;
    value.set_sensitive(true);
    Ok(request.header(COOKIE, value))
}

fn store_cookies(jar: &mut CookieStore, url: &Url, headers: &HeaderMap) -> anyhow::Result<()> {
    for header in headers.get_all(SET_COOKIE).iter().take(64) {
        if header.len() <= 4096 {
            if let Ok(raw) = header.to_str() {
                let _ = jar.parse(raw, url);
            }
        }
    }
    ensure!(jar.iter_any().count() <= 128);
    Ok(())
}

fn resource_type(headers: &HeaderMap) -> Option<&str> {
    let mut types = headers.get_all("content-type").iter();
    let value = types.next()?.to_str().ok()?;
    if types.next().is_some() || headers.contains_key("content-encoding") {
        return None;
    }
    let mut parts = value.split(';');
    let mime = parts.next()?.trim();
    parts
        .all(|p| p.trim().eq_ignore_ascii_case("charset=utf-8"))
        .then_some(mime)
}

// Only the web worker chooses the method, origin and headers. Do not follow
// redirects, even within the same origin, or return headers to script code.
fn resource(
    client: &Client,
    jar: &CookieStore,
    url: &Url,
    accept: &'static str,
    until: Instant,
) -> anyhow::Result<Response> {
    let request = client
        .get(url.clone())
        .header("accept", accept)
        .header("accept-encoding", "identity")
        .timeout(
            until
                .checked_duration_since(Instant::now())
                .context("resource deadline")?,
        );
    let response = with_cookies(request, jar, url)?.send().inspect_err(|e| {
        diagnostic(
            if e.is_timeout() {
                "resource-timeout"
            } else if e.is_connect() {
                "resource-connect"
            } else if transfer_interrupted(e) {
                "resource-disconnected"
            } else {
                "resource-send"
            },
            0,
        )
    })?;
    if response.status() != reqwest::StatusCode::OK || response.url() != url {
        diagnostic("resource-status", response.status().as_u16() as usize);
        anyhow::bail!("unavailable resource")
    }
    Ok(response)
}

fn resource_body(response: &mut Response, limit: usize) -> anyhow::Result<Vec<u8>> {
    ensure!(!response.content_length().is_some_and(|n| n > limit as u64));
    let mut body = Vec::new();
    response.take(limit as u64 + 1).read_to_end(&mut body)?;
    ensure!((1..=limit).contains(&body.len()));
    Ok(body)
}

fn json_url(page: &Url, path: &str) -> Option<Url> {
    if !path.starts_with('/')
        || path.starts_with("//")
        || path.len() > 1024
        || path.contains(['\\', '#'])
        || path.chars().any(|c| c.is_control() || c.is_whitespace())
    {
        return None;
    }
    target(page, path)
}

fn json_data(
    client: &Client,
    jar: &mut CookieStore,
    page: &Url,
    path: &str,
    until: Instant,
) -> anyhow::Result<Vec<u8>> {
    let url = json_url(page, path).context("unsupported login request")?;
    let mut response = resource(client, jar, &url, "application/json", until)?;
    let body = checked_json(&mut response)?;
    store_cookies(jar, &url, response.headers()).inspect_err(|_| diagnostic("json-cookie", 0))?;
    Ok(body)
}

fn checked_json(response: &mut Response) -> anyhow::Result<Vec<u8>> {
    if !resource_type(response.headers())
        .is_some_and(|t| t.eq_ignore_ascii_case("application/json"))
    {
        diagnostic("json-mime", 0);
        anyhow::bail!("unexpected resource type")
    }
    let body = resource_body(response, MAX_FRAME).inspect_err(|e| {
        diagnostic(
            if transfer_interrupted(e.as_ref()) {
                "json-truncated"
            } else {
                "json-body"
            },
            0,
        )
    })?;
    // Parse just to validate. Pass the original UTF-8 bytes to preserve
    // number formatting and avoid constructing executable source here.
    serde_json::from_slice::<serde::de::IgnoredAny>(&body)
        .inspect_err(|_| diagnostic("json-syntax", 0))?;
    std::str::from_utf8(&body).inspect_err(|_| diagnostic("json-encoding", 0))?;
    Ok(body)
}

// Only available while constructing the first page, in a new jar. This
// context is dropped before a keyboard is opened or a form can be submitted.
struct LoginResources<'a> {
    client: &'a Client,
    page: &'a Url,
    jar: &'a mut CookieStore,
    loader: Option<ScriptLoader>,
}

fn public_location(url: &Url) -> serde_json::Value {
    // No query, fragment or credentials enter the JS runtime.
    let origin = url.origin().ascii_serialization();
    let port = url.port().map(|p| p.to_string()).unwrap_or_default();
    let hostname = url.host_str().unwrap_or_default();
    let host = if port.is_empty() {
        hostname.to_owned()
    } else {
        format!("{hostname}:{port}")
    };
    json!({"origin":origin,"protocol":"https:","host":host,"hostname":hostname,"port":port,
            "pathname":url.path(),"search":"","hash":"","href":format!("{origin}{}",url.path())})
}

impl LoginResources<'_> {
    fn location(&self) -> serde_json::Value {
        public_location(self.page)
    }

    fn fetch(&mut self, path: &str, until: Instant) -> anyhow::Result<Vec<u8>> {
        json_data(self.client, self.jar, self.page, path, until)
    }

    fn script(&mut self, request: &[u8], until: Instant) -> anyhow::Result<Vec<u8>> {
        let mut loader = self.loader.take().context("no script context")?;
        let script = loader
            .select(self.page, request)
            .or_else(|| {
                diagnostic("lazy-policy", loader.lazy + 1);
                None
            })
            .context("unapproved script")?;
        let page = self.page.clone();
        let (mut result, loader) = asset_job_until(until, move |end| {
            fetch_scripts(vec![script], page, loader, end)
        })
        .context("script unavailable")?;
        self.loader = Some(loader);
        Ok(result.pop().context("empty script")?.into_bytes())
    }

    fn view(&self) -> anyhow::Result<String> {
        document_view(self.jar, self.page)
    }

    fn write(&mut self, assignment: &str) -> anyhow::Result<()> {
        document_write(self.jar, self.page, assignment)
    }
}

fn document_view(jar: &CookieStore, page: &Url) -> anyhow::Result<String> {
    let mut visible: Vec<_> = jar
        .matches(page)
        .into_iter()
        .filter(|c| c.http_only() != Some(true))
        .map(|c| (c.name(), c.value(), c.path.as_ref()))
        .collect();
    visible.sort_by_key(|(name, _, path)| (std::cmp::Reverse(path.len()), *name));
    let data = serde_json::to_string(&(page.path(), visible))?;
    ensure!(data.len() <= MAX_FRAME && data.is_ascii());
    Ok(data)
}

// Validate the raw assignment again here. A guest is never allowed to set
// Domain or HttpOnly, or to shadow even an out-of-path HttpOnly cookie.
fn document_write(jar: &mut CookieStore, page: &Url, raw: &str) -> anyhow::Result<()> {
    ensure!(
        page.scheme() == "https"
            && raw.len() <= 4096
            && raw.bytes().all(|b| matches!(b, 0x20..=0x7e))
    );
    let mut parts = raw.split(';').map(str::trim);
    let (name, value) = parts
        .next()
        .and_then(|p| p.split_once('='))
        .context("cookie pair")?;
    ensure!(
        !name.is_empty()
            && !name.starts_with("__")
            && name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
    );
    ensure!(!value.contains([' ', '"', ',', '\\']));
    ensure!(!jar
        .iter_unexpired()
        .any(|c| c.name() == name && c.http_only() == Some(true)));
    let mut seen = Vec::new();
    let mut expires = None;
    for part in parts {
        let (key, value) = part.split_once('=').unwrap_or((part, ""));
        let key = key.to_ascii_lowercase();
        ensure!(!seen.contains(&key));
        match key.as_str() {
            "path" => ensure!(value.starts_with('/') && !value.contains([' ', '\\'])),
            "secure" => ensure!(!part.contains('=')),
            "samesite" => ensure!(matches!(
                value.to_ascii_lowercase().as_str(),
                "strict" | "lax" | "none"
            )),
            "max-age" => {
                ensure!(!value.starts_with('+'));
                value.parse::<i32>()?;
            }
            "expires" => expires = Some(value),
            _ => anyhow::bail!("unsupported cookie attribute"),
        }
        seen.push(key);
    }
    let cookie = Cookie::parse(raw, page)?.into_owned();
    ensure!(cookie.name() == name && cookie.http_only() != Some(true));
    if let Some(value) = expires {
        // The cookie parser accepts legacy dates and silently ignores bad ones.
        // Require the exact UTC representation exposed to the page.
        let date = cookie.expires_datetime().context("cookie expiry")?;
        ensure!((1601..=9999).contains(&date.year()));
        let utc = chrono::DateTime::from_timestamp(date.unix_timestamp(), 0).context("UTC date")?;
        ensure!(utc.format("%a, %d %b %Y %H:%M:%S GMT").to_string() == value);
    }
    // cookie_store resolves Max-Age before Expires, regardless of their order.
    // Deletion of a missing entry is a no-op.
    if cookie.is_expired() {
        jar.remove(
            page.host_str().context("cookie host")?,
            cookie.path.as_ref(),
            name,
        );
    } else {
        jar.insert(cookie, page)?;
    }
    ensure!(jar.iter_any().count() <= 128);
    Ok(())
}

// Ignore ordinary logos. An explicitly labelled image challenge must be
// delivered with its input form, never silently dropped or replaced.
fn challenge_source(form: ElementRef<'_>) -> Option<String> {
    let mut source = None;
    for img in form.select(&Selector::parse("img").ok()?) {
        let marked = ["alt", "title", "id", "class", "src"].iter().any(|key| {
            let text = img.attr(key).unwrap_or_default().to_ascii_lowercase();
            [
                "captcha",
                "验证码",
                "驗證碼",
                "verifycode",
                "verify_code",
                "checkcode",
            ]
            .iter()
            .any(|pattern| text.contains(pattern))
        });
        if !marked {
            continue;
        }
        if source.is_some()
            || img.attr("srcset").is_some()
            || img.attr("onerror").is_some()
            || img.attr("onload").is_some()
        {
            return Some(String::new()); // Ambiguous or dynamic image, reject before prompting.
        }
        source = Some(img.attr("src").unwrap_or_default().trim().to_owned());
    }
    source
}

fn jpeg_size(mut data: &[u8]) -> Option<(u32, u32)> {
    data = data.strip_prefix(&[0xff, 0xd8])?;
    // Bounded marker walk. Only accept sequential/progressive frames.
    for _ in 0..64 {
        data = data.strip_prefix(&[0xff])?;
        let (&marker, rest) = data.split_first()?;
        if !matches!(marker, 0xc0..=0xc2 | 0xc4 | 0xdb | 0xdd | 0xe0..=0xef | 0xfe) {
            return None;
        }
        let length = u16::from_be_bytes(rest.get(..2)?.try_into().ok()?) as usize;
        if length < 2 {
            return None;
        }
        let segment = rest.get(..length)?;
        if matches!(marker, 0xc0..=0xc2) {
            if segment.len() < 8 || segment[2] != 8 {
                return None;
            }
            let h = u16::from_be_bytes([segment[3], segment[4]]);
            let w = u16::from_be_bytes([segment[5], segment[6]]);
            return Some((w.into(), h.into()));
        }
        data = &rest[length..];
    }
    None
}

fn image_dimensions(data: &[u8]) -> Option<(u32, u32)> {
    if data.len() > MAX_IMAGE {
        return None;
    }
    let size = if data.starts_with(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") && data.len() >= 33 {
        Some((
            u32::from_be_bytes(data[16..20].try_into().unwrap()),
            u32::from_be_bytes(data[20..24].try_into().unwrap()),
        ))
    } else {
        jpeg_size(data)
    };
    size.filter(|&(w, h)| (1..=512).contains(&w) && (1..=256).contains(&h))
}

fn supported_image(mime: &str, data: &[u8]) -> bool {
    ((mime.eq_ignore_ascii_case("image/png") && data.starts_with(b"\x89PNG"))
        || (mime.eq_ignore_ascii_case("image/jpeg") && data.starts_with(&[0xff, 0xd8])))
        && image_dimensions(data).is_some()
}

fn image_data(
    client: &Client,
    jar: &mut CookieStore,
    page: &Url,
    src: &str,
) -> anyhow::Result<Vec<u8>> {
    ensure!(!src.is_empty() && src.len() <= 4096 && !src.contains(['\\', '#']));
    let url = target(page, src).context("unsupported verification image")?;
    let mut response = resource(
        client,
        jar,
        &url,
        "image/png, image/jpeg",
        Instant::now() + Duration::from_secs(8),
    )?;
    let body = resource_body(&mut response, MAX_IMAGE)?;
    ensure!(resource_type(response.headers()).is_some_and(|t| supported_image(t, &body)));
    store_cookies(jar, &url, response.headers())?;
    Ok(body)
}

// The sandbox can describe images or paint an isolated preview. The login
// origin owns all fields, including the range and explicit submit action.
#[derive(Clone)]
struct Panel {
    url: Url,
    scripts: bool,
}
enum Preview {
    Picture {
        background: Vec<u8>,
        overlay: Option<Vec<u8>>,
    },
    Canvas(browser::Canvas),
}

struct PanelProgram {
    mounts: Vec<String>,
    data: Vec<(String, String)>,
    scripts: Vec<String>,
    first_deferred: Option<usize>,
}

enum PanelLoad {
    Picture(Vec<u8>),
    Script(PanelProgram),
}

fn widget_url(page: &Url, frame: ElementRef<'_>) -> Option<Panel> {
    let src = frame.attr("src")?.trim();
    let scripts = match frame.attr("sandbox")?.trim() {
        "" => false,
        "allow-scripts" => true,
        _ => return None,
    };
    if !frame
        .attr("referrerpolicy")?
        .eq_ignore_ascii_case("no-referrer")
        || frame.value().attrs().any(|(k, _)| {
            !matches!(
                k,
                "id" | "class"
                    | "src"
                    | "sandbox"
                    | "referrerpolicy"
                    | "title"
                    | "width"
                    | "height"
            )
        })
        || src.contains(['\\', '#'])
        || src.len() > 2048
    {
        return None;
    }
    let url = page.join(src).ok()?;
    if url.scheme() != "https"
        || url.domain().is_none()
        || url.domain() == page.domain()
        || url.port_or_known_default() != Some(443)
        || !url.username().is_empty()
        || url.password().is_some()
        || url.as_str().len() > 2048
    {
        return None;
    }
    Some(Panel { url, scripts })
}

fn panel_image_url(page: &Url, body: &[u8]) -> Option<Url> {
    if body.len() > 8192 || body.iter().filter(|&&c| c == b'<').count() > 24 {
        return None;
    }
    let doc = Html::parse_document(std::str::from_utf8(body).ok()?);
    let mut image = None;
    for node in doc.select(&Selector::parse("*").ok()?) {
        match node.value().name() {
            "html" | "head" | "body" | "title" if node.value().attrs().next().is_none() => (),
            "img"
                if image.is_none()
                    && node
                        .value()
                        .attrs()
                        .all(|(k, _)| matches!(k, "src" | "width" | "height" | "alt")) =>
            {
                image = Some(target(page, node.attr("src")?)?);
            }
            _ => return None,
        }
    }
    if doc
        .select(&Selector::parse("body").ok()?)
        .next()?
        .text()
        .any(|s| !s.trim().is_empty())
    {
        return None;
    }
    image
}

fn panel_allowed(headers: &HeaderMap, origin: &str) -> bool {
    panel_policy(headers, origin, false)
}

fn panel_policy(headers: &HeaderMap, origin: &str, session: bool) -> bool {
    let mut cors = headers.get_all("access-control-allow-origin").iter();
    let mut corp = headers.get_all("cross-origin-resource-policy").iter();
    let mut credentials = headers.get_all("access-control-allow-credentials").iter();
    let origin_allowed = if session {
        cors.next().is_some_and(|v| v == origin)
            && credentials.next().is_some_and(|v| v == "true")
            && credentials.next().is_none()
    } else {
        !headers.contains_key(SET_COOKIE) && cors.next().is_some_and(|v| v == "*" || v == origin)
    };
    script_page_allowed(headers)
        && !headers.contains_key("x-frame-options")
        && !headers.contains_key("refresh")
        && origin_allowed
        && cors.next().is_none()
        && corp.next().is_none_or(|v| v == "cross-origin")
        && corp.next().is_none()
}

// Each partition belongs to a single explicit login, never to the book source.
// Permit explicitly cross-site, server-only host cookies. No disk storage.
fn panel_cookies(jar: &mut CookieStore, url: &Url, headers: &HeaderMap) -> anyhow::Result<()> {
    for (i, header) in headers.get_all(SET_COOKIE).iter().enumerate() {
        ensure!(i < 8 && header.len() <= 2048 && url.scheme() == "https");
        let raw = header.to_str()?;
        let mut attributes = raw.split(';').map(str::trim);
        let (name, value) = attributes
            .next()
            .and_then(|p| p.split_once('='))
            .context("pair")?;
        ensure!(
            !name.is_empty()
                && name
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"-_.".contains(&c))
        );
        ensure!(!value.contains([' ', '"', ',', '\\']));
        let mut keys = std::collections::HashSet::new();
        for attr in attributes.filter(|s| !s.is_empty()) {
            let (key, value) = attr.split_once('=').unwrap_or((attr, ""));
            let key = key.trim().to_ascii_lowercase();
            match key.as_str() {
                "secure" | "httponly" | "partitioned" => ensure!(!attr.contains('=')),
                "samesite" => ensure!(value.eq_ignore_ascii_case("none")),
                "path" => ensure!(value.starts_with('/') && !value.contains([' ', '\\'])),
                "max-age" => {
                    value.parse::<i64>()?;
                }
                "expires" => ensure!(!value.is_empty()),
                _ => anyhow::bail!("unsupported panel cookie"),
            }
            ensure!(keys.insert(key));
        }
        let cookie = Cookie::parse(raw, url)?.into_owned();
        ensure!(
            keys.contains("samesite")
                && cookie.secure() == Some(true)
                && cookie.http_only() == Some(true)
                && cookie.domain().is_none()
                && cookie.name() == name
        );
        if name.starts_with("__Host-") {
            ensure!(keys.contains("path") && cookie.path.as_ref() == "/");
        }
        if cookie.is_expired() {
            jar.remove(url.domain().context("host")?, cookie.path.as_ref(), name);
        } else {
            jar.insert(cookie, url)?;
        }
        ensure!(jar.iter_any().count() <= 8);
    }
    Ok(())
}

// Only browse() owns this map. At most one panel per form and five forms
// per login. Passive frames neither receive nor update the script session.
#[derive(Default)]
struct PanelSessions(std::collections::HashMap<(String, String), CookieStore>);

impl PanelSessions {
    fn take(&mut self, origin: &str, panel: &Panel) -> Option<CookieStore> {
        if !panel.scripts {
            return None;
        }
        self.0
            .remove(&(origin.to_owned(), panel.url.origin().ascii_serialization()))
    }

    fn retain(&mut self, origin: String, panel: &Panel, session: Option<CookieStore>) {
        if let (true, Some(jar)) = (panel.scripts, session) {
            self.0
                .insert((origin, panel.url.origin().ascii_serialization()), jar);
        }
    }
}

// The panel has a separate HTTPS client and one pinned address. Apply the
// embedding policy on every response, including scripts and both image layers.
struct PanelClient {
    client: Client,
    origin: String,
    page: Url,
    session: Option<CookieStore>,
    deadline: Instant,
}

impl PanelClient {
    fn request(&self, url: &Url) -> Result<RequestBuilder, &'static str> {
        if target(&self.page, url.as_str()).as_ref() != Some(url) {
            return Err("widget-origin");
        }
        let request = self
            .client
            .get(url.clone())
            .header(ORIGIN, self.origin.as_str())
            .header("accept-encoding", "identity");
        match &self.session {
            Some(jar) => with_cookies(request, jar, url).map_err(|_| "widget-cookie"),
            None => Ok(request),
        }
    }

    fn allows(&self, url: &Url, response: &Response) -> bool {
        response.url() == url
            && if self.session.is_some() {
                panel_policy(response.headers(), &self.origin, true)
            } else {
                panel_allowed(response.headers(), &self.origin)
            }
    }

    fn get(&mut self, url: &Url) -> Result<Response, &'static str> {
        self.fetch(url, false)
    }

    fn config(&mut self, path: &str) -> anyhow::Result<Vec<u8>> {
        // No anonymous upgrade, arbitrary hosts or cookies from the main page.
        ensure!(self.session.is_some());
        let url = json_url(&self.page, path).context("unsupported panel request")?;
        let mut response = self.get(&url).map_err(anyhow::Error::msg)?;
        checked_json(&mut response)
    }

    fn fetch(&mut self, url: &Url, initial_script_panel: bool) -> Result<Response, &'static str> {
        let response = self
            .request(url)?
            .timeout(
                self.deadline
                    .checked_duration_since(Instant::now())
                    .ok_or("widget-time")?,
            )
            .send()
            .map_err(|_| "widget-get")?;
        if self.session.is_none()
            && initial_script_panel
            && url == &self.page
            && panel_policy(response.headers(), &self.origin, true)
        {
            self.session = Some(CookieStore::default());
        }
        if response.status() != reqwest::StatusCode::OK || !self.allows(url, &response) {
            return Err("widget-policy");
        }
        if let Some(jar) = &mut self.session {
            panel_cookies(jar, url, response.headers()).map_err(|_| "widget-cookie")?;
        }
        Ok(response)
    }
}

fn panel_script_plan(page: &Url, body: &[u8]) -> Option<(Vec<String>, ScriptPlan)> {
    if body.len() > 16 * 1024 || body.iter().filter(|&&b| b == b'<').count() > 64 {
        return None;
    }
    let doc = Html::parse_document(std::str::from_utf8(body).ok()?);
    let mut mounts = vec![];
    let plan = script_plan(&doc, page)?;
    let mut external = 0;
    if plan.ordered.len() > 4 {
        return None;
    }
    for script in &plan.ordered {
        match script {
            Script::Inline(_) => (),
            Script::External(_, _, ScriptAccess::SameOrigin) if external == 0 => external += 1,
            _ => return None,
        }
    }
    for node in doc.select(&Selector::parse("*").ok()?) {
        match node.value().name() {
            "html" | "head" | "body" | "title" if node.value().attrs().next().is_none() => (),
            "div" | "main" | "section"
                if node.children().next().is_none()
                    && node.value().attrs().all(|(key, _)| key == "id") =>
            {
                let id = node.attr("id")?;
                if id.is_empty()
                    || id.len() > 128
                    || mounts.len() >= 8
                    || mounts.iter().any(|m| m == id)
                    || plan.data.iter().any(|(key, _)| key == id)
                {
                    return None;
                }
                mounts.push(id.to_owned());
            }
            "script"
                if node.value().attrs().all(|(key, _)| {
                    matches!(
                        key,
                        "type" | "id" | "src" | "integrity" | "crossorigin" | "defer" | "charset"
                    )
                }) && (node.attr("src").is_some() || node.attr("integrity").is_none()) =>
            {
                ()
            }
            _ => return None,
        }
    }
    if doc
        .select(&Selector::parse("body").ok()?)
        .next()?
        .children()
        .filter_map(|n| n.value().as_text())
        .any(|s| !s.trim().is_empty())
    {
        return None;
    }
    Some((mounts, plan))
}

fn panel_layers(page: &Url, output: &str) -> Option<Vec<Url>> {
    if !output.starts_with("<img ") || output.matches('<').count() > 2 {
        return None;
    }
    let doc = Html::parse_fragment(output);
    let mut urls = vec![];
    for node in doc.select(&Selector::parse("*").ok()?) {
        if node.value().name() == "html" {
            continue;
        }
        if node.value().name() != "img"
            || !node
                .value()
                .attrs()
                .all(|(k, _)| matches!(k, "src" | "alt"))
        {
            return None;
        }
        let src = node.attr("src")?;
        if !src.starts_with('/')
            || src.starts_with("//")
            || src.contains(['\\', '#'])
            || src.chars().any(|c| c.is_control() || c.is_whitespace())
        {
            return None;
        }
        urls.push(target(page, src)?);
    }
    if doc.root_element().text().any(|t| !t.trim().is_empty()) {
        return None;
    }
    (1..=2).contains(&urls.len()).then_some(urls)
}

fn load_panel_scripts(
    page: &Url,
    body: &[u8],
    net: &mut PanelClient,
) -> Result<PanelProgram, &'static str> {
    let (mounts, plan) = panel_script_plan(page, body).ok_or("widget-plan")?;
    if !browser::has_form_js() {
        return Err("widget-helper");
    }
    let mut scripts = Vec::new();
    let mut retry = net.session.is_none();
    for (index, script) in plan.ordered.into_iter().enumerate() {
        let source = match script {
            Script::Inline(text) => text,
            Script::External(url, digest, ScriptAccess::SameOrigin) => {
                let (bytes, headers) = script_bytes(
                    &net.request(&url)?,
                    |response| {
                        net.allows(&url, response)
                            && script_response(
                                response.headers(),
                                ScriptAccess::Anonymous,
                                &net.origin,
                            )
                    },
                    16 * 1024,
                    net.deadline,
                    &mut retry,
                    index + 1,
                )?;
                if digest.is_some_and(|d| Sha256::digest(&bytes)[..] != d) {
                    return Err("widget-integrity");
                }
                let source = String::from_utf8(bytes).map_err(|_| "widget-script-utf8")?;
                if let Some(jar) = &mut net.session {
                    panel_cookies(jar, &url, &headers).map_err(|_| "widget-cookie")?;
                }
                source
            }
            _ => return Err("widget-origin"),
        };
        scripts.push(source);
    }
    Ok(PanelProgram {
        mounts,
        scripts,
        data: plan.data,
        first_deferred: plan.first_deferred,
    })
}

fn panel_image(mut response: Response) -> Result<Vec<u8>, &'static str> {
    let body = resource_body(&mut response, MAX_IMAGE).map_err(|_| "widget-body")?;
    resource_type(response.headers())
        .is_some_and(|mime| supported_image(mime, &body))
        .then_some(body)
        .ok_or("widget-image")
}

fn matching_layers(base: &[u8], layer: &[u8]) -> bool {
    matches!((image_dimensions(base),image_dimensions(layer)),
        (Some((w,h)), Some((lw,lh))) if lw<w && lh==h && base.starts_with(b"\x89PNG")
        && layer.starts_with(b"\x89PNG") && matches!(layer.get(25),Some(4|6)))
}

fn widget_data(
    ui: &UnixStream,
    page: &Url,
    panel: &Panel,
    range: Option<Slider>,
    sessions: &mut PanelSessions,
) -> Option<Preview> {
    let origin = page.origin().ascii_serialization();
    let session = sessions.take(&origin, panel);
    let url = panel.url.clone();
    let scripts = panel.scripts;
    let loaded = asset_job(move |deadline| {
        let host = url.domain().ok_or("widget-host")?;
        let addr = public_script_addr(host).ok_or("widget-dns")?;
        let client = anonymous_client()
            .resolve(host, addr)
            .build()
            .map_err(|_| "widget-client")?;
        let mut net = PanelClient {
            client,
            origin,
            page: url.clone(),
            session,
            deadline,
        };
        let mut response = net.fetch(&url, scripts)?;
        if !resource_type(response.headers()).is_some_and(|t| t.eq_ignore_ascii_case("text/html")) {
            return Ok((net, PanelLoad::Picture(panel_image(response)?)));
        }
        let body = resource_body(&mut response, 16 * 1024).map_err(|_| "widget-body")?;
        drop(response);
        if let Some(image) = panel_image_url(&url, &body) {
            let image = panel_image(net.get(&image)?)?;
            return Ok((net, PanelLoad::Picture(image)));
        }
        if !scripts {
            return Err("widget-active");
        }
        let program = load_panel_scripts(&url, &body, &mut net)?;
        Ok((net, PanelLoad::Script(program)))
    })?;
    let (mut net, content) = loaded;
    let program = match content {
        PanelLoad::Picture(background) => {
            sessions.retain(net.origin, panel, net.session);
            return Some(Preview::Picture {
                background,
                overlay: None,
            });
        }
        PanelLoad::Script(program) => program,
    };
    // Linux ties PR_SET_PDEATHSIG to the spawning thread. A live renderer
    // must be owned by this worker, never by the short-lived fetch thread.
    let output = browser::render_panel(ui, &panel.url, &mut net, &program, range?)
        .map_err(|_| diagnostic("widget-runtime", 0))
        .ok()?;
    let layers = match output {
        browser::PanelOutput::Interactive(canvas) => {
            sessions.retain(net.origin, panel, net.session);
            return Some(Preview::Canvas(canvas));
        }
        browser::PanelOutput::Images(html) => panel_layers(&panel.url, &html)?,
    };
    // The original pinned client and deadline are retained. Only static
    // image output can request assets, never an interactive canvas.
    let (preview, origin, session) = asset_job(move |_| {
        let background = panel_image(net.get(&layers[0])?)?;
        let overlay = if let Some(src) = layers.get(1) {
            let data = panel_image(net.get(src)?)?;
            if !matching_layers(&background, &data) {
                return Err("widget-dimensions");
            }
            Some(data)
        } else {
            None
        };
        Ok((
            Preview::Picture {
                background,
                overlay,
            },
            net.origin,
            net.session,
        ))
    })?;
    sessions.retain(origin, panel, session);
    Some(preview)
}

fn parse_form(page: &Url, form: ElementRef<'_>) -> Option<Form> {
    parse_form_inner(page, form, false)
}

fn parse_form_inner(page: &Url, form: ElementRef<'_>, consent: bool) -> Option<Form> {
    // Do not turn an inline handler into a POST to a placeholder action.
    // Only the isolated renderer can reduce a handler to a native form.
    if form.attr("onsubmit").is_some()
        || form.attr("onclick").is_some()
        || !form.attr("method")?.eq_ignore_ascii_case("post")
        || !form
            .attr("enctype")
            .unwrap_or("application/x-www-form-urlencoded")
            .eq_ignore_ascii_case("application/x-www-form-urlencoded")
    {
        return None;
    }
    let action = target(page, form.attr("action").unwrap_or(""))?;
    let mut items = Vec::new();
    let mut hidden = Vec::new();
    let mut challenge = challenge_source(form);
    let mut point = false;
    let labels = Selector::parse("label[for]").ok()?;
    for input in form.select(&Selector::parse("input, button, select, textarea").ok()?) {
        if input.attr("disabled").is_some() {
            continue;
        }
        if input.attr("form").is_some()
            || input.attr("onclick").is_some()
            || input.attr("formmethod").is_some()
            || input.attr("formenctype").is_some()
        {
            return None;
        }
        let name = input.attr("name").unwrap_or("");
        let value = input.attr("value").unwrap_or("");
        let tag = input.value().name();
        let default = match tag {
            "button" => "submit",
            "input" => "text",
            _ => return None,
        };
        let kind = match input
            .attr("type")
            .unwrap_or(default)
            .to_ascii_lowercase()
            .as_str()
        {
            "hidden" | "checkbox" | "radio"
                if input
                    .attr("type")
                    .is_some_and(|v| v.eq_ignore_ascii_case("hidden"))
                    || input.attr("checked").is_some() =>
            {
                if !name.is_empty() {
                    if hidden.len() >= 64 || name.len() > 256 || value.len() > 8192 {
                        return None;
                    }
                    hidden.push((name.to_owned(), value.to_owned()));
                }
                continue;
            }
            "checkbox" | "radio" if input.attr("required").is_none() => continue,
            "reset" | "button" => continue,
            "text" => "text",
            "password" => "password",
            "email" => "email",
            "number" => "number",
            "range" if tag == "input" => "range",
            "tel" => "tel",
            "submit" => "submit",
            "image" if tag == "input" => {
                if challenge.is_some()
                    || ["srcset", "onload", "onerror", "onclick"]
                        .iter()
                        .any(|key| input.attr(key).is_some())
                {
                    return None;
                }
                challenge = Some(input.attr("src")?.trim().to_owned());
                point = true;
                "image"
            }
            _ => return None,
        };
        if name.len() > 256 || items.len() >= MAX_ITEMS {
            return None;
        }
        let (label, destination, button_value) = if matches!(kind, "submit" | "image") {
            let text = input.text().collect::<String>();
            let title = if kind == "image" {
                "确认选择"
            } else if !text.trim().is_empty() {
                text.as_str()
            } else if !value.is_empty() {
                value
            } else {
                "登录"
            };
            let url = match input.attr("formaction") {
                Some(path) => target(page, path)?,
                None => action.clone(),
            };
            (caption(title, 72), Some(url), value.to_owned())
        } else {
            if name.is_empty() || input.attr("hidden").is_some() {
                return None;
            }
            let label = input
                .attr("id")
                .and_then(|id| form.select(&labels).find(|e| e.attr("for") == Some(id)))
                .or_else(|| {
                    input
                        .parent()
                        .and_then(ElementRef::wrap)
                        .filter(|e| e.value().name() == "label")
                })
                .map(|e| e.text().collect::<String>())
                .unwrap_or_default();
            let title = input
                .attr("aria-label")
                .or_else(|| (!label.trim().is_empty()).then_some(label.as_str()))
                .or_else(|| input.attr("placeholder"))
                .unwrap_or(name);
            (caption(title, 72), None, String::new())
        };
        items.push(Item {
            name: label,
            kind,
            key: name.to_owned(),
            value: button_value,
            target: destination,
            range: if kind == "range" {
                Some(Slider::parse(input)?)
            } else {
                None
            },
        });
    }
    if point {
        if items.iter().any(|i| i.kind == "submit") {
            return None;
        }
    } else if !items.iter().any(|i| i.target.is_none())
        && !(consent && items.iter().any(|i| i.kind == "submit"))
    {
        return None;
    }
    let explicit_range = items.len() == 2 && items[0].range.is_some() && items[1].kind == "submit";
    if !point && !items.iter().any(|i| i.kind == "submit") {
        if items.len() >= MAX_ITEMS
            || form
                .select(&Selector::parse("button, input[type=button]").ok()?)
                .next()
                .is_some()
        {
            return None;
        }
        items.push(Item {
            name: "登录".to_owned(),
            kind: "submit",
            key: String::new(),
            value: String::new(),
            target: Some(action),
            range: None,
        });
    }
    let frame_selector = Selector::parse("iframe").ok()?;
    let mut frames = form.select(&frame_selector);
    let widget = if let Some(frame) = frames.next() {
        if challenge.is_some() || frames.next().is_some() {
            return None;
        }
        let panel = widget_url(page, frame)?;
        if panel.scripts && !explicit_range {
            return None;
        }
        Some(panel)
    } else {
        None
    };
    Some(Form {
        hidden,
        items,
        challenge,
        widget,
    })
}

fn choose_form(document: &Html, url: &Url) -> Option<Form> {
    // Look past header/search forms. Do not auto-submit or run event handlers.
    document
        .select(&Selector::parse("form").ok()?)
        .take(12)
        .filter_map(|e| parse_form(url, e))
        .max_by_key(|f| f.items.iter().any(|i| i.kind == "password"))
}

// Keep the document local to this function. The keyboard can stay open for
// minutes and needs only the validated fields, not a copy of the whole DOM.
fn login_form(html: &str, url: &Url) -> Option<(String, Form)> {
    if !html
        .as_bytes()
        .windows(5)
        .any(|w| w.eq_ignore_ascii_case(b"<form"))
    {
        return None;
    }
    let document = Html::parse_document(html);
    let title = document
        .select(&Selector::parse("title").ok()?)
        .next()
        .map(|t| caption(&t.text().collect::<String>(), 96))
        .unwrap_or_default();
    if let Some(form) = choose_form(&document, url) {
        return Some((title, form));
    }
    // html5ever parses body noscript contents as raw text with scripting
    // enabled. Only parse the site's explicit fallback, never arbitrary JS.
    // Release the main document first, and apply identical POST/origin rules.
    let fallback = document
        .select(&Selector::parse("body noscript").ok()?)
        .filter_map(|node| node.text().next())
        .find(|text| {
            text.len() <= 128 * 1024
                && text
                    .as_bytes()
                    .windows(5)
                    .any(|w| w.eq_ignore_ascii_case(b"<form"))
        })?
        .to_owned();
    drop(document);
    choose_form(&Html::parse_fragment(&fallback), url).map(|form| (title, form))
}

// Bound the DOM input separately from the downloaded script graph.
const SCRIPT_HTML: usize = 192 * 1024;
const SCRIPT_BUDGET: usize = 2 * 1024 * 1024;
const STATIC_SCRIPT: usize = 768 * 1024;
const STATIC_COUNT: usize = 16;
const MAX_EXTERNAL_SCRIPTS: usize = 8;
// Unused static slots can be spent on independently authorised chunks.
// Preserve both original per-document ceilings, including redirects.
const TOTAL_COUNT: usize = 18;
const TOTAL_EXTERNAL: usize = 10;
const LATE_COUNT: usize = 8;

enum Script {
    Inline(String),
    External(Url, Option<[u8; 32]>, ScriptAccess),
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ScriptAccess {
    SameOrigin,
    Anonymous,
    CrossOriginClassic,
}

// Classic scripts don't normally require SRI. This small form renderer still
// restricts unpinned CDN requests to reviewed page/resource pairs. Sources
// cannot add hosts, change request modes or supply arbitrary query strings.
fn trusted_classic(page: &Url, url: &Url, anonymous: bool) -> bool {
    if page.as_str() != "https://fanqienovel.com/main/writer/login" {
        return false;
    }
    match url.as_str() {
        "https://ipolyfill-origin.bytedance.com/0.0.19/polyfill.min.js" => anonymous,
        "https://lf-c-flwb.bytetos.com/obj/rc-client-security/web/glue/1.0.0.65/sdk-glue.js"
        | "https://lf-security.bytegoofy.com/obj/security-secsdk/runtime.js"
        | "https://lf1-cdn-tos.bytegoofy.com/obj/goofy/secsdk/secsdk-lastest.umd.js"
        | "https://lf-serial-static.fanqienovel.com/obj/novel-serial-cdn/toutiao/muye/main/static/js/5526.480c26ff.js"
        | "https://lf-serial-static.fanqienovel.com/obj/novel-serial-cdn/toutiao/muye/main/static/js/main.b6720313.js" => !anonymous,
        // Match the complete SDK URL including its site-specific query.
        // This identifies a URL, not the integrity of the response body.
        _ => !anonymous && url.domain() == Some("privacy.zijieapi.com")
            && format!("{:x}", Sha256::digest(url.as_str().as_bytes()))
                == "28bcdfac96535e5f7d3086f5b3379df982c66b20617d638ca0cf9948f1c4fa82",
    }
}

fn public_script_ip(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => !matches!(
            v4.octets(),
            [0 | 10 | 127 | 224..=255, ..]
                | [100, 64..=127, ..]
                | [169, 254, ..]
                | [172, 16..=31, ..]
                | [192, 0, 0 | 2, _]
                | [192, 31, 196, _]
                | [192, 52, 193, _]
                | [192, 88, 99, _]
                | [192, 168, ..]
                | [192, 175, 48, _]
                | [198, 18 | 19, ..]
                | [198, 51, 100, _]
                | [203, 0, 113, _]
        ),
        IpAddr::V6(v6) => {
            // Only global unicast, excluding special-purpose, transition
            // and documentation prefixes (including IPv4-mapped addresses).
            let parts = v6.segments();
            matches!(parts[0], 0x2000..=0x3fff)
                && !matches!(
                    parts,
                    [0x2001, 0..=0x1ff | 0xdb8, ..]
                        | [0x2002, ..]
                        | [0x2620, 0x4f, 0x8000, ..]
                        | [0x3fff, 0..=0xfff, ..]
                )
        }
    }
}

pub(super) fn public_script_addr(host: &str) -> Option<SocketAddr> {
    // Url::domain supplies a lowercase ASCII name, never an IP literal.
    let (_, suffix) = host.rsplit_once('.')?;
    if host.len() > 253
        || suffix.len() < 2
        || !suffix.starts_with(|c: char| c.is_ascii_alphabetic())
        || matches!(
            suffix,
            "arpa"
                | "example"
                | "home"
                | "internal"
                | "invalid"
                | "lan"
                | "local"
                | "localdomain"
                | "localhost"
                | "onion"
                | "test"
        )
        || host.split('.').any(|part| {
            part.is_empty()
                || part.len() > 63
                || part.starts_with('-')
                || part.ends_with('-')
                || !part.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
        })
    {
        return None;
    }
    // Avoid resolver search suffixes and reject mixed public/private answers.
    let mut chosen = None;
    for addr in (format!("{host}."), 443).to_socket_addrs().ok()? {
        if !public_script_ip(addr.ip()) {
            return None;
        }
        if chosen.is_none() || addr.is_ipv4() {
            chosen = Some(addr);
        }
    }
    chosen
}

fn external_script(
    page: &Url,
    src: &str,
    integrity: Option<&str>,
    crossorigin: Option<&str>,
    charset: Option<&str>,
) -> Option<Script> {
    if src.trim().is_empty() {
        return None;
    }
    let mut url = page.join(src).ok()?;
    if url.scheme() != "https"
        || !url.username().is_empty()
        || url.password().is_some()
        || url.as_str().len() > 4096
        || crossorigin.is_some_and(|c| !c.is_empty() && !c.eq_ignore_ascii_case("anonymous"))
        || charset.is_some_and(|c| !c.eq_ignore_ascii_case("utf-8"))
    {
        return None;
    }
    url.set_fragment(None);
    // Accept exactly one SHA-256 token. Never ignore stronger or
    // malformed integrity metadata, even for a same-origin script.
    let digest = match integrity {
        Some(sri) => {
            let encoded = sri.trim().strip_prefix("sha256-")?;
            if encoded.len() != 44 {
                return None;
            }
            Some(STANDARD.decode(encoded).ok()?.try_into().ok()?)
        }
        None => None,
    };
    let access = if url.origin() == page.origin() {
        ScriptAccess::SameOrigin
    } else {
        let anonymous = crossorigin.is_some();
        if url.domain().is_none()
                    // A single pinned address per host cannot safely serve
                    // both an original nonstandard port and a CDN on 443.
                    || url.domain() == page.domain()
                    || url.port_or_known_default() != Some(443)
                    || match digest {
                        Some(_) => !anonymous,
                        None => !trusted_classic(page, &url, anonymous),
                    }
        {
            return None;
        }
        if anonymous {
            ScriptAccess::Anonymous
        } else {
            ScriptAccess::CrossOriginClassic
        }
    };

    Some(Script::External(url, digest, access))
}

// Only the original document can nominate a new URL. A JS-supplied hash
// alone must never authorize a request containing page state or cookies.
struct ScriptLoader {
    hints: Vec<Script>,
    seen: Vec<Url>,
    pins: Vec<(String, SocketAddr)>,
    peer: Option<SocketAddr>,
    remaining: usize,
    count: usize,
    lazy: usize,
    retry: bool,
}

impl ScriptLoader {
    fn new(doc: &Html, page: &Url, peer: Option<SocketAddr>) -> Self {
        let mut hints = Vec::new();
        for node in doc.select(&Selector::parse("link[rel][as][href][integrity]").unwrap()) {
            if !node.attr("rel").unwrap().eq_ignore_ascii_case("preload")
                || !node.attr("as").unwrap().eq_ignore_ascii_case("script")
                || node.attr("media").is_some()
                || node.attr("disabled").is_some()
                || node.attr("type").is_some_and(|v| {
                    !v.eq_ignore_ascii_case("text/javascript")
                        && !v.eq_ignore_ascii_case("application/javascript")
                })
            {
                continue;
            }
            if let Some(script) = external_script(
                page,
                node.attr("href").unwrap(),
                node.attr("integrity"),
                node.attr("crossorigin"),
                node.attr("charset"),
            ) {
                hints.push(script);
                if hints.len() == MAX_EXTERNAL_SCRIPTS {
                    break;
                }
            }
        }
        Self {
            hints,
            seen: Vec::new(),
            pins: Vec::new(),
            peer,
            remaining: SCRIPT_BUDGET,
            count: 0,
            lazy: 0,
            retry: true,
        }
    }

    fn select(&mut self, page: &Url, request: &[u8]) -> Option<Script> {
        if self.lazy >= LATE_COUNT
            || self.count >= TOTAL_COUNT
            || self.seen.len() >= TOTAL_EXTERNAL
            || self.remaining == 0
        {
            return None;
        }
        let (src, hash, anon): (&str, &str, bool) = serde_json::from_slice(request).ok()?;
        if src.len() > 4096
            || src.contains(['#', '\\'])
            || src.chars().any(|c| c.is_control() || c.is_whitespace())
        {
            return None;
        }
        let url = page.join(src).ok()?;
        if self.seen.contains(&url) {
            return None;
        }
        let mut matches = self.hints.iter().filter_map(|s| match s {
            Script::External(u, Some(d), a) if *u == url => Some((*d, *a)),
            _ => None,
        });
        let selected = if let Some((digest, access)) = matches.next() {
            if matches.next().is_some()
                || (access == ScriptAccess::Anonymous && !anon)
                || (!hash.is_empty() && hash != format!("sha256-{}", STANDARD.encode(digest)))
            {
                return None;
            }
            Script::External(url, Some(digest), access)
        } else {
            // An existing, exact reviewed entry can also be requested late.
            // Never trust a filename pattern or authorize extra query parameters.
            if !trusted_classic(page, &url, anon) {
                return None;
            }
            external_script(
                page,
                &src,
                (!hash.is_empty()).then_some(hash),
                anon.then_some("anonymous"),
                None,
            )?
        };
        self.lazy += 1;
        Some(selected)
    }
}

// Do not expose a query, nonce, integrity token or arbitrary element
// attributes to the VM. The full download URL stays in the worker.
type ScriptInfo = (String, bool, bool, String);

fn script_info(node: ElementRef<'_>, script: &Script) -> ScriptInfo {
    let src = match script {
        Script::Inline(_) => String::new(),
        Script::External(url, ..) => url
            .as_str()
            .split('?')
            .next()
            .unwrap_or_default()
            .to_owned(),
    };
    let project = node
        .attr("project-id")
        .filter(|v| {
            (1..=64).contains(&v.len())
                && v.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'_'))
        })
        .unwrap_or_default();
    (
        src,
        node.attr("defer").is_some(),
        node.attr("crossorigin").is_some(),
        project.to_owned(),
    )
}

struct ScriptPlan {
    ordered: Vec<Script>,
    // Only executable tags, in document order. Keep this separate from
    // the evaluation queue which moves deferred scripts to the end.
    descriptors: Vec<ScriptInfo>,
    // Read-only, unexecuted <script type=application/json id=...> nodes.
    data: Vec<(String, String)>,
    // First deferred classic script, if any. The helper switches readyState
    // before this script, without changing the text covered by integrity.
    first_deferred: Option<usize>,
}

fn script_plan(doc: &Html, page: &Url) -> Option<ScriptPlan> {
    let unsupported = Selector::parse(
        "form, base, iframe, script[async], script[nomodule], \
         script[defer]:not([src]), script[for], script[event], script[onerror], \
         [onload], [onclick], [onsubmit]",
    )
    .ok()?;
    if doc.select(&unsupported).next().is_some() {
        return None;
    }
    // Never discard a policy or redirect. Only inert browser hints and the
    // UTF-8 encoding already used to read this document are understood.
    for meta in doc.select(&Selector::parse("meta[http-equiv]").ok()?) {
        let content = meta.attr("content")?.trim();
        match meta
            .attr("http-equiv")?
            .trim()
            .to_ascii_lowercase()
            .as_str()
        {
            "x-ua-compatible" if content.eq_ignore_ascii_case("ie=edge") => (),
            "content-type"
                if content.split_once(';').is_some_and(|(mime, charset)| {
                    mime.trim().eq_ignore_ascii_case("text/html")
                        && charset.trim().eq_ignore_ascii_case("charset=utf-8")
                }) =>
            {
                ()
            }
            _ => return None,
        }
    }
    let mut scripts = Vec::new();
    let mut data = Vec::new();
    let mut data_remaining = 16 * 1024usize;
    let mut deferred = Vec::new();
    let mut descriptors = Vec::new();
    let mut external = 0;
    for node in doc.select(&Selector::parse("script").ok()?) {
        if node
            .attr("language")
            .is_some_and(|v| !v.eq_ignore_ascii_case("javascript"))
        {
            return None;
        }
        match node
            .attr("type")
            .unwrap_or("")
            .trim()
            .to_ascii_lowercase()
            .as_str()
        {
            "" | "application/javascript" | "text/javascript" => (),
            "application/json" if node.attr("src").is_none() => {
                if let Some(id) = node.attr("id") {
                    if id.is_empty()
                        || id.len() > 128
                        || data.len() >= 8
                        || data.iter().any(|(key, _)| key == id)
                    {
                        return None;
                    }
                    let raw = node.text().collect::<String>();
                    data_remaining = data_remaining.checked_sub(raw.len())?;
                    data.push((id.to_owned(), raw));
                }
                continue;
            }
            "application/ld+json" if node.attr("src").is_none() => continue,
            _ => return None,
        }
        let script = node.text().collect::<String>();
        if let Some(src) = node.attr("src") {
            external += 1;
            if external > MAX_EXTERNAL_SCRIPTS || !script.trim().is_empty() || src.trim().is_empty()
            {
                return None;
            }
            let script = external_script(
                page,
                src,
                node.attr("integrity"),
                node.attr("crossorigin"),
                node.attr("charset"),
            )?;
            let queue = if node.attr("defer").is_some() {
                &mut deferred
            } else {
                &mut scripts
            };
            descriptors.push(script_info(node, &script));
            queue.push(script);
        } else if !script.trim().is_empty() {
            let script = Script::Inline(script);
            descriptors.push(script_info(node, &script));
            scripts.push(script);
        }
        if scripts.len() + deferred.len() > STATIC_COUNT {
            return None;
        }
    }
    let first_deferred = (!deferred.is_empty()).then_some(scripts.len());
    scripts.extend(deferred);
    if scripts.is_empty() {
        return None;
    }
    Some(ScriptPlan {
        ordered: scripts,
        descriptors,
        data,
        first_deferred,
    })
}

// Leave pages requiring browser-enforced policies to the full renderer.
fn script_page_allowed(headers: &reqwest::header::HeaderMap) -> bool {
    ![
        "content-security-policy",
        "cross-origin-embedder-policy",
        "integrity-policy",
    ]
    .iter()
    .any(|key| headers.contains_key(*key))
}

fn script_response(
    headers: &reqwest::header::HeaderMap,
    access: ScriptAccess,
    origin: &str,
) -> bool {
    let single = |key: &'static str| {
        let mut values = headers.get_all(key).iter();
        let first = values.next()?.to_str().ok()?;
        values.next().is_none().then_some(first)
    };
    if headers.contains_key("content-encoding") && single("content-encoding") != Some("identity") {
        return false;
    }
    let corp = "cross-origin-resource-policy";
    if access == ScriptAccess::CrossOriginClassic
        && headers.contains_key(corp)
        && single(corp) != Some("cross-origin")
    {
        return false;
    }
    if access == ScriptAccess::Anonymous
        && !single("access-control-allow-origin").is_some_and(|v| v == "*" || v == origin)
    {
        return false;
    }
    if let Some(mime) = single("content-type") {
        let mut parts = mime.split(';');
        let kind = parts.next().unwrap_or_default().trim().to_ascii_lowercase();
        return matches!(kind.as_str(), "application/javascript" | "text/javascript")
            && parts.all(|p| p.trim().eq_ignore_ascii_case("charset=utf-8"));
    }
    false
}

// Never log the page, URLs, request data or error chains (which contain URLs).
fn diagnostic(stage: &'static str, position: usize) {
    if option_env!("KL_FORM_DIAGNOSTICS") == Some("1") {
        eprintln!("login-resource stage={stage} index={position}");
    }
}

fn asset_job<T: Send + 'static>(
    job: impl FnOnce(Instant) -> Result<T, &'static str> + Send + 'static,
) -> Option<T> {
    asset_job_until(Instant::now() + Duration::from_secs(8), job)
}

fn asset_job_until<T: Send + 'static>(
    deadline: Instant,
    job: impl FnOnce(Instant) -> Result<T, &'static str> + Send + 'static,
) -> Option<T> {
    if Instant::now() >= deadline {
        diagnostic("deadline", 0);
        return None;
    }
    // Never accumulate blocked system resolvers if the caller times out.
    static FETCHER: std::sync::Mutex<()> = std::sync::Mutex::new(());
    let (tx, rx) = std::sync::mpsc::sync_channel(1);
    std::thread::Builder::new()
        .spawn(move || {
            let result = match FETCHER.try_lock() {
                Ok(_guard) => job(deadline),
                Err(_) => Err("busy"),
            };
            let _ = tx.send(result);
        })
        .map_err(|_| diagnostic("spawn", 0))
        .ok()?;
    rx.recv_timeout(deadline.saturating_duration_since(Instant::now()))
        .unwrap_or_else(|error| {
            Err(match error {
                std::sync::mpsc::RecvTimeoutError::Timeout => "deadline",
                std::sync::mpsc::RecvTimeoutError::Disconnected => "disconnected",
            })
        })
        .map_err(|stage| diagnostic(stage, 0))
        .ok()
}

fn anonymous_client() -> reqwest::blocking::ClientBuilder {
    session::site_cookie::client()
        .https_only(true)
        .no_gzip()
        .no_brotli()
        .no_deflate()
        .no_zstd()
}

// No retry for HTTP errors, invalid content, TLS validation failures,
// a deadline, or a request carrying user input or cookies.
fn interrupted(error: &reqwest::Error) -> bool {
    if error.is_timeout() || !error.is_request() {
        return false;
    }
    if !error.is_connect() {
        return true;
    } // disconnected before first response
    transfer_interrupted(error)
}

fn transfer_interrupted(error: &(dyn std::error::Error + 'static)) -> bool {
    let mut source = Some(error);
    while let Some(err) = source {
        if let Some(io) = err.downcast_ref::<std::io::Error>() {
            use std::io::ErrorKind::*;
            match io.kind() {
                ConnectionAborted | ConnectionReset | BrokenPipe | UnexpectedEof => return true,
                Other => {
                    source = io.get_ref().map(|e| e as &dyn std::error::Error);
                    continue;
                }
                _ => return false,
            }
        }
        source = err.source();
    }
    false
}

fn script_bytes(
    request: &RequestBuilder,
    allowed: impl Fn(&Response) -> bool,
    limit: usize,
    deadline: Instant,
    retry: &mut bool,
    index: usize,
) -> Result<(Vec<u8>, HeaderMap), &'static str> {
    loop {
        let timeout = deadline
            .checked_duration_since(Instant::now())
            .ok_or("deadline")?;
        let mut response = match request
            .try_clone()
            .ok_or("request")?
            .timeout(timeout)
            .send()
        {
            Ok(response) => response,
            Err(err) if *retry && interrupted(&err) => {
                diagnostic("retry-send", index);
                *retry = false;
                continue;
            }
            Err(err) if err.is_timeout() => return Err("timeout"),
            Err(err) if err.is_connect() => return Err("connect"),
            Err(_) => return Err("send"),
        };
        if response.status() != reqwest::StatusCode::OK {
            return Err("status");
        }
        if !allowed(&response) {
            return Err("policy");
        }
        let length = response.content_length();
        if length.is_some_and(|n| n > limit as u64) {
            return Err("size");
        }
        let mut bytes = Vec::new();
        let result = (&mut response)
            .take(limit as u64 + 1)
            .read_to_end(&mut bytes);
        // An interrupted chunked stream has no Content-Length to compare.
        // Only retry transport failures, discarding the entire partial body.
        let truncated = length.is_some_and(|n| n > bytes.len() as u64);
        let disconnected = result.as_ref().is_err_and(|err| transfer_interrupted(err));
        if (truncated || disconnected) && *retry && Instant::now() < deadline {
            diagnostic(
                if truncated {
                    "retry-truncated"
                } else {
                    "retry-stream"
                },
                index,
            );
            *retry = false;
            continue;
        }
        result.map_err(|_| "body")?;
        if bytes.is_empty()
            || bytes.len() > limit
            || bytes.contains(&0)
            || length.is_some_and(|n| n != bytes.len() as u64)
        {
            return Err("content");
        }
        return Ok((bytes, std::mem::take(response.headers_mut())));
    }
}

fn fetch_scripts(
    plan: Vec<Script>,
    page: Url,
    mut loader: ScriptLoader,
    deadline: Instant,
) -> Result<(Vec<String>, ScriptLoader), &'static str> {
    // Resolve each host once, retaining the original name for TLS and HTTP.
    let mut client = anonymous_client();
    let mut hosts = Vec::new();
    let remaining = &mut loader.remaining;
    if loader.count + plan.len() > TOTAL_COUNT.min(STATIC_COUNT + loader.lazy) {
        return Err("count");
    }
    for script in &plan {
        if let Script::Inline(source) = script {
            *remaining = remaining.checked_sub(source.len()).ok_or("budget")?;
        } else if let Script::External(url, ..) = script {
            if let Some(host) = url.domain() {
                if hosts.contains(&host) {
                    continue;
                }
                if Instant::now() >= deadline {
                    return Err("deadline");
                }
                let addr =
                    if let Some((_, addr)) = loader.pins.iter().find(|(name, _)| name == host) {
                        *addr
                    } else if url.origin() == page.origin() {
                        loader.peer.ok_or("missing-peer")?
                    } else {
                        public_script_addr(host).ok_or("dns")?
                    };
                if !loader.pins.iter().any(|(name, _)| name == host) {
                    loader.pins.push((host.to_owned(), addr));
                }
                client = client.resolve(host, addr);
                hosts.push(host);
            }
        }
    }
    let client = client.build().map_err(|_| "client")?;
    let origin = page.origin().ascii_serialization();
    let mut sources = Vec::new();
    for script in plan {
        let index = loader.count;
        loader.count += 1;
        let source = match script {
            Script::Inline(source) => source,
            Script::External(url, digest, access) => {
                if *remaining == 0
                    || loader.seen.len() >= TOTAL_EXTERNAL.min(MAX_EXTERNAL_SCRIPTS + loader.lazy)
                {
                    return Err("budget");
                }
                loader.seen.push(url.clone());
                let mut request = client.get(url);
                if access == ScriptAccess::Anonymous {
                    request = request.header(ORIGIN, origin.as_str());
                }
                let (bytes, _) = script_bytes(
                    &request,
                    |response| script_response(response.headers(), access, &origin),
                    (*remaining).min(if loader.lazy > 0 {
                        64 * 1024
                    } else {
                        STATIC_SCRIPT
                    }),
                    deadline,
                    &mut loader.retry,
                    index + 1,
                )
                .map_err(|stage| {
                    diagnostic(stage, index + 1);
                    "script"
                })?;
                if digest.is_some_and(|d| Sha256::digest(&bytes)[..] != d) {
                    return Err("integrity");
                }
                *remaining -= bytes.len();
                String::from_utf8(bytes).map_err(|_| "encoding")?
            }
        };
        sources.push(source);
    }
    Ok((sources, loader))
}

// Only pass the viewport declaration, never the head markup or other meta
// elements (which can contain tokens). Presentation hints remain inert.
fn viewport_content(doc: &Html) -> Option<String> {
    let selector = Selector::parse("meta[name]").ok()?;
    let mut nodes = doc.select(&selector).filter(|node| {
        node.attr("name")
            .is_some_and(|name| name.eq_ignore_ascii_case("viewport"))
    });
    let value = nodes.next()?.attr("content").unwrap_or_default();
    (value.len() <= 512 && !value.chars().any(char::is_control)).then(|| value.to_owned())
}

fn empty_mount(node: ElementRef<'_>) -> bool {
    // React-style roots may contain an indentation newline or a comment.
    // Never discard visible text, controls or child elements.
    node.children().all(|child| match child.value() {
        scraper::Node::Comment(_) => true,
        scraper::Node::Text(t) => t
            .chars()
            .all(|c| matches!(c, ' ' | '\t' | '\n' | '\r' | '\x0c')),
        _ => false,
    })
}

// Never run a partial script graph, ignore a site's policy or evaluate
// responses to credentials. Only pre-input JSON GETs use the page session.
fn script_form(
    ui: &UnixStream,
    html: &str,
    page: &Url,
    peer: Option<SocketAddr>,
    client: &Client,
    jar: &mut CookieStore,
    storage: &[u8],
) -> Option<browser::Document<(String, Form)>> {
    if html.len() > SCRIPT_HTML {
        diagnostic("page-size", 0);
        return None;
    }
    if !browser::has_form_js() {
        diagnostic("helper-unavailable", 0);
        return None;
    }
    let doc = Html::parse_document(html);
    let plan = script_plan(&doc, page).or_else(|| {
        diagnostic("plan", 0);
        None
    })?;
    let mut mounts = Vec::new();
    for node in doc.select(&Selector::parse("main[id], section[id], div[id]").ok()?) {
        if empty_mount(node) {
            let id = node.attr("id")?;
            if id.is_empty()
                || id.len() > 128
                || mounts.len() >= 32
                || mounts.iter().any(|m| m == id)
                || plan.data.iter().any(|(key, _)| key == id)
            {
                return None;
            }
            mounts.push(id.to_owned());
        }
    }
    let viewport = viewport_content(&doc);
    let loader = ScriptLoader::new(&doc, page, peer);
    drop(doc);
    let source = page.clone();
    let (scripts, loader) = if plan
        .ordered
        .iter()
        .any(|s| matches!(s, Script::External(..)))
    {
        asset_job(move |until| fetch_scripts(plan.ordered, source, loader, until))?
    } else {
        // A page of only inline scripts needs no DNS, TLS client or thread.
        let mut loader = loader;
        let mut scripts = Vec::new();
        for entry in plan.ordered {
            let Script::Inline(text) = entry else {
                return None;
            };
            loader.remaining = loader.remaining.checked_sub(text.len())?;
            loader.count += 1;
            scripts.push(text);
        }
        (scripts, loader)
    };
    let output = browser::render_form(
        ui,
        &mounts,
        &plan.data,
        &plan.descriptors,
        viewport.as_deref(),
        &scripts,
        plan.first_deferred,
        storage,
        LoginResources {
            client,
            page,
            jar,
            loader: Some(loader),
        },
    )
    .map_err(|_| diagnostic("runtime", 0))
    .ok()?;
    let (output, local) = match output {
        browser::Document::Content(html, local) => (html, local),
        browser::Document::Next(url, seed) => return Some(browser::Document::Next(url, seed)),
    };
    let fragment = Html::parse_fragment(&output);
    // The helper is untrusted. Validate the entire result independently,
    // including the existence of an explicit submit and its destination.
    let allowed = [
        "html", "form", "div", "main", "section", "p", "br", "span", "h1", "h2", "h3", "h4", "h5",
        "h6", "strong", "label", "input", "button", "img",
    ];
    let attrs = [
        "id",
        "class",
        "title",
        "for",
        "aria-label",
        "action",
        "method",
        "enctype",
        "autocomplete",
        "name",
        "type",
        "value",
        "placeholder",
        "required",
    ];
    for node in fragment.select(&Selector::parse("*").ok()?) {
        let image = node.value().name() == "img"
            || (node.value().name() == "input"
                && node
                    .attr("type")
                    .is_some_and(|s| s.eq_ignore_ascii_case("image")));
        if !allowed.contains(&node.value().name())
            || node.value().attrs().any(|(key, _)| {
                !attrs.contains(&key)
                    && !(image && matches!(key, "src" | "alt"))
                    && !(node.attr("type") == Some("range")
                        && matches!(key, "min" | "max" | "step"))
            })
        {
            return None;
        }
        if matches!(node.value().name(), "button" | "input") {
            let button = node.value().name() == "button";
            let kind = node
                .attr("type")
                .unwrap_or(if button { "submit" } else { "text" })
                .to_ascii_lowercase();
            if !matches!(
                kind.as_str(),
                "submit"
                    | "image"
                    | "hidden"
                    | "email"
                    | "password"
                    | "tel"
                    | "number"
                    | "text"
                    | "range"
            ) || (button && kind != "submit")
                || (!matches!(kind.as_str(), "hidden" | "submit" | "range")
                    && node.attr("value").is_some())
            {
                return None;
            }
        }
    }
    let forms = Selector::parse("form").ok()?;
    let mut forms = fragment.select(&forms);
    let form = forms.next()?;
    if forms.next().is_some()
        || form
            .select(&Selector::parse("button, input[type=submit i], input[type=image i]").ok()?)
            .next()
            .is_none()
    {
        return None;
    }
    Some(browser::Document::Content(
        ("网页登录".into(), parse_form(page, form)?),
        local,
    ))
}

fn ask(
    channel: &mut UnixStream,
    host: &str,
    title: &str,
    form: Form,
    image: Option<Preview>,
) -> anyhow::Result<(Url, Vec<(String, String)>)> {
    let items: Vec<_> = form
        .items
        .iter()
        .map(|i| match i.range {
            Some(r) => json!({"name":i.name,"type":i.kind,"min":r.min,"max":r.max,"step":r.step,"value":r.value}),
            None => json!({"name":i.name,"type":i.kind}),
        })
        .collect();
    let data = serde_json::to_vec(&json!({"host":host,"title":title,"items":items}))?;
    ensure!(data.len() <= MAX_FRAME);
    let mut dimensions = None;
    let mut interactive = None;
    let prefix = |size: usize| (0xc0000000 | size as u32).to_be_bytes();
    match image {
        None => {
            channel.write_all(&prefix(data.len()))?;
            channel.write_all(&data)?;
        }
        Some(Preview::Picture {
            background,
            overlay,
        }) => {
            dimensions = image_dimensions(&background);
            let length =
                data.len() + 8 + background.len() + overlay.as_ref().map_or(0, |v| 4 + v.len());
            channel.write_all(&prefix(length))?;
            channel.write_all(if overlay.is_some() { b"KLC2" } else { b"KLC1" })?;
            channel.write_all(&(data.len() as u32).to_be_bytes())?;
            if overlay.is_some() {
                channel.write_all(&(background.len() as u32).to_be_bytes())?;
            }
            channel.write_all(&data)?;
            channel.write_all(&background)?;
            if let Some(layer) = overlay {
                channel.write_all(&layer)?;
            }
        }
        Some(Preview::Canvas(canvas)) => {
            let (w, h) = canvas.size();
            channel.write_all(&prefix(data.len() + 12 + canvas.pixels().len()))?;
            channel.write_all(b"KLC3")?;
            channel.write_all(&(data.len() as u32).to_be_bytes())?;
            channel.write_all(&w.to_be_bytes())?;
            channel.write_all(&h.to_be_bytes())?;
            channel.write_all(&data)?;
            channel.write_all(canvas.pixels())?;
            interactive = Some(canvas);
        }
    }
    loop {
        let mut length = [0u8; 4];
        channel.read_exact(&mut length)?;
        let size = u32::from_be_bytes(length) as usize;
        ensure!((1..=MAX_FRAME).contains(&size));
        let mut bytes = vec![0; size];
        channel.read_exact(&mut bytes)?;
        if !bytes.starts_with(b"{") {
            let canvas = interactive.as_mut().ok_or(Unsupported)?;
            canvas.event(&bytes).map_err(|_| {
                diagnostic("canvas-event", 0);
                Unsupported
            })?;
            channel.write_all(&prefix(4 + canvas.pixels().len()))?;
            channel.write_all(b"KLC4")?;
            channel.write_all(canvas.pixels())?;
            continue;
        }
        let answer: Answer = serde_json::from_slice(&bytes)?;
        if let Some(canvas) = interactive.as_ref() {
            ensure!(
                answer.index == 1
                    && answer
                        .values
                        .first()
                        .is_some_and(|value| canvas.can_confirm(value))
            );
        }
        return answered(form, answer, dimensions);
    }
}

fn answered(
    form: Form,
    answer: Answer,
    dimensions: Option<(u32, u32)>,
) -> anyhow::Result<(Url, Vec<(String, String)>)> {
    ensure!(answer.values.len() == form.items.len());
    let clicked = form
        .items
        .get(answer.index)
        .context("invalid form selection")?;
    let next = clicked.target.clone().context("submit required")?;
    let point = if clicked.kind == "image" {
        let (w, h) = dimensions.context("missing image")?;
        let (x, y) = (
            answer.x.context("select a point")?,
            answer.y.context("select a point")?,
        );
        ensure!(x < w && y < h);
        Some((x, y))
    } else {
        ensure!(answer.x.is_none() && answer.y.is_none());
        None
    };
    let mut fields = form.hidden;
    for (index, (item, value)) in form.items.into_iter().zip(answer.values).enumerate() {
        if item.kind == "image" {
            ensure!(answer.index == index && value.is_empty());
            let (x, y) = point.context("missing point")?;
            let prefix = if item.key.is_empty() {
                String::new()
            } else {
                format!("{}.", item.key)
            };
            fields.push((format!("{prefix}x"), x.to_string()));
            fields.push((format!("{prefix}y"), y.to_string()));
        } else if item.kind == "submit" {
            if answer.index == index && !item.key.is_empty() {
                fields.push((item.key, item.value));
            }
        } else {
            ensure!(value.len() <= 1024 && !value.chars().any(char::is_control));
            if let Some(range) = item.range {
                ensure!(range.accepts(&value), "invalid slider value");
            }
            fields.push((item.key, value));
        }
    }
    Ok((next, fields))
}

// A frame or unsupported slider still waiting for interaction must not
// be mistaken for the signed-in page, even if the response issued cookies.
fn validate_embeds(html: &str, form: Option<&Form>, resources_allowed: bool) -> anyhow::Result<()> {
    let panel = form.is_some_and(|f| f.widget.is_some());
    let image = panel || form.is_some_and(|f| f.challenge.is_some());
    let mentions = |needle: &[u8]| {
        html.as_bytes()
            .windows(needle.len())
            .any(|s| s.eq_ignore_ascii_case(needle))
    };
    if !image && !mentions(b"<iframe") && (form.is_some() || !mentions(b"range")) {
        return Ok(());
    }
    let doc = Html::parse_document(html);
    if doc.select(&Selector::parse("iframe").unwrap()).count() != usize::from(panel)
        || (form.is_none()
            && doc
                .select(&Selector::parse("input[type=range i]").unwrap())
                .next()
                .is_some())
    {
        return Err(Unsupported.into());
    }
    if image {
        let policies = Selector::parse(
            "base, meta[http-equiv='content-security-policy' i], meta[http-equiv='refresh' i]",
        )
        .unwrap();
        if !resources_allowed || doc.select(&policies).next().is_some() {
            return Err(Unsupported.into());
        }
    }
    Ok(())
}

pub(super) fn assisted_login(raw: &str, endpoint: u64) -> anyhow::Result<Vec<Cookie<'static>>> {
    // Do not prefetch the page or follow any website redirects on the device.
    // Only the computer's fresh browser session should create login state.
    browser::assisted(&mut side_channel(180)?, raw, endpoint)
}

pub(super) fn browse(
    raw: &str,
    host: &str,
    local: LocalStorage,
) -> anyhow::Result<(Vec<Cookie<'static>>, LocalStorage)> {
    let mut channel = side_channel(180)?;
    let mut url = Url::parse(raw)?;
    ensure!(url.scheme() == "https");
    let origin = url.origin().ascii_serialization();
    let client = session::site_cookie::client()
        .timeout(Duration::from_secs(16))
        .user_agent("Mozilla/5.0 (Kindle; Mobile) Kindle-Legado")
        .build()?;
    let mut jar = CookieStore::default();
    let mut panels = PanelSessions::default();
    let mut preflight = Vec::new();
    let mut post = None;
    let mut pages = 0;
    // New windows always start with empty sessionStorage. Only pre-input
    // documents at this exact origin receive a seed, never a panel or POST.
    let mut storage = serde_json::to_vec(&(local, [] as [u8; 0]))?;
    let mut pending_local = None;
    let mut navigations = 0;
    for _ in 0..16 {
        let posting = post.is_some();
        let request = match post.take() {
            Some(fields) => client
                .post(url.clone())
                .header(ORIGIN, &origin)
                .form(&fields),
            None => client.get(url.clone()),
        };
        let response = with_cookies(request, &jar, &url)?
            .send()
            .inspect_err(|_| diagnostic("page-send", pages))?;
        store_cookies(&mut jar, &url, response.headers())?;
        let code = response.status();
        if matches!(code.as_u16(), 301 | 302 | 303 | 307 | 308) {
            // Never replay a POST or hand fields to a new origin.
            ensure!(!posting || !matches!(code.as_u16(), 307 | 308));
            let location = response
                .headers()
                .get(LOCATION)
                .context("missing redirect")?
                .to_str()?;
            url = target(&url, location).context("unsupported redirect")?;
            continue;
        }
        ensure!(code.is_success());
        let resources_allowed = script_page_allowed(response.headers());
        let peer = response.remote_addr();
        let form = {
            let mut bytes = Vec::new();
            response
                .take(MAX_BODY + 1)
                .read_to_end(&mut bytes)
                .inspect_err(|_| diagnostic("page-body", pages))?;
            // A small response full of empty tags can expand to a very large
            // tree. Never pass on a partial form or replay a previous POST.
            if bytes.len() as u64 > MAX_BODY || bytes.iter().filter(|&&c| c == b'<').count() > 8192
            {
                ensure!(pages == 0);
                None
            } else {
                let html = std::str::from_utf8(&bytes)?;
                let mut found = login_form(html, &url);
                if found.is_none() && pages == 0 && resources_allowed {
                    match script_form(&channel, html, &url, peer, &client, &mut jar, &storage) {
                        Some(browser::Document::Next(next, seed)) => {
                            validate_embeds(html, None, resources_allowed)?;
                            ensure!(
                                navigations < 2 && next.origin() == url.origin(),
                                Unsupported
                            );
                            navigations += 1;
                            storage = seed;
                            url = next;
                            continue;
                        }
                        Some(browser::Document::Content(form, local)) => {
                            pending_local = Some(local);
                            found = Some(form);
                        }
                        None => {}
                    }
                }
                if pages > 0 || found.is_some() {
                    validate_embeds(html, found.as_ref().map(|(_, f)| f), resources_allowed)?;
                }
                found
            }
        };
        if let Some((mut title, form)) = form {
            // The scripted phase ends before any input. Even a later redirect
            // cannot hand a credential response back to this storage or VM.
            if pages == 0 {
                // Carry a script's navigation to a static form, but a
                // purely static rebind has no page storage of its own.
                if navigations > 0 && pending_local.is_none() {
                    let [local, _] = browser::validate_storage(&storage)?;
                    pending_local = Some(local);
                }
                storage = Vec::new();
            }
            ensure!(pages < 5);
            let image = if let Some(frame) = form.widget.as_ref() {
                let domain = frame.url.domain().ok_or(Unsupported)?;
                title = if domain.len() <= 48 {
                    format!("图片来自 {domain}")
                } else {
                    "外部验证图片".into()
                };
                let preview = widget_data(
                    &channel,
                    &url,
                    frame,
                    form.items.first().and_then(|item| item.range),
                    &mut panels,
                )
                .ok_or(Unsupported)?;
                if matches!(preview, Preview::Canvas(_)) {
                    title = if domain.len() <= 48 {
                        format!("组件来自 {domain}")
                    } else {
                        "外部互动组件".into()
                    };
                }
                Some(preview)
            } else if let Some(src) = form.challenge.as_deref() {
                let before: Vec<_> = jar.iter_unexpired().cloned().collect();
                let data = image_data(&client, &mut jar, &url, src).map_err(|_| Unsupported)?;
                // A challenge cookie can be needed on the next POST, but
                // receiving an image alone must never authorize the user.
                if pages > 0 {
                    preflight.extend(
                        jar.iter_unexpired()
                            .filter(|c| !before.contains(c))
                            .cloned(),
                    );
                }
                Some(Preview::Picture {
                    background: data,
                    overlay: None,
                })
            } else {
                None
            };
            if pages == 0 {
                preflight = jar.iter_unexpired().cloned().collect();
            }
            pages += 1;
            let (next, fields) = ask(&mut channel, host, &title, form, image)?;
            post = Some(fields);
            url = next;
            continue;
        }
        if pages == 0 {
            // Do not restart a partially executed navigation chain.
            ensure!(navigations == 0, Unsupported);
            // Never replay submitted fields or hand over a redirected URL.
            // Release the static page and its private preflight before startup.
            drop((client, jar));
            return browser::run(&mut channel, raw).map(|cookies| (cookies, Vec::new()));
        }
        // A tracking/CSRF cookie from merely visiting the page cannot sign
        // anyone in. The source must still check the identity afterwards.
        let mut entries: Vec<_> = jar
            .iter_unexpired()
            .filter(|c| !c.value().is_empty() && !preflight.contains(c))
            .cloned()
            .collect();
        ensure!(!entries.is_empty() && serde_json::to_vec(&entries)?.len() <= 64 * 1024);
        entries.sort_by_key(|c| std::cmp::Reverse(c.path.as_ref().len()));
        return Ok((entries, pending_local.unwrap_or_default()));
    }
    anyhow::bail!("too many redirects")
}

#[cfg(test)]
mod script_tests {
    use super::*;

    #[test]
    fn viewport_never_promotes_unrelated_metadata() {
        let read = |html: &str| viewport_content(&Html::parse_document(html));
        assert_eq!(read("<meta name=other content=private>"), None);
        assert_eq!(read("<meta name=other content=private><meta name=ViewPort content='width=device-width'>").as_deref(), Some("width=device-width"));
        assert!(read(&format!(
            "<meta name=viewport content='{}'>",
            "x".repeat(513)
        ))
        .is_none());
    }

    #[test]
    fn static_descriptors_keep_document_order_and_hide_private_attributes() {
        let page = Url::parse("https://app.example/writer/login").unwrap();
        let doc = Html::parse_document(
            r#"
           <script src="/late.js?secret=abc#token" nonce="hidden" defer project-id="app.42"></script>
           <script type="application/json" id="data">{}</script>
           <script>let i=1;</script>
           <script src="./entry.js" crossorigin="" project-id="unsafe value"></script>"#,
        );
        let plan = script_plan(&doc, &page).unwrap();
        assert_eq!(plan.first_deferred, Some(2));
        assert_eq!(
            plan.descriptors,
            vec![
                (
                    "https://app.example/late.js".into(),
                    true,
                    false,
                    "app.42".into()
                ),
                (String::new(), false, false, String::new()),
                (
                    "https://app.example/writer/entry.js".into(),
                    false,
                    true,
                    String::new()
                )
            ]
        );
        assert!(
            matches!(&plan.ordered[2], Script::External(u,..) if u.query()==Some("secret=abc"))
        );
    }

    #[test]
    fn mount_ignores_only_comments_and_html_whitespace() {
        for (inside, allowed) in [
            ("", true),
            ("\n <!-- root -->\t", true),
            ("&#160;", false),
            ("start", false),
            ("<input>", false),
            ("<i></i>", false),
        ] {
            let doc = Html::parse_document(&format!("<div>{inside}</div>"));
            assert_eq!(
                empty_mount(doc.select(&Selector::parse("div").unwrap()).next().unwrap()),
                allowed
            );
        }
    }

    #[test]
    fn dynamic_scripts_require_an_independent_manifest_and_shared_budget() {
        let page = Url::parse("https://site.example/a/login").unwrap();
        let hash = format!("sha256-{}", STANDARD.encode([7u8; 32]));
        let src = "https://cdn.example/app.js";
        let link = format!(
            r#"<link rel="preload" as="script" href="{src}" crossorigin integrity="{hash}">"#
        );
        let make = |html: &str| ScriptLoader::new(&Html::parse_document(html), &page, None);
        let data =
            |url: &str, sri: &str, anon: bool| json!([url, sri, anon]).to_string().into_bytes();
        let request = data(src, &hash, true);
        let mut state = make(&link);
        assert!(make("").select(&page, &request).is_none());
        assert!(make(&link.repeat(2)).select(&page, &request).is_none());
        assert!(make(&link.replace(" crossorigin", ""))
            .select(&page, &request)
            .is_none());
        for invalid in [
            data(src, &hash, false),
            data(src, "sha256-wrong", true),
            data(&format!("{src}?x"), &hash, true),
            data("https://unknown.example/", &hash, true),
        ] {
            assert!(state.select(&page, &invalid).is_none());
        }
        assert!(matches!(
            state.select(&page, &request),
            Some(Script::External(_, Some(_), ScriptAccess::Anonymous))
        ));
        state.seen.push(Url::parse(src).unwrap());
        assert!(state.select(&page, &request).is_none());
        state.seen.clear();
        state.count = TOTAL_COUNT;
        assert!(state.select(&page, &request).is_none());
        state.count = 0;
        state.remaining = 0;
        assert!(state.select(&page, &request).is_none());
        state.remaining = 1;
        state.lazy = 2;
        assert!(state.select(&page, &request).is_some());
        state.seen = vec![page.clone(); TOTAL_EXTERNAL];
        assert!(state.select(&page, &request).is_none());
        state.seen.clear();
        state.lazy = LATE_COUNT;
        assert!(state.select(&page, &request).is_none());
        assert!(matches!(
            make(&link.replace(src, "./boot.js").replace(" crossorigin", ""))
                .select(&page, &data("./boot.js", "", false)),
            Some(Script::External(_, Some(_), ScriptAccess::SameOrigin))
        ));
    }

    #[test]
    fn location_is_scoped_to_the_document_without_secrets() {
        let page = Url::parse("https://site.example:8443/a/b?ticket=secret#token").unwrap();
        let location = LoginResources {
            client: &Client::new(),
            page: &page,
            jar: &mut CookieStore::default(),
            loader: None,
        }
        .location();
        assert_eq!(
            location,
            json!({"host":"site.example:8443","hostname":"site.example","port":"8443",
            "origin":"https://site.example:8443","protocol":"https:","pathname":"/a/b",
            "search":"","hash":"","href":"https://site.example:8443/a/b"})
        );
    }

    #[test]
    fn slider_requires_a_valid_tick_and_a_separate_submit() {
        let page = Url::parse("https://site.example/login").unwrap();
        let form = |attrs: &str| {
            login_form(&format!("<form method=post><input type=range name=v {attrs}><button>确认</button></form>"), &page).map(|r| r.1)
        };
        for (attrs, value) in [
            ("", 50),
            ("min=-6 max=3 step=2", -2),
            ("max=4 step=4", 4),
            ("step=3 value=110", 99),
        ] {
            let slider = form(attrs).unwrap().items[0].range.unwrap();
            assert_eq!(slider.value, value);
        }
        for attrs in [
            "step=0",
            "min=7 max=7",
            "step=any",
            "oninput=active()",
            "value=2.1",
            "min=-2147483648",
            "max=9000000",
        ] {
            assert!(form(attrs).is_none());
        }
        for (index, value, ok) in [
            (0, "75", false),
            (1, "75", true),
            (1, "76", false),
            (1, "-5", false),
            (1, "105", false),
            (1, "+75", false),
        ] {
            let response = Answer {
                index,
                values: vec![value.into(), String::new()],
                x: None,
                y: None,
            };
            let result = answered(form("step=5").unwrap(), response, None);
            assert_eq!(result.is_ok(), ok);
            if let Ok((_, fields)) = result {
                assert_eq!(fields, [("v".to_owned(), "75".to_owned())]);
            }
        }
    }

    #[test]
    fn script_stream_retry_needs_a_transport_error() {
        use std::io::{Error, ErrorKind};
        assert!(transfer_interrupted(&Error::other(Error::from(
            ErrorKind::UnexpectedEof
        ))));
        assert!(transfer_interrupted(&Error::from(
            ErrorKind::ConnectionReset
        )));
        for kind in [
            ErrorKind::TimedOut,
            ErrorKind::InvalidData,
            ErrorKind::PermissionDenied,
        ] {
            assert!(!transfer_interrupted(&Error::from(kind)));
        }
    }

    #[test]
    fn scripted_layer_panel_needs_a_manual_range_and_restricted_origin() {
        let page = Url::parse("https://site.example/login").unwrap();
        let parent = |flags: &str, button: &str| {
            login_form(&format!("<form method=post><iframe sandbox='{flags}' referrerpolicy=no-referrer src='https://guard.example/panel'></iframe><input type=range name=position>{button}</form>"), &page)
        };
        let button = "<button>确认</button>";
        let frame = parent("allow-scripts", button).unwrap().1.widget.unwrap();
        assert!(frame.scripts);
        assert!(parent("allow-scripts allow-same-origin", button).is_none());
        assert!(parent("allow-scripts", "").is_none());
        let url = &frame.url;
        assert!(panel_script_plan(
            url,
            b"<div id=preview></div><script defer src=/preview.js></script>"
        )
        .is_some());
        for invalid in [
            "<script src='https://site.example/p.js'></script>",
            "<script src=/one></script><script src=/two></script>",
            "<body onload=f()><script>f()</script>",
            "<form></form><script>f()</script>",
            "<script>f()</script><iframe></iframe>",
            "<meta http-equiv=refresh content=0><script>f()</script>",
        ] {
            assert!(panel_script_plan(url, invalid.as_bytes()).is_none());
        }
        let layers = panel_layers(
            url,
            "<img src='/base'><img src='/piece?theme=ink&amp;frame=1'>",
        )
        .unwrap();
        assert_eq!(
            layers[1].as_str(),
            "https://guard.example/piece?theme=ink&frame=1"
        );
        for invalid in [
            "<img src='//site.example/other'>",
            "<img src='/one'><img src='/two'><img src='/three'>",
            "<img src='/x' onload=x()>",
            "<img src='/x'><input name=answer>",
            "<img src='/x'>other",
            "KLF1/path",
        ] {
            assert!(panel_layers(url, invalid).is_none());
        }
    }

    #[test]
    fn panel_sessions_follow_both_origins_only_for_this_login() {
        let parent = "https://books.example.invalid";
        let panel = |host: &str, path: &str, scripts| Panel {
            url: Url::parse(&format!("https://{host}.example.invalid/{path}")).unwrap(),
            scripts,
        };
        let page = panel("art", "start", true);
        let mut jar = CookieStore::default();
        let mut headers = HeaderMap::new();
        for raw in [
            "art=short; Secure; HttpOnly; SameSite=None; Path=/next",
            "art=base; Secure; HttpOnly; SameSite=None; Path=/",
        ] {
            headers.append(SET_COOKIE, raw.parse().unwrap());
        }
        panel_cookies(&mut jar, &page.url, &headers).unwrap();
        let mut login = PanelSessions::default();
        login.retain(parent.into(), &page, Some(jar));
        assert!(login
            .take("https://books.example.invalid:8443", &page)
            .is_none());
        assert!(login.take(parent, &panel("other", "next", true)).is_none());
        assert!(login.take(parent, &panel("art", "next", false)).is_none());
        let next = panel("art", "next/preview", true);
        let mut jar = login.take(parent, &next).unwrap();
        assert_eq!(jar.matches(&next.url).len(), 2);
        assert_eq!(jar.matches(&page.url).len(), 1);
        headers.insert(
            SET_COOKIE,
            "art=; Path=/next; Secure; SameSite=None; HttpOnly; Max-Age=0"
                .parse()
                .unwrap(),
        );
        panel_cookies(&mut jar, &next.url, &headers).unwrap();
        assert_eq!(jar.matches(&next.url).len(), 1);
        assert_eq!(jar.matches(&next.url)[0].value(), "base");
        // A failed load drops its checked-out jar. Even a successful one
        // must never be recoverable from a new login.
        assert!(login.take(parent, &next).is_none());
        login.retain(parent.into(), &next, Some(jar));
        assert!(PanelSessions::default().take(parent, &next).is_none());
    }

    #[test]
    fn panel_session_needs_explicit_origin_and_scoped_server_cookies() {
        let origin = "https://book.example.invalid";
        let url = Url::parse("https://art.example.invalid/panel").unwrap();
        let mut headers = HeaderMap::new();
        headers.insert(
            "access-control-allow-origin",
            HeaderValue::from_static(origin),
        );
        headers.insert(
            SET_COOKIE,
            HeaderValue::from_static("art=v1; Path=/panel; HttpOnly; SameSite=None; Secure"),
        );
        assert!(!panel_policy(&headers, origin, true));
        headers.insert(
            "access-control-allow-credentials",
            HeaderValue::from_static("true"),
        );
        assert!(panel_policy(&headers, origin, true));
        assert!(!panel_policy(&headers, "https://other.invalid", true));
        assert!(!panel_policy(&headers, origin, false));
        let mut jar = CookieStore::default();
        panel_cookies(&mut jar, &url, &headers).unwrap();
        assert_eq!(jar.matches(&url)[0].value(), "v1");
        assert!(jar.matches(&url.join("/other").unwrap()).is_empty());
        assert!(jar.matches(&Url::parse(origin).unwrap()).is_empty());
        for raw in [
            "art=v2; Path=/; HttpOnly; SameSite=None",
            "art=v2; Secure; SameSite=None",
            "art=v2; Secure; HttpOnly; SameSite=Lax",
            "art=v2; Secure; HttpOnly; SameSite=None; Domain=example.invalid",
            "art=v2; HttpOnly; Secure; SameSite=None; SameSite=None",
        ] {
            headers.insert(SET_COOKIE, HeaderValue::from_static(raw));
            assert!(panel_cookies(&mut jar, &url, &headers).is_err());
        }
        assert_eq!(jar.matches(&url)[0].value(), "v1");
        headers.insert(
            SET_COOKIE,
            HeaderValue::from_static(
                "art=; Max-Age=0; Path=/panel; HttpOnly; SameSite=None; Secure",
            ),
        );
        panel_cookies(&mut jar, &url, &headers).unwrap();
        assert!(jar.matches(&url).is_empty());
        headers.append(
            "access-control-allow-credentials",
            HeaderValue::from_static("true"),
        );
        assert!(!panel_policy(&headers, origin, true));
    }

    #[test]
    fn isolated_panel_only_accepts_a_single_passive_image() {
        let page = Url::parse("https://site.example/login").unwrap();
        let form = |src: &str, attrs: &str| {
            login_form(&format!("<form method=post><iframe src='{src}' {attrs}></iframe><input name=v><button>确认</button></form>"), &page)
        };
        assert!(validate_embeds("<iframe src=/v></iframe>", None, true).is_err());
        assert!(validate_embeds("<input type=range onchange=f()>", None, true).is_err());
        assert!(validate_embeds("<script>const s='<iframe>';</script>", None, true).is_ok());
        let attrs = "sandbox referrerpolicy=no-referrer";
        let src = "https://cdn.example/panel";
        let panel = form(src, attrs).unwrap().1.widget.unwrap().url;
        for path in [
            "/same",
            "http://cdn.example/widget",
            "https://127.0.0.1/widget",
            "https://cdn.example:8443/path",
            "https://user@cdn.example/login",
        ] {
            assert!(form(path, attrs).is_none());
        }
        for style in [
            "",
            "sandbox=allow-scripts referrerpolicy=no-referrer",
            "sandbox",
            "sandbox referrerpolicy=no-referrer srcdoc=x",
        ] {
            assert!(form(src, style).is_none());
        }
        assert_eq!(
            panel_image_url(&panel, b"<img src='/a.png'>")
                .unwrap()
                .as_str(),
            "https://cdn.example/a.png"
        );
        for text in [
            "<img src='//other.example/img'>",
            "<img src=a onload=f()>",
            "<script></script><img src=a>",
            "<img src=a><img src=b>",
            "<p>text</p><img src=a>",
        ] {
            assert!(panel_image_url(&panel, text.as_bytes()).is_none());
        }
        let mut headers = HeaderMap::new();
        let origin = "https://site.example";
        assert!(!panel_allowed(&headers, origin));
        headers.insert(
            "access-control-allow-origin",
            HeaderValue::from_static(origin),
        );
        assert!(panel_allowed(&headers, origin));
        for (key, value) in [
            ("content-security-policy", "default-src 'none'"),
            ("set-cookie", "a=b"),
            ("x-frame-options", "DENY"),
            ("cross-origin-resource-policy", "same-origin"),
            ("access-control-allow-origin", "*"),
        ] {
            let mut h = headers.clone();
            h.append(key, HeaderValue::from_static(value));
            assert!(!panel_allowed(&h, origin));
        }
    }

    fn plan(html: &str) -> Option<ScriptPlan> {
        let page = Url::parse("https://accounts.example.com/login/").unwrap();
        script_plan(&Html::parse_document(html), &page)
    }

    #[test]
    fn embedded_bootstrap_is_data_only_and_bounded() {
        let tag = r#"<script id="boot" type="application/json">{"k":1}</script>"#;
        let code = "<script>f()</script>";
        let p = plan(&format!("{tag}{code}")).unwrap();
        assert_eq!(p.data, vec![("boot".to_owned(), r#"{"k":1}"#.to_owned())]);
        assert_eq!(p.ordered.len(), 1);
        assert!(plan(&format!("{tag}{tag}{code}")).is_none());
        assert!(plan(&format!("{}{}", tag.replace('1', &"1".repeat(16384)), code)).is_none());
    }

    #[test]
    fn config_requests_are_root_relative_in_the_login_origin() {
        let page = Url::parse("https://accounts.example.com:8443/login/").unwrap();
        assert_eq!(
            json_url(&page, "/config?t=web").unwrap().as_str(),
            "https://accounts.example.com:8443/config?t=web"
        );
        for path in [
            "",
            "config",
            "https://accounts.example.com/config",
            "//other.example.com/config",
            "/\\other.example.com",
            "/config\nHeader: value",
            "/x#fragment",
            "/foo bar",
            "file:///tmp/a",
            &format!("/{}", "a".repeat(1024)),
        ] {
            assert!(json_url(&page, path).is_none());
        }
        assert!(target(&page, "//another.example.com/picture").is_none());
        assert!(target(&page, "http://accounts.example.com:8443/picture").is_none());
        assert!(target(&page, "https://accounts.example.com/picture").is_none());
    }

    #[test]
    fn challenge_and_ordinary_logo_are_distinct() {
        let page = Url::parse("https://accounts.example.com/login/").unwrap();
        let form = |imgs: &str| {
            let html = format!(
                r#"<form method="post">{imgs}
                <input type="text" name="code"><button>验证</button></form>"#
            );
            login_form(&html, &page).unwrap().1.challenge
        };
        let marked = r#"<img alt="图片验证码" src="/verify/image.png">"#;
        assert_eq!(form(marked).as_deref(), Some("/verify/image.png"));
        assert_eq!(
            form(r#"<img src="/captcha.jpg">"#).as_deref(),
            Some("/captcha.jpg")
        );
        assert_eq!(form(r#"<img src="/logo.jpg">"#), None);
        assert_eq!(form(&marked.repeat(2)).as_deref(), Some(""));
        assert_eq!(
            form(r#"<img alt="验证码" srcset="a,b">"#).as_deref(),
            Some("")
        );
    }

    #[test]
    fn verification_image_limits_precede_ui_decode() {
        let mut png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR".to_vec();
        png.extend_from_slice(&512u32.to_be_bytes());
        png.extend_from_slice(&256u32.to_be_bytes());
        png.resize(33, 0);
        assert!(supported_image("image/png", &png));
        assert!(!supported_image("image/jpeg", &png));
        png[23] = 1;
        assert!(!supported_image("image/png", &png));
        png[23] = 0;
        png.resize(MAX_IMAGE + 1, 0);
        assert!(!supported_image("image/png", &png));
        let jpg = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x0b\x08\x00\x30\x00\x80\x01\x01\x11\x00";
        assert_eq!(jpeg_size(jpg), Some((128, 48)));
        assert!(supported_image("image/jpeg", jpg));
        for cut in 0..jpg.len() {
            assert!(!supported_image("image/jpeg", &jpg[..cut]));
        }
        assert!(!supported_image("image/svg+xml", b"<svg/>"));
        let mut headers = HeaderMap::new();
        headers.insert(
            "content-type",
            "application/json; charset=UTF-8".parse().unwrap(),
        );
        assert_eq!(resource_type(&headers), Some("application/json"));
        headers.append("content-type", "text/plain".parse().unwrap());
        assert!(resource_type(&headers).is_none());
    }

    #[test]
    fn specific_cookies_precede_broader_ones_in_both_views() {
        let page = Url::parse("https://accounts.example.com/main/login").unwrap();
        let mut jar = CookieStore::default();
        for pair in ["a=general; Path=/", "a=local; Path=/main"] {
            jar.parse(pair, &page).unwrap();
        }
        let request = with_cookies(Client::new().get(page.clone()), &jar, &page)
            .unwrap()
            .build()
            .unwrap();
        assert_eq!(request.headers()[COOKIE], "a=local; a=general");
        assert_eq!(
            document_view(&jar, &page).unwrap(),
            r#"["/main/login",[["a","local","/main"],["a","general","/"]]]"#
        );
    }

    #[test]
    fn static_form_with_inline_submit_logic_is_not_sent_to_placeholder() {
        let page = Url::parse("https://accounts.example.com/main/login").unwrap();
        let form = r#"<form method=post action="/placeholder"><input name="account"><button>OK</button></form>"#;
        assert!(login_form(form, &page).is_some());
        for html in [
            form.replace("<form", "<form onsubmit='return false'"),
            form.replace("<button>", "<button onclick='submitHere()'>"),
        ] {
            assert!(login_form(&html, &page).is_none());
            let fallback = form.replace("/placeholder", "/alternative");
            let (_, valid) =
                login_form(&format!("{html}<noscript>{fallback}</noscript>"), &page).unwrap();
            assert_eq!(
                valid.items.last().unwrap().target.as_ref().unwrap().path(),
                "/alternative"
            );
        }
    }

    #[test]
    fn page_cookies_are_scoped_and_cannot_shadow_httponly() {
        let page = Url::parse("https://accounts.example.com/main/login").unwrap();
        let mut jar = CookieStore::default();
        jar.parse("ui=pw; Secure; Path=/", &page).unwrap();
        jar.parse("sid=private; Secure; HttpOnly; Path=/", &page)
            .unwrap();
        jar.parse("step=private; Secure; HttpOnly; Path=/verify", &page)
            .unwrap();
        document_write(
            &mut jar,
            &page,
            "pref=touch; Path=/api; Secure; SameSite=Lax",
        )
        .unwrap();
        assert_eq!(
            document_view(&jar, &page).unwrap(),
            r#"["/main/login",[["ui","pw","/"]]]"#
        );
        assert!(jar
            .get_request_values(&page.join("/api/config").unwrap())
            .any(|pair| pair == ("pref", "touch")));
        for bad in [
            "sid=bad",
            "step=bad; Path=/verify; Max-Age=0",
            "x=y; HttpOnly",
            "x=y; DOMAIN=example.com",
            "x=y; Path=//; path=/",
            "x=y\r\n",
            "__Host-token=x",
            "x=y; Secure=false",
            "x=y; Max-Age=1e3",
        ] {
            assert!(document_write(&mut jar, &page, bad).is_err(), "{bad}");
        }
        document_write(&mut jar, &page, "ui=; Max-Age=0; Path=/").unwrap();
        assert_eq!(document_view(&jar, &page).unwrap(), r#"["/main/login",[]]"#);
        assert!(jar
            .get_request_values(&page)
            .any(|pair| pair == ("sid", "private")));
    }

    #[test]
    fn script_cookie_expiry_requires_utc_and_respects_max_age() {
        let page = Url::parse("https://accounts.example.com/main/login").unwrap();
        let mut jar = CookieStore::default();
        let past = "Thu, 01 Jan 1970 00:00:00 GMT";
        let future = "Thu, 01 Jan 2099 00:00:00 GMT";
        let visible = |jar: &CookieStore| jar.get_request_values(&page).any(|c| c == ("ui", "pw"));
        document_write(&mut jar, &page, &format!("ui=pw; Expires={future}")).unwrap();
        assert!(visible(&jar));
        for attr in [
            "Expires=invalid",
            "Expires=Thu, 31 Feb 2099 00:00:00 GMT",
            "Expires=Fri, 01 Jan 2099 00:00:00 GMT",
            "Expires=Thu, 01 Jan 2099 00:00:00 UTC",
            "Expires=Thu, 01 Jan 1970 00:00:00 GMT; expires=Thu, 01 Jan 2099 00:00:00 GMT",
            "Expires=; Max-Age=0",
        ] {
            assert!(document_write(&mut jar, &page, &format!("ui=bad; {attr}")).is_err());
            assert!(visible(&jar));
        }
        for attrs in [
            format!("expires={past}"),
            format!("Expires={future}; Max-Age=0"),
            format!("Max-Age=0; Expires={future}"),
        ] {
            document_write(&mut jar, &page, &format!("ui=; {attrs}")).unwrap();
            assert!(!visible(&jar));
            document_write(
                &mut jar,
                &page,
                &format!("ui=pw; Max-Age=600; Expires={past}"),
            )
            .unwrap();
            assert!(visible(&jar));
        }
    }

    #[test]
    fn image_input_requires_an_explicit_in_bounds_selection() {
        let page = Url::parse("https://accounts.example.com/login").unwrap();
        let markup = r#"<form method=post action="/verify"><input type=hidden name=step value=2><input type=image name=point src="/image.png"></form>"#;
        let select = |x, y| {
            let (_, form) = login_form(markup, &page).unwrap();
            assert_eq!(form.challenge.as_deref(), Some("/image.png"));
            answered(
                form,
                Answer {
                    index: 0,
                    values: vec![String::new()],
                    x,
                    y,
                },
                Some((220, 72)),
            )
        };
        assert!(select(None, None).is_err());
        assert!(select(Some(220), Some(1)).is_err());
        assert!(select(Some(1), Some(72)).is_err());
        let (action, fields) = select(Some(0), Some(71)).unwrap();
        assert_eq!(action.path(), "/verify");
        assert_eq!(
            fields,
            [
                ("step".into(), "2".into()),
                ("point.x".into(), "0".into()),
                ("point.y".into(), "71".into())
            ]
        );
        for added in [
            "<button>submit</button>",
            "<input type=image src='/other'>",
            "<img src='/captcha.jpg'>",
        ] {
            assert!(login_form(
                &markup.replace("</form>", &format!("{added}</form>")),
                &page
            )
            .is_none());
        }
    }

    #[test]
    fn challenge_cookie_is_scoped_and_can_be_cleared() {
        let page = Url::parse("https://accounts.example.com/login/").unwrap();
        let step = page.join("/verify/image.png").unwrap();
        let submit = page.join("/verify").unwrap();
        let mut jar = CookieStore::default();
        for (value, expected) in [
            ("visit=first; Path=/verify; Secure; HttpOnly", Some("first")),
            (
                "visit=second; Path=/verify; Secure; HttpOnly",
                Some("second"),
            ),
            ("visit=; Path=/verify; Secure; HttpOnly; Max-Age=0", None),
        ] {
            let mut headers = HeaderMap::new();
            headers.insert(SET_COOKIE, value.parse().unwrap());
            store_cookies(&mut jar, &step, &headers).unwrap();
            assert_eq!(
                jar.get_request_values(&submit).next().map(|(_, v)| v),
                expected
            );
            assert!(jar.get_request_values(&page).next().is_none());
        }
    }

    #[test]
    fn ordered_classics_then_deferred() {
        let scripts = plan(
            r#"<script defer src="last.js"></script>
               <script src="/first.js"></script>
               <script>mount()</script>
               <script defer src="done.js"></script>"#,
        )
        .unwrap();
        assert_eq!(scripts.first_deferred, Some(2));
        let names = scripts
            .ordered
            .into_iter()
            .map(|s| match s {
                Script::Inline(value) => value,
                Script::External(url, ..) => url.path().to_owned(),
            })
            .collect::<Vec<_>>();
        assert_eq!(
            names,
            ["/first.js", "mount()", "/login/last.js", "/login/done.js"]
        );
    }

    #[test]
    fn graph_must_be_fully_supported_before_loading() {
        for attrs in [
            "async src='/a.js'",
            "type='module' src='/a.js'",
            "nomodule",
            "src='https://user:pass@accounts.example.com/a.js'",
            "src='http://accounts.example.com/a.js'",
            "src='/a.js' crossorigin='use-credentials'",
            "src='/a.js' integrity='invalid'",
            "src='https://assets.example.com/a.js' crossorigin",
        ] {
            assert!(plan(&format!(
                "<script>first()</script><script {attrs}></script>"
            ))
            .is_none());
        }
        assert!(
            plan("<meta http-equiv='Content-Security-Policy'><script>first()</script>").is_none()
        );
        let external = "<script src='/a.js'></script>";
        assert_eq!(plan(&external.repeat(8)).unwrap().first_deferred, None);
        assert!(plan(&external.repeat(9)).is_none());
        assert_eq!(
            plan("<script defer src='/a.js'></script>")
                .unwrap()
                .first_deferred,
            Some(0)
        );
        assert!(plan(&"<script>first()</script>".repeat(17)).is_none());
    }

    #[test]
    fn unregistered_cdn_requires_anonymous_cors_and_integrity() {
        let digest = STANDARD.encode(Sha256::digest(b"mount()"));
        let html = format!(
            "<script crossorigin='anonymous' integrity='sha256-{digest}' src='https://assets.example.com/app.js'></script>"
        );
        assert!(matches!(
            &plan(&html).unwrap().ordered[0],
            Script::External(_, Some(_), ScriptAccess::Anonymous)
        ));
        for invalid in [
            html.replace("crossorigin='anonymous'", ""),
            html.replace("anonymous", "use-credentials"),
            html.replace("sha256-", "sha384-"),
            html.replace("assets.example.com", "assets.example.com:8443"),
            html.replace("assets.example.com", "127.0.0.1"),
            html.replace("assets.example.com", "[::1]"),
        ] {
            assert!(plan(&invalid).is_none());
        }
        let mut headers = reqwest::header::HeaderMap::new();
        headers.insert(
            "content-type",
            "text/javascript; charset=UTF-8".parse().unwrap(),
        );
        let origin = "https://accounts.example.com";
        let allow = "access-control-allow-origin";
        let anon = ScriptAccess::Anonymous;
        assert!(script_response(&headers, ScriptAccess::SameOrigin, origin));
        assert!(!script_response(&headers, anon, origin));
        headers.insert(allow, "https://wrong.example.com".parse().unwrap());
        assert!(!script_response(&headers, anon, origin));
        headers.insert(allow, origin.parse().unwrap());
        assert!(script_response(&headers, anon, origin));
        headers.insert(allow, "*".parse().unwrap());
        assert!(script_response(&headers, anon, origin));
        headers.append(allow, "*".parse().unwrap());
        assert!(!script_response(&headers, anon, origin));
        headers.insert("content-type", "text/html".parse().unwrap());
        assert!(!script_response(&headers, ScriptAccess::SameOrigin, origin));
    }

    #[test]
    fn only_inert_page_hints_are_understood() {
        let html = "<meta http-equiv='X-UA-Compatible' content='IE=Edge'>
            <meta http-equiv='Content-type' content='text/html; charset=UTF-8'>
            <script>first()</script>";
        assert!(plan(html).is_some());
        for invalid in [
            "refresh",
            "Content-Security-Policy",
            "set-cookie",
            "unknown",
        ] {
            assert!(plan(&html.replace("X-UA-Compatible", invalid)).is_none());
        }
        assert!(plan(&html.replace("UTF-8", "GBK")).is_none());
        let mut headers = reqwest::header::HeaderMap::new();
        assert!(script_page_allowed(&headers));
        for key in [
            "content-security-policy",
            "integrity-policy",
            "cross-origin-embedder-policy",
        ] {
            headers.clear();
            headers.insert(key, "present".parse().unwrap());
            assert!(!script_page_allowed(&headers));
        }
    }

    #[test]
    fn classic_profile_is_bound_to_page_asset_and_mode() {
        let page = Url::parse("https://fanqienovel.com/main/writer/login").unwrap();
        let html = r#"<script src="//lf-security.bytegoofy.com/obj/security-secsdk/runtime.js"></script>
            <script crossorigin="" src="https://ipolyfill-origin.bytedance.com/0.0.19/polyfill.min.js"></script>"#;
        let doc = Html::parse_document(html);
        let plan = script_plan(&doc, &page).unwrap();
        assert!(matches!(
            &plan.ordered[..],
            [
                Script::External(_, None, ScriptAccess::CrossOriginClassic),
                Script::External(_, None, ScriptAccess::Anonymous),
            ]
        ));
        for change in [
            "/",
            "?other",
            "https://other.example.com/main/writer/login",
            "https://fanqienovel.com:8080/main/writer/login",
        ] {
            assert!(script_plan(&doc, &page.join(change).unwrap()).is_none());
        }
        for invalid in [
            html.replace("runtime.js", "runtime.js?other"),
            html.replace("runtime.js", "another.js"),
            html.replace("bytegoofy.com", "bytegoofy.com.example.org"),
            html.replace("crossorigin=\"\"", ""),
            html.replace("crossorigin=\"\"", "crossorigin integrity='bad'"),
            html.replacen("script src", "script crossorigin src", 1),
            html.replacen(
                "script src",
                &format!("script integrity='sha256-{}' src", STANDARD.encode([0; 32])),
                1,
            ),
        ] {
            assert!(script_plan(&Html::parse_document(&invalid), &page).is_none());
        }
    }

    #[test]
    #[ignore = "requires an anonymous HTML snapshot, no DNS, fetch or script execution"]
    fn offline_login_script_plan() {
        let path = std::env::var_os("KL_TEST_ANONYMOUS_HTML").unwrap();
        let html = std::fs::read_to_string(path).unwrap();
        assert!(html.len() <= SCRIPT_HTML);
        let page = Url::parse("https://fanqienovel.com/main/writer/login").unwrap();
        let plan = script_plan(&Html::parse_document(&html), &page).unwrap();
        assert_eq!(plan.first_deferred, Some(plan.ordered.len() - 2));
        assert!(plan.data.iter().any(|(id, data)| id == "garfishModuleInfo"
            && serde_json::from_str::<serde_json::Value>(data).is_ok()));
        assert_eq!(plan.descriptors.len(), 14);
        assert!(plan
            .descriptors
            .iter()
            .all(|(src, _, _, _)| !src.contains(['?', '#'])));
        let mut domains = std::collections::HashSet::new();
        let mut modes = Vec::new();
        for script in plan.ordered {
            if let Script::External(url, digest, access) = script {
                assert!(digest.is_none());
                domains.insert(url.host_str().unwrap().to_owned());
                modes.push(access == ScriptAccess::Anonymous);
            }
        }
        assert_eq!(domains.len(), 6);
        assert_eq!(modes, [false, false, false, false, true, false, false]);
    }

    #[test]
    fn classic_honors_cross_origin_resource_policy() {
        let mut headers = reqwest::header::HeaderMap::new();
        headers.insert("content-type", "application/javascript".parse().unwrap());
        let permits = |headers: &reqwest::header::HeaderMap| {
            script_response(
                headers,
                ScriptAccess::CrossOriginClassic,
                "https://example.org",
            )
        };
        let corp = "cross-origin-resource-policy";
        assert!(permits(&headers));
        for policy in ["same-origin", "same-site", "unknown"] {
            headers.insert(corp, policy.parse().unwrap());
            assert!(!permits(&headers));
        }
        headers.insert(corp, "cross-origin".parse().unwrap());
        assert!(permits(&headers));
        headers.append(corp, "same-origin".parse().unwrap());
        assert!(!permits(&headers));
    }

    #[test]
    fn reserved_addresses_are_rejected_without_network() {
        for ip in [
            "0.0.0.0",
            "127.0.0.1",
            "10.1.1.1",
            "100.64.0.1",
            "169.254.169.254",
            "172.31.1.2",
            "192.168.0.1",
            "198.19.1.2",
            "203.0.113.1",
            "224.0.0.1",
            "::",
            "::1",
            "fd00::1",
            "fe80::1",
            "::ffff:127.0.0.1",
            "64:ff9b::1",
            "2001:db8::1",
            "2002:7f00:1::1",
            "3fff::1",
            "ff02::1",
        ] {
            assert!(!public_script_ip(ip.parse().unwrap()), "{ip}");
        }
        for ip in ["1.1.1.1", "2606:4700:4700::1111"] {
            assert!(public_script_ip(ip.parse().unwrap()));
        }
        for host in [
            "localhost",
            "example.local",
            "bad..com",
            "cdn.test",
            "server.localhost",
        ] {
            assert!(public_script_addr(host).is_none());
        }
    }
}
