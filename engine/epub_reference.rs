// SPDX-License-Identifier: AGPL-3.0-only
// EPUB references resolve only within their own archive.
pub(super) fn reference(base: &str, href: &str) -> Option<(String, String)> {
    let href = href.trim();
    let (raw_path, raw_fragment) = href.split_once('#').unwrap_or((href, ""));
    if href.is_empty() || raw_path.contains('?') { return None; }
    let path = urlencoding::decode(raw_path).ok()?;
    let fragment = urlencoding::decode(raw_fragment).ok()?;
    if path.starts_with('/') || path.split('/').next().is_some_and(|part| part.contains(':')) ||
        path.contains('\\') || path.chars().any(char::is_control) ||
        fragment.chars().any(char::is_control) { return None; }
    if path.is_empty() { return (!base.is_empty()).then(|| (base.to_owned(), fragment.into_owned())); }
    let mut parts = Vec::new();
    if let Some((parent, _)) = base.rsplit_once('/') { parts.extend(parent.split('/')); }
    for part in path.split('/') {
        match part {
            "" | "." => (),
            ".." => { parts.pop()?; }
            part => parts.push(part),
        }
    }
    let path = parts.join("/");
    (!path.is_empty() && path.len() <= 512).then(|| (path, fragment.into_owned()))
}
