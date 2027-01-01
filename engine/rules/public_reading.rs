// SPDX-License-Identifier: AGPL-3.0-only
//! An optional, data-only public transport for imported app-style book rules.
//! A profile is useless without both the matching local library and selectors.
//! It supplies no scripts, credentials, fallback servers, or inline HTTP powers.
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use url::Url;

type Result<T> = std::result::Result<T, &'static str>;

pub const PROFILE: &str = "legadoPlusPublicReading";
pub const ATTACH: &str = "legadoPlusAttach";
pub const MISSING: &str = "请先导入与公开阅读配置匹配的原书源";
pub const MISMATCH: &str = "原书源版本或规则不匹配，请更新公开阅读配置";
pub const INVALID: &str = "公开阅读配置无效";
pub const ADDRESS: &str = "地址不属于这份公开阅读配置";
pub const DENIED: &str = "公开接口拒绝访问";
pub const EMPTY: &str = "公开检索没有返回有效数据，请稍后重试";
pub const DIRECTORY: &str = "官网返回的章节目录不完整，请稍后重试";
pub const DIRECTORY_FORMAT: &str = "无法识别官网返回的目录页，请稍后重试";
pub const DIRECTORY_ID: &str = "官网返回的作品编号不符，请重新搜索";
pub const DIRECTORY_EMPTY: &str = "官网未返回分卷目录，请稍后重试";
pub const CHAPTER: &str = "官网未提供匹配的公开正文";
pub const REQUIRED: &str = "该规则需要设备授权，请先导入公开阅读配置";

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Face {
    url: String,
    sha256: String,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Profile {
    version: u8,
    library_sha256: String,
    website: String,
    search: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    comments: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    font: Option<Face>,
}

fn digest(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}

fn number(s: &str) -> bool {
    (12..=22).contains(&s.len()) && s.bytes().all(|c| c.is_ascii_digit())
}

fn endpoint(raw: &str) -> Result<Url> {
    if raw.len() > 2048
        || raw.contains(['\\', '{', '}', '@', '#', ','])
        || raw.bytes().any(|c| c <= 32 || c >= 127)
    {
        return Err(INVALID);
    }
    let url = Url::parse(raw).map_err(|_| INVALID)?;
    let domain = url.domain().ok_or(INVALID)?;
    if url.scheme() != "https"
        || url.port().is_some()
        || !domain.contains('.')
        || domain.ends_with('.')
        || domain.ends_with(".local")
        || domain.ends_with(".localhost")
        || !url.username().is_empty()
        || url.password().is_some()
        || url.fragment().is_some()
        || !url
            .path()
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"/_-.~".contains(&b))
        || url.as_str().trim_end_matches('/') != raw.trim_end_matches('/')
    {
        return Err(INVALID);
    }
    Ok(url)
}

fn text<'a>(source: &'a Value, key: &str) -> &'a str {
    source[key].as_str().unwrap_or_default()
}

pub fn needs_profile(search: &str) -> bool {
    let Some((_, code)) = search.split_once("@js:") else {
        return false;
    };
    code.trim() == "fqBind(java,source);result=fqSearchApp(key,page)"
}

impl Profile {
    pub fn parse(value: &Value) -> Result<Self> {
        let p: Profile = serde_json::from_value(value.clone()).map_err(|_| INVALID)?;
        if p.version != 1
            || !digest(&p.library_sha256)
            || endpoint(&p.website)?.origin().ascii_serialization() != p.website
        {
            return Err(INVALID);
        }
        let search = endpoint(&p.search)?;
        let mut keys = HashSet::new();
        for (name, value) in search.query_pairs() {
            if !matches!(
                name.as_ref(),
                "device_platform" | "parent_enterfrom" | "aid"
            ) || !keys.insert(name)
                || value.len() > 80
                || !value
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
            {
                return Err(INVALID);
            }
        }
        if let Some(root) = &p.comments {
            if endpoint(root)?.query().is_some() || !root.ends_with('/') {
                return Err(INVALID);
            }
        }
        if let Some(face) = &p.font {
            if endpoint(&face.url)?.query().is_some() || !digest(&face.sha256) {
                return Err(INVALID);
            }
        }
        Ok(p)
    }

    fn check(&self, raw: &Value) -> Result<()> {
        let url = text(raw, "bookSourceUrl");
        let lib = raw["jsLib"].as_str().ok_or(MISMATCH)?;
        if endpoint(url)?.origin().ascii_serialization() != url
            || !needs_profile(text(raw, "searchUrl"))
            || raw["bookSourceType"] != 0
            || !lib.contains(&format!(
                "{}/api/author/search/search_book/v1",
                self.website
            ))
            || raw["ruleToc"]["chapterUrl"]
                != format!("{}/robots.txt?x={{{{$..item_id}}}}", self.website)
            || raw["ruleToc"]["chapterList"] != "$.data.item_data_list[*]"
            || raw["ruleToc"]["chapterName"] != "$..title"
            || raw["ruleBookInfo"]["init"] != "$.data.book_info"
            || !text(&raw["ruleSearch"], "bookList")
                .split("||")
                .any(|x| x.trim() == "$.data.search_book_data_list[*]")
            || !text(raw, "loginUrl").trim().is_empty()
            || !raw["loginUi"].is_null()
            || !raw["loginWebAuth"].is_null()
            || !raw["legadoPlusWeb"].is_null()
            || format!("{:x}", Sha256::digest(lib.as_bytes())) != self.library_sha256
        {
            return Err(MISMATCH);
        }
        Ok(())
    }

    // Two imports may have different original scripts, but share the same
    // anonymous read path. Only fold aliases in a combined title search.
    pub fn route_key(&self) -> String {
        let fields = json!([
            self.version,
            self.website,
            self.search,
            self.comments,
            self.font
        ]);
        format!("{:x}", Sha256::digest(fields.to_string().as_bytes()))
    }

    pub fn review(&self) -> Value {
        let Some(root) = &self.comments else {
            return Value::Null;
        };
        let base = root.to_owned() + "{{bookId}}/{{chapterId}}/comments";
        json!({
            "enabled":true, "summaryMap":true, "indexBase":0, "publicReadingSite":self.website,
            "reviewSummaryUrl":base.clone()+"/stats", "summaryListRule":"$.data",
            "reviewDetailUrl":base+"?para={{paraIndex}}&cursor={{offset}}&sort=1",
            "pageSize":20, "detailListRule":"$.data.comments[*]", "detailContentRule":"$.text",
            "detailNameRule":"$.user", "detailHasMoreRule":"$.data.has_more", "detailTotalRule":"$.data.total"
        })
    }

    // No code path accepts an address from a search hit, comment, or response.
    // The browser-facing origin comes from the original table of contents.
    pub fn search_url(&self, key: &str, page: u32) -> Result<String> {
        let word = key.trim();
        let word = word
            .strip_prefix('《')
            .and_then(|w| w.strip_suffix('》'))
            .unwrap_or(word)
            .trim();
        if word.is_empty() || word.len() > 1024 || word.chars().any(char::is_control) || page == 0 {
            return Err("请输入书名、作者或作品编号");
        }
        if number(word) {
            return Ok(format!("{}/page/{word}", self.website));
        }
        if word.contains("://") {
            let link = word
                .split_whitespace()
                .find(|s| s.contains("://"))
                .ok_or(ADDRESS)?;
            let u = Url::parse(link).map_err(|_| ADDRESS)?;
            let id = u
                .path()
                .trim_end_matches('/')
                .strip_prefix("/page/")
                .ok_or(ADDRESS)?;
            if u.origin().ascii_serialization() != self.website
                || !u.username().is_empty()
                || u.password().is_some()
                || !number(id)
            {
                return Err(ADDRESS);
            }
            return Ok(format!("{}/page/{id}", self.website));
        }
        let mut u = endpoint(&self.search)?;
        u.query_pairs_mut()
            .append_pair("offset", &(u64::from(page - 1) * 10).to_string())
            .append_pair("q", word);
        Ok(u.into())
    }

    pub fn check_read(&self, address: &str) -> Result<()> {
        if self.page_id(address, "page").is_some() || self.page_id(address, "reader").is_some() {
            Ok(())
        } else {
            Err(ADDRESS)
        }
    }

    fn page_id<'a>(&self, address: &'a str, part: &str) -> Option<&'a str> {
        let id = address
            .strip_prefix(&self.website)?
            .strip_prefix('/')?
            .strip_prefix(part)?
            .strip_prefix('/')?;
        number(id).then_some(id)
    }

    fn query(&self, address: &str) -> Result<String> {
        let u = Url::parse(address).map_err(|_| ADDRESS)?;
        let mut pairs = u.query_pairs().collect::<Vec<_>>().into_iter().rev();
        let (q, word) = pairs.next().ok_or(ADDRESS)?;
        let (key, value) = pairs.next().ok_or(ADDRESS)?;
        let skip = value.parse::<u64>().map_err(|_| ADDRESS)?;
        if q != "q"
            || key != "offset"
            || skip % 10 != 0
            || skip / 10 >= u32::MAX as u64
            || self.search_url(&word, (skip / 10 + 1) as u32)? != address
        {
            return Err(ADDRESS);
        }
        Ok(word.into_owned())
    }
}

pub fn attach(original: &Value, patch: &Value) -> Result<Value> {
    if original["bookSourceUrl"] != patch["bookSourceUrl"] {
        return Err(MISMATCH);
    }
    let profile = Profile::parse(&patch[ATTACH])?;
    profile.check(original)?;
    serde_json::to_value(profile).map_err(|_| INVALID)
}

// Build an ephemeral reader view. The editor, subscriptions and WebDAV retain
// the original selectors and library, along with only the small data profile.
pub fn view(raw: &Value) -> Result<Value> {
    let p = Profile::parse(&raw[PROFILE])?;
    p.check(raw)?;
    let site = &p.website;
    let mut content = json!({"content":"@css:.muye-reader-content p@text"});
    if let Some(font) = &p.font {
        content["webFont"] = json!({"auto":true,"faces":[font]});
    }
    let mut source = json!({
        "bookSourceUrl":raw["bookSourceUrl"], "bookSourceName":raw["bookSourceName"],
        "enabledCookieJar":false, "enabledExplore":false, "bookSourceType":0,
        "bookUrlPattern":format!("{}/page/[0-9]+",regex::escape(site)),
        "searchUrl":p.search,"legadoPlusPublicRoute":p.route_key(),
        "ruleSearch":{
            "bookList":"$.data.search_book_data_list[*]", "name":"$.book_name", "author":"$.author",
            "coverUrl":"$.thumb_url", "intro":"$.abstract", "kind":"$.category",
            "bookUrl":format!("{site}/page/{{{{$.book_id}}}}")
        },
        "ruleBookInfo":{
            "init":raw["ruleBookInfo"]["init"],"name":"book_name","author":"author",
            "intro":"abstract","wordCount":"word_number","kind":"category",
            "coverUrl":"thumb_url", "lastChapter":"last_chapter_title"
        },
        "ruleToc":{
            "chapterList":raw["ruleToc"]["chapterList"],"chapterName":raw["ruleToc"]["chapterName"],
            "chapterUrl":format!("{site}/reader/{{{{$.item_id}}}}")
        },
        "ruleContent":content
    });
    if p.comments.is_some() {
        source["ruleReview"] = p.review();
    }
    for key in [
        "enabled",
        "bookSourceGroup",
        "kindleSourceFile",
        "concurrentRate",
        PROFILE,
    ] {
        if let Some(v) = raw.get(key) {
            source[key] = v.clone();
        }
    }
    Ok(source)
}

// Hydration data is a large JSON object, often containing metadata for several
// unrelated books. Deserialize only the selected book and its ordered volumes.
#[derive(Deserialize)]
struct Directory {
    page: Book,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Book {
    book_id: String,
    book_name: String,
    author: String,
    genre: String,
    #[serde(default)]
    thumb_url: String,
    #[serde(default)]
    category: String,
    #[serde(default, rename = "abstract")]
    intro: String,
    #[serde(default)]
    last_chapter_title: String,
    word_number: Option<u64>,
    chapter_total: usize,
    chapter_list_with_volume: Vec<Vec<Entry>>,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Entry {
    item_id: String,
    title: String,
    #[serde(default)]
    is_chapter_lock: Value,
}

fn image(value: &str) -> &str {
    if value.len() <= 4096
        && Url::parse(value).is_ok_and(|u| {
            u.scheme() == "https"
                && u.domain().is_some()
                && u.username().is_empty()
                && u.password().is_none()
        })
    {
        value
    } else {
        ""
    }
}

fn directory(id: &str, html: &str) -> Result<String> {
    let book = super::page_state::initial::<Directory>(&scraper::Html::parse_document(html))
        .ok_or(DIRECTORY_FORMAT)?
        .page;
    if id != book.book_id {
        return Err(DIRECTORY_ID);
    }
    if book.book_name.trim().is_empty()
        || !matches!(book.genre.as_str(), "0" | "6")
        || book.chapter_total == 0
        || book.chapter_total > 100_000
    {
        return Err(DIRECTORY);
    }
    let mut seen = HashSet::new();
    let mut chapters = Vec::new();
    for item in book.chapter_list_with_volume.iter().flatten() {
        if !number(&item.item_id)
            || item.title.trim().is_empty()
            || !seen.insert(&item.item_id)
            || chapters.len() >= book.chapter_total
        {
            return Err(DIRECTORY);
        }
        let mut chapter = json!({"item_id":item.item_id,"title":item.title});
        // A directory hint is for display only. Always check the chapter page itself.
        if item.is_chapter_lock.as_bool() == Some(true) {
            chapter["web_preview"] = Value::Bool(true);
        }
        chapters.push(chapter);
    }
    if chapters.is_empty() {
        return Err(DIRECTORY_EMPTY);
    }
    if chapters.len() != book.chapter_total {
        return Err(DIRECTORY);
    }
    let info = json!({"book_name":book.book_name,"book_id":id,"author":book.author,"thumb_url":image(&book.thumb_url),
        "abstract":book.intro,"category":book.category,"word_number":book.word_number.map(|v|v.to_string()).unwrap_or_default(),
        "last_chapter_title":book.last_chapter_title});
    Ok(json!({"data":{"book_info":&info,"search_book_data_list":[&info],"item_data_list":chapters,"has_more":false}}).to_string())
}

fn normalized(s: &str) -> String {
    s.chars()
        .filter(|c| !c.is_whitespace() && !matches!(c, '《' | '》'))
        .flat_map(char::to_lowercase)
        .collect()
}

fn results(keyword: &str, body: &str) -> Result<String> {
    let data: Value = serde_json::from_str(body).map_err(|_| EMPTY)?;
    if data["code"] != 0 && data["code"] != "0" {
        return Err(EMPTY);
    }
    let rows = data["data"]["ret_data"].as_array().ok_or(EMPTY)?;
    let query = normalized(keyword);
    if rows.len() > 500 || query.is_empty() {
        return Err(EMPTY);
    }
    let mut seen = HashSet::new();
    let mut hits = Vec::new();
    let mut other = Vec::new();
    for item in rows {
        let id = text(item, "book_id");
        let title = text(item, "title");
        let name = normalized(title);
        let author = text(item, "author");
        if !number(id)
            || name.is_empty()
            || !matches!(text(item, "genre"), "0" | "6")
            || !(name.contains(&query) || normalized(author).contains(&query))
            || !seen.insert(id)
        {
            continue;
        }
        let target = if name == query { &mut hits } else { &mut other };
        target.push(
            json!({"book_id":id,"book_name":title,"author":author,"category":text(item,"category"),
            "abstract":text(item,"abstract"),"thumb_url":image(text(item,"thumb_url"))}),
        );
    }
    hits.append(&mut other);
    let more = &data["data"]["has_more"];
    Ok(json!({"data":{"search_book_data_list":hits,"has_more":more==true || more==1 || more=="1"}}).to_string())
}

impl Profile {
    pub fn accepts(&self, address: &str) -> Result<()> {
        if self.check_read(address).is_ok() {
            return Ok(());
        }
        self.query(address).map(|_| ())
    }

    // Only request targets generated for this profile may be parsed. Fail
    // closed on missing public chapter metadata, including server challenges.
    pub fn page(&self, address: &str, body: &str) -> Result<Option<String>> {
        if let Some(id) = self.page_id(address, "reader") {
            match super::page_state::chapter_lock(body, id) {
                Some(true) => Err(super::page_state::PREVIEW),
                Some(false) => Ok(None),
                None => Err(CHAPTER),
            }
        } else if let Some(id) = self.page_id(address, "page") {
            directory(id, body).map(Some)
        } else {
            results(&self.query(address)?, body).map(Some)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const BOOK: &str = "9223372036854775809";
    const CH: &str = "9223372036854775810";
    fn fixture() -> (Value, Value) {
        let lib = "/* https://books.example/api/author/search/search_book/v1 */";
        let raw = json!({
            "bookSourceUrl":"https://mirror.example","bookSourceType":0,"bookSourceName":"sample",
            "searchUrl":"@js:fqBind(java,source);result=fqSearchApp(key,page)","jsLib":lib,
            "enabledCookieJar":true, "header":"do not copy", "loginCheckJs":"do not execute",
            "ruleSearch":{"bookList":"$.data.search_book_data_list[*]||$.data.fallback"},
            "ruleBookInfo":{"init":"$.data.book_info"},
            "ruleToc":{"chapterList":"$.data.item_data_list[*]","chapterName":"$..title",
                "chapterUrl":"https://books.example/robots.txt?x={{$..item_id}}"}
        });
        let patch = json!({"bookSourceUrl":raw["bookSourceUrl"], ATTACH:{
            "version":1,"librarySha256":format!("{:x}",Sha256::digest(lib.as_bytes())),
            "search":"https://find.example/title?aid=123","website":"https://books.example",
            "comments":"https://discussion.example/public/"
        }});
        (raw, patch)
    }
    fn state(value: Value) -> String {
        format!("<html><body><script>window.__INITIAL_STATE__={value};</script></body></html>")
    }
    #[test]
    fn combined_search_groups_only_identical_public_routes() {
        let (mut raw, patch) = fixture();
        raw[PROFILE] = attach(&raw, &patch).unwrap();
        let profile = raw[PROFILE].clone();
        let key = |v: &Value| Profile::parse(v).unwrap().route_key();
        assert_eq!(view(&raw).unwrap()["legadoPlusPublicRoute"], key(&profile));
        let mut alias = profile.clone();
        alias["librarySha256"] = json!("a".repeat(64));
        assert_eq!(key(&alias), key(&profile));
        for (name, value) in [
            ("search", json!("https://find.example/other")),
            ("website", json!("https://other.example")),
            ("comments", Value::Null),
            (
                "font",
                json!({"url":"https://font.example/main.otf","sha256":"b".repeat(64)}),
            ),
        ] {
            let mut other = alias.clone();
            other[name] = value;
            assert_ne!(key(&other), key(&profile));
        }
    }
    #[test]
    fn projection_is_separate_and_requires_match() {
        let (mut raw, mut patch) = fixture();
        raw[PROFILE] = attach(&raw, &patch).unwrap();
        let public = view(&raw).unwrap();
        for key in [
            "header",
            "loginCheckJs",
            "jsLib",
            "loginUrl",
            "loginWebAuth",
        ] {
            assert!(public.get(key).is_none());
        }
        assert_eq!(public["enabledCookieJar"], false);
        assert_eq!(public["bookSourceUrl"], "https://mirror.example");
        assert_eq!(
            public["ruleReview"]["publicReadingSite"],
            "https://books.example"
        );
        assert!(raw["jsLib"].is_string());
        patch[ATTACH].as_object_mut().unwrap().remove("comments");
        raw[PROFILE] = attach(&raw, &patch).unwrap();
        assert!(view(&raw).unwrap().get("ruleReview").is_none());
        for (name, change) in [
            ("bookSourceType", json!(2)),
            ("jsLib", json!("replaced")),
            ("bookSourceUrl", json!("https://other.example")),
            ("loginUrl", json!("https://auth.example")),
            (
                "searchUrl",
                json!("@js:fqBind(java,source);result=fqSearchAppT(key,page,8)"),
            ),
            ("loginUi", json!(["email"])),
            ("legadoPlusWeb", json!({})),
            ("ruleToc", json!({})),
        ] {
            let mut changed = raw.clone();
            changed[name] = change;
            assert_eq!(attach(&changed, &patch), Err(MISMATCH));
        }
        assert!(!needs_profile(
            "@js:fqBind(java,source);result=fqSearchAppT(key,page,8)"
        ));
    }
    #[test]
    fn strict_https_query_and_chapter_routes() {
        let profile = fixture().1[ATTACH].clone();
        for url in [
            "http://find.example/",
            "https://127.0.0.1/",
            "https://lan.local/",
            "https://a@find.example/",
            "https://find.example/title?q=override",
            "https://find.example/?aid=12&aid=13",
            "https://find.example/a#z",
        ] {
            let mut bad = profile.clone();
            bad["search"] = json!(url);
            assert!(Profile::parse(&bad).is_err());
        }
        let mut bad = profile.clone();
        bad["cookie"] = json!("forbidden");
        assert!(Profile::parse(&bad).is_err());
        let p = Profile::parse(&profile).unwrap();
        let url = p.search_url("《甲 &q=乙》", 2).unwrap();
        assert_eq!(p.query(&url).unwrap(), "甲 &q=乙");
        assert_eq!(Url::parse(&url).unwrap().query_pairs().count(), 3);
        assert!(url.contains("&offset=10&"));
        assert_eq!(p.accepts(&format!("{url}&aid=2")), Err(ADDRESS));
        assert!(p.search_url("", 1).is_err());
        let book = format!("https://books.example/page/{BOOK}");
        assert_eq!(p.search_url(BOOK, 1).unwrap(), book);
        assert_eq!(p.search_url(&format!("{book}?ref=abc"), 1).unwrap(), book);
        assert!(p
            .search_url(&format!("https://other.example/page/{BOOK}"), 1)
            .is_err());
        for link in [
            format!("{book}/"),
            format!("{book}?x=1"),
            format!("https://mirror.example/reader/{CH}"),
            format!("https://books.example.invalid/reader/{CH}"),
            url,
        ] {
            assert_eq!(p.check_read(&link), Err(ADDRESS));
        }
    }
    #[test]
    fn keep_exact_first_without_reusing_hit_urls_or_rounding_ids() {
        let body = json!({"code":0,"data":{"has_more":1,"ret_data":[
            {"book_id":CH,"title":"远山记","genre":"0"},
            {"book_id":BOOK,"title":"远山","author":"示例","genre":"6","thumb_url":"file:///unused",
                "url":"https://other.example/reader/123"},
            {"book_id":BOOK,"title":"远山","genre":"0"},
            {"book_id":"1234567891234","title":"远山","genre":"4"},
            {"book_id":"1234567891235","title":"海","genre":"0"}
        ]}});
        let value: Value =
            serde_json::from_str(&results("远山", &body.to_string()).unwrap()).unwrap();
        let hits = value["data"]["search_book_data_list"].as_array().unwrap();
        assert_eq!(hits.len(), 2);
        assert_eq!(hits[0]["book_id"], BOOK);
        assert_eq!(hits[0]["thumb_url"], "");
        assert!(hits[0].get("url").is_none());
        assert_eq!(value["data"]["has_more"], true);
        assert_eq!(results("远山", ""), Err(EMPTY));
        assert_eq!(results("远山", r#"{"code":403}"#), Err(EMPTY));
    }
    #[test]
    fn verify_order_and_completeness_before_caching() {
        let mut book = json!({"page":{
            "bookId":BOOK,"bookName":"远山","author":"甲","genre":"0","chapterTotal":2,
            "chapterListWithVolume":[[{"itemId":CH,"title":"一"}],[{"itemId":BOOK,"title":"二"}]]
        }});
        book["page"]["chapterListWithVolume"][1][0]["isChapterLock"] = json!(true);
        let raw = directory(BOOK, &state(book.clone())).unwrap();
        let v: Value = serde_json::from_str(&raw).unwrap();
        assert_eq!(v["data"]["item_data_list"][1]["title"], "二");
        assert_eq!(v["data"]["item_data_list"][1]["web_preview"], true);
        assert!(v["data"]["item_data_list"][0].get("web_preview").is_none());
        assert_eq!(directory(CH, &state(book.clone())), Err(DIRECTORY_ID));
        assert_eq!(directory(BOOK, "<html></html>"), Err(DIRECTORY_FORMAT));
        // A mobile layout can return unrelated suggestions and a partial flat
        // list. Do not cache it as the complete ordered directory.
        let mut mobile = book.clone();
        mobile["page"]["chapterTotal"] = json!(1496);
        mobile["page"]["chapterList"] = mobile["page"]["chapterListWithVolume"][0].clone();
        mobile["page"]["chapterListWithVolume"] = json!([]);
        assert_eq!(directory(BOOK, &state(mobile)), Err(DIRECTORY_EMPTY));
        book["page"]["chapterTotal"] = json!(3);
        assert_eq!(directory(BOOK, &state(book.clone())), Err(DIRECTORY));
        book["page"]["chapterTotal"] = json!(2);
        book["page"]["chapterListWithVolume"][1][0]["itemId"] = json!(CH);
        assert_eq!(directory(BOOK, &state(book)), Err(DIRECTORY));
        let p = Profile::parse(&fixture().1[ATTACH]).unwrap();
        let url = format!("https://books.example/reader/{CH}");
        let page = |id: &str, lock: bool| {
            state(json!({"reader":{"chapterData":{"itemId":id,"isChapterLock":lock}}}))
        };
        assert_eq!(p.page(&url, &page(CH, false)), Ok(None));
        assert_eq!(p.page(&url, &page(BOOK, false)), Err(CHAPTER));
        assert_eq!(
            p.page(&url, &page(CH, true)),
            Err(super::super::page_state::PREVIEW)
        );
        assert_eq!(p.page(&url, "<html>error</html>"), Err(CHAPTER));
    }
}
