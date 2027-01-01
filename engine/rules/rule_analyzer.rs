// Legado Tauri d9f1890 (MIT, see LICENSE-MIT.txt), adapted in Legado plus for Kindle and Android.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SplitResult {
    pub parts: Vec<String>,
    pub delimiter: Option<String>,
}

pub fn split_top_level(rule: &str, delimiters: &[&str]) -> SplitResult {
    let Some((_, delimiter)) = find_next_delimiter(rule, delimiters, 0) else {
        return SplitResult {
            parts: vec![rule.trim().to_string()],
            delimiter: None,
        };
    };

    let mut parts = Vec::new();
    let mut start = 0usize;
    let mut search_from = 0usize;
    while let Some((idx, _)) = find_next_delimiter(rule, &[delimiter], search_from) {
        parts.push(rule[start..idx].trim().to_string());
        start = idx + delimiter.len();
        search_from = start;
    }
    parts.push(rule[start..].trim().to_string());

    SplitResult {
        parts,
        delimiter: Some(delimiter.to_string()),
    }
}

pub(super) fn combine_list_parts<T>(rule: &str, select: impl FnMut(&str) -> Vec<T>) -> Vec<T> {
    combine_parts(rule, &["&&", "||", "%%"], select, true)
}

pub(super) fn combine_rule_parts<T>(
    rule: &str,
    operators: &[&str],
    select: impl FnMut(&str) -> Vec<T>,
) -> Vec<T> {
    combine_parts(rule, operators, select, false)
}

fn combine_parts<T>(
    rule: &str,
    operators: &[&str],
    mut select: impl FnMut(&str) -> Vec<T>,
    keep_empty_interleave_branches: bool,
) -> Vec<T> {
    let combo = split_top_level(rule, operators);
    // Android retains empty element groups but skips them when combining text.
    let keep_empty = keep_empty_interleave_branches && combo.delimiter.as_deref() == Some("%%");
    let mut groups = combo
        .parts
        .iter()
        .map(|part| select(part))
        .filter(|group| keep_empty || !group.is_empty());
    let Some(mut matches) = groups.next() else {
        return Vec::new();
    };

    match combo.delimiter.as_deref() {
        Some("&&") => matches.extend(groups.flatten()),
        Some("%%") => {
            // The first retained branch determines the row count.
            let mut remaining: Vec<_> = groups.map(Vec::into_iter).collect();
            let mut interleaved = Vec::new();
            for entry in matches {
                interleaved.push(entry);
                interleaved.extend(remaining.iter_mut().filter_map(Iterator::next));
            }
            matches = interleaved;
        }
        _ => {}
    }
    matches
}

pub(super) fn find_next_delimiter<'a>(
    rule: &'a str,
    delimiters: &[&'a str],
    from: usize,
) -> Option<(usize, &'a str)> {
    let mut square_depth = 0i32;
    let mut paren_depth = 0i32;
    let mut brace_depth = 0i32;
    let mut quote: Option<char> = None;
    let mut escaped = false;

    for (offset, ch) in rule.get(from..)?.char_indices() {
        let idx = from + offset;
        // A literal bracket in a script regex or a CSS selector must not
        // hide later rule delimiters. Honor escapes outside quotes too.
        if escaped {
            escaped = false;
            continue;
        }
        if let Some(active_quote) = quote {
            if ch == '\\' {
                escaped = true;
                continue;
            }
            if ch == active_quote {
                quote = None;
            }
            continue;
        }

        match ch {
            '"' | '\'' => {
                quote = Some(ch);
                continue;
            }
            '[' => square_depth += 1,
            ']' => square_depth -= 1,
            '(' => paren_depth += 1,
            ')' => paren_depth -= 1,
            '{' => brace_depth += 1,
            '}' => brace_depth -= 1,
            '\\' => {
                escaped = true;
                continue;
            }
            _ => {}
        }

        if square_depth == 0 && paren_depth == 0 && brace_depth == 0 {
            if let Some(delimiter) = delimiters.iter().find(|delimiter| {
                rule[idx..].starts_with(**delimiter)
                    && !(**delimiter == "@" && rule[idx..].starts_with("@@"))
            }) {
                return Some((idx, *delimiter));
            }
        }
    }
    None
}

/// A bare @js: consumes the tail. Tagged steps can have a selector or
/// another step after them. Quoted markers belong to the input selector.
pub(super) fn chapter_js_step(rule: &str) -> Option<(&str, &str, &str)> {
    if let Some(script) = rule.strip_prefix("js:") {
        return Some(("", script, ""));
    }

    let folded = rule.to_ascii_lowercase();
    let (start, marker) = find_next_delimiter(&folded, &["<js>", "@js:"], 0)?;
    let script_start = start + marker.len();
    let selector = rule[..start].trim();
    if marker == "@js:" {
        return Some((selector, &rule[script_start..], ""));
    }
    let end = script_start + folded[script_start..].find("</js>")?;
    Some((
        selector,
        &rule[script_start..end],
        rule[end + "</js>".len()..].trim(),
    ))
}

/// Keep hashes in selectors and string literals out of the replacement chain.
pub(super) fn split_field_replacement(rule: &str) -> (&str, Option<&str>) {
    find_next_delimiter(rule, &["##"], 0).map_or((rule.trim(), None), |(at, _)| {
        (rule[..at].trim(), Some(&rule[at..]))
    })
}

/// Pagination accepts an optional selector and exactly one terminal script.
/// A malformed wrapper must not silently truncate a chapter or a catalogue.
pub(super) fn page_link_script(rule: &str) -> Result<Option<(&str, &str)>, &'static str> {
    let rule = rule.trim();
    let folded = rule.to_ascii_lowercase();
    let (selector, script) = if let Some(script) = rule.strip_prefix("js:") {
        ("", script)
    } else if let Some((at, tag)) = find_next_delimiter(&folded, &["@js:", "<js>"], 0) {
        let start = at + tag.len();
        let script = if tag == "<js>" {
            if !folded.ends_with("</js>") {
                return Err("invalid pagination script wrapper");
            }
            &rule[start..rule.len() - "</js>".len()]
        } else {
            &rule[start..]
        };
        (rule[..at].trim(), script)
    } else {
        return Ok(None);
    };
    if script.trim().is_empty() {
        return Err("empty pagination script");
    }
    Ok(Some((selector, script)))
}

pub(crate) fn requires_webview(rule: &str) -> bool {
    const WEB: &str = "@webjs:";
    if !rule
        .as_bytes()
        .windows(WEB.len())
        .any(|part| part.eq_ignore_ascii_case(WEB.as_bytes()))
    {
        return false;
    }
    let lower = rule.to_ascii_lowercase();
    let mut remaining = lower.as_str();
    while let Some((at, tag)) = find_next_delimiter(remaining, &[WEB, "@js:", "<js>"], 0) {
        let tail = &remaining[at + tag.len()..];
        match tag {
            WEB => return tail.chars().take(5).count() == 5,
            "@js:" => return false,
            _ => {
                let Some((_, after)) = tail.split_once("</js>") else {
                    return false;
                };
                remaining = after;
            }
        }
    }
    false
}

#[derive(Debug, Clone, PartialEq)]
pub(super) enum ParseMode {
    Css,      // CSS selector
    XPath,    // XPath expression
    JsonPath, // JSONPath expression
    Regex,    // Regex pattern
    Js,       // JavaScript
}

/// Detect the parsing mode from the rule string
pub(super) fn detect_mode(rule: &str, content: &str) -> ParseMode {
    let rule = rule.trim();

    // Explicit mode forcing
    if super::html::explicit_css(rule).is_some() {
        return ParseMode::Css;
    }
    if super::html::explicit_xpath(rule).is_some() {
        return ParseMode::XPath;
    }
    if rule.starts_with("@json:") || rule.starts_with("@Json:") || rule.starts_with("@JSON:") {
        return ParseMode::JsonPath;
    }
    if rule.starts_with("@regex:") || rule.starts_with("@Regex:") {
        return ParseMode::Regex;
    }
    if rule.starts_with("js:") || rule.starts_with("@js:") || rule.starts_with("<js>") {
        return ParseMode::Js;
    }

    // Auto-detect from rule prefix
    if rule.starts_with('/') || rule.starts_with("./") {
        return ParseMode::XPath;
    }
    if rule.starts_with("$.") || rule.starts_with("$[") {
        return ParseMode::JsonPath;
    }
    if rule.starts_with(':') {
        return ParseMode::Regex;
    }

    // Auto-detect from content
    let content_trimmed = content.trim();
    if content_trimmed.starts_with('{') || content_trimmed.starts_with('[') {
        // Try to parse as JSON
        if serde_json::from_str::<serde_json::Value>(content_trimmed).is_ok() {
            return ParseMode::JsonPath;
        }
    }

    // Default to CSS
    ParseMode::Css
}

pub(super) fn strip_mode_prefix(rule: &str) -> &str {
    let rule = rule.trim();
    if let Some(rest) = rule
        .strip_prefix("<js>")
        .and_then(|s| s.strip_suffix("</js>"))
    {
        return rest;
    }
    for prefix in [
        "@css:", "@CSS:", "@xpath:", "@XPath:", "@XPATH:", "@json:", "@Json:", "@JSON:", "@regex:",
        "@Regex:", "@js:", "js:",
    ] {
        if let Some(rest) = rule.strip_prefix(prefix) {
            return rest;
        }
    }
    rule
}

/// Parse a Legado field binding list, retaining commas inside quoted
/// selectors, JSON paths, attribute selectors and nested expressions.
pub(super) fn field_assignments(input: &str, limit: usize) -> Option<Vec<(String, String)>> {
    fn atom(raw: &str) -> Option<String> {
        let raw = raw.trim();
        if raw.starts_with('"') {
            if raw.contains(['\n', '\r', '\t']) {
                let escaped = raw.replace('\n', "\\n").replace('\r', "\\r").replace('\t', "\\t");
                return serde_json::from_str(&escaped).ok();
            }
            return serde_json::from_str(raw).ok();
        }
        if raw.starts_with('\'') {
            return Some(raw.strip_prefix('\'')?.strip_suffix('\'')?.replace("\\'", "'"));
        }
        Some(raw.to_string())
    }
    let parts = split_top_level(input, &[","]);
    if parts.parts.len() > limit { return None; }
    parts.parts.iter().filter(|part| !part.is_empty()).map(|part| {
        let (at, _) = find_next_delimiter(part, &[":"], 0)?;
        Some((atom(&part[..at])?, atom(&part[at + 1..])?))
    }).collect()
}

// Recognize only literal selector arguments and @get slots in quoted
// strings. The replacement program depends on the *rule*, never on book
// data. A quote, backslash or script marker in a field stays an ordinary
// JS value, including when the field occurs inside a URL in a string.
pub(super) fn script_fields(rule: &str) -> std::borrow::Cow<'_, str> {
    use std::{borrow::Cow, sync::LazyLock};
    if !rule.contains("{{$") && !rule.contains("@get:{") {
        return Cow::Borrowed(rule);
    }
    static VALUE: LazyLock<regex::Regex> = LazyLock::new(|| regex::Regex::new(
        r#"^(\{\{(\$[.\w\[\]-]+)\}\}|@get:\{([\w.-]+)\})"#
    ).unwrap());
    let mut out=String::new();
    let mut offset=0;
    let mut in_string=None;
    let mut escaped=false;
    for (i,ch) in rule.char_indices() {
        if i<offset {continue;}
        if escaped {escaped=false; continue;}
        if ch=='\\' {escaped=true; continue;}
        match in_string {
            None if matches!(ch,'\''|'"') => in_string=Some(ch),
            Some(q) if ch==q => in_string=None,
            Some(q) if matches!(ch,'{'|'@') => {
                let Some(m)=VALUE.captures(&rule[i..]) else {continue};
                out.push_str(&rule[offset..i]);
                out.push(q);
                if let Some(key)=m.get(2) {
                    out.push_str("+java.getString('");
                    out.push_str(key.as_str());
                } else {
                    out.push_str("+book.getVariable('");
                    out.push_str(&m[3]);
                }
                out.push_str("')+");
                out.push(q);
                offset=i+m[0].len();
            }
            _ => {}
        }
    }
    if offset==0 { return Cow::Borrowed(rule) }
    out.push_str(&rule[offset..]);
    Cow::Owned(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn split_ignores_delimiters_inside_attribute_selector() {
        let result = split_top_level(r#"div[a="x&&y"]&&span"#, &["&&", "||", "%%"]);

        assert_eq!(result.delimiter.as_deref(), Some("&&"));
        assert_eq!(result.parts, vec![r#"div[a="x&&y"]"#, "span"]);
    }
}
