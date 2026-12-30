// Legado Tauri d9f1890 (MIT, see LICENSE-MIT.txt), adapted in Legado plus for Kindle and Android.
use super::rule_analyzer::{combine_list_parts, combine_rule_parts};
use serde_json::Value;
use std::borrow::Cow;
use std::sync::LazyLock;

pub fn jsonpath_query(value: &Value, rule: &str) -> Vec<Value> {
    jsonpath_rows(value, rule)
        .into_iter()
        .map(Cow::into_owned)
        .collect()
}

// Only a rendered template needs owned data. Keep search and catalog rows
// borrowed while the parsed response is alive, including large nested arrays.
pub(super) fn jsonpath_rows<'a>(value: &'a Value, rule: &str) -> Vec<Cow<'a, Value>> {
    combine_rule_parts(rule, &["&&", "||", "%%"], |part| query_path(value, part))
}

pub(super) fn jsonpath_text(value: &Value, rule: &str) -> Option<String> {
    let text = combine_rule_parts(rule, &["&&", "||"], |part| {
        query_path(value, part)
            .into_iter()
            .filter_map(|item| value_to_string(&item))
            .filter(|text| !text.is_empty())
            .collect()
    });
    (!text.is_empty()).then(|| text.join("\n"))
}

// Resolve each branch relative to its current row or initialization scope.
// Preserve literal keys such as "author.name" before walking a dotted path.
fn select_branch<'a>(value: &'a Value, path: &str) -> Vec<&'a Value> {
    if path.is_empty() {
        return Vec::new();
    }
    if path.starts_with('$') {
        return jsonpath_lib::select(value, path).unwrap_or_default();
    }
    if let Some(field) = value.get(path) {
        return vec![field];
    }
    // Plain object fields dominate long catalogs. Avoid compiling a JSONPath
    // for each missing field or each component of a simple nested name.
    if path.split('.').all(|key| {
        !key.is_empty()
            && key
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-'))
    }) {
        return path
            .split('.')
            .try_fold(value, |v, key| v.get(key))
            .into_iter()
            .collect();
    }
    let prefix = if path.starts_with(['[', '.']) {
        "$"
    } else {
        "$."
    };
    jsonpath_lib::select(value, &format!("{prefix}{path}")).unwrap_or_default()
}

fn strip_prefix(rule: &str) -> &str {
    let rule = rule.trim();
    match rule.split_at_checked(6) {
        Some((prefix, path)) if prefix.eq_ignore_ascii_case("@json:") => path.trim(),
        _ => rule,
    }
}

// Initialization and java.getElement keep array-valued matches intact.
pub(super) fn select_elements<'a>(value: &'a Value, rule: &str) -> Vec<&'a Value> {
    combine_list_parts(rule, |part| select_branch(value, strip_prefix(part)))
}

fn query_path<'a>(value: &'a Value, rule: &str) -> Vec<Cow<'a, Value>> {
    let path = strip_prefix(rule);
    if let Some(rendered) = render_embedded_paths(value, path) {
        return vec![Cow::Owned(Value::String(rendered))];
    }
    select_branch(value, path)
        .into_iter()
        .flat_map(|item| match item {
            Value::Array(items) => items.as_slice(),
            other => std::slice::from_ref(other),
        })
        .map(Cow::Borrowed)
        .collect()
}

pub fn jsonpath_first_string(value: &Value, rule: &str) -> Option<String> {
    let res = jsonpath_rows(value, rule);
    res.first().and_then(|v| value_to_string(v))
}

pub fn value_to_string(v: &Value) -> Option<String> {
    match v {
        Value::Null => None,
        Value::String(s) => Some(s.clone()),
        Value::Number(n) => Some(n.to_string()),
        Value::Bool(b) => Some(b.to_string()),
        Value::Array(items) => Some(
            items
                .iter()
                .filter_map(value_to_string)
                .collect::<Vec<_>>()
                .join("\n"),
        ),
        Value::Object(_) => Some(v.to_string()),
    }
}

fn render_embedded_paths(value: &Value, rule: &str) -> Option<String> {
    if !rule.contains("{$") {
        return None;
    }
    static EMBEDDED: LazyLock<regex::Regex> =
        LazyLock::new(|| regex::Regex::new(r"\{\s*(\$[^}]+)\}").unwrap());
    let mut replaced_any = false;
    let rendered = EMBEDDED
        .replace_all(rule, |captures: &regex::Captures| {
            replaced_any = true;
            let path = captures.get(1).map(|m| m.as_str()).unwrap_or_default();
            jsonpath_first_string(value, path).unwrap_or_default()
        })
        .into_owned();
    if replaced_any {
        Some(rendered)
    } else {
        Some(String::new())
    }
}
