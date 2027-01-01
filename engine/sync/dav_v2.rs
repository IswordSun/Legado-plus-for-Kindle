// SPDX-License-Identifier: AGPL-3.0-only
//! Shared wire contract with Android's DavLayout. A V1 ETag is never valid
//! for a V2 resource. All V1 imports are validated by the regular merge path
//! and published with create-only writes, including unchanged snapshots.
use super::*;

type Key = (&'static str, &'static str);
const LIBRARY: Key = ("Sync", "library.json");
const PROGRESS: Key = ("Sync", "progress.json");
const GROUPS: Key = ("Sync", "groups.json");
const RULES: Key = ("Sources", "rules.json");
const RESOURCES: Key = ("Sync", "resources.json");

fn destination(domain: &str) -> Result<Key> {
    Ok(match domain {
        ORDER_DOMAIN => ("Sync", "order.json"),
        editions::DOMAIN => ("Sync", "editions.json"),
        sync_edits::BOOKS => ("Sync", "changes.json"),
        sync_annotations::DOMAIN => ("Sync", "annotations.json"),
        reading_stats::DOMAIN => ("Sync", "statistics.json"),
        sync_edits::SOURCES => ("Sources", "changes.json"),
        COVERS_DOMAIN => ("Covers", "index.json"),
        sync_edits::COVERS => ("Covers", "changes.json"),
        resources::FONTS => ("Fonts", "index.json"),
        resources::DICTIONARIES => ("Dictionaries", "index.json"),
        _ => return Err("unknown WebDAV document".into()),
    })
}

#[derive(Default)]
pub(in super::super) struct Version {
    tag: Option<HeaderValue>,
    pub(in super::super) legacy: bool,
}

async fn read_at<T: serde::de::DeserializeOwned>(
    dav: &WebDavClient,
    key: Key,
    limit: usize,
) -> Result<Option<(T, HeaderValue)>> {
    dav.plus_read(key.0, key.1, limit)
        .await
        .map_err(|e| dav_error(e, "WebDAV V2 read failed"))
}

async fn legacy<T: serde::de::DeserializeOwned>(
    dav: &WebDavClient,
    domain: &str,
    limit: usize,
) -> Result<Option<T>> {
    Ok(dav
        .get_versioned_domain_as(domain, limit)
        .await
        .map_err(|e| dav_error(e, "WebDAV V1 read failed"))?
        .map(|(v, _)| v))
}

pub(in super::super) async fn read<T: serde::de::DeserializeOwned>(
    dav: &WebDavClient,
    domain: &str,
    limit: usize,
) -> Result<(Option<T>, Version)> {
    if let Some((data, tag)) = read_at(dav, destination(domain)?, limit).await? {
        return Ok((
            Some(data),
            Version {
                tag: Some(tag),
                legacy: false,
            },
        ));
    }
    let data = legacy(dav, domain, limit).await?;
    let version = Version {
        tag: None,
        legacy: data.is_some(),
    };
    Ok((data, version))
}

async fn put(
    dav: &WebDavClient,
    key: Key,
    bytes: Vec<u8>,
    tag: Option<&HeaderValue>,
) -> Result<bool> {
    dav.plus_write(key.0, key.1, bytes, tag)
        .await
        .map_err(|e| dav_error(e, "WebDAV V2 write failed"))
}

pub(in super::super) async fn write(
    dav: &WebDavClient,
    domain: &str,
    bytes: Vec<u8>,
    version: &Version,
) -> Result<bool> {
    put(dav, destination(domain)?, bytes, version.tag.as_ref()).await
}

// Split documents have independent validators. A concurrent update to either
// half is never overwritten by an old snapshot of the other half.
#[derive(Default)]
struct Part {
    previous: Option<(HeaderValue, String)>,
}

impl Part {
    fn take<T: Serialize>(doc: Option<(T, HeaderValue)>) -> Result<(Option<T>, Self)> {
        let Some((value, tag)) = doc else {
            return Ok((None, Self::default()));
        };
        let hash = digest(&serde_json::to_vec(&value)?);
        Ok((
            Some(value),
            Self {
                previous: Some((tag, hash)),
            },
        ))
    }

    async fn save(&self, dav: &WebDavClient, key: Key, bytes: Vec<u8>) -> Result<bool> {
        if self
            .previous
            .as_ref()
            .is_some_and(|(_, hash)| hash == &digest(&bytes))
        {
            return Ok(true);
        }
        put(dav, key, bytes, self.previous.as_ref().map(|(tag, _)| tag)).await
    }
}

pub(super) struct Pair {
    first: Part,
    second: Part,
    pub(super) migrating: bool,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Metadata {
    binding: BookBinding,
    name: String,
    author: String,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Document<T> {
    version: u8,
    books: BTreeMap<String, T>,
}

impl<T> Document<T> {
    fn new() -> Self {
        Self {
            version: 2,
            books: BTreeMap::new(),
        }
    }
    fn check(&self) -> Result<()> {
        if self.version != 2 {
            return Err("unsupported WebDAV document version".into());
        }
        Ok(())
    }
}

type Catalog = Document<Metadata>;
type Progress = Document<Positions>;

fn split(remote: &Collection) -> (Catalog, Progress) {
    let mut catalog = Catalog::new();
    let mut progress = Progress::new();
    for (id, row) in &remote.books {
        catalog.books.insert(
            id.clone(),
            Metadata {
                binding: row.binding.clone(),
                name: row.name.clone(),
                author: row.author.clone(),
            },
        );
        if !row.positions.is_empty() {
            progress.books.insert(id.clone(), row.positions.clone());
        }
    }
    (catalog, progress)
}

pub(super) async fn library(dav: &WebDavClient) -> Result<(Collection, Pair)> {
    // Writers add book identities before their positions. Reading in the
    // opposite order avoids seeing an anchor before its parent exists.
    let (progress, second) = Part::take(read_at::<Progress>(dav, PROGRESS, MAX_RESPONSE).await?)?;
    let (catalog, first) = Part::take(read_at::<Catalog>(dav, LIBRARY, MAX_RESPONSE).await?)?;
    if catalog.is_none() && progress.is_some() {
        return Err("missing WebDAV catalog".into());
    }
    let mut version = Pair {
        first,
        second,
        migrating: false,
    };
    let mut progress = match progress {
        Some(value) => value,
        None => {
            // Also covers a power loss between creation of the two files.
            let old = legacy::<Collection>(dav, DOMAIN, MAX_RESPONSE).await?;
            version.migrating = old.is_some() || catalog.is_some();
            let old = old.unwrap_or_else(Collection::empty);
            old.validate()?;
            enqueue(dav, &old).await?;
            if catalog.is_none() {
                if !version.migrating {
                    check_base(dav).await?;
                }
                return Ok((old, version));
            }
            let mut saved = Progress::new();
            for (id, record) in old.books {
                if !record.positions.is_empty() {
                    saved.books.insert(id, record.positions);
                }
            }
            saved
        }
    };
    let catalog = catalog.ok_or("missing WebDAV catalog")?;
    catalog.check()?;
    progress.check()?;
    let mut all = Collection::empty();
    for (id, meta) in catalog.books {
        let positions = progress.books.remove(&id).unwrap_or_default();
        all.books.insert(
            id,
            Record {
                binding: meta.binding,
                name: meta.name,
                author: meta.author,
                positions,
            },
        );
    }
    if !progress.books.is_empty() {
        return Err("unbound WebDAV reading position".into());
    }
    Ok((all, version))
}

pub(super) async fn save_library(
    dav: &WebDavClient,
    version: &Pair,
    remote: &Collection,
) -> Result<bool> {
    let (catalog, progress) = split(remote);
    let meta = serde_json::to_vec(&catalog)?;
    let anchors = serde_json::to_vec(&progress)?;
    if meta.len().max(anchors.len()) > MAX_RESPONSE {
        return Err("WebDAV library exceeds size limit".into());
    }
    if !version.first.save(dav, LIBRARY, meta).await? {
        return Ok(false);
    }
    version.second.save(dav, PROGRESS, anchors).await
}

// Opening a book only needs its anchor. Never start migration on this path.
pub(super) async fn opening(
    dav: &WebDavClient,
    key: &str,
    book: &BookBinding,
) -> Result<Option<Anchor>> {
    let limit = 1024 * 1024;
    let mut positions =
        if let Some((mut data, _)) = read_at::<Progress>(dav, PROGRESS, limit).await? {
            data.check()?;
            data.books.remove(key).unwrap_or_default()
        } else {
            let Some(mut old) = legacy::<Collection>(dav, DOMAIN, limit).await? else {
                return Ok(None);
            };
            old.books.retain(|id, _| id == key);
            old.validate()?;
            old.books
                .remove(key)
                .filter(|row| row.binding.same_book(book))
                .map(|row| row.positions)
                .unwrap_or_default()
        };
    if positions.len() != 1 || book.id()? != key {
        return Ok(None);
    }
    let (revision, anchor) = positions.pop_first().ok_or("missing position")?;
    if !anchor.valid(book) || anchor.revision()? != revision {
        return Err("invalid WebDAV position".into());
    }
    Ok(Some(anchor))
}

pub(super) async fn shelf(dav: &WebDavClient) -> Result<(ShelfData, Pair)> {
    let (groups, first) = Part::take(read_at::<Organization>(dav, GROUPS, MAX_RESPONSE).await?)?;
    let (rules, second) =
        Part::take(read_at::<shelf_exchange::Sources>(dav, RULES, MAX_SOURCE_IMPORT_BYTES).await?)?;
    let old = if groups.is_none() || rules.is_none() {
        legacy::<ShelfData>(dav, SHELF_DOMAIN, MAX_SOURCE_IMPORT_BYTES).await?
    } else {
        None
    };
    let migrating = old.is_some() || groups.is_some() != rules.is_some();
    let fallback = old.unwrap_or_default();
    Ok((
        ShelfData {
            organization: groups.unwrap_or(fallback.organization),
            sources: rules.unwrap_or(fallback.sources),
        },
        Pair {
            first,
            second,
            migrating,
        },
    ))
}

pub(super) async fn save_shelf(
    dav: &WebDavClient,
    version: &Pair,
    data: &ShelfData,
) -> Result<bool> {
    let groups = serde_json::to_vec(&data.organization)?;
    let rules = serde_json::to_vec(&data.sources)?;
    if groups.len() > MAX_RESPONSE || rules.len() > MAX_SOURCE_IMPORT_BYTES {
        return Err("WebDAV shelf data exceeds size limit".into());
    }
    if !version.first.save(dav, GROUPS, groups).await? {
        return Ok(false);
    }
    version.second.save(dav, RULES, rules).await
}

// The old location was one JSON file per book. Persist the list of V1 hashes
// before publishing the catalog, so a different device can resume after a crash.
// A pending item is not a download: opening it still consults the old location.
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Resources {
    version: u8,
    books: BTreeMap<String, String>,
    pending: BTreeMap<String, String>,
}

async fn resources(dav: &WebDavClient) -> Result<(Resources, Option<HeaderValue>)> {
    let Some((data, tag)) = read_at::<Resources>(dav, RESOURCES, MAX_RESPONSE).await? else {
        return Ok((
            Resources {
                version: 2,
                books: BTreeMap::new(),
                pending: BTreeMap::new(),
            },
            None,
        ));
    };
    if data.version != 2
        || data.books.iter().any(|(hash, file)| {
            !hex_id(hash, 64)
                || !android_books::safe_segment(file)
                || android_books::format(file).is_none()
        })
        || data.pending.iter().any(|(hash, title)| {
            !hex_id(hash, 64)
                || data.books.contains_key(hash)
                || title.is_empty()
                || title.len() > 255
                || title.contains('\0')
        })
    {
        return Err("invalid WebDAV resource index".into());
    }
    Ok((data, Some(tag)))
}

async fn update_resources(dav: &WebDavClient, edit: impl Fn(&mut Resources) -> bool) -> Result<()> {
    for _ in 0..4 {
        let (mut data, tag) = resources(dav).await?;
        if !edit(&mut data) {
            return Ok(());
        }
        let bytes = serde_json::to_vec(&data)?;
        if bytes.len() > MAX_RESPONSE {
            return Err("WebDAV resource index too large".into());
        }
        if put(dav, RESOURCES, bytes, tag.as_ref()).await? {
            return Ok(());
        }
    }
    Err("WebDAV resource index changed repeatedly".into())
}

async fn enqueue(dav: &WebDavClient, old: &Collection) -> Result<()> {
    let mut names = BTreeMap::new();
    for row in old
        .books
        .values()
        .filter(|r| r.binding.source == local_books::SOURCE)
    {
        let hash = local_books::book_hash(&row.binding.book_url)?;
        names.insert(hash.to_owned(), row.name.clone());
    }
    if names.is_empty() {
        return Ok(());
    }
    update_resources(dav, |data| {
        let count = data.pending.len();
        for (hash, name) in &names {
            if !data.books.contains_key(hash) {
                data.pending
                    .entry(hash.clone())
                    .or_insert_with(|| name.clone());
            }
        }
        count != data.pending.len()
    })
    .await
}

pub(in super::super) async fn register(dav: &WebDavClient, hash: &str, file: &str) -> Result<()> {
    if !hex_id(hash, 64)
        || !android_books::safe_segment(file)
        || android_books::format(file).is_none()
    {
        return Err("invalid WebDAV book filename".into());
    }
    update_resources(dav, |data| {
        // Explicit re-upload can repair a missing or damaged original using a
        // verified alternate name. Never keep pointing at the damaged copy.
        if data.books.get(hash).is_some_and(|name| name == file) {
            return false;
        }
        data.pending.remove(hash);
        data.books.insert(hash.into(), file.into());
        true
    })
    .await
}

pub(super) async fn filenames(dav: &WebDavClient) -> Result<BTreeMap<String, String>> {
    Ok(resources(dav).await?.0.books)
}

async fn locator(dav: &WebDavClient, hash: &str) -> Result<Option<(String, &'static str)>> {
    let Some(name) = legacy::<String>(dav, &format!("book_file_{hash}"), 1024).await? else {
        return Ok(None);
    };
    if !android_books::safe_segment(&name) {
        return Err("invalid legacy WebDAV filename".into());
    }
    let ext = android_books::format(&name).ok_or("invalid legacy WebDAV format")?;
    Ok(Some((name, ext)))
}

pub(super) async fn old_book(
    state: &Path,
    dav: &WebDavClient,
    directory: &str,
    hash: &str,
) -> Result<Option<(ReceivedBook, &'static str)>> {
    read_old(state, dav, directory, hash, locator(dav, hash).await?).await
}

async fn read_old(
    state: &Path,
    dav: &WebDavClient,
    directory: &str,
    hash: &str,
    location: Option<(String, &'static str)>,
) -> Result<Option<(ReceivedBook, &'static str)>> {
    if let Some((name, ext)) = location {
        if let Some(book) = shared_book(state, dav, directory, &name).await? {
            return Ok(Some((book, ext)));
        }
    }
    for ext in local_books::SYNC_EXTENSIONS {
        if let Some(book) = get_file(state, dav, &format!("{hash}.{ext}")).await? {
            return Ok(Some((book, ext)));
        }
    }
    Ok(None)
}

// Runs on explicit sync or the idle publisher, never the page/standby path.
// Stage at most one file when the provider cannot copy a named V1 original.
pub(super) async fn migrate_books(
    state: &Path,
    dav: &WebDavClient,
    directory: &str,
) -> Result<usize> {
    let (index, _) = resources(dav).await?;
    let mut migrated = 0;
    let mut failed = false;
    for (hash, title) in index.pending {
        let transfer = async {
            let location = locator(dav, &hash).await?;
            if let Some((old, ext)) = &location {
                let name = android_books::upload_name(&title, ext);
                if dav.plus_copy_book(directory, old, &name).await? {
                    // Stream the server's copy without caching or trusting COPY's status.
                    // A collision goes through the ordinary verified alternate-name path.
                    let limit =
                        local_books::file_limit(Path::new(&name)).ok_or("unsupported book")?;
                    if let Some(response) = dav.plus_open("Books", &[&name]).await? {
                        if matches_bytes(response, &hash, None, limit).await? {
                            register(dav, &hash, &name).await?;
                            return Ok(true);
                        }
                    }
                }
            }
            let Some((book, ext)) = read_old(state, dav, directory, &hash, location).await? else {
                // Some V1 books have only metadata. Do not invent an original.
                update_resources(dav, |row| row.pending.remove(&hash).is_some()).await?;
                return Ok::<_, Box<dyn Error>>(false);
            };
            if book.hash != hash {
                return Err("damaged V1 WebDAV book".into());
            }
            let size = book.staged.as_file().metadata()?.len();
            let (name, _) =
                android_books::store(dav, &hash, &title, ext, book.open()?, size).await?;
            register(dav, &hash, &name).await?;
            Ok(true)
        }
        .await;
        match transfer {
            Ok(true) => migrated += 1,
            Ok(false) => (),
            Err(_) => failed = true, // continue copying other intact books
        }
    }
    if failed {
        return Err("WebDAV migration incomplete; original files retained".into());
    }
    Ok(migrated)
}

// A deletion ledger is V2-only. Never try a legacy fallback for a missing ledger.
const DELETIONS: Key = ("Sync", "deletions.json");

pub(super) async fn deletions(dav: &WebDavClient, pending: &BTreeMap<String, u64>) -> Result<BTreeMap<String, u64>> {
    for _ in 0..4 {
        let (data, tag) = read_at::<Document<u64>>(dav, DELETIONS, MAX_RESPONSE).await?
            .map_or_else(|| (Document::new(), None), |(rows, tag)| (rows, Some(tag)));
        data.check()?;
        let mut rows = data;
        super::deletions::validate(&rows.books)?;
        let mut changed = false;
        for (id, rev) in pending {
            if rows.books.get(id).is_none_or(|old| old < rev) {
                rows.books.insert(id.clone(), *rev);
                changed = true;
            }
        }
        if !changed { return Ok(rows.books); }
        let bytes = serde_json::to_vec(&rows)?;
        if bytes.len() > MAX_RESPONSE { return Err("WebDAV deletions too large".into()); }
        if put(dav, DELETIONS, bytes, tag.as_ref()).await? { return Ok(rows.books); }
    }
    Err("WebDAV deletions changed repeatedly".into())
}

// Write false membership revisions even with group sync disabled so an
// offline device cannot later pin or group a freshly imported copy.
pub(super) async fn discard_groups(dav: &WebDavClient, ids: &BTreeSet<String>) -> Result<()> {
    for _ in 0..4 {
        let (mut groups, tag) = match read_at::<Organization>(dav, GROUPS, MAX_RESPONSE).await? {
            Some((data, tag)) => (data, Some(tag)),
            None => match legacy::<ShelfData>(dav, SHELF_DOMAIN, MAX_SOURCE_IMPORT_BYTES).await? {
                Some(data) => (data.organization, None),
                None => return Ok(()),
            }
        };
        groups.validate()?;
        if !groups.forget_books(ids)? { return Ok(()); }
        let bytes = serde_json::to_vec(&groups)?;
        if bytes.len() > MAX_RESPONSE { return Err("WebDAV groups too large".into()); }
        if put(dav, GROUPS, bytes, tag.as_ref()).await? { return Ok(()); }
    }
    Err("WebDAV groups changed repeatedly".into())
}

pub(super) async fn discard_books(dav: &WebDavClient, ids: &BTreeSet<String>) -> Result<()> {
    for _ in 0..4 {
        let (mut data, tag) = resources(dav).await?;
        let mut remove = BTreeSet::new();
        for hash in data.books.keys().chain(data.pending.keys()) {
            let url = format!("local://{hash}");
            let id = BookBinding { source: local_books::SOURCE.into(), book_url: url.clone(), toc_url: url }.id()?;
            if ids.contains(&id) { remove.insert(hash.clone()); }
        }
        if remove.is_empty() { return Ok(()); }
        for hash in &remove {
            if let Some(file) = data.books.get(hash) {
                if !data.books.iter().any(|(key, name)| name == file && key != hash) {
                    dav.plus_delete_original(file, hash).await?;
                }
            }
        }
        data.pending.retain(|id, _| !remove.contains(id));
        data.books.retain(|id, _| !remove.contains(id));
        if put(dav, RESOURCES, serde_json::to_vec(&data)?, tag.as_ref()).await? { return Ok(()); }
    }
    Err("WebDAV original index changed repeatedly".into())
}

pub(super) async fn discard_records(dav: &WebDavClient, ids: &BTreeSet<String>) -> Result<()> {
    for _ in 0..4 {
        let (mut remote, version) = library(dav).await?;
        remote.validate()?;
        let before = remote.books.len();
        remote.books.retain(|id, _| !ids.contains(id));
        if version.migrating {
            if save_library(dav, &version, &remote).await? { return Ok(()); }
            continue;
        }
        if before == remote.books.len() { return Ok(()); }
        let (catalog, progress) = split(&remote);
        // Delete anchors first. If interrupted, the catalog still describes
        // every remaining position, and a retry can finish the same operation.
        if version.second.save(dav, PROGRESS, serde_json::to_vec(&progress)?).await?
            && version.first.save(dav, LIBRARY, serde_json::to_vec(&catalog)?).await? {
            return Ok(());
        }
    }
    Err("WebDAV catalog changed repeatedly".into())
}
