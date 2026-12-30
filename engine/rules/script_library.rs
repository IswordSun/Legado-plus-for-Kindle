// SPDX-License-Identifier: AGPL-3.0-only
//! Source-authored jsLib only. The host provides anonymous bytes, never the
//! authenticated reader client. Both engines verify the same canonical plan.
use anyhow::{bail, ensure, Context, Result};
use serde_json::Value;
use sha2::{Digest, Sha256};
use url::Url;

pub(crate) const EACH: usize = 256 * 1024;
pub(crate) const TOTAL: usize = 512 * 1024;
const REMOTES: usize = 8;

pub(crate) struct Asset {
    pub url: Url,
    pub digest: Option<String>,
}

impl Asset {
    pub fn check(&self, body: &[u8]) -> Result<()> {
        ensure!(!body.is_empty() && body.len() <= EACH, "script size");
        let text = std::str::from_utf8(body)?
            .trim_start_matches('\u{feff}')
            .trim();
        ensure!(
            !text.is_empty() && !text.starts_with('<') && !text.contains('\0'),
            "script type"
        );
        if let Some(pin) = &self.digest {
            ensure!(hex::encode(Sha256::digest(body)) == *pin, "script digest");
        }
        Ok(())
    }
}

fn remote(text: &str) -> bool {
    text.get(..8)
        .is_some_and(|p| p.eq_ignore_ascii_case("https://"))
        || text
            .get(..7)
            .is_some_and(|p| p.eq_ignore_ascii_case("http://"))
}

fn asset(site: &str, address: &str, pin: Option<&str>, loopback: bool) -> Result<Asset> {
    ensure!(
        address.len() <= 2048
            && !address.contains('\\')
            && !address.chars().any(|c| c.is_whitespace() || c.is_control()),
        "script address"
    );
    let base = Url::parse(site).ok();
    let mut url = if remote(address) {
        Url::parse(address)?
    } else {
        ensure!(address.starts_with('/') && !address.starts_with("//"));
        base.as_ref().context("script origin")?.join(address)?
    };
    ensure!(url.username().is_empty() && url.password().is_none());
    ensure!(
        url.scheme() == "https"
            || (loopback
                && url.scheme() == "http"
                && url.host_str() == Some("127.0.0.1")
                && url.port().is_some_and(|p| p > 1024))
    );
    let digest = match (pin, url.fragment()) {
        (None, Some(f)) => Some(f.strip_prefix("sha256=").context("script digest")?),
        (p, None) => p,
        _ => bail!("multiple script digests"),
    };
    if let Some(hex) = digest {
        ensure!(hex.len() == 64 && hex.bytes().all(|b| b.is_ascii_hexdigit()));
    } else {
        ensure!(
            base.is_some_and(|s| s.origin() == url.origin()),
            "pin cross-origin script"
        );
    }
    let digest = digest.map(str::to_ascii_lowercase);
    url.set_fragment(None);
    Ok(Asset { url, digest })
}

/// Strings can contain a program, a URL, or the legacy JSON dictionary.
/// Arrays explicitly preserve dependency order. Validate the whole manifest
/// before making the first request. A missing library never gives partial JS.
pub(crate) fn compile(
    raw: &str,
    site: &str,
    loopback: bool,
    mut fetch: impl FnMut(&Asset) -> Result<Vec<u8>>,
) -> Result<String> {
    enum Entry {
        Local(String),
        Remote(Asset),
    }
    ensure!(raw.len() <= TOTAL);
    let text = raw.trim();
    let parsed = if text.starts_with(['{', '[']) {
        serde_json::from_str::<Value>(text).ok()
    } else {
        None
    };
    let rows = match parsed {
        Some(Value::Array(a)) => a,
        Some(Value::Object(m))
            if m.contains_key("url") && (m.len() == 1 || m.contains_key("sha256")) =>
        {
            vec![Value::Object(m)]
        }
        Some(Value::Object(m)) => m.into_iter().map(|(_, v)| v).collect(),
        _ => vec![Value::String(text.to_owned())],
    };
    ensure!(rows.len() <= 64);
    let mut entries = Vec::with_capacity(rows.len());
    let mut count = 0;
    for row in rows {
        let item = match row {
            Value::String(value) if remote(value.trim()) => {
                asset(site, value.trim(), None, loopback)?
            }
            Value::Object(obj) => {
                ensure!(obj.keys().all(|k| matches!(k.as_str(), "url" | "sha256")));
                let pin = obj
                    .get("sha256")
                    .map(|p| p.as_str().context("script digest"))
                    .transpose()?;
                asset(
                    site,
                    obj.get("url")
                        .and_then(Value::as_str)
                        .context("script url")?,
                    pin,
                    loopback,
                )?
            }
            Value::String(value) => {
                entries.push(Entry::Local(value));
                continue;
            }
            Value::Null => continue,
            _ => bail!("script manifest"),
        };
        count += 1;
        ensure!(count <= REMOTES);
        entries.push(Entry::Remote(item));
    }
    let mut out = String::new();
    for item in entries {
        let source = match item {
            Entry::Local(text) => text,
            Entry::Remote(request) => {
                let bytes = fetch(&request)?;
                request.check(&bytes)?;
                String::from_utf8(bytes)?
            }
        };
        if !out.is_empty() {
            out.push_str("\n;\n");
        }
        out.push_str(source.trim_start_matches('\u{feff}').trim());
        ensure!(out.len() <= TOTAL);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    const BASE: &str = "https://read.example.test/library";
    #[test]
    fn mixed_manifest_checks_order_origin_and_bytes() {
        let script = "function title(){return prefix+'岸'}";
        let pin = hex::encode(Sha256::digest(script.as_bytes()));
        let cdn = format!("https://cdn.example.test/lib.js#sha256={pin}");
        let raw = serde_json::json!(["let prefix='东';",cdn,{"url":"/static.js"}]).to_string();
        let mut hits = Vec::new();
        let text = compile(&raw, BASE, false, |asset| {
            hits.push(asset.url.to_string());
            Ok(script.as_bytes().to_owned())
        })
        .unwrap();
        assert!(text.starts_with("let prefix='东';\n;\nfunction"));
        assert_eq!(
            hits,
            [
                "https://cdn.example.test/lib.js",
                "https://read.example.test/static.js"
            ]
        );
        assert!(compile(&cdn, BASE, false, |_| Ok(b"bad".to_vec())).is_err());
        assert!(
            compile("https://read.example.test/library.js", BASE, false, |_| Ok(
                b"<html>".to_vec()
            ))
            .is_err()
        );
    }
    #[test]
    fn same_site_relative_singleton_is_a_dependency() {
        let result = compile(r#"{"url":"/common.js"}"#, BASE, false, |asset| {
            assert_eq!(asset.url.as_str(), "https://read.example.test/common.js");
            Ok(b"let chapter=1;".to_vec())
        })
        .unwrap();
        assert_eq!(result, "let chapter=1;");
    }

    #[test]
    fn no_fetch_for_unapproved_assets_or_an_invalid_later_entry() {
        for raw in [
            "https://cdn.example.test/lib.js",
            "https://me:pw@read.example.test/lib",
            "http://127.0.0.1:8000/lib",
            "https://read.example.test/lib#sha256=invalid",
            r#"["https://read.example.test/a","https://read.example.test:4431/b"]"#,
            r#"[{"url":"//cdn.example.test/a"}]"#,
        ] {
            assert!(compile(raw, BASE, false, |_| panic!("not a library request")).is_err());
        }
        let huge = "x".repeat(EACH + 1);
        assert!(
            compile("https://read.example.test/lib", BASE, false, |_| Ok(huge
                .as_bytes()
                .to_vec()))
            .is_err()
        );
    }
}
