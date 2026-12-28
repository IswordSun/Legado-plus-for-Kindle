//! The phone supplies public references, never a fetch URL, an account or a rule.
//! Resolve them using the exact source selected and confirmed on this Kindle.
use super::*;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
pub(super) struct Selection {
    title: String,
    book_id: String,
    #[serde(default)]
    chapter_id: String,
}

pub(super) fn valid(books: &[Selection]) -> bool {
    let id = |s: &str| (1..=24).contains(&s.len()) && s.bytes().all(|v| v.is_ascii_digit());
    let mut seen = HashSet::new();
    (1..=8).contains(&books.len())
        && books.iter().all(|b| {
            id(&b.book_id)
                && seen.insert(&b.book_id)
                && (b.chapter_id.is_empty() || id(&b.chapter_id))
                && !b.title.trim().is_empty()
                && b.title.len() <= 192
                && !b.title.contains("://")
                && !b.title.chars().any(|c| {
                    c.is_control() || matches!(c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
                })
        })
}

fn matches_id(value: &Value, id: &str) -> bool {
    value.as_str() == Some(id) || value.as_u64().is_some_and(|n| n.to_string() == id)
}

impl Selection {
    // Some sources use public page links. Aggregators carry IDs in their own
    // data URLs. Keep their original opaque fields intact and out of the phone.
    fn matches(&self, url: &str, chapter: bool) -> bool {
        let kind = if chapter { "content" } else { "details" };
        if let Some(raw) = url.strip_prefix(&format!("data:{kind}Url;base64,")) {
            let Ok(decoded) = BASE64.decode(raw.split(',').next().unwrap_or_default()) else {
                return false;
            };
            let Ok(data) = serde_json::from_slice::<Value>(&decoded) else {
                return false;
            };
            return matches!(data["source"].as_str(), Some("番茄小说" | "番茄小說"))
                && matches_id(&data["book_id"], &self.book_id)
                && (!chapter || matches_id(&data["item_id"], &self.chapter_id));
        }
        let Ok(link) = url::Url::parse(url) else {
            return false;
        };
        if link.scheme() != "https"
            || !matches!(
                link.host_str(),
                Some("fanqienovel.com" | "www.fanqienovel.com")
            )
            || !link.username().is_empty()
            || link.password().is_some()
            || link.port().is_some()
        {
            return false;
        }
        let (path, id) = if chapter {
            ("reader", &self.chapter_id)
        } else {
            ("page", &self.book_id)
        };
        link.path().trim_end_matches('/') == format!("/{path}/{id}")
    }

    fn belongs(&self, book: &ShelfBook, source: &str) -> bool {
        book.binding.source == source && self.matches(&book.binding.book_url, false)
    }

    async fn resolve(
        &self,
        core: &ReaderCore,
        state: &Path,
        source: &str,
    ) -> Result<ShelfBook, Box<dyn Error>> {
        let shelf = read_shelf(state)?;
        let mut existing = shelf.into_iter().filter(|b| self.belongs(b, source));
        if let Some(book) = existing.next() {
            if existing.next().is_some() || title_key(&book.name) != title_key(&self.title) {
                return Err("ambiguous edition".into());
            }
            return Ok(book);
        }
        let hits = core.search(source, &self.title, 1, None).await?;
        let mut matches = hits.iter().filter(|b| {
            b.book_url.len() < 4096
                && self.matches(&b.book_url, false)
                && title_key(&b.name) == title_key(&self.title)
        });
        let hit = matches.next().ok_or("no exact book")?;
        if matches.any(|h| h.book_url != hit.book_url) {
            return Err("ambiguous result".into());
        }
        let detail = core
            .kindle_book_info_from_search(source, &hit.book_url)
            .await?;
        if title_key(&detail.name) != title_key(&self.title)
            || detail.name.len() >= 256
            || detail.author.len() >= 256
            || detail.author.contains('\0')
        {
            return Err("wrong detail".into());
        }
        let book_url = detail
            .book_url
            .filter(|u| !u.is_empty())
            .unwrap_or_else(|| hit.book_url.clone());
        if !self.matches(&book_url, false) {
            return Err("wrong edition".into());
        }
        let toc_url = detail
            .toc_url
            .filter(|u| !u.is_empty())
            .unwrap_or_else(|| book_url.clone());
        let binding = BookBinding {
            source: source.to_owned(),
            book_url,
            toc_url,
        };
        binding.validate()?;
        Ok(ShelfBook {
            id: binding.id()?,
            binding,
            name: detail.name,
            author: detail.author,
            previous_bindings: vec![],
            edition_choice: None,
            last_opened: 0,
            cover_file: None,
            skip_shelf_refresh: false,
            cloud_only: false,
        })
    }

    async fn import(
        &self,
        core: &ReaderCore,
        state: &Path,
        source: &str,
    ) -> Result<&'static str, Box<dyn Error>> {
        let book = self.resolve(core, state, source).await?;
        let binding = &book.binding;
        let info = ReadingInfo {
            name: book.name.clone(),
            author: book.author.clone(),
            ..Default::default()
        };
        let chapters = binding_toc(core, state, binding, info).await?;
        validate_toc(&chapters)?;
        let index = if self.chapter_id.is_empty() {
            0
        } else {
            let mut rows = chapters
                .iter()
                .enumerate()
                .filter(|(_, c)| self.matches(&c.url, true));
            let Some((i, _)) = rows.next() else {
                return Ok("missing");
            };
            if rows.next().is_some() {
                return Ok("missing");
            }
            i
        };
        // A search result is not evidence of access. Do not advance to a
        // chapter that the device cannot open with its own source credentials.
        let Ok(body) = binding_content(core, state, binding, &book, &chapters, index).await else {
            return Ok("unreadable");
        };
        if body.trim().is_empty() || body.len() > 2 * 1024 * 1024 || body.contains('\0') {
            return Ok("unreadable");
        }
        let _lock = state_lock(state, "kindle-shelf.lock")?;
        let mut shelf = read_shelf(state)?;
        let here = shelf
            .iter()
            .find(|b| b.id == book.id && b.binding == *binding);
        let added = here.is_none();
        if added {
            let conflict = |b: &ShelfBook| {
                b.id == book.id
                    || self.belongs(b, source)
                    || b.previous_bindings
                        .iter()
                        .any(|x| x.source == source && self.matches(&x.book_url, false))
            };
            if shelf.iter().any(conflict)
                || read_shelf_file(&state.join("kindle-shelf-removed.json"))?
                    .iter()
                    .any(conflict)
            {
                return Ok("kept");
            }
        }
        let progress = state
            .parent()
            .ok_or("missing data directory")?
            .join("progress");
        let mut checkpoint = None;
        if !self.chapter_id.is_empty() {
            let path = bookmark_path(&progress, &book.id, &binding.id()?)?;
            let old = read_bookmark(&path, binding);
            // Never replace a position we cannot place, a later chapter,
            // or even a single line of progress inside the same chapter.
            if let Some(ref saved) = old {
                if saved.finished_chapter.is_some()
                    || !chapters
                        .iter()
                        .position(|c| c.url == saved.chapter)
                        .is_some_and(|n| n < index)
                {
                    return Ok("kept");
                }
            } else if path.try_exists()? || here.is_some_and(|b| b.last_opened != 0) {
                return Ok("kept");
            }
            fs::create_dir_all(&progress)?;
            checkpoint = Some((
                path,
                Bookmark {
                    version: 1,
                    source: source.into(),
                    toc: binding.toc_url.clone(),
                    chapter: chapters[index].url.clone(),
                    document: "0000000000000000".into(),
                    offset: 0,
                    px: old.map_or(42, |b| b.px),
                    context: Value::Null,
                    relocated: Value::Null,
                    finished_chapter: None,
                },
            ));
        } else if !added {
            return Ok("kept");
        }
        let key = binding.id()?;
        if added {
            shelf.insert(0, book);
        }
        save_shelf_file(&state.join("kindle-shelf.json"), &shelf, checkpoint, true)?;
        if added {
            sync_edits::membership(state, sync_edits::BOOKS, vec![key], false)?;
        }
        Ok(if self.chapter_id.is_empty() {
            "added"
        } else {
            "located"
        })
    }
}

pub(super) async fn receive(
    core: &ReaderCore,
    state: &Path,
    source: &str,
    revision: &str,
    books: Vec<Selection>,
) -> Result<Value, Box<dyn Error>> {
    if !valid(&books) {
        return Err("invalid selection".into());
    }
    let guard = open_state_lock(state, "kindle-sources.lock")?;
    guard.try_lock_shared()?;
    let source = json_source_name(source)?;
    let rule = core.read_source(source, None).await?;
    if revision != sync::digest(rule.as_bytes())
        || !core
            .list_sources()
            .await?
            .iter()
            .any(|s| s.enabled && s.file_name == source)
    {
        return Err("source changed".into());
    }
    let mut results = Vec::new();
    let deadline = Instant::now() + Duration::from_secs(120);
    for book in books {
        let status = if Instant::now() >= deadline {
            "timeout"
        } else {
            match timeout_at(deadline, book.import(core, state, source)).await {
                Ok(Ok(s)) => s,
                Ok(Err(_)) => "unmatched",
                Err(_) => "timeout",
            }
        };
        results.push(json!({"status":status}));
    }
    Ok(json!({"books":results}))
}
