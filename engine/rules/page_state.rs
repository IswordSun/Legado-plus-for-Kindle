// SPDX-License-Identifier: AGPL-3.0-only
//! Public server-rendered metadata. Never evaluate site scripts. A directory
//! or recommendation can describe many other books and locked chapters.
use scraper::{Html, Selector};
use serde::Deserialize;
use url::Url;

pub const PREVIEW: &str = "本章网页仅提供试读，请在原站查看全文";

#[derive(Deserialize)]
struct ReaderState {
    reader: Reader,
}
#[derive(Deserialize)]
struct Reader {
    #[serde(rename = "chapterData")]
    chapter: Chapter,
}
#[derive(Deserialize)]
struct Chapter {
    #[serde(rename = "itemId")]
    id: String,
    #[serde(rename = "isChapterLock")]
    locked: bool,
}

#[derive(Deserialize)]
struct BookState {
    page: Book,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Book {
    book_id: String,
    book_name: String,
    thumb_url: String,
}

fn page_id(url: &Url) -> Option<&str> {
    let id = url.path().trim_end_matches('/').rsplit('/').next()?;
    (!id.is_empty() && id.len() <= 32 && id.bytes().all(|c| c.is_ascii_digit())).then_some(id)
}

// Deserialize only the requested fields, skip the (potentially large) book
// catalogue, text, adjacent chapters, account data and other page objects.
pub(crate) fn initial<T: serde::de::DeserializeOwned>(doc: &Html) -> Option<T> {
    let scripts = Selector::parse("script:not([src])").ok()?;
    for tag in doc.select(&scripts) {
        for script in tag.text() {
            let Some((prefix, tail)) = script.split_once("window.__INITIAL_STATE__") else {
                continue;
            };
            if !prefix.trim_end().is_empty() && !prefix.trim_end().ends_with([';', '{']) {
                continue;
            }
            let Some(data) = tail.trim_start().strip_prefix('=') else {
                continue;
            };
            let mut json = serde_json::Deserializer::from_str(data);
            if let Ok(state) = T::deserialize(&mut json) {
                return Some(state);
            }
        }
    }
    None
}

pub fn locked(body: &str, address: &str) -> bool {
    if !body.contains("isChapterLock") || !body.contains("window.__INITIAL_STATE__") {
        return false;
    }
    let Ok(url) = Url::parse(address) else {
        return false;
    };
    let Some(id) = page_id(&url) else {
        return false;
    };
    chapter_lock(body, id) == Some(true)
}

pub(crate) fn chapter_lock(body: &str, id: &str) -> Option<bool> {
    let chapter = initial::<ReaderState>(&Html::parse_document(body))?.reader.chapter;
    (chapter.id == id).then_some(chapter.locked)
}

// A rule selecting the visible cover may pick the loading sprite before the
// site hydrates. Honor explicit rule overrides: only replace an actual <img>
// on this same book's detail page, never an absent or unrelated URL.
pub fn cover(body: &str, address: &str, title: &str, selected: &str) -> Option<String> {
    if title.trim().is_empty()
        || selected.is_empty()
        || selected.len() > 4096
        || !body.contains("thumbUrl")
        || !body.contains("window.__INITIAL_STATE__")
    {
        return None;
    }
    let page = Url::parse(address).ok()?;
    let id = page_id(&page)?;
    let original = page.join(selected).ok()?;
    let doc = Html::parse_document(body);
    let book = initial::<BookState>(&doc)?.page;
    if book.book_id != id || book.book_name.trim() != title.trim() || book.thumb_url.len() > 4096 {
        return None;
    }
    let thumb = Url::parse(&book.thumb_url).ok()?;
    if thumb.scheme() != "https"
        || thumb.domain().is_none()
        || !thumb.username().is_empty()
        || thumb.password().is_some()
        || thumb.fragment().is_some()
        || thumb == original
        || book.thumb_url.contains(",{")
    {
        return None;
    }
    let images = Selector::parse("img[src][class*=cover], img[src][id*=cover]").ok()?;
    let from_image = doc.select(&images).any(|img| {
        img.value()
            .attr("src")
            .is_some_and(|src| src.len() <= 4096 && page.join(src).ok().as_ref() == Some(&original))
    });
    from_image.then(|| thumb.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn state(value: &str) -> String {
        format!(
            r#"<div><img class="book-cover-img" src="//img.example/loading"></div>
        <script nonce="sample">(function() {{
            window.__INITIAL_STATE__={value};
        }})();</script>"#
        )
    }

    #[test]
    fn current_chapter_only() {
        let url = "https://books.example/reader/902?from=index";
        let page = state(r#"{"reader":{"chapterData":{"itemId":"902","isChapterLock":true}}}"#);
        assert!(locked(&page, url));
        assert!(!locked(&page, "https://books.example/reader/903"));
        assert!(!locked(
            &state(
                r#"{"reader":{"chapterData":{"itemId":"902","isChapterLock":false},"nextChapterData":{"itemId":"903","isChapterLock":true}}}"#
            ),
            url
        ));
        assert!(!locked(
            &state(r#"{"page":{"chapterList":[{"itemId":"902","isChapterLock":true}]}}"#),
            url
        ));
        assert!(!locked(
            &state(r#"{"reader":{"chapterData":{"itemId":"902","isChapterLock":"false"}}}"#),
            url
        ));
        assert!(!locked(
            &page.replace("<script nonce", "<script src=\"remote\" nonce"),
            url
        ));
        assert!(!locked(&format!("<!--{page}-->"), url));
        assert!(!locked(
            "<p>试读结束。会员在原站可看全文。isChapterLock</p>",
            url
        ));
    }

    #[test]
    fn only_the_selected_book_and_cover() {
        let url = "https://books.example/page/901";
        let html = state(
            r#"{"page":{"bookName":"星光","bookId":"901","thumbUrl":"https:\u002F\u002Fimg.example\u002Ffull.jpg?t=123\u0026v=1"}}"#,
        );
        let pick = |html: &str| cover(html, url, "星光", "//img.example/loading");
        assert_eq!(
            pick(&html).as_deref(),
            Some("https://img.example/full.jpg?t=123&v=1")
        );
        assert_eq!(pick(&html.replace("901", "902")), None);
        assert_eq!(pick(&html.replace("星光", "月色")), None);
        assert_eq!(pick(&html.replace("https:", "http:")), None);
        assert_eq!(pick(&html.replace("full.jpg", "full.jpg#fragment")), None);
        assert_eq!(
            pick(&html.replace("img.example\\u002Ffull", "user@img.example\\u002Ffull")),
            None
        );
        assert_eq!(cover(&html, url, "星光", "//img.example/editorial"), None);
        assert_eq!(cover(&html, url, "星光", ""), None);
        assert_eq!(pick(&html.replace("book-cover-img", "other-image")), None);
    }
}
