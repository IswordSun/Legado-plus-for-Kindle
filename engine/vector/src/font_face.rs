// SPDX-License-Identifier: AGPL-3.0-only
//! Bounded EPUB font declarations for both HTML runs and SVG text.
use crate::epub;
use cssparser::{Delimiter, ParseError, Parser, ParserInput, Token};
use std::collections::HashSet;
pub(super) const FIRST: u8 = 32; // Native family numbers remain reserved.
const FAMILY_LIMIT: usize = 16;
pub(super) const MAX_FACES: usize = 32;
pub(super) const MAX_FONT: usize = 24 << 20;
#[derive(PartialEq)]
pub(super) struct Face {
    pub(super) family: u8,
    pub(super) weight: u16,
    pub(super) italic: bool,
    pub(super) sources: Vec<String>,
}

fn face<'i>(p: &mut Parser<'i, '_>, origin: &str, names: &mut Vec<String>) -> Option<Face> {
    let mut name = String::new();
    let mut sources = Vec::new();
    let mut italic = false;
    let mut weight = 400;
    while !p.is_exhausted() {
        let _: std::result::Result<(), ParseError<'i, ()>> =
            p.parse_until_after(Delimiter::Semicolon, |value| {
                let key = value.expect_ident_cloned()?;
                value.expect_colon()?;
                if key.eq_ignore_ascii_case("font-family") {
                    let mut family = value.expect_ident_or_string()?.to_string();
                    while !value.is_exhausted() {
                        family.push(' ');
                        family.push_str(value.expect_ident()?);
                    }
                    name = family;
                } else if key.eq_ignore_ascii_case("font-style") {
                    let style = value.expect_ident()?;
                    italic = style.eq_ignore_ascii_case("italic")
                        || style.eq_ignore_ascii_case("oblique");
                } else if key.eq_ignore_ascii_case("font-weight") {
                    weight = if let Ok(n) = value.try_parse(|v| v.expect_integer()) {
                        n.clamp(1, 1000) as u16
                    } else if value.expect_ident()?.eq_ignore_ascii_case("bold") {
                        700
                    } else {
                        400
                    };
                } else if key.eq_ignore_ascii_case("src") {
                    sources.clear();
                    while !value.is_exhausted() && sources.len() < 4 {
                        // Skip local(), format(), remote URLs, data URIs and fragments.
                        let Ok(url) = value.try_parse(|v| v.expect_url()) else {
                            value.next()?;
                            continue;
                        };
                        let Some((path, fragment)) = epub::reference(origin, &url) else {
                            continue;
                        };
                        if fragment.is_empty()
                            && path.rsplit_once('.').is_some_and(|(_, ext)| {
                                ext.eq_ignore_ascii_case("ttf") || ext.eq_ignore_ascii_case("otf")
                            })
                        {
                            sources.push(path);
                        }
                    }
                }
                while value.next().is_ok() {}
                Ok(())
            });
    }
    if name.is_empty()
        || name.len() >= 128
        || name.chars().any(char::is_control)
        || sources.is_empty()
    {
        return None;
    }
    let id = {
        if let Some(index) = names.iter().position(|s| s.eq_ignore_ascii_case(&name)) {
            index
        } else {
            if names.len() >= FAMILY_LIMIT {
                return None;
            }
            names.push(name);
            names.len() - 1
        }
    };
    Some(Face {
        family: FIRST + id as u8,
        weight,
        italic,
        sources,
    })
}

pub(super) fn declarations(
    css: &str,
    origin: &str,
    names: &mut Vec<String>,
    faces: &mut Vec<Face>,
) {
    let mut input = ParserInput::new(css);
    let mut parser = Parser::new(&mut input);
    while faces.len() < MAX_FACES {
        let Ok(token) = parser.next() else { break };
        if matches!(token, Token::AtKeyword(n) if n.eq_ignore_ascii_case("font-face"))
            && matches!(parser.next(), Ok(Token::CurlyBracketBlock))
        {
            if let Ok(Some(item)) =
                parser.parse_nested_block::<_, _, ()>(|p| Ok(face(p, origin, names)))
            {
                // Repeated chapter stylesheets may redeclare the same regular
                // font dozens of times. Leave room for later weight variants
                // while retaining source order for equal-priority fallbacks.
                faces.retain(|previous| previous != &item);
                faces.push(item);
            }
        }
    }
}

// Skip obfuscated, wrapped, truncated or malformed resources. Android's
// Typeface and SVG text shapers validate glyph data after this check.
pub(super) fn sfnt(data: &[u8]) -> bool {
    if data.len() < 12 || !(data.starts_with(b"\0\x01\0\0") || data.starts_with(b"OTTO")) {
        return false;
    }
    let count = u16::from_be_bytes([data[4], data[5]]) as usize;
    let end = 12 + count * 16;
    if !(1..=256).contains(&count) || end > data.len() {
        return false;
    }
    let mut tags = HashSet::new();
    for table in data[12..end].chunks_exact(16) {
        let start = u32::from_be_bytes(table[8..12].try_into().unwrap()) as usize;
        let length = u32::from_be_bytes(table[12..16].try_into().unwrap()) as usize;
        if start < end
            || start > data.len()
            || length > data.len() - start
            || !tags.insert(&table[..4])
        {
            return false;
        }
        if length
            < match &table[..4] {
                b"cmap" => 4,
                b"maxp" | b"name" => 6,
                b"CFF " | b"CFF2" => 4,
                _ => 0,
            }
        {
            return false;
        }
        if &table[..4] == b"head"
            && (length < 54 || data[start + 12..start + 16] != [0x5f, 0x0f, 0x3c, 0xf5])
        {
            return false;
        }
    }
    [b"head", b"maxp", b"cmap", b"name"]
        .iter()
        .all(|tag| tags.contains(tag.as_slice()))
        && (tags.contains(b"CFF ".as_slice())
            || tags.contains(b"CFF2".as_slice())
            || (tags.contains(b"glyf".as_slice()) && tags.contains(b"loca".as_slice())))
}
