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
    // Legacy rules use Rhino-style assignment to an undeclared variable.
    let mut options = rquickjs::context::EvalOptions::default();
    options.strict = false;
    ctx.eval_with_options(script, options)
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
