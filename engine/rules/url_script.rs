// SPDX-License-Identifier: AGPL-3.0-only
// Adapted from Legado Tauri reader-core d9f1890. See LICENSE-MIT.txt.
//! Only the rule can select code. The host supplies URL variables and an
//! evaluator, then encodes the keyword once it knows the request charset.
use encoding_rs::Encoding;
use regex::Regex;
use serde_json::Value;
use std::borrow::Cow;
use std::{fmt::Write, sync::LazyLock};
const LIMIT: usize = 1024 * 1024;

fn substitute(template: &str, value: &str) -> anyhow::Result<String> {
    let uses = template.matches("@result").count();
    anyhow::ensure!(
        template
            .len()
            .saturating_add(value.len().saturating_mul(uses))
            <= LIMIT,
        "URL substitution too long"
    );
    Ok(template.replace("@result", value))
}

pub(super) fn eval_url_js_segments(
    rule: &str,
    mut eval: impl FnMut(&str, &str) -> anyhow::Result<String>,
) -> anyhow::Result<String> {
    static PATTERN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?is)<js>(.*?)</js>|@js:([\w\W]*)").unwrap());
    if !PATTERN.is_match(rule) {
        return Ok(rule.to_string());
    }

    let mut result = rule.to_string();
    let mut start = 0usize;
    for (index, captures) in PATTERN.captures_iter(rule).enumerate() {
        anyhow::ensure!(index < 1024, "too many URL expressions");
        let Some(matched) = captures.get(0) else {
            continue;
        };
        if matched.start() > start {
            let prefix = rule[start..matched.start()].trim();
            if !prefix.is_empty() {
                result = substitute(prefix, &result)?;
            }
        }
        let script = captures
            .get(2)
            .or_else(|| captures.get(1))
            .map(|m| m.as_str())
            .unwrap_or_default();
        result = eval(script, &result)?;
        anyhow::ensure!(result.len() <= LIMIT, "URL expression too long");
        start = matched.end();
        if captures.get(2).is_some() {
            return Ok(result);
        }
    }
    if rule.len() > start {
        let suffix = rule[start..].trim();
        if !suffix.is_empty() {
            result = substitute(suffix, &result)?;
        }
    }
    Ok(result)
}

pub(super) fn replace_inline_js(
    rule: &str,
    page: i32,
    mut eval: impl FnMut(&str, &str) -> anyhow::Result<String>,
) -> anyhow::Result<String> {
    static PATTERN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?s)\{\{(.*?)\}\}|\{(key|page)\}").unwrap());
    let mut output = String::with_capacity(rule.len());
    let mut last = 0usize;
    for (index, captures) in PATTERN.captures_iter(rule).enumerate() {
        anyhow::ensure!(index < 1024, "too many URL expressions");
        let Some(matched) = captures.get(0) else {
            continue;
        };
        output.push_str(&rule[last..matched.start()]);
        let script = captures
            .get(1)
            .or_else(|| captures.get(2))
            .map(|m| m.as_str())
            .unwrap_or_default();
        match script.trim() {
            "key" => output.push_str("{{key}}"),
            "page" => {
                let _ = write!(output, "{page}");
            }
            _ => output.push_str(&eval(script, "")?),
        }
        anyhow::ensure!(output.len() <= LIMIT, "URL template too long");
        last = matched.end();
    }
    output.push_str(&rule[last..]);
    Ok(output)
}

pub(super) fn replace_page_choices(rule: &str, page: i32) -> String {
    static PATTERN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"<(.*?)>").unwrap());
    PATTERN
        .replace_all(rule, |captures: &regex::Captures| {
            let pages = captures
                .get(1)
                .map(|m| m.as_str())
                .unwrap_or_default()
                .split(',')
                .map(str::trim)
                .collect::<Vec<_>>();
            if pages.is_empty() {
                return String::new();
            }
            let idx = page.saturating_sub(1) as usize;
            pages
                .get(idx)
                .or_else(|| pages.last())
                .copied()
                .unwrap_or_default()
                .to_string()
        })
        .into_owned()
}

pub(crate) fn split_url_options(rule: &str) -> (&str, Option<&str>) {
    for (idx, ch) in rule.char_indices() {
        if ch != ',' {
            continue;
        }
        let after = &rule[idx + ch.len_utf8()..];
        let trimmed = after.trim_start();
        if trimmed.starts_with('{') && !trimmed.starts_with("{{") {
            let option_start = rule.len() - trimmed.len();
            return (rule[..idx].trim_end(), Some(&rule[option_start..]));
        }
    }
    (rule, None)
}

// Some scripts concatenate the literal search term into a query, leaving
// page templates for the next pass. Defer only complete, unchanged values
// until address() knows the charset. Never re-run the source's script.
pub(super) fn defer_script_key(rule: &mut String, key: &str) {
    if !key.contains(['&', '#', '%', '+', '{', '<']) {
        return;
    }
    let (address, _) = split_url_options(rule);
    let Some((prefix, _)) = address.split_once('?') else {
        return;
    };
    if prefix.contains('#') || prefix.starts_with("data:") {
        return;
    }
    let mut cursor = prefix.len() + 1;
    let mut end = address.len();
    while let Some(offset) = rule[cursor..end].find(['=', '&', '#']) {
        cursor += offset + 1;
        match rule.as_bytes()[cursor - 1] {
            b'#' => break,
            b'&' => continue,
            _ => (),
        }
        if rule[cursor..end]
            .strip_prefix(key)
            .is_some_and(|tail| tail.is_empty() || tail.starts_with(['&', '#']))
        {
            rule.replace_range(cursor..cursor + key.len(), KEY);
            end = end - key.len() + KEY.len();
            cursor += KEY.len();
        }
        // Skip any '=' inside this value. Stop at a real fragment.
        let Some(next) = rule[cursor..end].find(['&', '#']) else {
            break;
        };
        cursor += next;
    }
}

pub(super) const KEY: &str = "{{key}}";

// Old imports saved e.g. "?{{key}}={{key}}". Only repair exact repeated
// pairs in a search query at request time. Never rewrite the stored source.
pub(super) fn restore_query(rule: &str) -> Option<String> {
    if !rule.contains("}}={{") {
        return None;
    }
    let (address, _) = split_url_options(rule);
    let (path, query) = address.split_once('?')?;
    let query = query.split('#').next()?;
    let fields = query
        .split('&')
        .map(|field| match field {
            "{{key}}={{key}}" => "searchKey={{key}}",
            "{{page}}={{page}}" => "searchPage={{page}}",
            _ => field,
        })
        .collect::<Vec<_>>()
        .join("&");
    let suffix = &rule[path.len() + 1 + query.len()..];
    (fields != query).then(|| format!("{path}?{fields}{suffix}"))
}

// Legacy placeholders appear as values in URLs and form bodies. Skip expressions,
// parameter names, longer identifiers and JSON field names.
pub(crate) fn normalize_legacy(rule: &str) -> Cow<'_, str> {
    if !rule.contains("searchKey") && !rule.contains("searchPage") {
        return Cow::Borrowed(rule);
    }
    static TOKENS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?s)\{\{.*?\}\}|\bsearch(?:Key|Page)\b").unwrap());
    let mut out = String::new();
    let mut start = 0;
    for token in TOKENS.find_iter(rule) {
        let name = token.as_str();
        if name.starts_with("{{") {
            continue;
        }
        let before = rule[..token.start()].trim_end();
        let after = rule[token.end()..].trim_start();
        if !(before.is_empty() || before.ends_with(['=', '/'])) || after.starts_with(['=', ':']) {
            continue;
        }
        out.push_str(&rule[start..token.start()]);
        out.push_str(match name {
            "searchKey" => KEY,
            _ => "{{page}}",
        });
        start = token.end();
    }
    if start == 0 {
        return Cow::Borrowed(rule);
    }
    out.push_str(&rule[start..]);
    Cow::Owned(out)
}

pub(super) fn address<'a>(raw: &'a str, key: &str, charset: Option<&str>) -> Cow<'a, str> {
    if !raw.contains(KEY) {
        return Cow::Borrowed(raw);
    }
    let encoding = charset
        .and_then(|s| Encoding::for_label_no_replacement(s.trim().as_bytes()))
        .unwrap_or(encoding_rs::UTF_8);
    let bytes = encoded_bytes(key, encoding);
    Cow::Owned(raw.replace(KEY, &urlencoding::encode_binary(&bytes)))
}

// JSON bodies can be nested objects or verbatim JSON strings. Preserve original
// whitespace and escaping, including when an explicit content type is supplied.
pub(super) fn json(raw: &str, key: &str) -> String {
    static TOKENS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#""(?:[^"\\]|\\[\s\S])*"|\{\{key\}\}"#).unwrap());
    let quoted = Value::String(key.to_owned()).to_string();
    TOKENS
        .replace_all(raw, |token: &regex::Captures<'_>| {
            if &token[0] == KEY {
                quoted.clone()
            } else {
                token[0].replace(KEY, &quoted[1..quoted.len() - 1])
            }
        })
        .into_owned()
}

pub(super) fn encoded_bytes<'a>(
    value: &'a str,
    encoding: &'static Encoding,
) -> std::borrow::Cow<'a, [u8]> {
    let (bytes, _, unmappable) = encoding.encode(value);
    if !unmappable {
        return bytes;
    }
    // Java's URL encoder substitutes '?' outside the target charset.
    let mut output = Vec::with_capacity(value.len());
    for ch in value.chars() {
        let mut utf8 = [0; 4];
        let (bytes, _, unmappable) = encoding.encode(ch.encode_utf8(&mut utf8));
        output.extend_from_slice(if unmappable { b"?" } else { &bytes });
    }
    output.into()
}

// A few sources concatenate a literal address, one JSON identifier and
// a literal request decorator. Reconstruct the program from the installed
// template. A scraped URL can supply only the identifier, never JS.
fn detail_request<'a>(rule: &'a str, link: &'a str) -> Option<(&'a str, &'a str)> {
    if link.len() > 4096 || rule.len() > 8192 {
        return None;
    }
    let expr = rule
        .trim()
        .strip_prefix("@js:")
        .or_else(|| rule.trim().strip_prefix("<js>")?.strip_suffix("</js>"))?
        .trim()
        .trim_end_matches(';')
        .trim();
    let quote = expr.chars().next().filter(|c| matches!(c, '\'' | '"'))?;
    let (prefix, rest) = expr.strip_prefix(quote)?.split_once(quote)?;
    // Accept the two equivalent, single-ID spellings. All code still
    // originates from this installed, closed literal, never a response.
    let (prefix, name, suffix) = if rest.trim().is_empty() {
        let (base, args) = prefix.split_once("{{$.")?;
        let (key, decoration) = args.split_once("}}")?;
        if base.contains("{{") || decoration.contains("{{") {
            return None;
        }
        (base, key, decoration)
    } else {
        let (field, suffix) = rest.trim().strip_prefix('+')?.trim().split_once('+')?;
        let arg = field
            .trim()
            .strip_prefix("result.get(")?
            .strip_suffix(')')?
            .trim();
        let name = arg
            .strip_prefix('"')
            .and_then(|s| s.strip_suffix('"'))
            .or_else(|| arg.strip_prefix('\'')?.strip_suffix('\''))?;
        let suffix = suffix.trim().strip_prefix(quote)?.strip_suffix(quote)?;
        (prefix, name, suffix)
    };
    let code = suffix.strip_prefix("@js:")?;
    let address = link.strip_suffix(suffix)?;
    let id = address.strip_prefix(prefix)?;
    if name.is_empty()
        || !name.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
        || code.is_empty()
        || code.contains([quote, '\\', '\r', '\n'])
        || id.len() > 256
        || matches!(id, "" | "." | "..")
        || !id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._~-".contains(&c))
    {
        return None;
    }
    let original = url::Url::parse(prefix).ok()?;
    if !matches!(original.scheme(), "http" | "https")
        || original.fragment().is_some()
        || original.origin() != url::Url::parse(address).ok()?.origin()
    {
        return None;
    }
    Some((address, code))
}

pub(super) fn decorate_detail(
    template: &str,
    link: &str,
    mut eval: impl FnMut(&str, &str) -> anyhow::Result<String>,
) -> anyhow::Result<String> {
    let (address, code) = detail_request(template, link)
        .ok_or_else(|| anyhow::anyhow!("unrecognized detail template"))?;
    let resolved = eval(code, address)?;
    anyhow::ensure!(resolved.len() <= 65536);
    let target = split_url_options(&resolved).0;
    anyhow::ensure!(!target.contains("@js:") && !target.contains("<js>") && !target.contains("{{"));
    let url = url::Url::parse(target)?;
    anyhow::ensure!(
        url.origin() == url::Url::parse(address)?.origin()
            && url.username().is_empty()
            && url.password().is_none()
    );
    Ok(resolved)
}
