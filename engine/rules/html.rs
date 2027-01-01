// Legado Tauri d9f1890 (MIT, see LICENSE-MIT.txt), adapted in Legado plus for Kindle and Android.
#[path = "../jsoup.rs"]
mod jsoup;

use scraper::{ElementRef, Html, Selector};
use std::collections::HashSet;
use std::fmt::{self, Write};
use sxd_document::dom::{ChildOfElement, Element};
use sxd_xpath::{nodeset::Node as XPathNode, Value as XPathValue};

use super::rule_analyzer::{
    combine_list_parts, combine_rule_parts, find_next_delimiter, split_top_level,
};

#[derive(Clone, Debug, PartialEq)]
enum SelectorBase {
    Css(String),
    Children,
    Text(String),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum IndexMode {
    Select,
    Exclude,
}

#[derive(Clone, Debug, PartialEq)]
enum IndexItem {
    Single(i32),
    Range {
        start: Option<i32>,
        end: Option<i32>,
        step: i32,
    },
}

#[derive(Clone, Debug, PartialEq)]
struct ParsedSelector {
    base: SelectorBase,
    explicit_index: bool,
    index_mode: IndexMode,
    index_items: Vec<IndexItem>,
}

pub fn parse_document(html: &str) -> Html {
    Html::parse_document(html)
}

/// Convert Legado selector format to CSS selector
/// Legado formats:
/// - class.xxx yyy zzz → .xxx.yyy.zzz (multiple classes on one element)
/// - class.xxx or .xxx → .xxx
/// - tag.xxx → xxx (tag name)
/// - id.xxx or #xxx → #xxx
/// - tag.xxx@tag.yyy → nested selectors (split by @)
fn legado_to_css(selector: &str) -> String {
    let selector = selector.trim();

    // Handle special "class." prefix - multiple classes separated by space
    if selector.starts_with("class.") {
        let rest = &selector[6..];
        let classes: Vec<&str> = rest.split_whitespace().collect();
        if classes.len() > 1 {
            return format!(".{}", classes.join("."));
        } else {
            return format!(".{}", rest.trim());
        }
    }

    // Handle id. prefix
    if selector.starts_with("id.") {
        return format!("#{}", &selector[3..]);
    }

    // Handle tag. prefix
    if selector.starts_with("tag.") {
        return selector[4..].to_string();
    }

    // Only "class." joins class names. In bare CSS, whitespace is a descendant combinator.
    selector.to_owned()
}

fn parse_selector_with_index(selector: &str) -> ParsedSelector {
    let selector = selector.trim();

    if let Some((base, index_mode, index_items)) = parse_bracket_index_spec(selector) {
        return ParsedSelector {
            base: parse_selector_base(base),
            explicit_index: true,
            index_mode,
            index_items,
        };
    }

    if let Some((base, index_mode, index_items)) = parse_legacy_index_spec(selector) {
        return ParsedSelector {
            base: parse_selector_base(base),
            explicit_index: true,
            index_mode,
            index_items,
        };
    }

    ParsedSelector {
        base: parse_selector_base(selector),
        explicit_index: false,
        index_mode: IndexMode::Select,
        index_items: Vec::new(),
    }
}

fn parse_selector_base(selector: &str) -> SelectorBase {
    let selector = selector.trim();
    if selector.is_empty() || selector == "children" {
        return SelectorBase::Children;
    }
    if let Some(text) = selector.strip_prefix("text.") {
        return SelectorBase::Text(text.trim().to_string());
    }
    SelectorBase::Css(legado_to_css(selector))
}

fn parse_bracket_index_spec(selector: &str) -> Option<(&str, IndexMode, Vec<IndexItem>)> {
    let selector = selector.trim();
    if !selector.ends_with(']') {
        return None;
    }
    let start = selector.rfind('[')?;
    let base = selector[..start].trim();
    let mut inner = selector[start + 1..selector.len() - 1].trim();
    let index_mode = if let Some(rest) = inner.strip_prefix('!') {
        inner = rest.trim();
        IndexMode::Exclude
    } else {
        IndexMode::Select
    };

    let mut items = Vec::new();
    if !inner.is_empty() {
        for part in inner.split(',') {
            let part = part.trim();
            if part.is_empty() {
                continue;
            }
            if let Some(item) = parse_bracket_index_item(part) {
                items.push(item);
            } else {
                return None;
            }
        }
    }

    Some((base, index_mode, items))
}

fn parse_bracket_index_item(part: &str) -> Option<IndexItem> {
    if part.contains(':') {
        let segments: Vec<&str> = part.split(':').collect();
        if segments.len() < 2 || segments.len() > 3 {
            return None;
        }
        let start = parse_optional_i32(segments[0])?;
        let end = parse_optional_i32(segments[1])?;
        let step = match segments.get(2) {
            Some(value) => parse_optional_i32(value)?.unwrap_or(1),
            None => 1,
        };
        return Some(IndexItem::Range { start, end, step });
    }

    Some(IndexItem::Single(part.parse().ok()?))
}

fn parse_optional_i32(part: &str) -> Option<Option<i32>> {
    let part = part.trim();
    if part.is_empty() {
        return Some(None);
    }
    Some(Some(part.parse().ok()?))
}

fn parse_legacy_index_spec(selector: &str) -> Option<(&str, IndexMode, Vec<IndexItem>)> {
    for (delimiter, index_mode) in [('!', IndexMode::Exclude), ('.', IndexMode::Select)] {
        let Some(pos) = selector.rfind(delimiter) else {
            continue;
        };
        let base = selector[..pos].trim();
        let tail = selector[pos + 1..].trim();
        if tail.is_empty() {
            continue;
        }

        let mut items = Vec::new();
        for part in tail.split(':') {
            let part = part.trim();
            if part.is_empty() {
                return None;
            }
            items.push(IndexItem::Single(part.parse().ok()?));
        }
        return Some((base, index_mode, items));
    }
    None
}

fn collect_matches<'a>(doc: &'a Html, selector: &ParsedSelector) -> Vec<ElementRef<'a>> {
    let matches = match &selector.base {
        SelectorBase::Css(css_selector) => select_css(doc, css_selector),
        SelectorBase::Children => Vec::new(),
        SelectorBase::Text(text) => select_by_text_doc(doc, text),
    };
    apply_indices(matches, selector)
}

fn collect_matches_from_element<'a>(
    el: ElementRef<'a>,
    selector: &ParsedSelector,
) -> Vec<ElementRef<'a>> {
    let matches = match &selector.base {
        SelectorBase::Css(css_selector) => select_css_in_scope(el, css_selector),
        SelectorBase::Children => child_elements(el),
        SelectorBase::Text(text) => select_by_text_from_element(el, text),
    };
    apply_indices(matches, selector)
}

fn select_css<'a>(doc: &'a Html, css_selector: &str) -> Vec<ElementRef<'a>> {
    if css_selector.contains(['=', ':']) {
        return jsoup::select(
            css_selector,
            doc.tree.nodes().filter_map(ElementRef::wrap),
            None,
        );
    }
    let sel = match Selector::parse(css_selector) {
        Ok(s) => s,
        Err(_) => return vec![],
    };
    doc.select(&sel).collect()
}

fn child_elements<'a>(el: ElementRef<'a>) -> Vec<ElementRef<'a>> {
    el.children().filter_map(ElementRef::wrap).collect()
}

fn select_by_text_doc<'a>(doc: &'a Html, needle: &str) -> Vec<ElementRef<'a>> {
    let sel = Selector::parse("*").unwrap();
    doc.select(&sel)
        .filter(|el| own_text(el).contains(needle))
        .collect()
}

fn select_by_text_from_element<'a>(el: ElementRef<'a>, needle: &str) -> Vec<ElementRef<'a>> {
    let mut matches = Vec::new();
    if own_text(&el).contains(needle) {
        matches.push(el);
    }
    if let Ok(sel) = Selector::parse("*") {
        matches.extend(
            el.select(&sel)
                .filter(|candidate| own_text(candidate).contains(needle)),
        );
    }
    matches
}

fn own_text(el: &ElementRef) -> String {
    let mut text = String::new();
    for node in el.children() {
        if let Some(text_node) = node.value().as_text() {
            text.push_str(text_node.text.trim());
        }
    }
    text
}

fn apply_indices<'a>(
    matches: Vec<ElementRef<'a>>,
    selector: &ParsedSelector,
) -> Vec<ElementRef<'a>> {
    if !selector.explicit_index {
        return matches;
    }

    let resolved = resolve_indices(matches.len(), &selector.index_items);
    if selector.index_mode == IndexMode::Exclude {
        let exclude_set: HashSet<usize> = resolved.into_iter().collect();
        return matches
            .into_iter()
            .enumerate()
            .filter(|(idx, _)| !exclude_set.contains(idx))
            .map(|(_, el)| el)
            .collect();
    }

    resolved
        .into_iter()
        .filter_map(|idx| matches.get(idx).copied())
        .collect()
}

fn resolve_indices(len: usize, items: &[IndexItem]) -> Vec<usize> {
    if len == 0 {
        return Vec::new();
    }

    let mut seen = HashSet::new();
    let mut resolved = Vec::new();
    for item in items {
        for idx in expand_index_item(len, item) {
            if seen.insert(idx) {
                resolved.push(idx);
            }
        }
    }
    resolved
}

fn expand_index_item(len: usize, item: &IndexItem) -> Vec<usize> {
    match item {
        IndexItem::Single(idx) => normalize_index(*idx, len).into_iter().collect(),
        IndexItem::Range { start, end, step } => expand_range(len, *start, *end, *step),
    }
}

fn normalize_index(index: i32, len: usize) -> Option<usize> {
    let len_i32 = len as i32;
    let resolved = if index < 0 { len_i32 + index } else { index };
    if resolved < 0 || resolved >= len_i32 {
        return None;
    }
    Some(resolved as usize)
}

fn expand_range(len: usize, start: Option<i32>, end: Option<i32>, step: i32) -> Vec<usize> {
    if len == 0 {
        return Vec::new();
    }

    let len_i32 = len as i32;
    let mut start = start.unwrap_or(0);
    let mut end = end.unwrap_or(len_i32 - 1);

    if start < 0 {
        start += len_i32;
    }
    if end < 0 {
        end += len_i32;
    }

    if (start < 0 && end < 0) || (start >= len_i32 && end >= len_i32) {
        return Vec::new();
    }

    start = start.clamp(0, len_i32 - 1);
    end = end.clamp(0, len_i32 - 1);

    let step = if step > 0 {
        step as usize
    } else if -step < len_i32 {
        (step + len_i32).max(1) as usize
    } else {
        1
    };

    let mut indices = Vec::new();
    if start <= end {
        let mut current = start as usize;
        let end = end as usize;
        while current <= end {
            indices.push(current);
            current = match current.checked_add(step) {
                Some(next) => next,
                None => break,
            };
        }
    } else {
        let mut current = start as usize;
        let end = end as usize;
        loop {
            indices.push(current);
            if current <= end || current < step {
                break;
            }
            current -= step;
        }
    }

    indices
}

pub(super) fn explicit_css(rule: &str) -> Option<&str> {
    let rule = rule.trim();
    let (prefix, body) = rule.split_at_checked(5)?;
    prefix.eq_ignore_ascii_case("@css:").then_some(body.trim())
}

fn extract_css_values<'a>(
    rule: &str,
    extract_default: impl Fn(&ElementRef<'a>) -> Option<String>,
    select: impl Fn(&str) -> Vec<ElementRef<'a>>,
) -> Vec<String> {
    combine_rule_parts(rule, &["&&", "||", "%%"], |part| {
        let part = explicit_css(part).unwrap_or(part);
        let pieces = split_top_level(part, &["@"]).parts;
        match pieces.as_slice() {
            [selector] if !selector.is_empty() => select(selector)
                .iter()
                .filter_map(&extract_default)
                .collect(),
            [selector, extractor] => select(selector)
                .iter()
                .filter_map(|element| extract_text(element, extractor))
                .collect(),
            _ => Vec::new(),
        }
    })
}

pub(super) fn select_css_in_scope<'a>(
    scope: ElementRef<'a>,
    selector: &str,
) -> Vec<ElementRef<'a>> {
    // An explicit extraction with no selector reads the element selected by the list rule.
    if selector.is_empty() {
        return vec![scope];
    }
    if selector.contains(['=', ':']) {
        return jsoup::select(
            selector,
            scope.descendants().filter_map(ElementRef::wrap),
            Some(scope),
        );
    }
    let Ok(selector) = Selector::parse(selector) else {
        return Vec::new();
    };
    // A CSS field can match the row itself as well as its descendants.
    let root = selector
        .matches_with_scope(&scope, Some(scope))
        .then_some(scope);
    root.into_iter().chain(scope.select(&selector)).collect()
}

/// Select elements with Legado rule syntax.
pub fn select_list<'a>(doc: &'a Html, rule: &str) -> Vec<ElementRef<'a>> {
    if let Some(selector) = explicit_css(rule) {
        return combine_list_parts(selector, |part| select_css(doc, part));
    }
    combine_list_parts(rule, |part| select_legacy_list(doc, part))
}

/// Keep the selected nodes themselves, including attributes and table cells.
/// Copy the union in rule order. Overlapping selectors must not multiply a
/// large subtree, and nested markup must not consume the call stack.
pub(super) fn selected_document(doc: &Html, rule: &str) -> Html {
    let mut result = Html::new_document();
    let root = result.tree.root().id();
    let matches = select_list(doc, rule);
    let multiple = matches.len() > 1;
    let mut seen = HashSet::new();
    let mut pending = Vec::new();
    for element in matches {
        pending.push((root, *element));
        while let Some((parent, node)) = pending.pop() {
            if multiple && !seen.insert(node.id()) {
                continue;
            }
            // Parent IDs are always from result, never from the source tree.
            let id = result
                .tree
                .get_mut(parent)
                .unwrap()
                .append(node.value().clone())
                .id();
            pending.extend(node.children().rev().map(|child| (id, child)));
        }
    }
    result
}

fn select_legacy_list<'a>(doc: &'a Html, rule: &str) -> Vec<ElementRef<'a>> {
    let rule = rule.trim().trim_start_matches('@');
    let selector = rule.split_once("@@").map_or(rule, |(selector, _)| selector);
    let parts = split_top_level(selector, &["@"]).parts;
    select_path(doc, &parts)
}

fn select_path<'a>(doc: &'a Html, parts: &[String]) -> Vec<ElementRef<'a>> {
    let Some((first, rest)) = parts.split_first() else {
        return Vec::new();
    };
    let mut matches = collect_matches(doc, &parse_selector_with_index(first));
    for part in rest {
        let selector = parse_selector_with_index(part);
        matches = matches
            .into_iter()
            .flat_map(|scope| collect_matches_from_element(scope, &selector))
            .collect();
    }
    matches
}

/// Extract text from element with various Legado extractors
pub fn extract_text(el: &ElementRef, extractor: &str) -> Option<String> {
    let extractor = extractor.trim();

    match extractor {
        "textNodes" | "@textNodes" | "ownText" | "@ownText" if is_data_element(*el) => None,
        "text" | "@text" => visible_element_text(*el),
        "textNodes" | "@textNodes" => {
            let text = el
                .children()
                .filter_map(|child| child.value().as_text())
                .map(|node| normalize_text_node(&node.text))
                .filter(|text| !text.is_empty())
                .collect::<Vec<_>>()
                .join("\n");
            (!text.is_empty()).then_some(text)
        }
        "ownText" | "@ownText" => {
            let mut own_text = String::new();
            for node in el.children() {
                if let Some(text_node) = node.value().as_text() {
                    own_text.push_str(text_node.text.trim());
                    own_text.push(' ');
                }
            }
            let text = own_text.trim().to_string();
            if text.is_empty() {
                None
            } else {
                Some(text)
            }
        }
        "html" | "@html" => Some(el.html()),
        "all" | "@all" => Some(el.html()),
        _ => {
            let attribute = parse_attr_extractor(extractor)
                .unwrap_or_else(|| extractor.strip_prefix('@').unwrap_or(extractor));
            el.value()
                .attr(attribute)
                .filter(|value| !value.trim().is_empty())
                .map(str::to_owned)
        }
    }
}

fn parse_attr_extractor(extractor: &str) -> Option<&str> {
    let extractor = extractor.trim();
    let extractor = extractor.strip_prefix('@').unwrap_or(extractor);
    extractor
        .strip_prefix("attr[")
        .and_then(|s| s.strip_suffix(']'))
        .filter(|s| !s.is_empty())
}

fn visible_element_text(el: ElementRef<'_>) -> Option<String> {
    let mut output = String::new();
    let mut stack = vec![(*el, false)];
    while let Some((node, end_boundary)) = stack.pop() {
        if end_boundary {
            append_text_space(&mut output);
        } else if let Some(text) = node.value().as_text() {
            // Keep preformatted source text, including whitespace inside inline descendants.
            let preserve = node
                .ancestors()
                .take(6)
                .filter_map(ElementRef::wrap)
                .any(|parent| {
                    matches!(
                        parent.value().name(),
                        "pre" | "plaintext" | "textarea" | "title"
                    )
                });
            if preserve {
                output.push_str(&text.text);
            } else {
                append_normalized_text(&mut output, &text.text);
            }
        } else if let Some(element) = ElementRef::wrap(node) {
            let tag = element.value().name();
            if matches!(
                tag,
                "address"
                    | "article"
                    | "aside"
                    | "blockquote"
                    | "body"
                    | "br"
                    | "caption"
                    | "center"
                    | "colgroup"
                    | "dd"
                    | "details"
                    | "dialog"
                    | "div"
                    | "dl"
                    | "dt"
                    | "fieldset"
                    | "figcaption"
                    | "figure"
                    | "footer"
                    | "form"
                    | "h1"
                    | "h2"
                    | "h3"
                    | "h4"
                    | "h5"
                    | "h6"
                    | "header"
                    | "hgroup"
                    | "hr"
                    | "li"
                    | "link"
                    | "main"
                    | "menu"
                    | "meta"
                    | "nav"
                    | "ol"
                    | "p"
                    | "pre"
                    | "script"
                    | "section"
                    | "style"
                    | "table"
                    | "tbody"
                    | "td"
                    | "tfoot"
                    | "th"
                    | "thead"
                    | "tr"
                    | "ul"
            ) {
                append_text_space(&mut output);
                stack.push((node, true));
            } else if matches!(tag, "img" | "input") {
                stack.push((node, true));
            }
            if !is_data_element(element) {
                stack.extend(node.children().rev().map(|child| (child, false)));
            }
        }
    }
    let text = output.trim_matches(|c| c <= ' ');
    (!text.is_empty()).then(|| text.to_owned())
}

fn append_text_space(output: &mut String) {
    if !output.is_empty() && !output.ends_with(' ') {
        output.push(' ');
    }
}

fn append_normalized_text(output: &mut String, text: &str) {
    for c in text.chars() {
        match c {
            '\u{200b}' | '\u{ad}' => {}
            ' ' | '\t' | '\n' | '\r' | '\u{c}' | '\u{a0}' => append_text_space(output),
            _ => output.push(c),
        }
    }
}

// Each directly selected text node is normalized first, then the rule joins the
// nodes as separate paragraphs.
fn normalize_text_node(text: &str) -> String {
    let mut output = String::with_capacity(text.len());
    append_normalized_text(&mut output, text);
    if output.ends_with(' ') {
        output.pop();
    }
    output
}

/// Chapter fallback for selectors that omit an explicit text extractor.
pub(super) fn descendant_text(el: &ElementRef) -> Option<String> {
    let mut texts = Vec::new();
    collect_text_nodes(*el, &mut texts);
    (!texts.is_empty()).then(|| texts.join("\n"))
}

// Jsoup treats the contents of these raw-text elements as data, not text.
fn is_data_element(element: ElementRef) -> bool {
    let name = element.value().name();
    match element.value().name.ns.as_ref() {
        "http://www.w3.org/1999/xhtml" => matches!(
            name,
            "iframe" | "noembed" | "noframes" | "script" | "style" | "xmp"
        ),
        "http://www.w3.org/2000/svg" => name == "script",
        _ => false,
    }
}

fn collect_text_nodes(el: ElementRef, texts: &mut Vec<String>) {
    if is_data_element(el) {
        return;
    }
    for node in el.children() {
        if let Some(text_node) = node.value().as_text() {
            let text = text_node.text.trim().to_string();
            if !text.is_empty() {
                texts.push(text);
            }
        }
        if let Some(child_el) = ElementRef::wrap(node) {
            collect_text_nodes(child_el, texts);
        }
    }
}

pub fn select_text_from_element(el: &ElementRef, rule: &str) -> Option<String> {
    if let Some(rule) = explicit_css(rule) {
        return extract_css_values(
            rule,
            |element| extract_text(element, "text"),
            |part| select_css_in_scope(*el, part),
        )
        .into_iter()
        .next();
    }
    let rule = rule.trim();
    let combo = split_top_level(rule, &["&&", "||", "%%"]);
    if let Some(operator) = combo.delimiter.as_deref() {
        let mut values = combo
            .parts
            .iter()
            .filter_map(|part| select_text_from_element(el, part))
            .filter(|value| !value.is_empty());
        if operator == "||" {
            return values.next();
        }
        let text = values.collect::<Vec<_>>().join("\n");
        return (!text.is_empty()).then_some(text);
    }

    let parts = split_top_level(rule, &["@"]).parts;
    let mut current_matches = vec![*el];

    for i in 0..parts.len() {
        let part = parts[i].trim();
        if part.is_empty() {
            continue;
        }

        if i == parts.len() - 1 {
            return current_matches
                .into_iter()
                .find_map(|current| extract_text(&current, part));
        }

        let parsed = parse_selector_with_index(part);
        let current_level = current_matches;
        let mut next_matches = Vec::new();
        for current in current_level {
            next_matches.extend(collect_matches_from_element(current, &parsed));
        }
        if next_matches.is_empty() {
            return None;
        }
        current_matches = next_matches;
    }

    current_matches
        .into_iter()
        .find_map(|current| extract_text(&current, "text"))
}

/// Select chapter paragraphs and combine rule branches in Legado order.
pub fn select_all_text(doc: &Html, rule: &str) -> Option<String> {
    let texts = if let Some(rule) = explicit_css(rule) {
        extract_css_values(rule, descendant_text, |part| select_css(doc, part))
    } else {
        combine_rule_parts(rule, &["&&", "||", "%%"], |part| {
            select_content_parts(doc, part)
        })
    };
    (!texts.is_empty()).then(|| texts.join("\n"))
}

fn select_content_parts(doc: &Html, rule: &str) -> Vec<String> {
    let parts = split_top_level(rule, &["@"]).parts;
    let Some((first, rest)) = parts.split_first() else {
        return Vec::new();
    };
    let mut roots = collect_matches(doc, &parse_selector_with_index(first));
    let Some((last, selectors)) = rest.split_last() else {
        return roots.iter().filter_map(descendant_text).collect();
    };

    for part in selectors.iter().filter(|part| !part.is_empty()) {
        let selector = parse_selector_with_index(part);
        roots = roots
            .into_iter()
            .flat_map(|root| collect_matches_from_element(root, &selector))
            .collect();
    }

    let mut texts = Vec::new();
    let terminal_selector = parse_selector_with_index(last);
    for root in roots {
        if let Some(text) = extract_text(&root, last) {
            if !text.is_empty() {
                texts.push(text);
            }
        } else {
            texts.extend(
                collect_matches_from_element(root, &terminal_selector)
                    .iter()
                    .filter_map(|element| extract_text(element, "text")),
            );
        }
    }
    texts
}

pub fn select_text(doc: &Html, rule: &str) -> Option<String> {
    select_text_list(doc, rule).into_iter().next()
}

pub fn select_text_list(doc: &Html, rule: &str) -> Vec<String> {
    // An initial @css: applies to the entire expression, including its alternatives.
    if explicit_css(rule).is_some() {
        return select_path_values(doc, rule);
    }
    combine_rule_parts(rule, &["&&", "||", "%%"], |part| {
        let part = part.strip_prefix("@@").unwrap_or(part);
        if !part.contains("@@") {
            return select_path_values(doc, part);
        }
        let chain = split_top_level(part, &["@@"]).parts;
        let Some((first, rest)) = chain.split_first() else {
            return Vec::new();
        };
        let mut values = select_path_values(doc, first);
        for next in rest {
            values = values
                .into_iter()
                .flat_map(|text| select_path_values(&Html::parse_document(&text), next))
                .collect();
        }
        values
    })
}

fn select_path_values(doc: &Html, rule: &str) -> Vec<String> {
    if let Some(rule) = explicit_css(rule) {
        return extract_css_values(
            rule,
            |element| extract_text(element, "text"),
            |part| select_css(doc, part),
        );
    }
    let parts = split_top_level(rule, &["@"]).parts;
    let (path, field) = match parts.split_last() {
        Some((field, path)) if !path.is_empty() => (path, field.as_str()),
        _ => (parts.as_slice(), "text"),
    };
    // A single pager may contain every link. Apply indices within each
    // parent, then read the field from every matching child in order.
    select_path(doc, path)
        .iter()
        .filter_map(|node| extract_text(node, field))
        .collect()
}

pub(super) fn has_xml_declaration(source: &str) -> bool {
    source
        .trim_start_matches('\u{feff}')
        .trim_start()
        .starts_with("<?xml")
}

/// Use the XML tree as-is when possible, and recover ordinary HTML with the HTML parser.
pub(super) fn parse_xpath_document(source: &str) -> Option<sxd_document::Package> {
    if let Ok(package) = sxd_document::parser::parse(source) {
        return Some(package);
    }
    if has_xml_declaration(source) {
        return None;
    }

    let html = parse_document(source);
    let package = sxd_document::Package::new();
    let document = package.as_document();
    let root = document.root();
    let mut pending = Vec::new();
    for child in html.tree.root().children() {
        if let Some(element) = ElementRef::wrap(child) {
            let target = document.create_element(element.value().name());
            root.append_child(target);
            pending.push((element, target));
        } else if let Some(comment) = child.value().as_comment() {
            root.append_child(document.create_comment(comment));
        }
    }
    while let Some((element, target)) = pending.pop() {
        for (name, value) in element.value().attrs() {
            target.set_attribute_value(name, value);
        }
        for child in element.children() {
            if let Some(element) = ElementRef::wrap(child) {
                let node = document.create_element(element.value().name());
                target.append_child(node);
                pending.push((element, node));
            } else if let Some(text) = child.value().as_text() {
                target.append_child(document.create_text(text));
            } else if let Some(comment) = child.value().as_comment() {
                target.append_child(document.create_comment(comment));
            }
        }
    }
    Some(package)
}

pub(super) fn explicit_xpath(rule: &str) -> Option<&str> {
    let (prefix, expression) = rule.trim().split_at_checked(7)?;
    prefix
        .eq_ignore_ascii_case("@xpath:")
        .then_some(expression.trim())
}

fn with_xpath_root<T>(html: &str, select: impl FnOnce(XPathNode<'_>) -> T) -> Option<T> {
    let package = parse_xpath_document(html)?;
    let document = package.as_document();
    Some(select(XPathNode::Root(document.root())))
}

fn evaluate_xpath<'a>(node: XPathNode<'a>, rule: &str) -> Option<XPathValue<'a>> {
    let xpath = explicit_xpath(rule).unwrap_or(rule.trim());
    if xpath.is_empty() {
        return None;
    }
    let context = sxd_xpath::Context::new();
    let expr = sxd_xpath::Factory::new().build(xpath).ok()??;
    expr.evaluate(&context, node).ok()
}

const XPATH_LIST_OPERATORS: &[&str] = &["&&", "||", "%%"];
const XPATH_TEXT_OPERATORS: &[&str] = &["&&", "||"];

fn xpath_rule_results<'a, T>(
    node: XPathNode<'a>,
    rule: &str,
    operators: &[&str],
    select: &mut impl FnMut(XPathValue<'a>) -> Vec<T>,
) -> Vec<T> {
    combine_rule_parts(rule, operators, |branch| {
        if find_next_delimiter(branch, operators, 0).is_some() {
            // The parent split consumed every occurrence of its operator at this level.
            return xpath_rule_results(node, branch, operators, select);
        }
        evaluate_xpath(node, branch)
            .map(&mut *select)
            .unwrap_or_default()
    })
}

pub(super) fn select_xpath_nodes<'a>(node: XPathNode<'a>, xpath: &str) -> Vec<XPathNode<'a>> {
    xpath_rule_results(
        node,
        xpath,
        XPATH_LIST_OPERATORS,
        &mut |value| match value {
            XPathValue::Nodeset(nodes) => nodes.document_order(),
            _ => Vec::new(),
        },
    )
}

fn xpath_node_text(node: XPathNode<'_>) -> String {
    match node {
        XPathNode::Text(text) => normalize_text_node(text.text()),
        _ => node.string_value(),
    }
}

fn xpath_value_strings<'a>(
    value: XPathValue<'a>,
    node_text: impl Fn(XPathNode<'a>) -> String,
) -> Vec<String> {
    match value {
        XPathValue::Nodeset(nodes) => nodes.document_order().into_iter().map(node_text).collect(),
        XPathValue::String(text) => vec![text],
        XPathValue::Number(number) => vec![number.to_string()],
        XPathValue::Boolean(flag) => vec![flag.to_string()],
    }
}

fn xpath_string_results<'a>(
    node: XPathNode<'a>,
    xpath: &str,
    operators: &[&str],
    node_text: impl Fn(XPathNode<'a>) -> String,
) -> Vec<String> {
    xpath_rule_results(node, xpath, operators, &mut |value| {
        xpath_value_strings(value, &node_text)
            .into_iter()
            .filter(|text| !text.trim().is_empty())
            .collect()
    })
}

pub(super) fn select_xpath_links(node: XPathNode<'_>, xpath: &str) -> Vec<String> {
    xpath_string_results(node, xpath, XPATH_LIST_OPERATORS, |node| {
        node.string_value()
    })
}

pub fn select_xpath(html: &str, xpath: &str) -> Vec<String> {
    with_xpath_root(html, |node| {
        xpath_string_results(node, xpath, XPATH_LIST_OPERATORS, xpath_node_text)
    })
    .unwrap_or_default()
}

fn xpath_field<'a>(
    node: XPathNode<'a>,
    xpath: &str,
    node_text: impl Fn(XPathNode<'a>) -> String,
) -> Option<String> {
    if find_next_delimiter(xpath, XPATH_TEXT_OPERATORS, 0).is_none() {
        return xpath_value_strings(evaluate_xpath(node, xpath)?, node_text)
            .into_iter()
            .next();
    }
    let fields = xpath_string_results(node, xpath, XPATH_TEXT_OPERATORS, node_text);
    (!fields.is_empty()).then(|| fields.join("\n"))
}

pub(super) fn select_xpath_field(node: XPathNode<'_>, xpath: &str) -> Option<String> {
    // Some sources use XPath for the list, then Legado CSS for each field.
    // Select only within this node, not the whole response or its siblings.
    let rule = xpath.trim();
    if explicit_css(rule).is_some() || (explicit_xpath(rule).is_none()
        && (rule.starts_with("tag.") || rule.starts_with("class.") || rule.starts_with("id."))) {
        let XPathNode::Element(element) = node else { return None };
        let mut markup = ChapterMarkup(String::new());
        write_xpath_element(&mut markup, element).ok()?;
        return select_text(&parse_document(&markup.0), rule);
    }
    xpath_field(node, xpath, |node| node.string_value())
}

pub(super) fn select_xpath_document_field(html: &str, xpath: &str) -> Option<String> {
    with_xpath_root(html, |node| xpath_field(node, xpath, xpath_node_text)).flatten()
}

// A rule may select overlapping elements. Cap the combined markup before
// serializing it so a small input page cannot multiply into a large fragment.
struct ChapterMarkup(String);

impl Write for ChapterMarkup {
    fn write_str(&mut self, text: &str) -> fmt::Result {
        const MAX_MARKUP_BYTES: usize = 8 * 1024 * 1024;
        if text.len() > MAX_MARKUP_BYTES - self.0.len() {
            return Err(fmt::Error);
        }
        self.0.push_str(text);
        Ok(())
    }
}

fn write_html_escaped(output: &mut ChapterMarkup, text: &str, attribute: bool) -> fmt::Result {
    for c in text.chars() {
        match c {
            '&' => output.write_str("&amp;")?,
            '<' => output.write_str("&lt;")?,
            '>' => output.write_str("&gt;")?,
            '"' if attribute => output.write_str("&quot;")?,
            _ => output.write_char(c)?,
        }
    }
    Ok(())
}

fn write_xpath_element(output: &mut ChapterMarkup, root: Element<'_>) -> fmt::Result {
    enum Event<'a> {
        Visit(ChildOfElement<'a>),
        Close(&'a str),
    }
    let mut pending = vec![Event::Visit(ChildOfElement::Element(root))];
    while let Some(event) = pending.pop() {
        match event {
            Event::Visit(ChildOfElement::Element(element)) => {
                let tag = element.name().local_part();
                write!(output, "<{tag}")?;
                for attribute in element.attributes() {
                    write!(output, " {}=\"", attribute.name().local_part())?;
                    write_html_escaped(output, attribute.value(), true)?;
                    output.write_char('"')?;
                }
                output.write_char('>')?;
                if !matches!(
                    tag,
                    "area"
                        | "base"
                        | "br"
                        | "col"
                        | "embed"
                        | "hr"
                        | "img"
                        | "input"
                        | "link"
                        | "meta"
                        | "param"
                        | "source"
                        | "track"
                        | "wbr"
                ) {
                    pending.push(Event::Close(tag));
                    pending.extend(element.children().into_iter().rev().map(Event::Visit));
                }
            }
            Event::Visit(ChildOfElement::Text(text)) => {
                write_html_escaped(output, text.text(), false)?
            }
            Event::Visit(ChildOfElement::Comment(comment)) => {
                write!(output, "<!--{}-->", comment.text())?
            }
            Event::Visit(ChildOfElement::ProcessingInstruction(_)) => {}
            Event::Close(tag) => write!(output, "</{tag}>")?,
        }
    }
    Ok(())
}

fn write_chapter_xpath_value(output: &mut ChapterMarkup, value: XPathValue<'_>) -> fmt::Result {
    let XPathValue::Nodeset(nodes) = value else {
        let text = value.string();
        if !text.is_empty() {
            output.append_separator()?;
            output.write_str(&text)?;
        }
        return Ok(());
    };
    let nodes = nodes.document_order();
    let has_markup = nodes
        .iter()
        .any(|node| matches!(node, XPathNode::Element(_)));
    for node in nodes {
        if let XPathNode::Element(element) = node {
            output.append_separator()?;
            write_xpath_element(output, element)?;
            continue;
        }
        let text = xpath_node_text(node);
        if text.is_empty() {
            continue;
        }
        output.append_separator()?;
        if has_markup {
            write_html_escaped(output, &text, false)?;
        } else {
            output.write_str(&text)?;
        }
    }
    Ok(())
}

impl ChapterMarkup {
    fn append_separator(&mut self) -> fmt::Result {
        if !self.0.is_empty() {
            self.write_char('\n')?;
        }
        Ok(())
    }
}

fn write_chapter_xpath_rule(
    output: &mut ChapterMarkup,
    node: XPathNode<'_>,
    xpath: &str,
) -> fmt::Result {
    let rules = split_top_level(xpath, XPATH_TEXT_OPERATORS);
    if let Some(operator) = rules.delimiter.as_deref() {
        for branch in &rules.parts {
            let before = output.0.len();
            write_chapter_xpath_rule(output, node, branch)?;
            if operator == "||" && output.0.len() != before {
                break;
            }
        }
    } else if let Some(value) = evaluate_xpath(node, xpath) {
        write_chapter_xpath_value(output, value)?;
    }
    Ok(())
}

pub(super) fn select_xpath_chapter(html: &str, xpath: &str) -> String {
    with_xpath_root(html, |node| {
        let mut output = ChapterMarkup(String::new());
        write_chapter_xpath_rule(&mut output, node, xpath).ok()?;
        Some(output.0)
    })
    .flatten()
    .unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn explicit_css_can_extract_from_the_current_element() {
        let doc = parse_document(r#"<a href="/wiki/第001回"><span>第一回</span></a>"#);
        let rows = select_list(&doc, "@css:a");
        assert_eq!(rows.len(), 1);
        assert_eq!(
            select_text_from_element(&rows[0], "@css:@text").as_deref(),
            Some("第一回")
        );
        assert_eq!(
            select_text_from_element(&rows[0], "@css:@href").as_deref(),
            Some("/wiki/第001回")
        );
        assert_eq!(
            select_text_from_element(&rows[0], "@css:span@text").as_deref(),
            Some("第一回")
        );
        assert_eq!(select_text_from_element(&rows[0], "@css:"), None);
    }

    #[test]
    fn test_legado_to_css() {
        assert_eq!(legado_to_css("class.mod block"), ".mod.block");
        assert_eq!(legado_to_css("class.test"), ".test");
        assert_eq!(legado_to_css("id.main"), "#main");
        assert_eq!(legado_to_css("tag.div"), "div");
    }

    #[test]
    fn test_parse_selector_with_index() {
        let parsed = parse_selector_with_index(".test.0");
        assert_eq!(parsed.base, SelectorBase::Css(".test".to_string()));
        assert!(parsed.explicit_index);
        assert_eq!(parsed.index_mode, IndexMode::Select);
        assert_eq!(parsed.index_items, vec![IndexItem::Single(0)]);

        let parsed = parse_selector_with_index(".test.-1");
        assert_eq!(parsed.base, SelectorBase::Css(".test".to_string()));
        assert_eq!(parsed.index_items, vec![IndexItem::Single(-1)]);

        let parsed = parse_selector_with_index(".test!0");
        assert_eq!(parsed.base, SelectorBase::Css(".test".to_string()));
        assert_eq!(parsed.index_mode, IndexMode::Exclude);
        assert_eq!(parsed.index_items, vec![IndexItem::Single(0)]);

        let parsed = parse_selector_with_index("div[-1, 1:3]");
        assert_eq!(parsed.base, SelectorBase::Css("div".to_string()));
        assert_eq!(
            parsed.index_items,
            vec![
                IndexItem::Single(-1),
                IndexItem::Range {
                    start: Some(1),
                    end: Some(3),
                    step: 1,
                },
            ]
        );
    }

    #[test]
    fn test_select_text_list_with_bracket_indices() {
        let doc = parse_document(
            r#"<div><a href="/1">A</a><a href="/2">B</a><a href="/3">C</a><a href="/4">D</a></div>"#,
        );

        assert_eq!(
            select_text_list(&doc, "a[1:2]@text"),
            vec!["B".to_string(), "C".to_string()]
        );
        assert_eq!(
            select_text_list(&doc, "a[!1,2]@text"),
            vec!["A".to_string(), "D".to_string()]
        );
        assert_eq!(
            select_text_list(&doc, "a[-1:0]@text"),
            vec![
                "D".to_string(),
                "C".to_string(),
                "B".to_string(),
                "A".to_string()
            ]
        );
    }

    #[test]
    fn test_extract_attr_bracket_syntax() {
        let doc = parse_document(r#"<div><a href="/book/1" data-id="abc">Book</a></div>"#);

        assert_eq!(
            select_text(&doc, "a@attr[href]"),
            Some("/book/1".to_string())
        );
        assert_eq!(
            select_text(&doc, "a@attr[data-id]"),
            Some("abc".to_string())
        );
        assert_eq!(select_text(&doc, "a@href"), Some("/book/1".to_string()));
    }
}
