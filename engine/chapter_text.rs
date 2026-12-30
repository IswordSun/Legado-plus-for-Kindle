// SPDX-License-Identifier: AGPL-3.0-only
// Kindle chapter image retention and plain-text projection.
/// Convert marked-up chapter fragments into the reader's plain-text paragraphs.
pub(super) fn chapter_plain_text(
    content: String,
    preserve_nbsp: bool,
    keep_markup: bool,
    page: Option<(&str, usize)>,
) -> crate::kindle_illustrations::ChapterPage {
    use crate::kindle_illustrations::{Pending, LABEL, MAX_PICTURES};
    if !content.contains('<') || !content.contains('>') {
        return (content, None, Vec::new());
    }

    let fragment = Html::parse_fragment(&content);
    let mut stack: Vec<_> = fragment
        .root_element()
        .children()
        .rev()
        .map(|node| (node, false))
        .collect();
    let mut has_markup = false;
    let mut output = String::new();
    let mut text = String::new();
    let mut images = Vec::new();
    let mut prose = crate::kindle_illustrations::Prose::default();
    let mut append = |text: &mut String, images: &mut [Pending], fragment: &str| {
        let normalized = fragment.replace(
            |c| matches!(c, '\u{2002}' | '\u{2003}') || (!preserve_nbsp && c == '\u{a0}'),
            " ",
        );
        prose.append(text, images, &normalized);
    };
    while let Some((node, closing_block)) = stack.pop() {
        if closing_block {
            output.push('\n');
            continue;
        }
        if let Some(text) = node.value().as_text() {
            output.push_str(text);
        } else if let Some(element) = node.value().as_element() {
            has_markup = true;
            let tag = element.name();
            if matches!(tag, "script" | "style" | "template" | "noscript") {
                continue;
            }
            if tag == "img" && images.len() < MAX_PICTURES {
                if let Some(mut image) = page
                    .filter(|&(_, room)| images.len() < room)
                    .and_then(|(url, _)| Pending::from_tag(element, url))
                {
                    append(&mut text, &mut images, &output);
                    output.clear();
                    if !text.is_empty() {
                        text.push('\n');
                    }
                    image.span.start = text.len();
                    text.push_str(LABEL);
                    image.span.end = text.len();
                    images.push(image);
                }
                continue;
            }
            if matches!(
                tag,
                "article"
                    | "div"
                    | "p"
                    | "br"
                    | "hr"
                    | "h1"
                    | "h2"
                    | "h3"
                    | "h4"
                    | "h5"
                    | "h6"
                    | "dd"
                    | "dl"
            ) {
                output.push('\n');
                stack.push((node, true));
            }
            stack.extend(node.children().rev().map(|child| (child, false)));
        } else if node.value().as_comment().is_some() {
            has_markup = true;
        }
    }
    if !has_markup {
        return (content, None, Vec::new());
    }

    append(&mut text, &mut images, &output);
    (text, keep_markup.then_some(content), images)
}
