// SPDX-License-Identifier: AGPL-3.0-only
//! Explicit deletion is separate from hiding a book and evicting its download.
//! The replicated ledger contains only binding ids and generations. Only the
//! device where the user confirmed deletion can remove a remote original.
use super::*;

const MAX_REVISION: u64 = (1 << 53) - 1;
type Revisions = BTreeMap<String, u64>;

#[derive(Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Local {
    seen: Revisions,
    pending: Revisions,
}

pub(super) fn validate(entries: &Revisions) -> Result<()> {
    if entries
        .iter()
        .any(|(id, rev)| !hex_id(id, 32) || !(1..=MAX_REVISION).contains(rev))
    {
        return Err("invalid book deletion record".into());
    }
    Ok(())
}

impl Local {
    fn path(state: &Path, account: &str) -> PathBuf {
        state.join(format!("kindle-book-deletions-{account}.json"))
    }

    fn read(state: &Path, account: &str) -> Result<Self> {
        let local: Self = load(&Self::path(state, account), MAX_RESPONSE * 2)?.unwrap_or_default();
        validate(&local.pending)?;
        validate(&local.seen)?;
        Ok(local)
    }

    fn store(&self, state: &Path, account: &str) -> Result<()> {
        let bytes = serde_json::to_vec(self)?;
        if bytes.len() > MAX_RESPONSE * 2 {
            return Err("too many local deletion records".into());
        }
        save_bytes(&Self::path(state, account), &bytes)
    }
}

pub(super) fn pending(state: &Path, account: &str) -> Result<bool> {
    Ok(!Local::read(state, account)?.pending.is_empty())
}

fn remove_file(path: &Path) -> Result<()> {
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e.into()),
    }
}

fn selected(books: &[ShelfBook], id: &str, binding: &str) -> Result<BTreeSet<String>> {
    let book = books
        .iter()
        .find(|b| b.id == id)
        .ok_or("book no longer on shelf")?;
    if book.binding.id()? != binding {
        return Err("book changed before deletion".into());
    }
    let mut ids = BTreeSet::new();
    for b in std::iter::once(&book.binding).chain(&book.previous_bindings) {
        b.validate()?;
        ids.insert(b.id()?);
    }
    Ok(ids)
}

// A different device might know another edition absent from the confirmation.
// Keep that edition, together with its marks and stable shelf id.
fn filter(
    rows: &mut Vec<ShelfBook>,
    ids: &BTreeSet<String>,
    discarded: &mut Vec<ShelfBook>,
    roots: &mut BTreeSet<String>,
) -> Result<bool> {
    let mut changed = false;
    let mut keep = Vec::with_capacity(rows.len());
    for mut book in rows.drain(..) {
        let mut alive = Vec::new();
        let mut hit = false;
        for binding in std::iter::once(&book.binding).chain(&book.previous_bindings) {
            if ids.contains(&binding.id()?) {
                binding.validate()?;
                discarded.push(ShelfBook {
                    binding: binding.clone(),
                    previous_bindings: Vec::new(),
                    ..book.clone()
                });
                hit = true;
            } else {
                alive.push(binding.clone());
            }
        }
        if hit {
            changed = true;
            if alive.is_empty() {
                roots.insert(book.id);
                continue;
            }
            book.binding = alive.remove(0);
            book.previous_bindings = alive;
            book.edition_choice = None;
        }
        keep.push(book);
    }
    *rows = keep;
    Ok(changed)
}

// The caller holds the shelf lock. Do not perform network operations here.
async fn purge(
    core: &ReaderCore,
    state: &Path,
    progress: &Path,
    account: &str,
    mut shelf: Vec<ShelfBook>,
    ids: &BTreeSet<String>,
) -> Result<bool> {
    let archive_path = state.join("kindle-shelf-removed.json");
    let mut archive = read_shelf_file(&archive_path)?;
    let mut removed = Vec::new();
    let mut roots = BTreeSet::new();
    let visible = filter(&mut shelf, ids, &mut removed, &mut roots)?;
    let archived = filter(&mut archive, ids, &mut removed, &mut roots)?;
    roots.retain(|root| !shelf.iter().chain(&archive).any(|row| &row.id == root));
    let mut log = journal(state)?;
    let mut changed = false;
    if log.account == account {
        for id in ids {
            changed |= log.books.remove(id).is_some();
            changed |= log.pending.remove(id).is_some();
            changed |= log.attempted.remove(id).is_some();
        }
    }
    let originals = state.join("kindle-webdav-originals.json");
    if let Some((account_key, mut uploaded)) =
        load::<(String, BTreeSet<String>)>(&originals, MAX_RESPONSE)?
    {
        let before = uploaded.len();
        for book in &removed {
            if book.binding.source == local_books::SOURCE {
                uploaded.remove(local_books::book_hash(&book.binding.book_url)?);
            }
        }
        if uploaded.len() != before {
            save(&originals, &(account_key, uploaded))?;
        }
    }
    for book in removed {
        let binding = &book.binding;
        let id = binding.id()?;
        let path = bookmark_path(progress, &book.id, &id)?;
        for file in [
            &path,
            &path.with_extension("json.annotations.json"),
            &path.with_extension("json.download"),
            &path.with_extension("json.resume"),
        ] {
            remove_file(file)?;
        }
        if binding.source == local_books::SOURCE {
            local_books::delete_copy(state, &binding.book_url)?;
        } else {
            // URL-only legacy caches may be shared. Suppress fallback for this
            // binding and purge only its scoped downloaded content.
            save(&super::super::legacy_chapter_marker(state, binding)?, &true)?;
            core.kindle_clear_cached_chapters(&binding.source, &binding.book_url, Vec::new())
                .await?;
        }
    }
    super::super::shelf_groups::forget(state, &roots)?;
    sync_edits::forget_covers(state, ids, &roots)?;
    if changed {
        save(&state.join(JOURNAL), &log)?;
    }
    if archived {
        save_shelf_file(&archive_path, &archive, None, true)?;
    }
    if visible {
        save_shelf_file(&state.join("kindle-shelf.json"), &shelf, None, true)?;
    }
    Ok(visible || archived || changed)
}

// Keep lock acquisition non-blocking when a reader or another publisher is
// active. Retrying must never replay an old open book over the deletion.
fn leases(state: &Path) -> Result<Vec<File>> {
    [
        "kindle-webdav.lock",
        "kindle-webdav-annotations.lock",
        "kindle-webdav-originals.lock",
        "local-books.lock",
        "kindle-shelf.lock",
        "kindle-reading.lock",
    ]
    .iter()
    .map(|name| try_lease(state, name)?.ok_or_else(|| "book in use; retry deletion".into()))
    .collect()
}

pub(in super::super) async fn delete(
    core: &ReaderCore,
    state: &Path,
    config: &Path,
    progress: &Path,
    id: &str,
    binding: &str,
) -> Result<Value> {
    if !progress.is_absolute() {
        return Err("invalid bookmark directory".into());
    }
    let connection = Connection::load(config)?;
    let account = match &connection {
        Some(c) => c.destination()?.1,
        None => String::new(),
    };
    let _lease = try_lease(state, "kindle-deletions.lock")?.ok_or("book deletion busy")?;
    let mut local = Local::read(state, &account)?;
    {
        let _guard = leases(state)?;
        let books = read_shelf(state)?;
        let ids = selected(&books, id, binding)?;
        let mut membership =
            sync_edits::Membership::load(state, sync_edits::BOOKS, Some(&account))?;
        if connection.is_some() {
            let now = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)?
                .as_millis() as u64;
            for id in &ids {
                let previous = membership
                    .revision(id)
                    .max(local.seen.get(id).copied().unwrap_or(0));
                if previous >= MAX_REVISION - 1 {
                    return Err("deletion revision overflow".into());
                }
                let revision = now.max(previous + 1);
                local.pending.insert(id.clone(), revision);
                membership.remove_at(id.clone(), revision);
            }
            // A power loss anywhere after this point leaves a replayable intent.
            local.store(state, &account)?;
        }
        purge(core, state, progress, &account, books, &ids).await?;
        if connection.is_some() {
            membership.save(state, sync_edits::BOOKS)?;
            local.seen.extend(
                local
                    .pending
                    .iter()
                    .filter(|(id, _)| ids.contains(*id))
                    .map(|(id, rev)| (id.clone(), *rev)),
            );
            local.store(state, &account)?;
        }
    }
    let Some(connection) = connection else {
        return Ok(json!({"deleted":true,"pending":false}));
    };
    let queued = match connection.open() {
        Ok((dav, _)) => !matches!(
            timeout(
                Duration::from_secs(5),
                exchange(core, state, progress, &dav, &account)
            )
            .await,
            Ok(Ok(_))
        ),
        Err(_) => true,
    };
    Ok(json!({"deleted":true, "pending":queued}))
}

pub(super) async fn sync(
    core: &ReaderCore,
    state: &Path,
    progress: &Path,
    dav: &WebDavClient,
    account: &str,
) -> Result<bool> {
    let _lease = try_lease(state, "kindle-deletions.lock")?.ok_or("book deletion busy")?;
    exchange(core, state, progress, dav, account).await
}

async fn exchange(
    core: &ReaderCore,
    state: &Path,
    progress: &Path,
    dav: &WebDavClient,
    account: &str,
) -> Result<bool> {
    let mut local = Local::read(state, account)?;
    let pending = &local.pending;
    let incoming = v2::deletions(dav, pending).await?;
    let fresh: Revisions = incoming
        .into_iter()
        .filter(|(id, rev)| local.seen.get(id).is_none_or(|old| old < rev))
        .collect();
    if fresh.is_empty() && pending.is_empty() {
        return Ok(false);
    }

    // Finish a confirmed deletion before publishing any later local import.
    // A newer remote edition must survive an interrupted or offline retry.
    let mut actions = sync_edits::Membership::empty(account);
    if !pending.is_empty() {
        for (id, rev) in pending {
            actions.remove_at(id.clone(), *rev);
        }
        let changes = actions.publish(dav, sync_edits::BOOKS).await?;
        actions.merge(&changes);
    }
    let mut changed = false;
    let mut erase = BTreeSet::new();
    {
        let _guard = leases(state)?;
        let mut edits = sync_edits::Membership::load(state, sync_edits::BOOKS, Some(account))?;
        for (id, rev) in pending {
            if actions.revision(id) == *rev && actions.removed(id) {
                erase.insert(id.clone());
            }
        }
        let mut targets = BTreeSet::new();
        for (id, rev) in &fresh {
            // A peer can miss BOTH the deletion and a later clean import.
            // Purge its old copy before the normal membership exchange brings
            // back that book. Only a newer local change owns fresh data.
            if edits.revision(id) <= *rev {
                targets.insert(id.clone());
                edits.remove_at(id.clone(), *rev);
            }
        }
        if !targets.is_empty() {
            changed = purge(core, state, progress, account, read_shelf(state)?, &targets).await?;
            edits.save(state, sync_edits::BOOKS)?;
        }
        if !fresh.is_empty() {
            local.seen.extend(fresh);
            local.store(state, account)?;
        }
    }
    if !erase.is_empty() {
        let _originals =
            try_lease(state, "kindle-webdav-originals.lock")?.ok_or("originals busy")?;
        erase_remote(dav, &erase).await?;
    }
    if !local.pending.is_empty() {
        local.pending.clear();
        local.store(state, account)?;
    }
    Ok(changed)
}

// Remove only the selected keys, preserving unknown fields and unrelated
// concurrent edits. Retry with a fresh document after any If-Match conflict.
async fn prune(dav: &WebDavClient, domain: &str, ids: &BTreeSet<String>) -> Result<()> {
    let limit = if domain == sync_annotations::DOMAIN {
        MAX_SOURCE_IMPORT_BYTES
    } else {
        MAX_RESPONSE
    };
    for _ in 0..4 {
        let (old, version) = v2::read::<Value>(dav, domain, limit).await?;
        let Some(mut doc) = old else { return Ok(()) };
        let changed = if domain == ORDER_DOMAIN {
            let rows = doc["books"].as_array_mut().ok_or("invalid WebDAV order")?;
            let count = rows.len();
            rows.retain(|row| row["book"].as_str().is_none_or(|id| !ids.contains(id)));
            count != rows.len()
        } else {
            let rows = if domain == sync_annotations::DOMAIN {
                &mut doc["books"]
            } else {
                &mut doc
            };
            let rows = rows.as_object_mut().ok_or("invalid WebDAV collection")?;
            let count = rows.len();
            rows.retain(|id, row| {
                !ids.contains(id)
                    && !(domain == editions::DOMAIN
                        && row["members"].as_array().is_some_and(|members| {
                            members
                                .iter()
                                .any(|member| member.as_str().is_some_and(|key| ids.contains(key)))
                        }))
            });
            count != rows.len()
        };
        if !changed {
            return Ok(());
        }
        let bytes = serde_json::to_vec(&doc)?;
        if bytes.len() > limit {
            return Err("oversized WebDAV collection".into());
        }
        if v2::write(dav, domain, bytes, &version).await? {
            return Ok(());
        }
    }
    Err("WebDAV data changed during deletion".into())
}

async fn erase_remote(dav: &WebDavClient, ids: &BTreeSet<String>) -> Result<()> {
    let mut covers = BTreeSet::new();
    let (remote, version) = v2::library(dav).await?;
    remote.validate()?;
    if version.migrating && !v2::save_library(dav, &version, &remote).await? {
        return Err("WebDAV migration busy".into());
    }
    for id in ids {
        if let Some(record) = remote
            .books
            .get(id)
            .filter(|record| record.binding.source == local_books::SOURCE)
        {
            covers.insert(local_books::book_hash(&record.binding.book_url)?.to_owned());
        } else {
            covers.insert(digest(format!("online-cover-v1:{id}").as_bytes()));
        }
    }
    for domain in [
        sync_annotations::DOMAIN,
        editions::DOMAIN,
        ORDER_DOMAIN,
        sync_edits::COVERS,
    ] {
        prune(dav, domain, ids).await?;
    }
    prune(dav, COVERS_DOMAIN, &covers).await?;
    v2::discard_groups(dav, ids).await?;
    v2::discard_books(dav, ids).await?;
    v2::discard_records(dav, ids).await
}
