// SPDX-License-Identifier: AGPL-3.0-only
//! Local Wi-Fi transfers. A multi-file dictionary travels in one request with a
//! small length manifest. Only the original filename, never a browser-supplied
//! path, can become a public file on the shared volume.
use super::{UploadError, StatusCode};
use super::super::{covers, dictionaries, local_books, sync::resources, MAX_SOURCE_IMPORT_BYTES};
use serde::Deserialize;
use std::{fs, io, path::{Path, PathBuf}};
use tempfile::{TempDir, TempPath};

pub(super) const STORAGE: UploadError =
    (StatusCode::INSUFFICIENT_STORAGE, "无法写入文件，请检查 Kindle 剩余空间");
const INVALID: UploadError = (StatusCode::BAD_REQUEST, "文件名无效");
const FORMAT: UploadError = (StatusCode::UNSUPPORTED_MEDIA_TYPE, "文件格式与所选类别不符");
const LARGE: UploadError = (StatusCode::PAYLOAD_TOO_LARGE, "文件超过格式大小限制");
const BUNDLE: UploadError = (StatusCode::BAD_REQUEST, "请一起选择同名的 IFO、IDX 和 DICT 文件，可附加 SYN");
const DUPLICATE: UploadError = (StatusCode::CONFLICT, "已有同名文件，请改名后再传");
const WALLPAPER_LIMIT: usize = 8 * 1024 * 1024; // native/settings/wallpaper.c: IMAGE_BYTES and IMAGE_PIXELS

#[derive(Deserialize)]
pub(super) struct Upload {
    pub name: String,
    kind: Option<String>,
    parts: Option<String>,
}

#[derive(Deserialize)]
struct Part {
    name: String,
    size: u64,
}

#[derive(PartialEq, Clone, Copy)]
pub(super) enum Kind { Book, Sources, Font, Dictionary, Wallpaper }

fn validate_name(name: &str) -> Result<(), UploadError> {
    if name.trim().is_empty() || name.starts_with('.') || name.len() > 255 ||
       name.chars().any(|ch| ch.is_control() || matches!(ch, '/' | '\\')) {
        return Err(INVALID);
    }
    Ok(())
}

impl Upload {
    pub(super) fn classify(&self, length: u64) -> Result<Kind, UploadError> {
        validate_name(&self.name)?;
        let path = Path::new(&self.name);
        let ext = path.extension().and_then(|x| x.to_str()).unwrap_or("").to_ascii_lowercase();
        // Older clients omit kind; in that protocol TXT is always a book.
        let kind = self.kind.as_deref().unwrap_or(if ext == "json" { "sources" } else { "books" });
        let (kind, limit) = match (kind, ext.as_str(), self.parts.is_some()) {
            ("books", _, false) => (Kind::Book, local_books::file_limit(path).ok_or(FORMAT)?),
            ("sources", "json", false) => (Kind::Sources, MAX_SOURCE_IMPORT_BYTES as u64),
            ("fonts", "ttf" | "otf" | "ttc", false) => (Kind::Font, resources::FONT_LIMIT),
            ("wallpapers", "png" | "jpg" | "jpeg", false) => (Kind::Wallpaper, WALLPAPER_LIMIT as u64),
            ("dictionary", "tsv" | "tab" | "txt" | "u8", false) => (Kind::Dictionary, dictionaries::MAX_BYTES),
            ("dictionary", "ifo", true) => (Kind::Dictionary, 4 * dictionaries::MAX_BYTES),
            ("dictionary", "ifo" | "idx" | "dict" | "dz" | "gz" | "syn", _) => return Err(BUNDLE),
            _ => return Err(FORMAT),
        };
        if length > limit { return Err(LARGE); }
        if matches!(kind, Kind::Font | Kind::Wallpaper) &&
           (self.name.contains([':', '*', '?', '"', '<', '>', '|']) || self.name.starts_with(' ')) {
            return Err(INVALID);
        }
        Ok(kind)
    }

    fn dictionary_parts(&self, manifest: &str, length: u64) -> Result<Vec<Part>, UploadError> {
        if manifest.len() > 4096 { return Err(BUNDLE); }
        let mut parts: Vec<Part> = serde_json::from_str(manifest).map_err(|_| BUNDLE)?;
        if !(3..=4).contains(&parts.len()) { return Err(BUNDLE); }
        let stem = self.name.rsplit_once('.').ok_or(BUNDLE)?.0;
        let mut seen = 0;
        let mut total = 0;
        for part in &mut parts {
            validate_name(&part.name)?;
            let suffix = part.name.strip_prefix(stem).ok_or(BUNDLE)?.to_ascii_lowercase();
            let flag = match suffix.as_str() {
                ".ifo" if part.name == self.name && part.size <= 65536 => 1,
                ".idx" | ".idx.gz" => 2,
                ".dict" | ".dict.dz" => 4,
                ".syn" => 8,
                _ => return Err(BUNDLE),
            };
            if part.size > dictionaries::MAX_BYTES { return Err(LARGE); }
            if part.size == 0 || seen & flag != 0 { return Err(BUNDLE); }
            seen |= flag;
            total += part.size;
            part.name = format!("payload{suffix}");
        }
        if seen & 7 != 7 || total != length { return Err(BUNDLE); }
        Ok(parts)
    }

    pub(super) fn stage(&self, incoming: &Path, length: u64) -> Result<(Staged, Vec<Output>), UploadError> {
        if let Some(manifest) = &self.parts {
            let parts = self.dictionary_parts(manifest, length)?;
            let dir = tempfile::tempdir_in(incoming).map_err(|_| STORAGE)?;
            let mut files = Vec::new();
            for part in parts {
                let file = fs::File::create_new(dir.path().join(part.name)).map_err(|_| STORAGE)?;
                files.push((file.into(), part.size));
            }
            return Ok((Staged::StarDict(dir), files));
        }
        let (file, path) = tempfile::NamedTempFile::new_in(incoming).map_err(|_| STORAGE)?.into_parts();
        Ok((Staged::Single(path), vec![(file.into(), length)]))
    }
}

pub(super) type Output = (tokio::fs::File, u64);
pub(super) enum Staged { Single(TempPath), StarDict(TempDir) }

impl Staged {
    pub(super) fn path(&self) -> PathBuf {
        match self {
            Self::Single(path) => path.to_path_buf(),
            Self::StarDict(dir) => dir.path().join("payload.ifo"),
        }
    }
}

fn directory(dir: &Path) -> Result<(), UploadError> {
    match fs::create_dir(dir) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == io::ErrorKind::AlreadyExists &&
            dir.symlink_metadata().is_ok_and(|m| m.is_dir()) => Ok(()),
        _ => Err(STORAGE),
    }
}

// Reserve the name before the rename, including on case-insensitive FSP/FAT
// volumes that do not support hard links. Never replace an existing file.
fn install(dir: &Path, name: &str, path: &Path) -> Result<(), UploadError> {
    directory(dir)?;
    let target = dir.join(name);
    let reserved = fs::File::create_new(&target).map_err(|e| {
        if e.kind() == io::ErrorKind::AlreadyExists { DUPLICATE } else { STORAGE }
    })?;
    drop(reserved);
    if fs::rename(path, &target).is_err() {
        let _ = fs::remove_file(target);
        return Err(STORAGE);
    }
    Ok(())
}

pub(super) fn font(state: &Path, name: &str, path: &Path) -> Result<(), UploadError> {
    let dir = resources::upload_font_dir(state, name, path)
        .map_err(|_| (StatusCode::UNPROCESSABLE_ENTITY, "请检查字体文件、名称和字体数量"))?;
    install(&dir, name, path)
}

pub(super) fn wallpaper(state: &Path, name: &str, path: &Path) -> Result<(), UploadError> {
    if !state.ends_with("data/source-state") { return Err(STORAGE); }
    let inbox = state.parent().and_then(Path::parent).ok_or(STORAGE)?.join("inbox");
    let bytes = fs::read(path).map_err(|_| STORAGE)?;
    let signature: &[u8] = if name.to_ascii_lowercase().ends_with(".png") {
        b"\x89PNG\r\n\x1a\n"
    } else {
        b"\xff\xd8\xff"
    };
    if !bytes.starts_with(signature) || !covers::decodes_at_limit(&bytes, WALLPAPER_LIMIT) {
        return Err((StatusCode::UNPROCESSABLE_ENTITY, "请检查图片格式和尺寸，最多 8388608 像素"));
    }
    directory(&inbox)?;
    // Keep the exact original, especially the alpha channel of transparent PNGs.
    install(&inbox.join("wallpapers"), name, path)
}

pub(super) fn dictionary(state: &Path, name: &str, path: &Path, cancelled: impl Fn() -> bool)
    -> Result<(usize,usize), UploadError>
{
    use dictionaries::ImportError;
    dictionaries::install_upload(state, path, name, &cancelled).map_err(|e| {
        if cancelled() { return (StatusCode::GONE, "传书已结束"); }
        if e.downcast_ref::<io::Error>().is_some_and(|e| e.kind() == io::ErrorKind::StorageFull) {
            return STORAGE;
        }
        let message = match e.downcast_ref::<ImportError>() {
            Some(ImportError::AlreadyInstalled) => return (StatusCode::CONFLICT, "已有同名词典，请在 Kindle 上管理"),
            Some(ImportError::CatalogFull) => "已安装 16 部词典，请先移除不用的词典",
            Some(ImportError::MissingSynonyms | ImportError::InvalidSynonyms) => "缺少或无法读取配套的 SYN 文件",
            Some(ImportError::EntryLimit) => "词典超过 50 万条",
            _ => "词典导入失败，请检查编码、词条格式和配套文件",
        };
        (StatusCode::UNPROCESSABLE_ENTITY, message)
    })
}
