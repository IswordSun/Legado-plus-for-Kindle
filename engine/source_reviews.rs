// Read-only review adapters. Review pages cannot supply programs or open
// WebViews. Templates come from the installed source, never from a comment.
use super::{json, Error, ReaderCore, Value};
use reader_core::kindle_review_rules::{self as rules, field, CHAPTER, PARAGRAPH};
use reqwest::Url;
use scraper::{ElementRef, Html, Selector};
use std::collections::BTreeMap;
type Result<T> = std::result::Result<T, Box<dyn Error>>;

#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct Source {
    book_source_url: String,
    #[serde(default)]
    rule_review: Value,
    #[serde(default)]
    pub(super) rule_content: Value,
    #[serde(default)]
    login_ui: Value,
    #[serde(default)]
    js_lib: Value,
}

// The native reader returns this small value unchanged when a thread opens.
// Preserve both opaque keys even if the source has reordered its comments.
#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct ReplyTarget {
    id: String,
    paragraph_data: String,
}

fn valid_key(key: &str) -> bool {
    !key.trim().is_empty()
        && key.len() <= 512
        && !matches!(key, "." | "..")
        && !key.chars().any(char::is_control)
}

pub(super) async fn load(core: &ReaderCore, source: &str) -> Option<Source> {
    let raw = core
        .read_source(super::json_source_name(source).ok()?, None)
        .await
        .ok()?;
    use reader_core::kindle_public_reading as public;
    let mut s: Source = if raw.contains(public::PROFILE) {
        let rule: Value = serde_json::from_str(&raw).ok()?;
        if rule.get(public::PROFILE).is_some() {
            serde_json::from_value(public::view(&rule).ok()?).ok()?
        } else { serde_json::from_value(rule).ok()? }
    } else { serde_json::from_str(&raw).ok()? };
    if let Some(text) = s.rule_content.as_str() {
        s.rule_content = serde_json::from_str(text).unwrap_or(Value::Null);
    }
    if let Some(text) = s.rule_review.as_str() {
        s.rule_review = serde_json::from_str(text).unwrap_or(Value::Null);
    }
    Some(s)
}

fn encoded(s: &str) -> String {
    urlencoding::encode(s).into_owned()
}

fn rows<'a>(data: &'a Value, path: &str) -> Result<Vec<&'a Value>> {
    let mut selected = if path.is_empty() {
        let mut root = data;
        for key in ["data", "items", "comments", "list"] {
            if let Some(child) = root.get(key) {
                root = child;
            }
        }
        vec![root]
    } else {
        jsonpath_lib::select(data, path)?
    };
    if let [Value::Array(items)] = selected.as_slice() {
        selected = items.iter().collect();
    }
    Ok(selected)
}

fn string(row: &Value, selector: &str) -> String {
    if selector.is_empty() {
        return String::new();
    }
    let Ok(values) = jsonpath_lib::select(row, selector) else {
        return String::new();
    };
    match values.first() {
        Some(Value::String(s)) => s.trim().to_owned(),
        Some(Value::Number(n)) => n.to_string(),
        _ => String::new(),
    }
}

fn css(s: &str) -> Result<Selector> {
    Selector::parse(s.strip_prefix("@css:").ok_or("expected CSS")?)
        .map_err(|_| "invalid review selector".into())
}
fn html_value(row: ElementRef<'_>, key: &str) -> Result<String> {
    if key.is_empty() {
        return Ok(String::new());
    }
    if !key.starts_with("@css:") {
        return Err("expected CSS field".into());
    }
    let (selector, attr) = key[5..]
        .rsplit_once('@')
        .map_or((key, "text"), |(s, a)| (&key[..5 + s.len()], a));
    let element = if selector == "@css::scope" {
        Some(row)
    } else {
        row.select(&css(selector)?).next()
    };
    let Some(element) = element else {
        return Ok(String::new());
    };
    Ok(match attr {
        "text" | "html" | "textNodes" => super::reviews::comment_body(element, true).0,
        a => element.attr(a).unwrap_or("").to_owned(),
    })
}

#[derive(Clone, Copy)]
struct Fields<'a> {
    author: &'a str,
    body: &'a str,
    time: &'a str,
}

impl<'a> Fields<'a> {
    fn replies(self, rule: &'a Value) -> Self {
        let inherit = |key, default| match field(rule, key) {
            "" => default,
            value => value,
        };
        Self {
            author: inherit("replyNameRule", self.author),
            body: inherit("replyContentRule", self.body),
            time: inherit("replyTimeRule", self.time),
        }
    }

    fn json(self, row: &Value) -> Option<Value> {
        comment(
            string(row, self.author),
            string(row, self.body),
            string(row, self.time),
        )
    }

    fn html(self, row: ElementRef<'_>) -> Result<Option<Value>> {
        Ok(comment(
            html_value(row, self.author)?,
            html_value(row, self.body)?,
            html_value(row, self.time)?,
        ))
    }
}

struct ReplyRule<'a> {
    id: &'a str,
    count: &'a str,
    template: &'a str,
    fields: Fields<'a>,
}

impl<'a> ReplyRule<'a> {
    fn new(source: &'a Source, para: bool, parent: Fields<'a>, html: bool) -> Option<Self> {
        let rule = &source.rule_review;
        let template = field(rule, "reviewQuoteUrl");
        rules::reply_url(&source.book_source_url, template, para, "1")?;
        let id = if !para && !field(rule, "reviewIdRule").is_empty() {
            field(rule, "reviewIdRule")
        } else {
            field(rule, "detailIdRule")
        };
        let count = field(rule, "replyCountRule");
        let reply_html = field(rule, "replyListRule").starts_with("@css:");
        let fields = if reply_html == html {
            parent
        } else {
            Fields {
                author: "",
                body: "",
                time: "",
            }
        }
        .replies(rule);
        (rules::selector(id, html, false)
            && rules::selector(count, html, false)
            && rules::reply_selectors(rule, reply_html)
            && rules::selector(fields.body, reply_html, false))
        .then_some(Self {
            id,
            count,
            template,
            fields,
        })
    }

    fn attach(&self, item: &mut Value, id: String, count: String, paragraph_data: &str) {
        let Ok(total) = count.trim().parse::<u32>() else {
            return;
        };
        // Prefer the local snapshot when it already contains every reply.
        if total <= super::reviews::number(&item["replies"]).unwrap_or(0)
            || !valid_key(&id)
            || !valid_key(paragraph_data)
        {
            return;
        }
        item.as_object_mut().unwrap().remove("inlineReplies");
        item["replies"] = total.into();
        item["replyTo"] = json!({"id": id, "paragraphData": paragraph_data});
    }
}

fn comment(author: String, body: String, time: String) -> Option<Value> {
    let body = body.trim();
    (!body.is_empty()).then(|| {
        json!({
            "author":author.chars().take(48).collect::<String>(), "body":body,
            "time":time.chars().take(32).collect::<String>(), "bodyTruncated":false, "replies":0
        })
    })
}

// Keep replies with their parent in the same snapshot. A later click must
// not refetch an edited page and accidentally show another reader's thread.
fn attach_replies(
    parent: &mut Value,
    children: impl Iterator<Item = Result<Option<Value>>>,
    size: &mut super::ResponseSize,
) -> Result<()> {
    let mut replies = Vec::new();
    for row in children {
        if let Some(reply) = row? {
            serde_json::to_writer(&mut *size, &reply)?;
            if size.0 > super::MAX_RESULT {
                return Err("review replies exceed response limit".into());
            }
            replies.push(reply);
        }
    }
    if !replies.is_empty() {
        parent["replies"] = replies.len().into();
        parent["inlineReplies"] = Value::Array(replies);
    }
    Ok(())
}

impl Source {
    pub(super) fn progress(&self) -> Option<super::source_progress::Progress> {
        super::source_progress::Progress::from_rule(&self.book_source_url, &self.login_ui)
    }

    async fn read_page(&self, url: Url, referer: &str) -> Result<Vec<u8>> {
        if let Some(value) = self.rule_review.get("deviceOrigin") {
            let origin = value.as_str().ok_or("invalid review origin")?.to_owned();
            let source = self.book_source_url.clone();
            return tokio::task::spawn_blocking(move || {
                reader_core::parser::js::source_login::device_request(
                    &source, &origin, url, None, super::reviews::MAX_BODY, std::time::Duration::from_secs(8)
                )
            }).await?.map_err(|_| "personal review unavailable".into());
        }
        super::reviews::public_read(url, referer).await
    }

    pub(super) fn flags(&self) -> u8 {
        rules::flags(&self.book_source_url, &self.rule_review)
    }

    async fn fetch(
        &self,
        template: &str,
        chapter: &str,
        book: &str,
        page: u32,
        is_reply: bool,
        index: usize,
        data: &str,
    ) -> Result<Vec<u8>> {
        if !rules::valid_reading_pair(&self.rule_review, book, chapter) {
            return Err("mismatched public book or chapter".into());
        }
        let full = template.starts_with("{{chapterUrl}}") || template.starts_with("{{chapter.url}}");
        let chapter_value = if full {
            chapter.to_owned()
        } else {
            encoded(chapter)
        };
        let vars = [
            ("{{chapterUrl}}", chapter_value.clone()),
            ("{{chapter.url}}", chapter_value),
            ("{{bookUrl}}", encoded(book)),
            ("{{bookId}}", encoded(&rules::resource_id(book, "bookId"))),
            ("{{chapterId}}", encoded(&rules::resource_id(chapter, "chapterId"))),
            ("{{page}}", page.to_string()),
            ("{{offset}}", rules::offset(&self.rule_review, template, is_reply, page)),
            ("{{paraIndex}}", index.to_string()),
            ("{{paragraphId}}", encoded(data)),
            ("{{paraData}}", encoded(data)),
        ];
        let context = rules::ReviewPage { book, chapter, library: self.js_lib.as_str().unwrap_or("") };
        let url = match context.endpoint(&self.book_source_url, template, index, data, page)? {
            Some(query) => {
                if let Some(json) = query.json {
                    return super::reviews::public_query(query.url, json).await;
                }
                query.url
            },
            None => rules::resolve(&self.book_source_url, template, &vars).ok_or("invalid review URL")?,
        };
        let response = self.read_page(url.clone(), chapter).await?;
        // A category archive can contain the entire chapter, but the
        // discussion may live only on its permalink. Follow at most one
        // same-origin link selected by the rule, never an arbitrary redirect.
        let link = field(&self.rule_review, "reviewLinkRule");
        if link.is_empty() || template != rules::chapter_url(&self.rule_review) {
            return Ok(response);
        }
        let href = {
            let doc = Html::parse_document(std::str::from_utf8(&response)?);
            html_value(doc.root_element(), link)?
        };
        if href.is_empty() {
            return Ok(response);
        }
        let target = url.join(&href)?;
        if target.origin() != url.origin() || !target.username().is_empty() || target.password().is_some() {
            return Err("unsafe review link".into());
        }
        if target == url {
            return Ok(response);
        }
        self.read_page(target, url.as_str()).await
    }

    fn origin(&self) -> usize {
        if self.rule_review["indexBase"] == 0 {
            0
        } else {
            1
        }
    }

    // Keep the external identifier separate from the nonzero position used
    // by the native popup. Some APIs index from zero, some use opaque keys.
    async fn counts(
        &self,
        chapter: &str,
        book: &str,
        body: Option<&str>,
    ) -> Result<BTreeMap<usize, (String, u32)>> {
        let r = &self.rule_review;
        let raw = self
            .fetch(field(r, "reviewSummaryUrl"), chapter, book, 1, false, 0, "")
            .await?;
        let json: Value = rules::response(&raw)?;
        let lines = field(r, "summaryParagraphsRule");
        if let Some(body) = body.filter(|_| !lines.is_empty()) {
            let parts = rows(&json, lines)?;
            let mut local = body.lines().map(str::trim).filter(|l| !l.is_empty());
            for part in parts {
                let line = part.as_str().ok_or("invalid paragraph text")?.trim();
                if line.is_empty() {
                    continue;
                }
                if !local.next().is_some_and(|s| {
                    s.chars()
                        .filter(|c| !c.is_whitespace())
                        .eq(line.chars().filter(|c| !c.is_whitespace()))
                }) {
                    return Err("paragraph mismatch".into());
                }
            }
            if local.next().is_some() {
                return Err("paragraph count mismatch".into());
            }
        }
        let computed = rules::ReviewPage { book, chapter, library: self.js_lib.as_str().unwrap_or("") }.summary(r, &json)?;
        let mut result = BTreeMap::new();
        let mut add = |key: &str, count: &str, data: String| {
            if let (Ok(n), Ok(c)) = (key.parse::<usize>(), count.parse::<u32>()) {
                if n >= self.origin() && n < 2_097_152 && c > 0 {
                    result.insert(
                        n - self.origin() + 1,
                        (if data.is_empty() { key.to_string() } else { data }, c),
                    );
                }
            }
        };
        if let Some(rows) = computed {
            for [key,count,data] in rows { add(&key,&count,data); }
        } else if r["summaryMap"] == true {
            let selected = rows(&json, field(r,"summaryListRule"))?;
            let map = selected
                .first()
                .and_then(|v| v.as_object())
                .ok_or("invalid paragraph counts")?;
            for (k, v) in map {
                let (count, data) = rules::map_entry(r, v, string);
                add(k, &count, data);
            }
        } else {
            for row in rows(&json, field(r, "summaryListRule"))? {
                add(
                    &string(row, field(r, "summaryParagraphIndexRule")),
                    &string(row, field(r, "summaryCountRule")),
                    string(row, field(r, "summaryParagraphDataRule")),
                );
            }
        }
        Ok(result)
    }

    pub(super) async fn marks(&self, chapter: &str, book: &str, body: &str) -> Result<Value> {
        if self.flags() & PARAGRAPH == 0 {
            return Err("no paragraph rule".into());
        }
        let counts = self.counts(chapter, book, Some(body)).await?;
        let mut start = 0;
        let marks: Vec<_> = body
            .split_inclusive('\n')
            .filter_map(|s| {
                let end = s.trim_end().len();
                start += s.len();
                (end > 0).then_some(start - s.len() + end)
            })
            .enumerate()
            .filter_map(|(i, end)| {
                let (_, count) = counts.get(&(i + 1))?;
                Some(json!({"id":i+1,"count":count,"end":end}))
            })
            .take(512)
            .collect();
        Ok(json!({"document":super::reviews::document_hash(body),"marks":marks}))
    }

    pub(super) async fn list(
        &self,
        chapter: &str,
        book: &str,
        paragraph: u32,
        page: u32,
        reply_to: Option<ReplyTarget>,
    ) -> Result<Value> {
        let para = paragraph != 0;
        let r = &self.rule_review;
        if page == 0 || page > 100000 || self.flags() & (if para { PARAGRAPH } else { CHAPTER }) == 0 {
            return Err("no matching review rule".into());
        }
        let (parent_url, list, author, body, time) = if para {
            (
                rules::detail_url(r),
                "detailListRule",
                "detailNameRule",
                "detailContentRule",
                "detailTimeRule",
            )
        } else {
            (
                rules::chapter_url(r),
                "reviewList",
                "authorRule",
                "contentRule",
                "postTimeRule",
            )
        };
        let index = if para {
            paragraph as usize - 1 + self.origin()
        } else {
            0
        };
        let parent = Fields {
            author: field(r, author),
            body: field(r, body),
            time: field(r, time),
        };
        let selector = field(r, list);
        let remote = ReplyRule::new(self, para, parent, selector.starts_with("@css:"));
        let is_reply = reply_to.is_some();
        let key = if let Some(target) = &reply_to {
            if !valid_key(&target.id) || !valid_key(&target.paragraph_data) {
                return Err("invalid reply identifier".into());
            }
            target.paragraph_data.clone()
        } else if para && !field(r, "summaryParagraphDataRule").is_empty() {
            self.counts(chapter, book, None)
                .await?
                .remove(&(paragraph as usize))
                .ok_or("unknown paragraph")?
                .0
        } else {
            index.to_string()
        };
        let reply_url;
        let (template, selector, fields) = if let Some(target) = &reply_to {
            let spec = remote.as_ref().ok_or("missing reply rule")?;
            reply_url = rules::reply_url(&self.book_source_url, spec.template, para, &encoded(&target.id))
                .ok_or("invalid reply template")?;
            (reply_url.as_str(), field(r, "replyListRule"), spec.fields)
        } else {
            (parent_url, selector, parent)
        };
        let by_page = rules::paged(template);
        let snapshot = is_reply && !by_page;
        if snapshot && page != 1 {
            return Err("unpaged replies are returned in one response".into());
        }
        let raw = self.fetch(template, chapter, book, page, is_reply, index, &key).await?;
        let per_page = rules::page_size(r, template, is_reply);
        let mut paging = (None, None);
        let limit = if snapshot { usize::MAX } else { per_page };
        let skip = (page as usize - 1) * per_page;
        let start = if by_page { 0 } else { skip };
        let mut items = Vec::new();
        let reply = parent.replies(r);
        let reply_list = field(r, "replyListRule");
        let html = selector.starts_with("@css:");
        // "$" selects an entire reply response, but would repeat the parent
        // itself if interpreted as an embedded preview.
        let threaded = !is_reply && reply_list != "$" && rules::reply_selectors(r, html);
        let metadata = remote.as_ref().filter(|_| !is_reply);
        let mut size = super::ResponseSize::default();
        let mut push = |item: Value| -> Result<()> {
            if snapshot {
                serde_json::to_writer(&mut size, &item)?;
                if size.0 > super::MAX_RESULT {
                    return Err("review replies exceed response limit".into());
                }
            }
            items.push(item);
            Ok(())
        };
        let mut inline_size = super::ResponseSize::default();
        let count;
        if html {
            let doc = Html::parse_document(std::str::from_utf8(&raw)?);
            let children = threaded.then(|| css(reply_list)).transpose()?;
            let css = css(selector)?;
            let all: Vec<_> = doc.select(&css).collect();
            count = all.len();
            for row in all.into_iter().skip(start).take(limit) {
                if let Some(mut item) = fields.html(row)? {
                    if let Some(path) = &children {
                        attach_replies(
                            &mut item,
                            row.select(path).map(|v| reply.html(v)),
                            &mut inline_size,
                        )?;
                    }
                    if let Some(spec) = metadata {
                        spec.attach(
                            &mut item,
                            html_value(row, spec.id)?,
                            html_value(row, spec.count)?,
                            &key,
                        );
                    }
                    push(item)?;
                }
            }
        } else {
            let root: Value = rules::response(&raw)?;
            if para && !is_reply && by_page {
                paging = rules::detail_paging(r, &root)?;
            }
            let mut all = rows(&root, selector)?;
            if !is_reply && para && r["detailMap"] == true {
                all = all
                    .first()
                    .and_then(|v| v.get(&key))
                    .and_then(Value::as_array)
                    .map(|items| items.iter().collect())
                    .unwrap_or_default();
            }
            count = all.len();
            let visible = &all[start.min(count)..start.saturating_add(limit).min(count)];
            let bodies = rules::ReviewPage { book, chapter, library: self.js_lib.as_str().unwrap_or("") }.bodies(fields.body, visible)?;
            for (i, row) in visible.iter().copied().enumerate() {
                let parsed = match &bodies {
                    Some(text) => comment(string(row, fields.author), text[i].clone(), string(row, fields.time)),
                    None => fields.json(row),
                };
                if let Some(mut item) = parsed {
                    if threaded {
                        let children = rows(row, reply_list)?;
                        attach_replies(
                            &mut item,
                            children.into_iter().map(|v| Ok(reply.json(v))),
                            &mut inline_size,
                        )?;
                    }
                    if let Some(spec) = metadata {
                        spec.attach(&mut item, string(row, spec.id), string(row, spec.count), &key);
                    }
                    push(item)?;
                }
            }
        }
        if count > start && items.is_empty() {
            return Err("review body did not match".into());
        }
        if snapshot {
            return Ok(json!({"snapshot":true,"total":items.len(),"items":items,"more":false}));
        }
        let (flag, total) = paging;
        let more = if by_page {
            count > 0 && flag.unwrap_or_else(|| total.map_or(count >= per_page, |n| skip + count < n as usize))
        } else {
            count > skip + per_page
        };
        Ok(json!({"items":items,"more":more,"batchSize":per_page,
            "total":if by_page {total.map(|n| n as usize)} else {Some(count)}}))
    }
}
