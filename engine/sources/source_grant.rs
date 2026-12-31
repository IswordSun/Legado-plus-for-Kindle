//! Explicit, provider-issued device sessions. The mobile browser only sees
//! the provider's public verification link. No phone session is imported.
use super::{destination, prompt, session::site_cookie, web};
use cookie_store::Cookie;
use reqwest::{blocking::Response, header::SET_COOKIE, Url};
use serde::Deserialize;
use std::{io::Read, time::Duration, time::Instant};

pub(crate) enum Failure {
    Pending,
    Denied,
    Expired,
    Unavailable,
    Cancelled,
}

impl Failure {
    pub(super) fn outcome(&self) -> &'static str {
        match self {
            Self::Pending => "deviceGrantPending",
            Self::Denied => "deviceGrantDenied",
            Self::Expired => "deviceGrantExpired",
            Self::Unavailable => "deviceGrantUnavailable",
            Self::Cancelled => "close",
        }
    }
}

use Failure::Unavailable;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Endpoints {
    start: String,
    exchange: String,
}

#[derive(Deserialize)]
struct Challenge {
    device_code: String,
    verification_uri_complete: String,
    expires_in: u64,
}

fn endpoint(base: &Url, path: &str) -> Result<Url, Failure> {
    if !path.starts_with('/')
        || path.starts_with("//")
        || path.len() > 512
        || !path
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"/._~-".contains(&c))
    {
        return Err(Unavailable);
    }
    let url = base.join(path).map_err(|_| Unavailable)?;
    if url.origin() != base.origin() || url.path() != path {
        return Err(Unavailable);
    }
    Ok(url)
}

fn decode<T: serde::de::DeserializeOwned>(response: Response) -> Result<T, Failure> {
    let mut data = Vec::new();
    response
        .take(8193)
        .read_to_end(&mut data)
        .map_err(|_| Unavailable)?;
    if data.len() > 8192 {
        return Err(Unavailable);
    }
    serde_json::from_slice(&data).map_err(|_| Unavailable)
}

// The same pinned TLS client handles both POSTs. Do not share the regular
// source HTTP client, the account header, the browser jar or any redirects.
fn issue(target: Url, config: Endpoints) -> Result<Cookie<'static>, Failure> {
    let start = endpoint(&target, &config.start)?;
    let exchange = endpoint(&target, &config.exchange)?;
    if start == exchange {
        return Err(Unavailable);
    }
    let host = target.domain().ok_or(Unavailable)?;
    let mut address = web::public_script_addr(host).ok_or(Unavailable)?;
    address.set_port(0);
    let client = site_cookie::client()
        .resolve(host, address)
        .timeout(Duration::from_secs(10))
        .build()
        .map_err(|_| Unavailable)?;
    let started = Instant::now();
    let response = client.post(start).send().map_err(|_| Unavailable)?;
    if response.status() != 200 {
        return Err(Unavailable);
    }
    let challenge: Challenge = decode(response)?;
    let code = &challenge.device_code;
    let url = &challenge.verification_uri_complete;
    if !(24..=256).contains(&code.len())
        || !code
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"-_".contains(&c))
        || !(1..=1800).contains(&challenge.expires_in)
        || destination(url).is_none()
        || url.contains(code)
    {
        return Err(Unavailable);
    }
    let verify = Url::parse(url).map_err(|_| Unavailable)?;
    if verify.origin() != target.origin()
        || verify.fragment().is_some()
        || verify
            .query_pairs()
            .any(|(k, v)| k.eq_ignore_ascii_case("device_code") || v.contains(code))
    {
        return Err(Unavailable);
    }

    // A tap is never proof. Only this device can finish its own request.
    prompt(url, "grant").map_err(|_| Failure::Cancelled)?;
    if started.elapsed().as_secs() >= challenge.expires_in {
        return Err(Failure::Expired);
    }
    let response = client
        .post(exchange.clone())
        .header("Content-Type", "application/json")
        .body(serde_json::json!({"device_code":code}).to_string())
        .send()
        .map_err(|_| Unavailable)?;
    let status = response.status().as_u16();
    if !matches!(status, 200 | 400 | 401 | 403 | 410) {
        return Err(Unavailable);
    }
    let headers = response.headers().get_all(SET_COOKIE);
    let mut values = headers.iter();
    let raw = values
        .next()
        .and_then(|h| h.to_str().ok())
        .map(str::to_owned);
    if values.next().is_some() {
        return Err(Unavailable);
    }
    let result: serde_json::Value = decode(response)?;
    if status != 200 || result["authorized"] != true || !result["error"].is_null() {
        return Err(match result["error"].as_str() {
            Some("authorization_pending" | "slow_down") => Failure::Pending,
            Some("expired_token") => Failure::Expired,
            Some("access_denied") => Failure::Denied,
            _ => Unavailable,
        });
    }
    let raw = raw.ok_or(Unavailable)?;
    if raw.len() > 4096 || !raw.is_ascii() {
        return Err(Unavailable);
    }
    let cookie = Cookie::parse(raw, &exchange)
        .map_err(|_| Unavailable)?
        .into_owned();
    if cookie.secure() != Some(true)
        || cookie.http_only() != Some(true)
        || cookie.domain().is_some()
        || cookie.path.as_ref() != "/"
        || !cookie.is_persistent()
        || cookie.is_expired()
        || !cookie.matches(&target)
        || cookie.value().len() < 12
        || cookie.value() == code
        || cookie.name().is_empty()
        || !cookie
            .name()
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
        || !cookie
            .value()
            .bytes()
            .all(|c| c.is_ascii_graphic() && !b"\",;\\".contains(&c))
    {
        return Err(Unavailable);
    }
    Ok(cookie)
}

pub(super) fn authorize(target: &str, config: serde_json::Value) -> Result<String, Failure> {
    let url = Url::parse(target).map_err(|_| Unavailable)?;
    let endpoints = serde_json::from_value(config).map_err(|_| Unavailable)?;
    // Blocking TLS must not run inside Tokio. Keep the pending grant off
    // the script thread and charge only script work against its deadline.
    let start = Instant::now();
    let result = std::thread::Builder::new()
        .spawn(move || issue(url, endpoints))
        .map_err(|_| Unavailable)?
        .join();
    super::super::super::JS_EVAL_DEADLINE
        .with(|cell| cell.set(cell.get().map(|end| end + start.elapsed())));
    let cookie = result.map_err(|_| Unavailable)??;
    // Still uncommitted: the rule must now verify identity at this origin.
    site_cookie::stage_device(target, cookie).ok_or(Unavailable)
}
