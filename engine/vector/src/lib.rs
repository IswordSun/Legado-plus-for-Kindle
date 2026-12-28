// SPDX-License-Identifier: AGPL-3.0-only
//! Paint in the bounded page process. Archive I/O finishes before usvg runs:
//! neither the font selector nor URI resolution can open a file or socket.
use resvg::{tiny_skia, usvg};
use std::{
    collections::HashMap,
    ffi::{c_char, c_void, CStr, CString},
    sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    },
};
use usvg::{fontdb, ImageKind};

mod epub {
    include!("../../epub_reference.rs");
}
mod font_face;

const MAX_SVG: usize = 4 << 20;
const MAX_RESOURCES: usize = 24 << 20;
const MAX_RASTER: usize = 8 << 20;
const MAX_PIXELS: usize = 8_388_608;
const MAX_READS: usize = 48;

type ReadMember = unsafe extern "C" fn(*mut c_void, *const c_char, usize, *mut *const u8) -> usize;

struct Archive {
    opaque: *mut c_void,
    read: ReadMember,
    remaining: usize,
    attempts: usize,
}

impl Archive {
    fn bytes(&mut self, name: Option<&str>, limit: usize) -> Option<Vec<u8>> {
        let name = name.map(CString::new).transpose().ok()?;
        let limit = self.remaining.min(limit);
        if limit == 0 || self.attempts >= MAX_READS {
            return None;
        }
        self.attempts += 1;
        let mut data = std::ptr::null();
        // C retains this slice until the next read. Copy it before returning.
        let n = unsafe {
            (self.read)(
                self.opaque,
                name.as_ref().map_or(std::ptr::null(), |s| s.as_ptr()),
                limit,
                &mut data,
            )
        };
        if n == 0 || n > limit || data.is_null() {
            return None;
        }
        self.remaining -= n;
        Some(unsafe { std::slice::from_raw_parts(data, n) }.to_vec())
    }
}

fn raster(bytes: Arc<Vec<u8>>, budget: &AtomicUsize) -> Option<ImageKind> {
    use imagesize::ImageType;
    if bytes.len() > MAX_RASTER {
        return None;
    }
    let kind = match imagesize::image_type(&bytes).ok()? {
        ImageType::Png => ImageKind::PNG,
        ImageType::Jpeg => ImageKind::JPEG,
        ImageType::Gif => ImageKind::GIF,
        ImageType::Webp => ImageKind::WEBP,
        _ => return None, // No recursive SVGs or nested resource resolvers.
    };
    let size = imagesize::blob_size(&bytes).ok()?;
    if !(1..=8192).contains(&size.width) || !(1..=8192).contains(&size.height) {
        return None;
    }
    let pixels = size.width * size.height;
    budget
        .try_update(Ordering::Relaxed, Ordering::Relaxed, |n| {
            n.checked_sub(pixels)
        })
        .ok()?;
    Some(kind(bytes))
}

// MuPDF's subset lacks a PostScript name. Register an explicit alias for
// it and CSS @font-face subsets instead of relying on fontdb name scanning.
fn register(
    db: &mut fontdb::Database,
    name: &str,
    bytes: Vec<u8>,
    weight: u16,
    italic: bool,
) -> bool {
    if ttf_parser::Face::parse(&bytes, 0).is_err() {
        return false;
    }
    db.push_face_info(fontdb::FaceInfo {
        id: fontdb::ID::dummy(),
        source: fontdb::Source::Binary(Arc::new(bytes)),
        index: 0,
        families: vec![(name.to_owned(), fontdb::Language::English_UnitedStates)],
        post_script_name: name.to_owned(),
        style: if italic {
            fontdb::Style::Italic
        } else {
            fontdb::Style::Normal
        },
        weight: fontdb::Weight(weight),
        stretch: fontdb::Stretch::Normal,
        monospaced: false,
    });
    true
}

fn fonts(
    xml: &usvg::roxmltree::Document,
    path: &str,
    archive: &mut Archive,
    opts: &mut usvg::Options,
) -> Option<()> {
    let db = opts.fontdb_mut();
    // Use the decoder's bundled typeface for both Chinese and Latin. Do not
    // scan the system or leak a publisher font to the next book or spread.
    let family = "Droid Sans Fallback";
    if !register(db, family, archive.bytes(None, 8 << 20)?, 400, false) {
        return None;
    }
    db.set_serif_family(family);
    db.set_sans_serif_family(family);
    db.set_monospace_family(family);
    let mut names = Vec::new();
    let mut faces = Vec::new();
    let mut left = 96 << 10;
    for style in xml
        .descendants()
        .filter(|n| n.has_tag_name("style"))
        .take(32)
    {
        let css = style.text().unwrap_or("");
        if css.len() > left {
            break;
        }
        left -= css.len();
        font_face::declarations(css, path, &mut names, &mut faces);
    }
    // CSS names may have no relationship to the internal family name.
    for face in faces.iter().rev() {
        for src in &face.sources {
            let Some(bytes) = archive.bytes(Some(src), font_face::MAX_FONT) else {
                continue;
            };
            if !font_face::sfnt(&bytes) {
                continue;
            }
            let name = &names[usize::from(face.family - font_face::FIRST)];
            if register(db, name, bytes, face.weight, face.italic) {
                break;
            }
        }
    }
    opts.font_family = family.to_owned();
    Some(())
}

// For standalone spine items MuPDF applies the EPUB viewport to the SVG
// root before collecting links. Apply that viewport before usvg computes
// preserveAspectRatio too. CSS-sized XHTML images retain their own viewBox.
fn page_xml(doc: &usvg::roxmltree::Document, size: (f32, f32)) -> Option<String> {
    let root = doc.root_element();
    let matches =
        |name: &str, value| root.attribute(name).and_then(|s| s.parse::<f32>().ok()) == Some(value);
    if matches("width", size.0) && matches("height", size.1) {
        return None;
    }
    let mut text = doc.input_text().to_owned();
    for attr in root.attributes().rev() {
        if attr.namespace().is_none() && matches!(attr.name(), "width" | "height") {
            text.replace_range(attr.range(), "");
        }
    }
    let start = root.range().start;
    let offset = text
        .get(start..)?
        .find(|ch: char| ch.is_ascii_whitespace() || ch == '/' || ch == '>')?;
    text.insert_str(
        start + offset,
        &format!(r#" width="{}" height="{}""#, size.0, size.1),
    );
    Some(text)
}

fn paint(
    data: &[u8],
    pixels: &mut [u8],
    width: u32,
    height: u32,
    path: &str,
    archive: &mut Archive,
    page: Option<(f32, f32)>,
) -> Option<()> {
    let mut target = tiny_skia::PixmapMut::from_bytes(pixels, width, height)?;
    let original = usvg::roxmltree::Document::parse(std::str::from_utf8(data).ok()?).ok()?;
    let adjusted = page.and_then(|size| page_xml(&original, size));
    let xml = match adjusted.as_deref() {
        Some(text) => {
            drop(original);
            usvg::roxmltree::Document::parse(text).ok()?
        }
        None => original,
    };
    if xml.descendants().any(|n| n.has_tag_name("foreignObject")) {
        return None;
    }
    let mut assets = HashMap::new();
    let budget = AtomicUsize::new(MAX_PIXELS);
    let mut opts = usvg::Options::default();
    // Broken image references must not consume the text fallback's budget.
    if xml.descendants().any(|n| n.has_tag_name("text")) {
        fonts(&xml, path, archive, &mut opts)?;
    }
    for node in xml
        .descendants()
        .filter(|n| n.has_tag_name("image") || n.has_tag_name("feImage"))
    {
        let Some(href) = node
            .attribute("href")
            .or_else(|| node.attribute(("http://www.w3.org/1999/xlink", "href")))
        else {
            continue;
        };
        if href.len() > 2048 || href.starts_with('#') || assets.contains_key(href) {
            continue;
        }
        let Some((member, _)) = epub::reference(path, href) else {
            continue;
        };
        if let Some(bytes) = archive.bytes(Some(&member), MAX_RASTER) {
            assets.insert(href, Arc::new(bytes));
        }
        if archive.attempts == MAX_READS {
            break;
        }
    }
    opts.image_href_resolver = usvg::ImageHrefResolver {
        resolve_string: Box::new(|href, _| raster(assets.get(href)?.clone(), &budget)),
        resolve_data: Box::new(|_, data, _| raster(data, &budget)),
    };
    let tree = usvg::Tree::from_xmltree(&xml, &opts).ok()?;
    if tree.root().children().is_empty() {
        return None;
    }
    let transform = tiny_skia::Transform::from_scale(
        width as f32 / tree.size().width(),
        height as f32 / tree.size().height(),
    );
    target.fill(tiny_skia::Color::TRANSPARENT);
    resvg::render(&tree, transform, &mut target);
    Some(())
}

// Resolve an inline fixed-layout SVG by document order, never by guessing its
// image box. Preserve the publisher's UTF-8 text and inherited XML namespaces.
fn inline_svg(html: &[u8], ordinal: u32) -> Option<String> {
    let text = std::str::from_utf8(html).ok()?;
    let doc = usvg::roxmltree::Document::parse(text).ok()?;
    let node = doc
        .descendants()
        .filter(|n| n.has_tag_name("svg"))
        .nth(ordinal.checked_sub(1)? as usize)?;
    let raw = text.get(node.range())?;
    let (tag, rest) = raw.split_once('>')?;
    let mut result = tag.to_owned();
    if !tag.contains("xmlns=") && !tag.contains("xmlns ") {
        result.push_str(r#" xmlns="http://www.w3.org/2000/svg""#);
    }
    if !tag.contains("xmlns:xlink") {
        result.push_str(r#" xmlns:xlink="http://www.w3.org/1999/xlink""#);
    }
    result.push('>');
    result.push_str(rest);
    Some(result)
}

/// # Safety
/// The caller owns the NUL-terminated member path, the disjoint SVG and
/// premultiplied RGBA buffers, and a synchronous archive reader. The reader
/// must not unwind. The optional src is NUL-terminated. Each returned
/// slice must stay valid until the next call to the reader.
#[no_mangle]
pub unsafe extern "C" fn kl_paint_svg(
    bytes: *const u8,
    length: usize,
    rgba: *mut u8,
    width: u32,
    height: u32,
    page_width: f32,
    page_height: f32,
    path: *const c_char,
    ordinal: u32,
    src: *const c_char,
    opaque: *mut c_void,
    read: ReadMember,
) -> i32 {
    if length == 0
        || length > MAX_SVG
        || width == 0
        || height == 0
        || u64::from(width) * u64::from(height) > 1986 * 2648
        || bytes.is_null()
        || rgba.is_null()
        || path.is_null()
    {
        return 0;
    }
    let Ok(path) = CStr::from_ptr(path).to_str() else {
        return 0;
    };
    let source = std::slice::from_raw_parts(bytes, length);
    let pixels = std::slice::from_raw_parts_mut(rgba, (width * height * 4) as usize);
    let mut archive = Archive {
        opaque,
        read,
        remaining: MAX_RESOURCES,
        attempts: 0,
    };
    let result = if !src.is_null() {
        CStr::from_ptr(src)
            .to_str()
            .ok()
            .and_then(|value| epub::reference(path, value))
            .and_then(|(member, _)| {
                let svg = archive.bytes(Some(&member), MAX_SVG)?;
                paint(&svg, pixels, width, height, &member, &mut archive, None)
            })
    } else if ordinal != 0 {
        inline_svg(source, ordinal).and_then(|svg| {
            paint(
                svg.as_bytes(),
                pixels,
                width,
                height,
                path,
                &mut archive,
                None,
            )
        })
    } else {
        paint(
            source,
            pixels,
            width,
            height,
            path,
            &mut archive,
            Some((page_width, page_height)),
        )
    };
    i32::from(result.is_some())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn page_size_changes_only_the_outer_viewport() {
        let xml = r#"<s:svg xmlns:s="http://www.w3.org/2000/svg" height="80%" viewBox="0 0 20 30" width="40">
            <s:text>潮汐</s:text><s:svg width="9" height="12"/></s:svg>"#;
        let doc = usvg::roxmltree::Document::parse(xml).unwrap();
        let adjusted = page_xml(&doc, (20., 30.)).unwrap();
        let doc = usvg::roxmltree::Document::parse(&adjusted).unwrap();
        let root = doc.root_element();
        assert_eq!(root.attribute("viewBox"), Some("0 0 20 30"));
        assert_eq!(root.first_element_child().unwrap().text(), Some("潮汐"));
        assert_eq!(
            root.last_element_child().unwrap().attribute("width"),
            Some("9")
        );
        assert!(page_xml(&doc, (20., 30.)).is_none());
    }

    #[test]
    fn archive_names_are_relative_and_cannot_escape() {
        let origin = "OEBPS/Art/Map.svg";
        assert_eq!(
            epub::reference(origin, "../img/sea%20bird.png").unwrap().0,
            "OEBPS/img/sea bird.png"
        );
        for bad in [
            "file:///outside.png",
            "//outside.png",
            "https://example.test/img.jpg",
            "%2Fabsolute",
            "..%2f..%2f..%2foutside",
            r"..\host",
            "a%00b",
        ] {
            assert!(epub::reference(origin, bad).is_none(), "{bad}");
        }
    }

    #[test]
    fn inline_ordinal_preserves_utf8_and_inherited_xlink() {
        let text = r#"<html xmlns:xlink="http://www.w3.org/1999/xlink"><svg/><svg>
            <text>海上</text><image xlink:href="map.png"/></svg></html>"#;
        let raw = inline_svg(text.as_bytes(), 2).unwrap();
        let doc = usvg::roxmltree::Document::parse(&raw).unwrap();
        assert_eq!(
            doc.descendants()
                .find(|n| n.has_tag_name("text"))
                .unwrap()
                .text(),
            Some("海上")
        );
        assert!(inline_svg(text.as_bytes(), 3).is_none());
    }

    #[test]
    fn per_page_budget_counts_each_decoding() {
        let image = tiny_skia::Pixmap::new(3, 2).unwrap();
        let bytes = Arc::new(image.encode_png().unwrap());
        let budget = AtomicUsize::new(11);
        assert!(raster(bytes.clone(), &budget).is_some());
        assert!(raster(bytes, &budget).is_none());
        assert!(raster(Arc::new(b"<svg/>".to_vec()), &budget).is_none());
    }

    #[test]
    fn resolver_never_requests_host_paths_or_external_schemes() {
        unsafe extern "C" fn record(
            opaque: *mut c_void,
            name: *const c_char,
            _: usize,
            _: *mut *const u8,
        ) -> usize {
            let seen = &mut *opaque.cast::<Vec<String>>();
            seen.push(CStr::from_ptr(name).to_string_lossy().into_owned());
            0
        }
        let mut calls = Vec::<String>::new();
        let mut archive = Archive {
            opaque: std::ptr::from_mut(&mut calls).cast(),
            read: record,
            remaining: MAX_RESOURCES,
            attempts: 0,
        };
        let xml = br#"<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">
            <image href="../img/missing.png"/><image href="../../outside"/>
            <image href="file:///etc/passwd"/><image href="https://example.test/a"/>
            <rect width="20" height="20" fill="red"/></svg>"#;
        let mut pixels = vec![0; 20 * 20 * 4];
        paint(
            xml,
            &mut pixels,
            20,
            20,
            "Art/plate.svg",
            &mut archive,
            None,
        )
        .unwrap();
        assert_eq!(calls, ["img/missing.png"]);
        assert_eq!(&pixels[..4], &[255, 0, 0, 255]);
    }
}
