// Declarative, read-only subset of ruleReview. The source picker and the
// chapter loader deliberately use the same checks. Never evaluate source JS
// or fetch a review endpoint while listing installed sources.
use serde_json::Value;
use url::Url;

pub const PARAGRAPH: u8 = 1;
pub const CHAPTER: u8 = 2;

// An imported public reading profile sends only the numeric IDs for its
// canonical book and chapter. Never substitute a pasted link or query data.
pub fn valid_reading_pair(rule: &Value, book: &str, chapter: &str) -> bool {
    let Some(site) = rule.get("publicReadingSite") else { return true };
    let Some(site) = site.as_str() else { return false };
    let valid = |url: &str, part: &str| {
        url.strip_prefix(site).and_then(|tail| tail.strip_prefix(part))
            .is_some_and(|id| (12..=22).contains(&id.len()) && id.bytes().all(|b| b.is_ascii_digit()))
    };
    valid(book,"/page/") && valid(chapter,"/reader/")
}

pub fn field<'a>(rule: &'a Value, name: &str) -> &'a str {
    rule.get(name).and_then(Value::as_str).unwrap_or("").trim()
}

// Explicit identifiers take priority over a generic id or the last path
// component (often just "directory" when the source uses query parameters).
pub fn resource_id(raw: &str, kind: &str) -> String {
    let Ok(url) = Url::parse(raw) else {
        return String::new();
    };
    let names: &[&str] = match kind {
        "bookId" => &["bookId", "book_id", "id"],
        "chapterId" => &["chapterId", "chapter_id", "item_id", "id"],
        _ => &["id"],
    };
    for key in names {
        if let Some((_, value)) = url
            .query_pairs()
            .find(|(k, v)| k.eq_ignore_ascii_case(key) && !v.is_empty())
        {
            return value.into_owned();
        }
    }
    url.path()
        .trim_end_matches('/')
        .rsplit('/')
        .next()
        .unwrap_or("")
        .to_owned()
}

// Paragraph maps can store either a scalar count or an object per index.
// Keep the key as the default opaque detail identifier on both platforms.
pub fn map_entry(
    rule: &Value,
    value: &Value,
    select: fn(&Value, &str) -> String,
) -> (String, String) {
    let count = field(rule, "summaryCountRule");
    if value.is_object() {
        let count = select(value, if count.is_empty() { "$.count" } else { count });
        return (
            count,
            select(value, field(rule, "summaryParagraphDataRule")),
        );
    }
    let count = value
        .as_str()
        .and_then(|s| s.parse::<u32>().ok())
        .or_else(|| value.as_u64()?.try_into().ok())
        .unwrap_or(0);
    (count.to_string(), String::new())
}

pub fn chapter_url(rule: &Value) -> &str {
    match field(rule, "chapterReviewUrl") {
        "" => field(rule, "reviewUrl"),
        url => url,
    }
}

pub fn detail_url(rule: &Value) -> &str {
    match field(rule, "reviewDetailUrl") {
        "" => field(rule, "paragraphReviewUrl"),
        url => url,
    }
}

fn http(url: &Url) -> bool {
    matches!(url.scheme(), "https" | "http")
        && url.username().is_empty()
        && url.password().is_none()
}

pub fn resolve(base: &str, template: &str, vars: &[(&str, String)]) -> Option<Url> {
    if template.is_empty()
        || template.len() > 4096
        || template.contains(",{")
        || template.contains("<js>")
        || template.starts_with('@')
        || template.chars().any(char::is_control)
    {
        return None;
    }
    let mut rendered = template.to_owned();
    for (name, value) in vars {
        if rendered.contains(name) {
            rendered = rendered.replace(name, value);
        }
    }
    if rendered.contains(['{', '}']) || rendered.len() > 8192 {
        return None;
    }
    let url = Url::parse(&rendered)
        .or_else(|_| Url::parse(base)?.join(&rendered))
        .ok()?;
    http(&url).then_some(url)
}

fn example_url(base: &str, url: &str, paragraph: bool) -> Option<Url> {
    let mut vars = vec![
        ("{{chapterUrl}}", "https://example.org/1".to_string()),
        ("{{chapter.url}}", "https://example.org/1".to_string()),
        ("{{bookUrl}}", "1".into()),
        ("{{bookId}}", "1".into()),
        ("{{chapterId}}", "1".into()),
        ("{{page}}", "1".into()),
        ("{{offset}}", "0".into()),
    ];
    if paragraph {
        vars.extend([
            ("{{paraIndex}}", "1".into()),
            ("{{paraData}}", "1".into()),
            ("{{paragraphId}}", "1".into()),
        ]);
    }
    resolve(base, url, &vars)
}

fn endpoint(base: &str, url: &str, paragraph: bool) -> bool {
    example_url(base, url, paragraph).is_some()
}

pub fn selector(value: &str, html: bool, list: bool) -> bool {
    if value.is_empty() || value.len() > 1024 {
        return false;
    }
    if !html {
        return value.starts_with('$') && jsonpath_lib::Compiled::compile(value).is_ok();
    }
    let Some(raw) = value.strip_prefix("@css:") else {
        return false;
    };
    let selector = match raw.rsplit_once('@') {
        Some((_, _)) if list => return false,
        Some((css, attr))
            if !attr.is_empty() && attr.chars().all(|c| c.is_ascii_alphanumeric() || c == '-') =>
        {
            css
        }
        _ => raw,
    };
    scraper::Selector::parse(selector).is_ok()
}

// Replies are optional. An unsupported selector must not hide a usable
// top-level discussion, including rules that mix HTML and JSON endpoints.
pub fn reply_selectors(rule: &Value, html: bool) -> bool {
    selector(field(rule, "replyListRule"), html, true)
        && ["replyNameRule", "replyContentRule", "replyTimeRule"]
            .iter()
            .all(|key| field(rule, key).is_empty() || selector(field(rule, key), html, false))
}

// A comment can supply an opaque identifier, never an endpoint or host.
pub fn reply_url(base: &str, template: &str, paragraph: bool, encoded_id: &str) -> Option<String> {
    if template.is_empty() || template.contains('#') || template.len() > 4096 {
        return None;
    }
    let render = |id: &str| {
        template
            .replace("{{commentId}}", id)
            .replace("{{reviewId}}", id)
    };
    let sample = render("1");
    let other = render("2");
    if sample == other {
        return None;
    }
    let other = other
        .replace("{{paraData}}", "2")
        .replace("{{paragraphId}}", "2");
    if example_url(base, &sample, paragraph)?.origin()
        != example_url(base, &other, paragraph)?.origin()
    {
        return None;
    }
    Some(render(encoded_id))
}

// Metadata only. A complete set of fields may still require an unavailable
// script host. Never use this mask to plan requests or enable reader actions.
pub fn declared(rule: &Value) -> u8 {
    if !enabled(rule) || rule.get("deviceOrigin").is_some() {
        return 0;
    }
    let has = |key| !field(rule, key).is_empty();
    let mut mask = 0;
    let chapter = chapter_url(rule);
    if has("contentRule") && (has("chapterReviewUrl") || chapter.contains("{{chapter")) {
        mask |= CHAPTER;
    }
    if has("reviewSummaryUrl") && has("summaryListRule") && !detail_url(rule).is_empty()
        && (rule["summaryMap"] == true || (has("summaryParagraphIndexRule") && has("summaryCountRule")))
        && has("detailListRule") && has("detailContentRule")
    {
        mask |= PARAGRAPH;
    }
    mask
}

fn enabled(rule: &Value) -> bool {
    rule.is_object() && rule["enabled"] != false && rule["enabled"] != 0
        && !field(rule, "enabled").eq_ignore_ascii_case("false") && field(rule, "enabled") != "0"
}

pub fn flags(base: &str, rule: &Value) -> u8 {
    if !enabled(rule) {
        return 0;
    }
    let optional = |k, html| field(rule, k).is_empty() || selector(field(rule, k), html, false);
    let mut flags = 0;
    let list = field(rule, "reviewList");
    let html = list.starts_with("@css:");
    if selector(field(rule, "contentRule"), html, false)
        && (list.is_empty() || selector(list, html, true))
        && optional("reviewLinkRule", true)
        && optional("authorRule", html)
        && optional("postTimeRule", html)
        && endpoint(base, chapter_url(rule), false)
        && (chapter_url(rule).contains("{{chapter") || !field(rule, "chapterReviewUrl").is_empty())
    {
        flags |= CHAPTER;
    }
    let computed = |name| code(field(rule, name)).is_some() && rule["summaryMap"] != true;
    let detail = detail_url(rule);
    let html = field(rule, "detailListRule").starts_with("@css:");
    let public_script =
        |template| rule.get("deviceOrigin").is_none() && url_program(template).is_some();
    let summary = field(rule, "reviewSummaryUrl");
    if (endpoint(base, summary, false) || public_script(summary))
        && (endpoint(base, detail, true) || public_script(detail))
        && (selector(field(rule, "summaryListRule"), false, true) || computed("summaryListRule"))
        && (selector(field(rule, "detailContentRule"), html, false)
            || (!html && code(field(rule, "detailContentRule")).is_some()))
        && optional("detailNameRule", html)
        && optional("detailTimeRule", html)
        && (["detailHasMoreRule", "detailTotalRule"].iter().all(|k| field(rule, k).is_empty())
            || (!html && paged(detail)
                && optional("detailHasMoreRule", false) && optional("detailTotalRule", false)))
        && optional("summaryParagraphsRule", false)
        && (optional("summaryParagraphDataRule", false) || computed("summaryParagraphDataRule"))
        && (if rule["summaryMap"] == true {
            optional("summaryCountRule", false)
        } else {
            (selector(field(rule, "summaryParagraphIndexRule"), false, false)
                || computed("summaryParagraphIndexRule"))
                && (selector(field(rule, "summaryCountRule"), false, false)
                    || computed("summaryCountRule"))
        })
        && (detail.contains("{{paraIndex}}")
            || detail.contains("{{paraData}}")
            || detail.contains("{{paragraphId}}")
            || (public_script(detail)
                && (detail.contains("paraIndex") || detail.contains("paraData")))
            || rule["detailMap"] == true)
        && !(html && rule["detailMap"] == true)
        && selector(field(rule, "detailListRule"), html, true)
    {
        flags |= PARAGRAPH;
    }
    flags
}

pub fn add_capabilities(base: &str, raw: Option<&Value>, out: &mut Vec<String>) {
    let parsed;
    let rule = match raw {
        Some(Value::String(s)) => {
            parsed = serde_json::from_str(s).unwrap_or(Value::Null);
            &parsed
        }
        _ => raw.unwrap_or(&Value::Null),
    };
    let jj = Url::parse(base).ok().is_some_and(|u| {
        http(&u)
            && u.port().is_none()
            && matches!(u.host_str(), Some("m.jjwxc.net" | "www.jjwxc.net"))
    });
    let supported = if jj {
        PARAGRAPH | CHAPTER
    } else {
        flags(base, rule)
    };
    let advertised = declared(rule);
    if supported & PARAGRAPH != 0 {
        out.push("paragraphReview".into());
    } else if advertised & PARAGRAPH != 0 {
        out.push("paragraphReviewPending".into());
    }
    if supported & CHAPTER != 0 {
        out.push("chapterReview".into());
    } else if advertised & CHAPTER != 0 {
        out.push("chapterReviewPending".into());
    }
}

// Listing is static. Do not advertise an endpoint that explicitly needs
// a network bridge, login or device storage. The isolated runtime below
// has none of those capabilities even for indirect calls.
fn url_program(template: &str) -> Option<&str> {
    code(template).filter(|s| {
        !s.split(|c: char| !c.is_ascii_alphanumeric() && c != '_')
            .any(|word| {
                matches!(
                    word,
                    "java" | "source" | "fetch" | "XMLHttpRequest" | "cookie"
                )
            })
    })
}

pub fn paged(template: &str) -> bool {
    template.contains("{{page}}")
        || template.contains("{{offset}}")
        || url_program(template).is_some_and(|s| {
            s.split(|c: char| !c.is_ascii_alphanumeric() && c != '_')
                .any(|w| w == "page")
        })
}

// Use one bounded size for both the server offset and the visible rows.
// A numeric offset is not a server-supplied continuation URL.
pub fn page_size(rule: &Value, template: &str, reply: bool) -> usize {
    if !paged(template) {
        return 20;
    }
    let size = if reply { rule["replyPageSize"].as_u64() } else { None };
    size.or_else(|| rule["pageSize"].as_u64()).unwrap_or(20).clamp(1, 100) as usize
}

pub fn offset(rule: &Value, template: &str, reply: bool, page: u32) -> String {
    (u64::from(page.saturating_sub(1)) * page_size(rule, template, reply) as u64).to_string()
}

// An explicitly configured selector must point to one scalar. Do not turn
// a login page, an error envelope or a missing flag into a successful last page.
pub fn detail_paging(rule: &Value, root: &Value) -> ReviewResult<(Option<bool>, Option<u32>)> {
    let scalar = |key| -> ReviewResult<Option<&Value>> {
        let path = field(rule, key);
        if path.is_empty() {
            return Ok(None);
        }
        let values = jsonpath_lib::select(root, path).map_err(|_| "invalid review paging rule")?;
        match values.as_slice() {
            [value] => Ok(Some(*value)),
            _ => Err("missing review paging field"),
        }
    };
    let more = match scalar("detailHasMoreRule")? {
        None => None,
        Some(Value::Bool(value)) => Some(*value),
        Some(value) => match (value.as_u64(), value.as_str().map(str::trim)) {
            (Some(1), _) | (_, Some("1" | "true")) => Some(true),
            (Some(0), _) | (_, Some("0" | "false")) => Some(false),
            _ => return Err("invalid review paging flag"),
        },
    };
    let total = scalar("detailTotalRule")?.map(|v| {
        v.as_u64().and_then(|n| n.try_into().ok())
            .or_else(|| v.as_str()?.trim().parse::<u32>().ok())
            .ok_or("invalid review total")
    }).transpose()?;
    Ok((more, total))
}

// Imported selectors run only after a page arrives. The realm has no host
// functions, session, storage or HTTP client. No response becomes JS source.
fn code(rule: &str) -> Option<&str> {
    rule.strip_prefix("@js:")
        .or_else(|| rule.strip_prefix("<js>")?.strip_suffix("</js>"))
        .map(str::trim)
        .filter(|s| !s.is_empty() && s.len() <= 8192)
}

pub struct ReviewPage<'a> {
    pub book: &'a str,
    pub chapter: &'a str,
    pub library: &'a str,
}

type ReviewResult<T> = Result<T, &'static str>;

pub struct PublicQuery {
    pub url: Url,
    pub json: Option<String>,
}

// The same-origin check is applied to the final URL, independently of
// the source expression. Only a JSON query is accepted, no caller-supplied
// credentials, arbitrary headers, redirect options or script extensions.
fn public_query(site: &str, raw: &str) -> ReviewResult<PublicQuery> {
    if raw.len() > 65536 {
        return Err("review query too large");
    }
    let (path, options) = match raw
        .match_indices(',')
        .find(|(i, _)| raw[i + 1..].trim_start().starts_with('{'))
    {
        None => (raw, None),
        Some((i, _)) => (&raw[..i], Some(&raw[i + 1..])),
    };
    let url = resolve(site, path.trim(), &[]).ok_or("invalid review URL")?;
    let base = Url::parse(site).map_err(|_| "invalid site")?;
    if url.origin() != base.origin() || url.fragment().is_some() {
        return Err("invalid review host");
    }
    let mut json = None;
    if let Some(options) = options {
        let mut opts = serde_json::from_str::<serde_json::Map<String, Value>>(options)
            .map_err(|_| "invalid query options")?;
        if let Some(headers) = opts.remove("headers") {
            let headers = headers.as_object().ok_or("invalid headers")?;
            for (name, value) in headers {
                if !name.eq_ignore_ascii_case("content-type")
                    || !value.as_str().is_some_and(|v| {
                        v.split(';')
                            .next()
                            .unwrap_or("")
                            .trim()
                            .eq_ignore_ascii_case("application/json")
                    })
                {
                    return Err("unsupported review header");
                }
            }
        }
        let method = opts
            .remove("method")
            .unwrap_or_else(|| Value::String("GET".into()));
        match method.as_str().map(str::to_ascii_uppercase).as_deref() {
            Some("GET") => {}
            Some("POST") => {
                let body = match opts.remove("body") {
                    Some(Value::String(text)) => {
                        serde_json::from_str(&text).map_err(|_| "invalid review JSON")?
                    }
                    Some(value) => value,
                    None => return Err("missing review query"),
                };
                if !body.is_object() {
                    return Err("invalid JSON query");
                }
                let text = body.to_string();
                if text.len() > 32768 {
                    return Err("review query too large");
                }
                json = Some(text);
            }
            _ => return Err("unsupported review method"),
        }
        if !opts.is_empty() {
            return Err("unsupported review options");
        }
    }
    Ok(PublicQuery { url, json })
}

// Some public APIs serialize their data object twice or prefix JSON with a
// UTF-8 BOM. A service error must not be mistaken for an empty conversation.
pub fn response(bytes: &[u8]) -> ReviewResult<Value> {
    let bytes = bytes.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(bytes);
    let mut root: Value = serde_json::from_slice(bytes).map_err(|_| "invalid review JSON")?;
    // Validate the service envelope before any rule can mistake an
    // access error for a successful response containing no comments.
    let check = |v: &Value| -> ReviewResult<()> {
        if v["ok"] == false || v["success"] == false
            || v.get("code").filter(|code| !code.is_null()).is_some_and(|code| {
                !matches!(code.as_i64().or_else(|| code.as_str()?.parse().ok()), Some(0 | 200))
            })
        {
            return Err("review unavailable");
        }
        Ok(())
    };
    check(&root)?;
    if let Some(text) = root["data"].as_str() {
        let data = text.trim_start_matches('\u{feff}').trim_start();
        if data.starts_with(['{', '[']) {
            root["data"] = serde_json::from_str(data).map_err(|_| "invalid review data")?;
        }
    }
    if root["data"].is_object() && (root["data"].get("data").is_some()
        || root["data"].get("success").is_some() || root["data"].get("ok").is_some())
    {
        check(&root["data"])?;
    }
    Ok(root)
}

impl ReviewPage<'_> {
    fn run<T>(&self, f: impl FnOnce(rquickjs::Ctx<'_>) -> rquickjs::Result<T>) -> ReviewResult<T> {
        use std::time::{Duration, Instant};
        if self.library.len() > 256 * 1024 {
            return Err("review library too large");
        }
        let vm = rquickjs::Runtime::new().map_err(|_| "review runtime")?;
        vm.set_memory_limit(8 * 1024 * 1024);
        vm.set_max_stack_size(256 * 1024);
        let until = Instant::now() + Duration::from_millis(750);
        vm.set_interrupt_handler(Some(Box::new(move || Instant::now() >= until)));
        let context = rquickjs::Context::full(&vm).map_err(|_| "review context")?;
        let out = context
            .with(|ctx| {
                let globals = ctx.globals();
                globals.set("baseUrl", self.chapter)?;
                let book = rquickjs::Object::new(ctx.clone())?;
                book.set("bookUrl", self.book)?;
                globals.set("book", book)?;
                let chapter = rquickjs::Object::new(ctx.clone())?;
                chapter.set("url", self.chapter)?;
                globals.set("chapter", chapter)?;
                if !self.library.is_empty() {
                    if self.library.contains("Packages.java") {
                        ctx.eval::<(), _>(include_str!("script_namespaces.js"))?;
                    }
                    if self.library.contains("CryptoJS.enc.Utf8") && !self.library.contains("var CryptoJS") {
                        ctx.eval::<(), _>(include_str!("script_utf8.js"))?;
                    }
                    ctx.eval::<(), _>(self.library)?;
                }
                f(ctx)
            })
            .map_err(|_| "invalid review script")?;
        if vm.is_job_pending() || Instant::now() >= until {
            return Err("review budget exceeded");
        }
        Ok(out)
    }

    // Scripted endpoints may only query a public same-origin resource.
    // An opaque comment ID cannot redirect the reader to another host.
    pub fn endpoint(
        &self,
        site: &str,
        template: &str,
        index: usize,
        data: &str,
        page: u32,
    ) -> ReviewResult<Option<PublicQuery>> {
        let Some(program) = url_program(template) else {
            return Ok(None);
        };
        let raw: String = self.run(|ctx| {
            ctx.globals().set("paraIndex", index as u32)?;
            ctx.globals().set("paraData", data)?;
            ctx.globals().set("page", page)?;
            ctx.eval(program)
        })?;
        public_query(site, raw.trim()).map(Some)
    }

    // Run the list transform once, then evaluate each computed field against
    // its row. JSONPath siblings still read the unmodified input row.
    pub fn summary(&self, rule: &Value, root: &Value) -> ReviewResult<Option<Vec<[String; 3]>>> {
        let list = field(rule, "summaryListRule");
        let keys = [
            "summaryParagraphIndexRule",
            "summaryCountRule",
            "summaryParagraphDataRule",
        ];
        let selectors = keys.map(|k| field(rule, k));
        if code(list).is_none() && selectors.iter().all(|s| code(s).is_none()) {
            return Ok(None);
        }
        let rows = if code(list).is_none() {
            let result = jsonpath_lib::select(root, list).map_err(|_| "invalid review list")?;
            if result.len() > 4096 {
                return Err("review row limit");
            }
            if let [Value::Array(items)] = result.as_slice() {
                serde_json::to_string(items)
            } else {
                serde_json::to_string(&result)
            }
        } else {
            serde_json::to_string(root)
        }
        .map_err(|_| "invalid review rows")?;
        let encoded = self.transform(&rows, code(list), &selectors)?;
        let mut result = Vec::new();
        for pair in &encoded {
            let mut fields = [String::new(), String::new(), String::new()];
            for (i, key) in selectors.iter().enumerate() {
                if key.is_empty() {
                    continue;
                }
                let value = if code(key).is_some() {
                    &pair[1][i]
                } else {
                    jsonpath_lib::select(&pair[0], key)
                        .ok()
                        .and_then(|r| r.first().copied())
                        .unwrap_or(&Value::Null)
                };
                fields[i] = match value {
                    Value::Number(n) => n.to_string(),
                    Value::String(s) => s.trim().to_owned(),
                    _ => String::new(),
                };
            }
            result.push(fields);
        }
        Ok(Some(result))
    }

    pub fn bodies(&self, selector: &str, rows: &[&Value]) -> ReviewResult<Option<Vec<String>>> {
        if code(selector).is_none() {
            return Ok(None);
        }
        let input = serde_json::to_string(rows).map_err(|_| "review input")?;
        let encoded = self.transform(&input, None, &[selector])?;
        if encoded.len() != rows.len() {
            return Err("review length mismatch");
        }
        Ok(Some(
            encoded
                .into_iter()
                .map(|pair| {
                    let value = &pair[1][0];
                    let raw = value.as_str().unwrap_or("");
                    if let Some(text) = value["text"].as_str() {
                        return text.to_owned();
                    }
                    if raw.trim_start().starts_with('{') {
                        if let Ok(obj) = serde_json::from_str::<Value>(raw) {
                            return obj["text"].as_str().unwrap_or("").to_owned();
                        }
                    }
                    raw.to_owned()
                })
                .collect(),
        ))
    }

    fn transform(
        &self,
        input: &str,
        list: Option<&str>,
        selectors: &[&str],
    ) -> ReviewResult<Vec<Value>> {
        if input.len() > 1024 * 1024 {
            return Err("review input limit");
        }
        let scripts =
            serde_json::to_string(&selectors.iter().map(|s| code(s)).collect::<Vec<_>>()).unwrap();
        let output:String=self.run(|ctx|{
            let apply:rquickjs::Function=ctx.eval(r#"
            (function(raw, list, fields){
                const own = (o,k) => Object.prototype.hasOwnProperty.call(o,k);
                function wrap(o) {
                    if (o===null || typeof o!=='object') return o;
                    return new Proxy(o,{get(t,k){
                        if (own(t,k)) return wrap(t[k]);
                        if (k==='get') return x => own(t,x) ? wrap(t[x]) : null;
                        if (k==='size' && Array.isArray(t)) return () => t.length;
                        if (k==='containsKey') return x => own(t,x);
                        return t[k];
                    }});
                }
                function select(program,src) { let result=src; return eval(program); }
                const rows=list ? select(list,raw) : JSON.parse(raw);
                if (!Array.isArray(rows) || rows.length>4096) throw Error();
                return JSON.stringify(rows.map(row=>{
                    const src=wrap(row);
                    return [fields.every(Boolean)?null:row,fields.map(fn=>fn ? select(fn,src):null)];
                }));
            })"#)?;
            apply.call((input,list,ctx.json_parse(scripts)?))
        })?;
        if output.len() > 2 * 1024 * 1024 {
            return Err("review output limit");
        }
        serde_json::from_str(&output).map_err(|_| "review result")
    }
}
