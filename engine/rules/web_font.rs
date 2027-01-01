// SPDX-License-Identifier: AGPL-3.0-only
// Only select from files pinned by the imported source. CSS never supplies a
// network target. Keep just the digest next to the cached chapter.
use cssparser::{Parser, ParserInput, Token};
use scraper::{Html, Selector};
use serde_json::Value;
use url::Url;

const UNKNOWN: &str = "网页字体未匹配，请更新书源并刷新章节";
const CONFLICT: &str = "本章节使用多种网页字体";
const MAX_STYLE: usize = 256 * 1024;

pub fn candidates(spec: &Value) -> Result<&[Value], &'static str> {
    spec.get("faces")
        .and_then(Value::as_array)
        .filter(|list| (1..=16).contains(&list.len()))
        .map(Vec::as_slice)
        .ok_or("网页字体候选列表无效")
}

fn declaration(input: &mut Parser<'_, '_>, page: &Url, faces: &[Value]) -> Option<String> {
    let mut regular = true;
    let mut choice = None;
    while let Ok(token) = input.next() {
        let Token::Ident(property) = token else {
            continue;
        };
        let weight = property.eq_ignore_ascii_case("font-weight");
        let style = property.eq_ignore_ascii_case("font-style");
        let src = property.eq_ignore_ascii_case("src");
        if input.expect_colon().is_err() {
            return None;
        }
        loop {
            match input.next() {
                Err(_) | Ok(Token::Semicolon) => break,
                Ok(Token::Ident(v)) if (weight || style) && v.eq_ignore_ascii_case("normal") => {}
                Ok(Token::Number {
                    int_value: Some(400),
                    ..
                }) if weight => {}
                Ok(_) if weight || style => regular = false,
                Ok(Token::Function(f)) if src && f.eq_ignore_ascii_case("format") => {}
                Ok(token) if src && choice.is_none() => {
                    let href = match token {
                        Token::UnquotedUrl(s) => s.to_string(),
                        Token::Function(f) if f.eq_ignore_ascii_case("url") => input
                            .parse_nested_block(|p| {
                                p.expect_string_cloned()
                                    .map_err(cssparser::ParseError::<()>::from)
                            })
                            .ok()?
                            .to_string(),
                        _ => continue,
                    };
                    if href.len() > 2048 {
                        continue;
                    }
                    if let Ok(url) = page.join(&href) {
                        if let Some(face) = faces
                            .iter()
                            .find(|x| x["url"].as_str() == Some(url.as_str()))
                        {
                            choice = face["sha256"].as_str().map(str::to_owned);
                        }
                    }
                }
                _ => {}
            }
        }
    }
    choice.filter(|_| regular)
}

pub fn detect(
    spec: &Value,
    html: &str,
    url: &str,
    text: &str,
) -> Result<Option<String>, &'static str> {
    if spec["auto"] != true || !text.chars().any(|c| ('\u{e000}'..='\u{f8ff}').contains(&c)) {
        return Ok(None);
    }
    let faces = candidates(spec)?;
    let page = Url::parse(url).map_err(|_| UNKNOWN)?;
    let mut chosen = None;
    let mut budget = MAX_STYLE;
    let doc = Html::parse_document(html);
    for style in doc.select(&Selector::parse("style").unwrap()) {
        for css in style.text() {
            budget = budget.checked_sub(css.len()).ok_or("网页样式过大")?;
            let mut source = ParserInput::new(css);
            let mut input = Parser::new(&mut source);
            while let Ok(token) = input.next() {
                if !matches!(token,Token::AtKeyword(k) if k.eq_ignore_ascii_case("font-face")) {
                    continue;
                }
                if !matches!(input.next(), Ok(Token::CurlyBracketBlock)) {
                    continue;
                }
                if let Ok(Some(key)) = input.parse_nested_block(|block| {
                    Ok::<_, cssparser::ParseError<'_, ()>>(declaration(block, &page, faces))
                }) {
                    merge(&mut chosen, Some(key))?;
                }
            }
        }
    }
    chosen.map(Some).ok_or(UNKNOWN)
}

pub fn merge(current: &mut Option<String>, found: Option<String>) -> Result<(), &'static str> {
    if let Some(key) = found {
        if key.len() != 64
            || !key
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        {
            return Err("网页字体校验值无效");
        }
        if current.as_ref().is_some_and(|old| *old != key) {
            return Err(CONFLICT);
        }
        *current = Some(key);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn regular_face_only_and_pins() {
        let key = "b".repeat(64);
        let spec = json!({"auto":true,"faces":[
            {"url":"https://example.org/b.ttf","sha256":"a".repeat(64)},
            {"url":"https://example.org/a.ttf","sha256":key}]});
        let body = r#"<script>@font-face{src:url(/b.ttf)}</script><style>
           @font-face { src: url(/b.ttf); font-weight: 700 }
           /* @font-face {src:url(/b.ttf)} */
           @FONT-FACE {font-family: 'reader'; src: url(x.woff2) format('woff2'), URL("../a.ttf") format("truetype"); font-weight:400}
           </style>"#;
        let run = |s: &str| detect(&spec, s, "https://example.org/a/p", "\u{e040}");
        assert_eq!(run(body).unwrap(), Some(key));
        assert!(run(&body.replace("700", "normal")).is_err());
        assert!(run(&body.replace("../a.ttf", "https://other.org/a.ttf")).is_err());
        assert_eq!(detect(&spec, "", "", "普通正文").unwrap(), None);
        assert_eq!(detect(&Value::Null, "", "", "\u{f8ff}").unwrap(), None);
    }
}
