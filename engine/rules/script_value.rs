// SPDX-License-Identifier: AGPL-3.0-only
//! Values crossing the script boundary in both readers. This module never
//! installs a platform bridge. The caller owns the runtime and its limits.
use rquickjs::{qjs, Ctx, FromJs, Result, Value};
use std::{ffi::CString, sync::OnceLock};

#[path = "script_library.rs"]
pub(crate) mod library;

/// A fixed reader shim, compiled once per process. Cache only instructions:
/// objects, bindings and globals must always belong to the calling context.
/// QuickJS bytecode is private to this build. Never persist or import it.
pub(crate) struct Builtin {
    source: &'static str,
    bytecode: OnceLock<Box<[u8]>>,
}

impl Builtin {
    pub(crate) const fn new(source: &'static str) -> Self {
        Self {
            source,
            bytecode: OnceLock::new(),
        }
    }

    pub(crate) fn eval<'js, T: FromJs<'js>>(&'static self, ctx: &Ctx<'js>) -> Result<T> {
        let raw = ctx.as_raw().as_ptr();
        // SAFETY: the only bytes accepted by ReadObject are produced below
        // from this built-in source by this very QuickJS binary. No ROM_DATA
        // flags: each invocation allocates a new program in the active realm.
        let value = unsafe {
            let program = if let Some(bytes) = self.bytecode.get() {
                qjs::JS_ReadObject(
                    raw,
                    bytes.as_ptr(),
                    bytes.len() as _,
                    qjs::JS_READ_OBJ_BYTECODE as _,
                )
            } else {
                let source = CString::new(self.source)?;
                let flags = qjs::JS_EVAL_TYPE_GLOBAL
                    | qjs::JS_EVAL_FLAG_STRICT
                    | qjs::JS_EVAL_FLAG_COMPILE_ONLY;
                let program = qjs::JS_Eval(
                    raw,
                    source.as_ptr(),
                    self.source.len() as _,
                    c"eval_script".as_ptr(),
                    flags as _,
                );
                if qjs::JS_IsException(program) {
                    return Err(rquickjs::Error::Exception);
                }
                let mut size = 0;
                let bytes =
                    qjs::JS_WriteObject(raw, &mut size, program, qjs::JS_WRITE_OBJ_BYTECODE as _);
                if bytes.is_null() {
                    qjs::JS_FreeValue(raw, program);
                    return Err(rquickjs::Error::Exception);
                }
                let owned = std::slice::from_raw_parts(bytes, size as usize)
                    .to_vec()
                    .into_boxed_slice();
                qjs::js_free(raw, bytes.cast());
                let _ = self.bytecode.set(owned);
                program
            };
            if qjs::JS_IsException(program) {
                return Err(rquickjs::Error::Exception);
            }
            // EvalFunction consumes the program on both success and failure.
            let result = qjs::JS_EvalFunction(raw, program);
            if qjs::JS_IsException(result) {
                return Err(rquickjs::Error::Exception);
            }
            Value::from_raw(ctx.clone(), result)
        };
        T::from_js(ctx, value)
    }
}

/// Keep the selected value and original document separate. Neither is
/// interpolated into executable code, even if it contains rule delimiters.
pub(super) fn bind(ctx: &Ctx<'_>, input: &str, document: Option<&str>, base: &str) -> Result<()> {
    let globals = ctx.globals();
    let initial = rquickjs::String::from_str(ctx.clone(), input)?;
    globals.set("input", initial.clone())?;
    globals.set("result", initial.clone())?;
    let src = match document {
        Some(doc) if !std::ptr::eq(doc, input) => rquickjs::String::from_str(ctx.clone(), doc)?,
        _ => initial,
    };
    globals.set("src", src)?;
    globals.set("base_url", base)?;
    globals.set("baseUrl", base)?;
    globals.set("url", base)
}

pub(super) fn eval<'js>(ctx: &Ctx<'js>, script: &str) -> Result<Value<'js>> {
    eval_with_wait(ctx, script, |_| {})
}

/// Some request libraries pace consecutive calls with a Date.now() loop.
/// Yield the worker thread on sustained polling, without skipping the site's
/// delay, interpolating the script, or granting JS a general sleep primitive.
pub(super) fn eval_with_wait<'js>(
    ctx: &Ctx<'js>,
    script: &str,
    on_wait: impl Fn(std::time::Duration) + 'static,
) -> Result<Value<'js>> {
    // A Rhino library can bind optional Java classes at the top level
    // even when the selected rule only reads a public JSON/HTML document.
    // Provide empty namespaces only. Classes remain undefined and invoking
    // them fails normally. No Java VM, host object or IO is exposed.
    if script.contains("Packages.java") {
        static NAMESPACES: Builtin = Builtin::new(include_str!("../script_namespaces.js"));
        NAMESPACES.eval::<()>(ctx)?;
    }
    if script.contains("CryptoJS.enc.Utf8") && !script.contains("var CryptoJS") {
        static UTF8: Builtin = Builtin::new(include_str!("../script_utf8.js"));
        UTF8.eval::<()>(ctx)?;
    }
    if script.contains("while") && script.contains("Date.now()") {
        use std::time::{Duration, Instant};
        let pause = rquickjs::Function::new(ctx.clone(), move || {
            let start = Instant::now();
            let slice = Duration::from_millis(10);
            std::thread::sleep(slice);
            on_wait(start.elapsed().min(slice));
        })?;
        let install: rquickjs::Function = ctx.eval(
            r#"(pause => {
                const now = Date.now;
                let start = now(), reads = 0;
                Date.now = function nowWithYield() {
                    if (++reads < 64) return now();
                    reads = 0;
                    if (now() - start < 20) pause();
                    return start = now();
                };
            })"#,
        )?;
        install.call::<_, ()>((pause,))?;
    }
    // Legacy rules use Rhino-style assignment to an undeclared variable.
    let mut options = rquickjs::context::EvalOptions::default();
    options.strict = false;
    let result: Value = ctx.eval_with_options(script, options)?;
    // Some libraries return a diagnostic with a snippet of the HTTP reply
    // instead of throwing. Do not cache that reply or show it to the reader.
    // Only recognize the explicit error convention used by this script.
    const ERROR: &str = "接口错误 code=";
    if script.contains(ERROR) {
        if let Some(text) = result.as_string() {
            let text = text.to_string()?;
            let diagnostic = text.trim();
            if (matches!(diagnostic, "章节不可用" | "正文获取失败" | "无法解析章节ID")
                && script.contains(diagnostic))
                || (diagnostic.starts_with("正文异常:") && script.contains("正文异常:"))
            {
                return Err(rquickjs::Exception::throw_type(
                    ctx,
                    "source chapter failed",
                ));
            }
            if let Some(rest) = diagnostic.strip_prefix(ERROR) {
                let code = rest.split_whitespace().next().unwrap_or("");
                if matches!(code, "null" | "undefined") || code.parse::<i64>().is_ok_and(|n| n != 0)
                {
                    return Err(rquickjs::Exception::throw_type(
                        ctx,
                        "source request failed",
                    ));
                }
            }
        }
    }
    Ok(result)
}

// Batch APIs can return adjacent chapters in arbitrary order. Never use
// the first entry as a fallback for a missing or inaccessible chapter.
fn chapter_key(url: &str) -> Option<String> {
    let url = url::Url::parse(url).ok()?;
    for name in ["item_id", "chapter_id", "chapterId", "itemId", "id", "x"] {
        if let Some((_, id)) = url.query_pairs().find(|(k, v)| k == name && !v.is_empty()) {
            return Some(id.into_owned());
        }
    }
    Some(
        url.path_segments()?
            .filter(|s| !s.is_empty())
            .next_back()?
            .to_owned(),
    )
}

fn chapter_id_matches(value: &serde_json::Value, key: &str, lossless: bool) -> bool {
    value.as_str() == Some(key)
        || value.as_u64().is_some_and(|n| {
            (lossless || n <= 9_007_199_254_740_991) && n.to_string() == key
        })
}

fn chapter_text(
    mut record: serde_json::Value,
    id: Option<&str>,
    mut lossless: bool,
) -> Option<String> {
    use serde_json::Value as Json;
    let mut single_chapter = false;
    for _ in 0..6 {
        if let Some(entries) = record.as_array_mut() {
            let key = id?;
            record = entries
                .iter_mut()
                .find(|row| {
                    ["item_id", "chapter_id", "chapterId", "itemId", "id"]
                        .iter()
                        .find_map(|k| row.get(*k))
                        .is_some_and(|v| chapter_id_matches(v, key, lossless))
                })?
                .take();
            continue;
        }
        let object = record.as_object_mut()?;
        let code = object.get("code").filter(|v| !v.is_null());
        if object.get("success") == Some(&Json::Bool(false))
            || code.is_some_and(|v| {
                !matches!(
                    v.as_i64().or_else(|| v.as_str()?.parse().ok()),
                    Some(0 | 200)
                )
            })
        {
            return None;
        }
        // This bridge accepts plain text/HTML only. An encoded payload
        // requires its own authorized provider before reaching the reader.
        if [
            "compress_status",
            "encrypt_status",
            "encrypted",
            "compressed",
            "isChapterLock",
            "needPay",
        ]
        .iter()
        .filter_map(|k| object.get(*k))
        .any(|v| !v.is_null() && v != false && v != 0 && v != "0")
        {
            return None;
        }
        if let Some(item) = id.and_then(|key| object.remove(key)) {
            record = item;
            continue;
        }
        // A reader response may contain a single chapter and unrelated
        // metadata. Validate the returned chapter, including prefetches.
        if single_chapter {
            if let Some(item) = ["itemId", "chapterId", "item_id", "chapter_id"]
                .iter()
                .find_map(|name| object.get(*name))
            {
                if !chapter_id_matches(item, id?, lossless) {
                    return None;
                }
            }
        }
        let next = if let Some(chapter) = object.remove("chapterData") {
            single_chapter = true;
            Some(chapter)
        } else {
            object.remove("data").or_else(|| object.remove("items"))
        };
        if let Some(data) = next {
            record = match data {
                Json::String(s) if s.trim_start().starts_with(['{', '[']) => {
                    lossless = true;
                    serde_json::from_str(&s).ok()?
                }
                other => other,
            };
            continue;
        }
        for name in ["content", "text", "body", "html"] {
            if let Some(Json::String(s)) = object.remove(name) {
                if !s.trim().is_empty() {
                    return Some(s);
                }
            }
        }
        return None;
    }
    None
}

// Interpret objects only at the final chapter boundary. A novel may
// legitimately contain JSON examples as ordinary string content.
pub(super) fn chapter_output<'js>(
    ctx: &Ctx<'js>,
    value: Value<'js>,
    script: &str,
    input: &str,
) -> Result<String> {
    if !value.is_object() || value.is_array() {
        return stringify(ctx, value);
    }
    // A direct JSON.parse round-trip through QuickJS would silently round
    // numeric IDs above 2^53. Use the original bytes only for a pure parse;
    // never replace a transformed script result or guess a rounded ID.
    let lossless = script.trim().trim_end_matches(';').trim() == "JSON.parse(result)";
    let raw = if lossless {
        input.to_owned()
    } else {
        stringify(ctx, value)?
    };
    let Ok(obj) = serde_json::from_str::<serde_json::Value>(&raw) else {
        return Ok(raw);
    };
    let url = ctx
        .globals()
        .get::<_, Option<rquickjs::Object>>("chapter")?
        .and_then(|chapter| chapter.get::<_, String>("url").ok())
        .filter(|s| !s.is_empty())
        .or_else(|| ctx.globals().get::<_, String>("baseUrl").ok());
    let key = url.as_deref().and_then(chapter_key);
    if ![
        "data", "items", "chapterData", "code", "success", "content", "text", "body", "html",
    ]
    .iter()
    .any(|k| obj.get(*k).is_some())
        && !key.as_deref().is_some_and(|k| obj.get(k).is_some())
    {
        return Ok(raw);
    }
    chapter_text(obj, key.as_deref(), lossless)
        .ok_or_else(|| rquickjs::Exception::throw_type(ctx, "missing or unavailable chapter"))
}

pub(super) fn stringify<'js>(ctx: &Ctx<'js>, value: Value<'js>) -> Result<String> {
    if value.is_null() || value.is_undefined() {
        return Ok(String::new());
    }
    if let Some(text) = value.as_string() {
        return text.to_string();
    }
    match ctx.json_stringify(value)? {
        Some(json) => json.to_string(),
        None => Ok(String::new()),
    }
}

/// Keep null, newline-separated strings and arrays distinct from a generic
/// JSON field. Bound the converted bytes even when many slots share one JS string.
pub(super) fn links(value: Value<'_>) -> anyhow::Result<Vec<String>> {
    let mut links = Vec::new();
    let mut bytes = 0;
    let mut append = |link: String| -> anyhow::Result<()> {
        bytes += link.len();
        anyhow::ensure!(
            bytes <= 4 * 1024 * 1024 && links.len() < 4096,
            "too many page links"
        );
        links.push(link);
        Ok(())
    };
    if let Some(text) = value.as_string() {
        for line in text.to_string()?.lines() {
            append(line.to_owned())?;
        }
    } else if let Some(array) = value.as_array() {
        for link in array.iter::<String>() {
            append(link?)?;
        }
    } else if !value.is_null() && !value.is_undefined() {
        anyhow::bail!("pagination script must return a URL, a list of URLs, or null");
    }
    Ok(links)
}

#[cfg(test)]
mod tests {
    use super::Builtin;
    use rquickjs::{Context, Runtime};

    #[test]
    fn builtins_share_code_but_never_realm_state() {
        static SHIM: Builtin = Builtin::new(
            "if (globalThis.used) throw Error('leak'); globalThis.used = true; input + 1",
        );
        std::thread::scope(|s| {
            for i in 0..4 {
                s.spawn(move || {
                    let runtime = Runtime::new().unwrap();
                    for n in 0..8 {
                        Context::full(&runtime).unwrap().with(|ctx| {
                            let input = i * 8 + n;
                            ctx.globals().set("input", input).unwrap();
                            assert_eq!(SHIM.eval::<i32>(&ctx).unwrap(), input + 1);
                        });
                    }
                });
            }
        });
        assert!(SHIM.bytecode.get().is_some_and(|code| !code.is_empty()));
    }

    #[test]
    fn compile_failure_does_not_publish_or_poison_other_builtins() {
        static BAD: Builtin = Builtin::new("let = ;");
        static GOOD: Builtin = Builtin::new("42");
        let runtime = Runtime::new().unwrap();
        Context::full(&runtime).unwrap().with(|ctx| {
            for _ in 0..2 {
                assert!(BAD.eval::<()>(&ctx).is_err());
                assert!(ctx.catch().is_error());
                assert!(BAD.bytecode.get().is_none());
                assert_eq!(GOOD.eval::<i32>(&ctx).unwrap(), 42);
            }
        });
    }
}
