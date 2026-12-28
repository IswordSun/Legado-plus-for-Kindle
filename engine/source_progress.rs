//! Optional, chapter-level progress for independently authorized providers.
//! Send only stable identifiers. Never upload source URLs, request options,
//! chapter text, or the user's Kindle/WebDAV bookmark.
use super::{shelf_catalog, Value, BASE64};
use base64::Engine as _;
use reqwest::Url;
use std::time::Duration;

pub(super) struct Progress {
    source: String,
    origin: String,
    url: Url,
}

fn key(text: &str) -> Option<&str> {
    (!text.is_empty()
        && text.len() <= 128
        && text != "."
        && text != ".."
        && text
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c)))
    .then_some(text)
}

// Support both data:...Url;base64 JSON rules and ordinary URL-based sources.
// A missing or ambiguous identifier is never guessed from the chapter index.
fn identifier(raw: &str, book: bool) -> Option<String> {
    let names = if book {
        ["bookId", "book_id"]
    } else {
        ["chapterId", "item_id"]
    };
    if raw.len() > 16384 {
        return None;
    }
    if raw.starts_with("data:") {
        let (_, encoded) = raw.split_once(";base64,")?;
        // Legado appends request options after the data URI. They are not
        // part of the encoded identifier and must not be sent to the provider.
        let encoded = encoded.split(',').next()?;
        let object: Value = serde_json::from_slice(&BASE64.decode(encoded).ok()?).ok()?;
        let mut found = names.iter().filter_map(|name| object.get(*name));
        let id = found.next()?;
        if found.next().is_some() {
            return None;
        }
        return match id.as_u64() {
            Some(number) => Some(number.to_string()),
            None => Some(key(id.as_str()?)?.to_owned()),
        };
    }
    let url = Url::parse(raw).ok()?;
    if !matches!(url.scheme(), "https" | "http") {
        return None;
    }
    let mut matches = url
        .query_pairs()
        .filter(|(name, _)| names.contains(&name.as_ref()));
    let id = key(&matches.next()?.1)?.to_owned();
    matches.next().is_none().then_some(id)
}

impl Progress {
    pub(super) fn from_rule(source: &str, ui: &Value) -> Option<Self> {
        let parsed: Value;
        let buttons = if let Some(text) = ui.as_str() {
            if !text.contains("deviceProgress") {
                return None;
            }
            parsed = serde_json::from_str(text).ok()?;
            parsed.as_array()?
        } else {
            ui.as_array()?
        };
        let mut entries = buttons
            .iter()
            .filter(|b| b["deviceAuthorization"].is_object())
            .filter_map(|b| b.get("deviceProgress"));
        let rule = entries.next()?;
        if entries.next().is_some() {
            return None;
        }
        let origin = rule["origin"].as_str()?;
        let path = rule["path"].as_str()?;
        if path.len() > 512
            || !path.starts_with('/')
            || path.starts_with("//")
            || !path
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"/._~-".contains(&c))
        {
            return None;
        }
        let url = Url::parse(origin).ok()?.join(path).ok()?;
        if url.scheme() != "https"
            || url.origin().ascii_serialization() != origin
            || url.path() != path
        {
            return None;
        }
        Some(Self {
            source: source.into(),
            origin: origin.into(),
            url,
        })
    }

    async fn request(mut self, book: String, chapter: Option<String>) -> Option<Vec<u8>> {
        tokio::task::spawn_blocking(move || {
            if chapter.is_none() {
                self.url.query_pairs_mut().append_pair("bookId", &book);
            }
            reader_core::parser::js::source_login::device_request(
                &self.source,
                &self.origin,
                self.url,
                chapter.as_deref().map(|id| (book.as_str(), id)),
                4096,
                Duration::from_millis(1800),
            )
            .ok()
        })
        .await
        .ok()
        .flatten()
    }

    pub(super) async fn resume(self, book: Option<&str>, rows: &mut Value) -> Option<()> {
        let bytes = self.request(identifier(book?, true)?, None).await?;
        let reply: Value = serde_json::from_slice(&bytes).ok()?;
        let id = key(reply["chapterId"].as_str()?)?;
        let mut matches = rows.as_array()?.iter().enumerate().filter_map(|(i, item)| {
            (identifier(item["url"].as_str()?, false)?.as_str() == id).then_some(i)
        });
        let index = matches.next()?;
        if matches.next().is_some() {
            return None;
        }
        if rows[0]["catalogHash"].is_null() {
            shelf_catalog::preserve_catalog_hash(rows).ok()?;
        }
        rows[index]["deviceResume"] = true.into();
        Some(())
    }

    pub(super) async fn record(self, book: Option<&str>, chapter: &str) -> Option<()> {
        self.request(identifier(book?, true)?, Some(identifier(chapter, false)?))
            .await?;
        Some(())
    }
}
