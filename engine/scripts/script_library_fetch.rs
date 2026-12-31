// SPDX-License-Identifier: AGPL-3.0-only
//! Public source dependencies are isolated from the source and browser jars.
use crate::kindle_source_session::{site_cookie, SourceFile};
use crate::parser::js::script_value::library::{Asset, EACH};
use anyhow::{ensure, Context};
use sha2::{Digest, Sha256};
use std::{
    io::Read,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

fn fetch(asset: &Asset) -> anyhow::Result<Vec<u8>> {
    let host = asset.url.domain().context("library host")?;
    let mut ip = super::web::public_script_addr(host).context("library address")?;
    ip.set_port(0);
    let client = site_cookie::client()
        .resolve(host, ip)
        .timeout(Duration::from_secs(8))
        .build()?;
    let response = client
        .get(asset.url.clone())
        .header(
            "Accept",
            "application/javascript, text/javascript, text/plain",
        )
        .send()?;
    ensure!(response.status() == 200 && !response.headers().contains_key("content-range"));
    ensure!(response.content_length().is_none_or(|n| n <= EACH as u64));
    let mut data = Vec::new();
    response.take(EACH as u64 + 1).read_to_end(&mut data)?;
    asset.check(&data)?;
    Ok(data)
}

pub(crate) fn load(source: &str, asset: &Asset) -> anyhow::Result<Vec<u8>> {
    // Four slots per bucket keep libraries which hash to the same position
    // from evicting one another. Never hold a cache lock over the network.
    let id = Sha256::digest(format!(
        "{}\0{}\0{}",
        source,
        asset.url,
        asset.digest.as_deref().unwrap_or("")
    ));
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let ttl = if asset.digest.is_some() {
        7 * 86400
    } else {
        600
    };
    let mut slot = None;
    let mut oldest = u64::MAX;
    for offset in 0..4 {
        let index = (id[0] % 8) * 4 + offset;
        let Some(entry) = SourceFile::open("KL_SOURCE_CACHE", "jslib", &index.to_string()) else {
            continue;
        };
        let Some(raw) = entry.read(EACH + 72).ok().filter(|v| v.len() > 72) else {
            if oldest > 0 {
                oldest = 0;
                slot = Some(entry);
            }
            continue;
        };
        let stamp = u64::from_be_bytes(raw[64..72].try_into()?);
        let data = &raw[72..];
        if raw[..32] == id[..]
            && now.checked_sub(stamp).is_some_and(|age| age < ttl)
            && raw[32..64] == Sha256::digest(data)[..]
            && asset.check(data).is_ok()
        {
            return Ok(data.to_owned());
        }
        if raw[..32] == id[..] {
            slot = Some(entry);
            break;
        }
        if stamp < oldest {
            slot = Some(entry);
            oldest = stamp;
        }
    }
    // The blocking client must never run on a Tokio worker thread.
    let start = Instant::now();
    let result = std::thread::scope(|s| {
        std::thread::Builder::new()
            .spawn_scoped(s, || fetch(asset))?
            .join()
            .map_err(|_| anyhow::anyhow!("library transport"))?
    });
    crate::parser::js::JS_EVAL_DEADLINE.with(|d| d.set(d.get().map(|end| end + start.elapsed())));
    let data = result?;
    if let Some(slot) = slot {
        if let Ok(_guard) = slot.lock() {
            let raw = [
                &id[..],
                &Sha256::digest(&data)[..],
                &now.to_be_bytes()[..],
                &data,
            ]
            .concat();
            let _ = slot.publish(&raw);
        }
    }
    Ok(data)
}
