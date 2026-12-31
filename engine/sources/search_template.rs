//! Keep the search term out of the rule language until options have been parsed.
use super::url_script::json;
pub(crate) use super::url_script::normalize_legacy;
pub(super) use super::url_script::{address, defer_script_key, restore_query, KEY};
use super::{parse_url_options, AppError, Value};

// An object body can contain a bare placeholder. Quote it so the outer options
// parse before inserting the term. Unquoted page numbers stay numeric.
pub(super) fn options(raw: &str) -> Result<Value, AppError> {
    match parse_url_options(raw) {
        Err(_) if raw.contains(KEY) => parse_url_options(&json(raw, KEY)),
        result => result,
    }
}

pub(super) fn body(raw: String, key: &str, charset: Option<&str>, mime: Option<&str>) -> String {
    if !raw.contains(KEY) {
        return raw;
    }
    if raw.trim_start().starts_with(['{', '[']) {
        return json(&raw, key);
    }
    if raw.trim_start().starts_with('<') {
        return raw.replace(KEY, key);
    }
    if let Some(mime) = mime {
        if mime
            .split(';')
            .next()
            .unwrap_or_default()
            .trim()
            .eq_ignore_ascii_case("application/x-www-form-urlencoded")
        {
            return raw.replace(KEY, &super::encode_uri(key, charset));
        }
        return raw.replace(KEY, key);
    }
    // The default form encoder substitutes within each component after splitting.
    raw
}
