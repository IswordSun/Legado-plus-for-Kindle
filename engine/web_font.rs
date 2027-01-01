// SPDX-License-Identifier: AGPL-3.0-only
//! A pinned, regular OpenType face for private-use glyphs in online chapters.
//! The chapter and script output never choose a URL, path or digest.
use super::{sync, Error, Path, Value};
use std::time::Duration;
const LIMIT: usize = 2 * 1024 * 1024;

fn valid(bytes: &[u8], digest: &str) -> bool {
    bytes.len() >= 12
        && (bytes.starts_with(b"OTTO") || bytes.starts_with(b"\0\x01\0\0"))
        && sync::digest(bytes) == digest
}

async fn download(raw: &str) -> Option<Vec<u8>> {
    let url = reqwest::Url::parse(raw).ok()?;
    if url.scheme() != "https"
        || url.port().is_some()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.fragment().is_some()
        || raw.len() > 2048
    {
        return None;
    }
    let host = url.domain()?;
    let mut addr = tokio::net::lookup_host((host, 443))
        .await
        .ok()?
        .find(|addr| match addr.ip() {
            std::net::IpAddr::V4(ip) => {
                !ip.is_private()
                    && !ip.is_loopback()
                    && !ip.is_link_local()
                    && !ip.is_multicast()
                    && !ip.is_documentation()
                    && ip.octets()[0] != 0
                    && ip.octets()[0] < 240
                    && !(ip.octets()[0] == 100 && ip.octets()[1] & 192 == 64)
            }
            std::net::IpAddr::V6(ip) => ip.segments()[0] & 0xe000 == 0x2000,
        })?;
    addr.set_port(0);
    let client = reqwest::Client::builder()
        .no_proxy()
        .resolve(host, addr)
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .ok()?;
    let mut response = client.get(url).send().await.ok()?;
    if response.status() != 200 || response.content_length().is_some_and(|n| n > LIMIT as u64) {
        return None;
    }
    let mut data = Vec::new();
    while let Some(chunk) = response.chunk().await.ok()? {
        if chunk.len() > LIMIT - data.len() {
            return None;
        }
        data.extend_from_slice(&chunk);
    }
    Some(data)
}

pub(super) async fn resolve(
    state: &Path,
    spec: &Value,
    detected: Option<&str>,
    offline: bool,
) -> Result<String, Box<dyn Error>> {
    let spec = if spec["auto"] == true {
        let hash = detected.ok_or("refresh chapter to detect web font")?;
        spec["faces"]
            .as_array()
            .filter(|list| list.len() <= 16)
            .and_then(|list| list.iter().find(|face| face["sha256"] == hash))
            .ok_or("chapter font no longer in source")?
    } else {
        spec
    };
    let key = spec["sha256"]
        .as_str()
        .filter(|s| sync::hex_id(s, 64))
        .ok_or("invalid web font digest")?;
    let path = state.join("web-fonts").join(format!("{key}.otf"));
    if !sync::load_bytes(&path, LIMIT)
        .ok()
        .flatten()
        .is_some_and(|b| valid(&b, key))
    {
        if offline {
            return Err("missing offline web font".into());
        }
        let url = spec["url"].as_str().ok_or("missing web font URL")?;
        let bytes = tokio::time::timeout(Duration::from_secs(10), download(url))
            .await?
            .filter(|b| valid(b, key))
            .ok_or("web font unavailable")?;
        sync::save_bytes(&path, &bytes)?;
    }
    Ok(path.to_str().ok_or("invalid web font path")?.to_owned())
}
