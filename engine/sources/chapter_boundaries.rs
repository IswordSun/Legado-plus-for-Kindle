//! Distinguish a chapter's continuation links from the other chapters in its pager.
use super::{page_address, page_key, read_verified_cache, BookService, FetchResponse};
use crate::dto::ChapterItem;
use scraper::{Html, Selector};
use sha2::{Digest, Sha256};
use std::path::Path;
use url::Url;

pub(crate) enum Catalog<'a> {
    Live(&'a [ChapterItem]),
    Cached(String),
    Unknown,
}

type Key = [u8; 16];

fn key(page: &str) -> Key {
    let digest = Sha256::digest(page.as_bytes());
    digest[..16].try_into().unwrap()
}

#[derive(Default)]
pub(super) struct Boundaries(Vec<Key>);

impl Boundaries {
    // Only consult the catalog on the first page with real outgoing links.
    // Source tests have an unpublished catalog and must not use a stale copy.
    pub(super) async fn load(
        service: &BookService,
        user: &str,
        catalog: &Catalog<'_>,
        current: &str,
    ) -> Self {
        let keys = match catalog {
            Catalog::Unknown => return Self::default(),
            Catalog::Live(items) => Self::new(items.iter().map(|item| item.url.as_str())),
            Catalog::Cached(name) => {
                let path = service.chapter_list_cache_path(user, name);
                Self::cached(&service.storage_dir, &path)
                    .await
                    .unwrap_or_default()
            }
        };
        if keys.contains(&page_key(current)) {
            keys
        } else {
            Self::default()
        }
    }

    fn new<'a>(urls: impl Iterator<Item = &'a str>) -> Self {
        let mut keys: Vec<_> = urls.map(|url| key(&page_key(url))).collect();
        // Preserve the last chapter in the index, without a second copy of the catalog.
        if let Some((_, rest)) = keys.split_last_mut() {
            rest.sort_unstable();
        }
        Self(keys)
    }

    pub(super) fn contains(&self, page: &str) -> bool {
        self.0.split_last().is_some_and(|(last, rest)| {
            let page = key(page);
            *last == page || rest.binary_search(&page).is_ok()
        })
    }

    // A path alone cannot identify a continuation like "part/end". Require
    // both a verified last chapter and the source's actual anchor, not a
    // script result or a similarly named link elsewhere in the document.
    pub(super) fn next_anchor(
        &self,
        chapter: &str,
        rule: Option<&str>,
        page: &FetchResponse,
        links: &[String],
    ) -> Option<String> {
        if self.0.last()? != &key(&page_key(chapter)) || links.is_empty() {
            return None;
        }
        let selector = rule?.trim().strip_suffix("@href")?.trim();
        let selector = Selector::parse(selector.strip_prefix("@css:").unwrap_or(selector)).ok()?;
        let base = Url::parse(&page.url).ok()?;
        if !same_origin(chapter, &base) || !page.body.trim_start().starts_with('<') {
            return None;
        }
        let document = Html::parse_document(&page.body);
        let mut result = None;
        for anchor in document.select(&selector) {
            if anchor.value().name() != "a"
                || !matches!(
                    anchor.text().collect::<String>().trim(),
                    "下一页" | "下一頁"
                )
            {
                continue;
            }
            let Some(raw) = anchor.attr("href").map(str::trim) else {
                continue;
            };
            if raw.is_empty() || raw.contains(['{', '}', '<', '>']) || raw.contains("@js:") {
                continue;
            }
            let Ok(mut url) = base.join(raw) else {
                continue;
            };
            url.set_fragment(None);
            let address = url.as_str();
            if !same_origin(chapter, &url)
                || self.contains(address)
                || address == page_address(&page.url)
                || !links
                    .iter()
                    .any(|link| link.split('#').next() == Some(address))
            {
                continue;
            }
            // Duplicate controls at the top and bottom are common. Two
            // different destinations are ambiguous, so don't guess.
            if result.as_deref().is_some_and(|first| first != address) {
                return None;
            }
            result = Some(address.to_owned());
        }
        result
    }

    async fn cached(root: &Path, path: &Path) -> Option<Self> {
        #[derive(serde::Deserialize)]
        struct Row<'a> {
            #[serde(borrow)]
            url: std::borrow::Cow<'a, str>,
        }
        #[cfg(unix)]
        let index = session::Index::open(path);
        #[cfg(unix)]
        if let Some(keys) = index.as_ref().and_then(session::Index::read) {
            return Some(keys);
        }
        // Existing installs and sessions without a writable private directory
        // can always reconstruct the index from the verified catalog.
        let data = read_verified_cache(root, path, None).await.ok()??;
        let rows: Vec<Row> = serde_json::from_str(&data).ok()?;
        let keys = Self::new(rows.iter().map(|row| row.url.as_ref()));
        #[cfg(unix)]
        if let Some(index) = index.filter(|_| (64..=16_384).contains(&keys.0.len())) {
            index.save(path, &keys);
        }
        Some(keys)
    }
}

pub(super) fn same_origin(chapter: &str, url: &Url) -> bool {
    matches!(url.scheme(), "http" | "https")
        && url.username().is_empty()
        && url.password().is_none()
        && Url::parse(page_address(chapter)).is_ok_and(|first| first.origin() == url.origin())
}

// A download can launch a separate worker for each chapter. Keep one bounded,
// disposable index in private session storage, never in the offline book.
#[cfg(unix)]
mod session {
    use super::*;
    use crate::kindle_source_session::SourceFile;
    use std::io::Read;
    use std::os::unix::fs::MetadataExt;

    pub(super) struct Index {
        file: SourceFile,
        stamp: [u8; 32],
    }

    impl Index {
        fn stamp(path: &Path) -> Option<[u8; 32]> {
            let mut hash = Sha256::new();
            hash.update(path.as_os_str().as_encoded_bytes());
            let m = path.metadata().ok()?;
            for n in [
                m.dev(),
                m.ino(),
                m.len(),
                m.mtime() as u64,
                m.mtime_nsec() as u64,
            ] {
                hash.update(n.to_le_bytes());
            }
            // FAT timestamps can coincide on same-size catalog updates. The
            // small provenance file also records the actual content revision.
            let mut revision = Vec::new();
            std::fs::File::open(path.with_extension("provenance"))
                .ok()?
                .take(1025)
                .read_to_end(&mut revision)
                .ok()?;
            if revision.is_empty() || revision.len() > 1024 {
                return None;
            }
            hash.update(revision);
            Some(hash.finalize().into())
        }

        pub(super) fn open(path: &Path) -> Option<Self> {
            Some(Self {
                file: SourceFile::open("KL_SOURCE_SESSION", "chapter-pages", "v2")?,
                stamp: Self::stamp(path)?,
            })
        }

        pub(super) fn read(&self) -> Option<Boundaries> {
            let data = self.file.read(64 + 16384 * 16).ok()?;
            let keys = data.get(64..)?;
            if data[..32] != self.stamp
                || keys.len() % 16 != 0
                || data[32..64] != Sha256::digest(keys)[..]
            {
                return None;
            }
            Some(Boundaries(
                keys.chunks_exact(16)
                    .map(|chunk| chunk.try_into().unwrap())
                    .collect(),
            ))
        }

        pub(super) fn save(&self, path: &Path, keys: &Boundaries) {
            let bytes = keys.0.as_flattened();
            let mut data = Vec::with_capacity(64 + bytes.len());
            data.extend_from_slice(&self.stamp);
            data.extend_from_slice(&Sha256::digest(bytes));
            data.extend_from_slice(bytes);
            if let Ok(_lock) = self.file.lock() {
                if Self::stamp(path) == Some(self.stamp) {
                    let _ = self.file.publish(&data);
                }
            }
        }
    }
}
