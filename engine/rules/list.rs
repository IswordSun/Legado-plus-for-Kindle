// SPDX-License-Identifier: AGPL-3.0-only
// Search and catalogue list rules alternate selectors with JS. Only the
// authored rule may supply steps. A downloaded string always stays data.
use super::{html, jsonpath, rule_analyzer, RowDocument};
use rule_analyzer::{chapter_js_step, detect_mode, strip_mode_prefix, ParseMode};
use serde_json::Value;

pub(crate) enum ListOutput {
    Rows(RowDocument, Vec<ego_tree::NodeId>),
    Text(String),
}

pub(crate) enum ListInput<'a> {
    Text(&'a str),
    Json(&'a str),
    Nodes(&'a RowDocument, Vec<ego_tree::NodeId>),
}

fn parse_js_output_items(output: &str) -> Option<Vec<Value>> {
    let value = serde_json::from_str::<Value>(output.trim()).ok()?;
    match value {
        Value::Array(mut items) => {
            // Some script hosts return one serialized map per result row.
            // Unwrap at most once. Keep scalars, URLs and arbitrary text intact.
            for row in &mut items {
                if let Value::String(s) = row {
                    if s.trim_start().starts_with('{') {
                        if let Ok(map @ Value::Object(_)) = serde_json::from_str(s) {
                            *row = map;
                        }
                    }
                }
            }
            Some(items)
        }
        Value::Object(_) => Some(vec![value]),
        _ => None,
    }
}

pub(crate) enum Scope<'a> {
    Page,
    Html(&'a RowDocument),
    Json(&'a Value),
}

pub(crate) enum Rows {
    Nodes(RowDocument, Vec<ego_tree::NodeId>),
    Data(Vec<Value>),
    XPath(String, String),
}

/// Page rules operate on all matching links, not the first scalar field.
/// Both adapters apply replacements before passing the list to a script.
pub(crate) fn json_links(value: &Value, selector: &str) -> Vec<String> {
    jsonpath::jsonpath_rows(value, selector)
        .into_iter()
        .filter_map(|value| value.as_str().map(str::to_owned))
        .collect()
}

pub(crate) fn page_links(body: &str, selector: &str) -> Vec<String> {
    let stripped = strip_mode_prefix(selector);
    match detect_mode(selector, body) {
        ParseMode::JsonPath => serde_json::from_str::<Value>(body)
            .map(|value| json_links(&value, stripped))
            .unwrap_or_default(),
        ParseMode::XPath => html::select_xpath(body, stripped),
        ParseMode::Css => html::select_text_list(&html::parse_document(body), selector),
        _ => html::select_text_list(&html::parse_document(body), stripped),
    }
}

pub(super) fn select(
    initial: Scope<'_>,
    mut rule: &str,
    source: &str,
    mut eval: impl FnMut(&str, ListInput<'_>, bool) -> anyhow::Result<ListOutput>,
) -> anyhow::Result<Rows> {
    // Each iteration consumes a script from rule. Do not recurse on input
    // supplied by a book source or retain every intermediate document.
    let mut transformed: Option<String> = None;
    loop {
        let step = chapter_js_step(rule);
        let selector = step.map_or(rule, |(s, _, _)| s).trim();
        let input = transformed.as_deref().unwrap_or(source);
        let scope = if transformed.is_some() {
            &Scope::Page
        } else {
            &initial
        };
        let page;
        let data;
        let json;
        let selected = if step.is_some() && selector.is_empty() {
            ListInput::Text(input)
        } else {
            let scope = match scope {
                Scope::Page if selector.is_empty() => {
                    if let Some(items) = parse_js_output_items(input) {
                        return Ok(Rows::Data(items));
                    }
                    page = RowDocument::new(html::parse_document(input), input.len());
                    Scope::Html(&page)
                }
                Scope::Page => match detect_mode(selector, input) {
                    ParseMode::JsonPath => {
                        data = serde_json::from_str(input).map_err(|_| {
                            anyhow::anyhow!("JS Exception: expected JSON list input")
                        })?;
                        Scope::Json(&data)
                    }
                    ParseMode::XPath if step.is_none() => {
                        return Ok(Rows::XPath(input.to_owned(), selector.to_owned()));
                    }
                    ParseMode::XPath | ParseMode::Regex | ParseMode::Js => {
                        anyhow::bail!("JS Exception: unsupported list selector");
                    }
                    ParseMode::Css => {
                        page = RowDocument::new(html::parse_document(input), input.len());
                        Scope::Html(&page)
                    }
                },
                Scope::Html(doc) => Scope::Html(doc),
                Scope::Json(value) => Scope::Json(value),
            };
            match scope {
                Scope::Html(doc) => {
                    let sel = if selector.is_empty() {
                        "@css:body > *"
                    } else {
                        selector
                    };
                    let ids = html::select_list(doc, sel)
                        .into_iter()
                        .map(|el| el.id())
                        .collect();
                    if step.is_none() {
                        return Ok(Rows::Nodes(doc.clone(), ids));
                    }
                    ListInput::Nodes(doc, ids)
                }
                Scope::Json(value) => {
                    let path = strip_mode_prefix(selector);
                    if step.is_none() {
                        return Ok(Rows::Data(jsonpath::jsonpath_query(value, path)));
                    }
                    json = serde_json::to_string(&jsonpath::jsonpath_rows(value, path))?;
                    ListInput::Json(&json)
                }
                Scope::Page => unreachable!(),
            }
        };
        let (_, script, tail) = step.expect("a terminal selector already returned its rows");
        let result = eval(script, selected, tail.is_empty())?;
        match result {
            ListOutput::Rows(doc, ids) => return Ok(Rows::Nodes(doc, ids)),
            ListOutput::Text(text) => transformed = Some(text),
        }
        rule = tail;
    }
}
