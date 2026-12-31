// SPDX-License-Identifier: AGPL-3.0-only
//! Opt-in, immutable resources. A shelf pass never fetches a remote font or
//! dictionary body. Only an explicit download installs a resource locally.
use super::super::dictionaries;
use super::{
    dav_error, file_body, fs, hex_id, io, json, load, matches_original, receive_stream, save,
    state_lock, BTreeMap, Connection, Deserialize, Digest, File, Path, PathBuf, Read,
    Result, Serialize, Sha256, SyncContent, Value, WebDavClient,
};
use std::collections::BTreeSet;
use std::io::{Seek, SeekFrom};
use std::os::unix::fs::MetadataExt;

#[path = "kindle_reading_formats.rs"]
mod formats;

pub(super) const FONTS: &str = "reading_fonts_v1";
pub(super) const DICTIONARIES: &str = "reading_dictionaries_v1";
const LIMIT: usize = 256;
pub(in super::super) const FONT_LIMIT: u64 = 64 << 20;
const MAX_BYTES: usize = 256 * 1024;

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Font,
    Dictionary,
}
const KINDS: [Kind; 2] = [Kind::Font, Kind::Dictionary];

impl Kind {
    fn key(self) -> &'static str {
        match self {
            Self::Font => "fonts",
            Self::Dictionary => "dictionaries",
        }
    }
    fn folder(self) -> &'static str {
        match self {
            Self::Font => "Fonts",
            Self::Dictionary => "Dictionaries",
        }
    }
    fn domain(self) -> &'static str {
        match self {
            Self::Font => FONTS,
            Self::Dictionary => DICTIONARIES,
        }
    }
    fn enabled(self, c: &SyncContent) -> bool {
        match self {
            Self::Font => c.fonts,
            Self::Dictionary => c.dictionaries,
        }
    }
    fn limit(self) -> u64 {
        match self {
            Self::Font => FONT_LIMIT,
            Self::Dictionary => (512 << 20) + 16 * 500_000,
        }
    }
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Asset {
    name: String,
    format: String,
    bytes: u64,
}
impl Asset {
    fn valid(&self, kind: Kind) -> bool {
        !self.name.trim().is_empty()
            && self.name.len() <= 120
            && !self.name.chars().any(char::is_control)
            && self.bytes >= 12
            && self.bytes <= kind.limit()
            && match kind {
                Kind::Font => matches!(self.format.as_str(), "ttf" | "otf" | "ttc"),
                Kind::Dictionary => self.format == "kld",
            }
    }
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Index {
    version: u8,
    items: BTreeMap<String, Asset>,
}
type Files = BTreeMap<String, (Asset, PathBuf)>;

async fn index(dav: &WebDavClient, kind: Kind) -> Result<(Index, super::v2::Version)> {
    let (old, version) = super::v2::read::<Index>(dav, kind.domain(), MAX_BYTES).await?;
    let remote = old.unwrap_or_else(|| Index { version: 1, items: BTreeMap::new() });
    if remote.version != 1
        || remote.items.len() > LIMIT
        || remote
            .items
            .iter()
            .any(|(hash, item)| !hex_id(hash, 64) || !item.valid(kind))
    {
        return Err("invalid reading resource list".into());
    }
    Ok((remote, version))
}

// User-installed files at the top of the same shared directory as fontcatalog.c.
// Never scan firmware paths, bundled faces, fallbacks or symbolic links.
fn fonts(state: &Path) -> Result<PathBuf> {
    let app = state
        .parent()
        .and_then(Path::parent)
        .ok_or("missing resource root")?;
    if !state.ends_with("data/source-state")
        || app.file_name().and_then(|s| s.to_str()) != Some("kindle-legado")
    {
        return Err("unexpected resource root".into());
    }
    let path = app.parent().ok_or("missing volume")?.join("fonts");
    match path.symlink_metadata() {
        Ok(meta) if !meta.is_dir() => return Err("invalid shared font directory".into()),
        Err(err) if err.kind() != io::ErrorKind::NotFound => return Err(err.into()),
        _ => (),
    }
    Ok(path)
}

fn bundled(name: &str) -> bool {
    matches!(
        name.to_ascii_lowercase().as_str(),
        "alibabapuhuiti-3-55-regular.ttf" | "lxgwwenkai-regular.ttf" | "notoemoji.ttf"
    )
}

fn local_fonts(state: &Path) -> Result<Vec<(PathBuf, String)>> {
    let dir = fonts(state)?;
    if !dir.exists() {
        return Ok(Vec::new());
    }
    let mut result = Vec::new();
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let Ok(name) = entry.file_name().into_string() else {
            continue;
        };
        if name.starts_with('.') || bundled(&name) || !entry.file_type()?.is_file() {
            continue;
        }
        let path = entry.path();
        let Some(title) = path.file_stem().and_then(|v| v.to_str()) else {
            continue;
        };
        if !matches!(
            path.extension()
                .and_then(|s| s.to_str())
                .map(str::to_ascii_lowercase)
                .as_deref(),
            Some("ttf" | "otf" | "ttc")
        ) {
            continue;
        }
        if result.len() >= LIMIT {
            return Err("too many fonts".into());
        }
        result.push((path.clone(), title.to_owned()));
    }
    result.sort();
    Ok(result)
}

// Reject short, truncated or non-font payloads without rasterising a face or
// loading an entire CJK font. The normal picker performs glyph selection.
fn font_header(file: &mut File, size: u64) -> io::Result<bool> {
    file.rewind()?;
    let mut header = [0; 12];
    file.read_exact(&mut header)?;
    if &header[..4] == b"ttcf" {
        let count = u32::from_be_bytes(header[8..].try_into().unwrap());
        if count == 0 || 12 + u64::from(count) * 4 > size {
            return Ok(false);
        }
        let mut offset = [0; 4];
        file.read_exact(&mut offset)?;
        file.seek(SeekFrom::Start(u32::from_be_bytes(offset).into()))?;
        file.read_exact(&mut header)?;
    }
    if !matches!(&header[0..4], b"\0\x01\0\0" | b"OTTO" | b"true") {
        return Ok(false);
    }
    let count = u16::from_be_bytes([header[4], header[5]]);
    if !(1..=4095).contains(&count) {
        return Ok(false);
    }
    let mut dir = vec![0; usize::from(count) * 16];
    file.read_exact(&mut dir)?;
    let mut head = false;
    let mut cmap = false;
    for table in dir.chunks_exact(16) {
        let offset = u32::from_be_bytes(table[8..12].try_into().unwrap());
        let length = u32::from_be_bytes(table[12..].try_into().unwrap());
        if u64::from(offset) + u64::from(length) > size {
            return Ok(false);
        }
        head |= &table[..4] == b"head" && length >= 54;
        cmap |= &table[..4] == b"cmap" && length >= 4;
    }
    Ok(head && cmap)
}

fn local(state: &Path, kind: Kind) -> Result<Files> {
    // Only serialize the digest cache update. A slow transfer must not hold
    // this lock across a network wait.
    let _lease = state_lock(state, "reading-resources.lock")?;
    let candidates = match kind {
        Kind::Font => local_fonts(state)?,
        Kind::Dictionary => dictionaries::installed(state)?,
    };
    let path = state.join(format!("{}-hashes.json", kind.domain()));
    let cache: BTreeMap<String, String> = load(&path, MAX_BYTES)
        .unwrap_or_default()
        .unwrap_or_default();
    let mut fresh = BTreeMap::new();
    let mut result = Files::new();
    for (path, mut name) in candidates {
        let format = if kind == Kind::Dictionary {
            "kld".to_owned()
        } else {
            path.extension()
                .unwrap()
                .to_string_lossy()
                .to_ascii_lowercase()
        };
        let meta = path.symlink_metadata()?;
        if !meta.is_file() {
            continue;
        }
        name.truncate(name.floor_char_boundary(120));
        let item = Asset {
            name,
            format,
            bytes: meta.len(),
        };
        if !item.valid(kind) {
            continue;
        }
        let key = super::digest(&serde_json::to_vec(&(
            &path,
            meta.ino(),
            meta.len(),
            meta.mtime(),
            meta.mtime_nsec(),
            meta.ctime(),
            meta.ctime_nsec(),
        ))?);
        let hash = if let Some(h) = cache.get(&key).filter(|h| hex_id(h, 64)) {
            h.clone()
        } else {
            let mut file = File::open(&path)?;
            if kind == Kind::Font && !font_header(&mut file, meta.len()).unwrap_or(false) {
                continue;
            }
            file.rewind()?;
            let mut sum = Sha256::new();
            let n = io::copy(&mut file.take(meta.len() + 1), &mut sum)?;
            if n != meta.len() {
                return Err("resource changed during scan".into());
            }
            hex::encode(sum.finalize())
        };
        fresh.insert(key, hash.clone());
        result.entry(hash).or_insert((item, path));
    }
    if fresh != cache {
        save(&path, &fresh)?;
    }
    Ok(result)
}

struct Consent<'a> {
    config: &'a Path,
    account: &'a str,
    background: bool,
}

impl Consent<'_> {
    // A sync can outlive the account or the user's opt-in. Recheck before
    // each file and before committing any new catalog.
    fn check(&self, kind: Kind) -> Result<()> {
        let current = Connection::load(self.config)?.ok_or("account changed")?;
        if (self.background && !current.auto_sync)
            || !kind.enabled(&SyncContent::load(self.config)?)
            || current.destination()?.1 != self.account
            || (current.url.starts_with("http://") && !current.allow_http)
        {
            return Err("resource sync changed".into());
        }
        Ok(())
    }
}

fn check_sizes(remote: &Index, files: &Files) -> Result<()> {
    if remote.items.iter().any(|(id, item)| {
        files
            .get(id)
            .is_some_and(|(other, _)| other.bytes != item.bytes)
    }) {
        return Err("invalid resource size".into());
    }
    Ok(())
}

async fn publish_one(
    dav: &WebDavClient,
    kind: Kind,
    files: &Files,
    consent: &Consent<'_>,
) -> Result<usize> {
    let mut sent = BTreeSet::new();
    for _ in 0..4 {
        let (mut current, etag) = index(dav, kind).await?;
        check_sizes(&current, files)?;
        let mut changed = etag.legacy;
        if etag.legacy {
            for (hash, item) in &current.items {
                if files.contains_key(hash) { continue; }
                consent.check(kind)?;
                let filename = format!("{hash}.{}", item.format);
                dav.plus_copy_asset(kind.folder(), &filename).await
                    .map_err(|e| dav_error(e, "reading resource migration failed"))?;
            }
        }
        for (hash, (item, path)) in files {
            if current.items.contains_key(hash) && !etag.legacy {
                continue;
            }
            if current.items.len() >= LIMIT && !current.items.contains_key(hash) {
                return Err("reading resource limit".into());
            }
            if sent.insert(hash) {
                consent.check(kind)?;
                let filename = format!("{hash}.{}", item.format);
                let file = File::open(path)?;
                if file.metadata()?.len() != item.bytes {
                    return Err("resource changed".into());
                }
                let created = dav
                    .plus_upload(kind.folder(), &filename, file_body(file, item.bytes), item.bytes)
                    .await
                    .map_err(|e| dav_error(e, "reading resource upload failed"))?;
                if !created {
                    // An interrupted writer may have finished the blob but not
                    // its list. Never publish an unverified existing object.
                    let res = dav
                        .plus_open(kind.folder(), &[&filename])
                        .await?
                        .ok_or("missing resource")?;
                    if !matches_original(res, hash, item.bytes).await? {
                        return Err("resource mismatch".into());
                    }
                }
            }
            current.items.entry(hash.clone()).or_insert_with(|| item.clone());
            changed = true;
        }
        if !changed {
            return Ok(sent.len());
        }
        consent.check(kind)?;
        let bytes = serde_json::to_vec(&current)?;
        if bytes.len() > MAX_BYTES {
            return Err("reading resource list too large".into());
        }
        if super::v2::write(dav, kind.domain(), bytes, &etag).await? {
            return Ok(sent.len());
        }
    }
    Err("concurrent resource updates".into())
}

pub(super) async fn sync_selected(
    state: &Path,
    dav: &WebDavClient,
    content: &SyncContent,
    config: &Path,
    account: &str,
    background: bool,
) -> Value {
    let consent = Consent {
        config,
        account,
        background,
    };
    let mut result = json!({"status":"synced"});
    for kind in KINDS.into_iter().filter(|k| k.enabled(content)) {
        let synced: Result<_> = async {
            let files = local(state, kind)?;
            consent.check(kind)?;
            publish_one(dav, kind, &files, &consent).await
        }
        .await;
        match synced {
            Ok(uploaded) => result[kind.key()] = json!({"uploaded": uploaded}),
            Err(_) => {
                result["status"] = "failed".into();
                result[kind.key()] = json!({"status":"failed"});
            }
        }
    }
    result
}

// The Wi-Fi importer uses the same font validation and directory policy as
// WebDAV, but leaves a name collision for the user to resolve explicitly.
pub(in super::super) fn upload_font_dir(state: &Path, name: &str, path: &Path) -> Result<PathBuf> {
    let mut file = File::open(path)?;
    let size = file.metadata()?.len();
    if bundled(name) || size > FONT_LIMIT || !font_header(&mut file, size)? {
        return Err("invalid or reserved font".into());
    }
    if local_fonts(state)?.len() >= LIMIT {
        return Err("too many fonts".into());
    }
    fonts(state)
}

fn install_font(
    state: &Path,
    hash: &str,
    item: &Asset,
    mut file: tempfile::NamedTempFile,
) -> Result<()> {
    if !font_header(file.as_file_mut(), item.bytes)? {
        return Err("invalid font".into());
    }
    let dir = fonts(state)?;
    if !dir.exists() {
        fs::create_dir(&dir)?;
    }
    let clean = item
        .name
        .replace(['/', '\\', '*', '?', ':', '"', '|', '<', '>'], "_");
    let clean = clean.trim_matches(['.', ' ']);
    let name = if clean.is_empty() { "Font" } else { clean };
    let mut target = format!("{name}.{}", item.format);
    if bundled(&target) || dir.join(&target).symlink_metadata().is_ok() {
        target = format!("{name}-{}.{}", &hash[..12], item.format);
    }
    let dest = dir.join(target);
    // FSP/FAT need a same-volume rename. Reserve a free name first, even
    // when the underlying volume is case insensitive and lacks hardlinks.
    drop(
        fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&dest)?,
    );
    if let Err(error) = file.persist(&dest) {
        let _ = fs::remove_file(&dest);
        return Err(error.error.into());
    }
    Ok(())
}

pub(in super::super) async fn browse(
    state: &Path,
    config: &Path,
    category: String,
    id: Option<String>,
) -> Result<Value> {
    let content = SyncContent::load(config)?;
    let kind = KINDS
        .into_iter()
        .find(|k| k.key() == category)
        .ok_or("unknown resource type")?;
    if id.as_deref().is_some_and(|s| !hex_id(s, 64)) {
        return Err("invalid resource selection".into());
    }
    if !kind.enabled(&content) {
        if id.is_some() {
            return Err("resource sync disabled".into());
        }
        return Ok(json!({"status":"disabled","items":[]}));
    }
    let Some(connection) = Connection::load(config)? else {
        return Ok(json!({"status":"unconfigured","items":[]}));
    };
    let (dav, account) = connection.open()?;
    let consent = Consent {
        config,
        account: &account,
        background: false,
    };
    // A category page only enumerates the selected type, including locally.
    let (remote, _) = index(&dav, kind).await?;
    let files = local(state, kind)?;
    check_sizes(&remote, &files)?;
    consent.check(kind)?;
    let mut items = Vec::new();
    if let Some(ref hash) = id {
        let asset = remote.items.get(hash).ok_or("missing resource")?;
        if !files.contains_key(hash) {
            let filename = format!("{hash}.{}", asset.format);
            let (res, legacy) = match dav.plus_open(kind.folder(), &[&filename]).await
                .map_err(|e| dav_error(e, "reading resource download failed"))? {
                Some(res) => (res, false),
                None => (dav.open_book_file(&filename).await
                    .map_err(|e| dav_error(e, "legacy reading resource download failed"))?
                    .ok_or("missing resource")?, true),
            };
            let mut file = receive_stream(state, res, None, asset.bytes, |_, _| {}).await?;
            if &file.hash != hash || file.staged.as_file().metadata()?.len() != asset.bytes {
                return Err("damaged resource".into());
            }
            consent.check(kind)?;
            if legacy {
                // If server-side COPY was unavailable the explicit download
                // is the first time this device has the bytes. Preserve V1.
                let source = file.staged.reopen()?;
                dav.plus_upload(kind.folder(), &filename, file_body(source, asset.bytes), asset.bytes)
                    .await.map_err(|e| dav_error(e, "reading resource migration failed"))?;
                consent.check(kind)?;
            }
            let _lease = state_lock(state, "reading-resource-install.lock")?;
            // A second reader could have completed the same request.
            if local(state, kind)?.contains_key(hash) {
                return Ok(json!({"status":"installed","id":hash}));
            }
            file.staged.as_file().sync_all()?;
            match kind {
                Kind::Font => install_font(state, hash, asset, file.staged)?,
                Kind::Dictionary => {
                    let count = formats::check_dictionary(file.staged.as_file_mut())?;
                    dictionaries::install_cloud(state, hash, &asset.name, count, file.staged)?;
                }
            }
        }
        return Ok(json!({"status":"installed","id":hash}));
    }
    let mut rows: Vec<_> = remote.items.into_iter().collect();
    rows.sort_by(|(_, a), (_, b)| a.name.cmp(&b.name));
    for (hash, asset) in rows {
        items.push(json!({"id":hash, "kind":kind.key(), "name":asset.name,
                "bytes":asset.bytes, "installed":files.contains_key(&hash)}));
    }
    Ok(json!({"status":"ready","items":items}))
}
