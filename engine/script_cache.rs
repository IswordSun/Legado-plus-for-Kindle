//! Legado's script cache, scoped to the current book source.
use crate::parser::js::js_callback_arg_to_string;
use crate::parser::rule_engine::variables;
use rquickjs::{Ctx, Object};
use serde::{Deserialize, Serialize};
use serde_json::Value as Json;
use std::collections::{BTreeMap, HashMap};
use std::io;
use std::rc::Rc;
use std::sync::{LazyLock, Mutex};

#[cfg(unix)]
use crate::kindle_source_session::SourceFile;
#[cfg(unix)]
use std::cell::OnceCell;

#[path = "kindle_script_store.rs"]
mod store;
use store::{insert, Changes, State, Values, Variables, MAX_FILE, MAX_KEY, MAX_VALUE};

static LOCAL: LazyLock<Mutex<HashMap<String, State>>> = LazyLock::new(Mutex::default);

#[derive(Default, Deserialize, Serialize)]
pub(crate) struct SourceValues {
    // Not exposed as a named or default script variable.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub(crate) sites: Values<crate::kindle_source_session::site_cookie::Credential>,
    default: Option<String>,
    named: Values<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    captured: Option<Captured>,
}

#[cfg(unix)]
impl SourceValues {
    // Browser window state is optional. Reserve room for credentials and
    // settings, including ordinary variable writes after a browser login.
    pub(crate) fn encode_for_file(&mut self, updated_site: Option<&str>) -> io::Result<Vec<u8>> {
        use crate::kindle_source_session::site_cookie::Credential;
        let mut bytes = serde_json::to_vec(&self)?;
        // Up to 16 sites. Discard the new window first, then the largest
        // remaining areas. Never truncate a key or touch a cookie jar.
        while bytes.len() > MAX_FILE {
            let candidate = self.sites.iter_mut().filter_map(|(site, entry)| {
                let Credential::Web { local, .. } = entry else { return None };
                if local.is_empty() { return None; }
                let size: usize = local.iter().map(|(k, v)| k.len() + v.len()).sum();
                Some(((Some(site.as_str()) == updated_site, size), local))
            }).max_by_key(|(priority, _)| *priority);
            let Some((_, area)) = candidate else {
                return Err(io::Error::other("source script cache exceeds its size limit"));
            };
            area.clear();
            bytes.clear();
            serde_json::to_writer(&mut bytes, &self)?;
        }
        Ok(bytes)
    }
}

#[derive(Deserialize, Serialize)]
struct Captured {
    revision: String,
    fields: HashMap<String, String>,
}

static LOCAL_VARIABLES: LazyLock<Mutex<HashMap<(&'static str, String), SourceValues>>> =
    LazyLock::new(Mutex::default);

pub(crate) struct SourceVariables {
    namespace: &'static str,
    source: String,
    #[cfg(unix)]
    file: OnceCell<Option<SourceFile>>,
}

impl SourceVariables {
    fn new(namespace: &'static str, source: String) -> Self {
        Self { namespace, source, #[cfg(unix)] file: OnceCell::new() }
    }

    fn access<T>(
        &self,
        write: bool,
        apply: impl FnOnce(&mut SourceValues) -> (T, bool),
    ) -> io::Result<T> {
        #[cfg(unix)]
        if let Some(file) = self.file.get_or_init(|| {
            SourceFile::open("KL_SOURCE_CACHE", self.namespace, &self.source)
        }) {
            let _lock = write.then(|| file.lock()).transpose()?;
            let mut values = serde_json::from_slice(&file.read(MAX_FILE)?).unwrap_or_default();
            let (result, changed) = apply(&mut values);
            if changed {
                file.publish(&values.encode_for_file(None)?)?;
            }
            return Ok(result);
        }

        #[cfg(not(unix))]
        let _ = write;
        let mut local = LOCAL_VARIABLES.lock().unwrap_or_else(|e| e.into_inner());
        Ok(apply(local.entry((self.namespace, self.source.clone())).or_default()).0)
    }
}

impl Variables for SourceVariables {
    fn find(&self, key: Option<&str>) -> Option<String> {
        let value = self.access(false, |values| {
            let value = match key {
                Some(key) => values.named.get(key),
                None => values.default.as_ref(),
            };
            let captured = values.captured.as_ref().and_then(|c| {
                if crate::parser::js::matches_reading_revision(&c.revision) {
                    c.fields.get(key?).cloned()
                } else { None }
            });
            ((value.cloned(), captured), false)
        }).unwrap_or_default();
        value.0.or_else(|| {
            let chapter = match self.namespace {
                "chapter-variables" => true,
                "book-variables" => false,
                _ => return None,
            };
            crate::parser::js::catalog_value(key?, chapter)
        }).or(value.1)
    }

    fn put(&self, key: Option<String>, value: Option<String>) -> bool {
        if value.as_ref().is_some_and(|text| text.len() > MAX_VALUE) {
            return false;
        }
        self.access(true, |values| match (key, value) {
            (Some(key), Some(text)) => {
                let saved = insert(&mut values.named, key, text);
                (saved, saved)
            }
            (Some(key), None) => (true, values.named.remove(&key).is_some()),
            (None, value) => {
                let changed = values.default != value;
                values.default = value;
                (true, changed)
            }
        })
        .unwrap_or(false)
    }
}

pub(crate) fn install_source_variables(object: &Object<'_>, source: String) -> rquickjs::Result<Rc<SourceVariables>> {
    let vars = Rc::new(SourceVariables::new("variables", source));
    store::install_source(object, vars.clone())?;
    Ok(vars)
}

fn book_variables(source: &str, book: &str) -> SourceVariables {
    SourceVariables::new("book-variables", serde_json::json!([source, book]).to_string())
}

// A fresh detail replaces the captured fields, leaving the script's own
// variables intact. Never reuse captures after editing a source's rules.
pub(crate) fn read_fields(source: &str, book: &str, revision: &str) -> Values<String> {
    book_variables(source, book)
        .access(false, |values| {
            let mut fields = values.named.clone();
            if let Some(captured) = values.captured.as_ref().filter(|v| v.revision == revision) {
                fields.extend(captured.fields.clone());
            }
            (fields, false)
        })
        .unwrap_or_default()
}

pub(crate) fn save_fields(source: &str, book: &str, revision: String, fields: &HashMap<String, String>) {
    if book.is_empty() { return; }
    let _ = book_variables(source, book).access(true, |values| {
        if values.captured.as_ref().is_some_and(|v| v.revision == revision && v.fields == *fields) {
            return ((), false);
        }
        values.captured = Some(Captured { revision, fields: fields.clone() });
        ((), true)
    });
}

pub(crate) fn install_book_variables(
    object: &Object<'_>, source: &str, book: Option<&str>, legacy: Rc<SourceVariables>,
) -> rquickjs::Result<Option<Rc<SourceVariables>>> {
    let vars = book.filter(|book| !book.is_empty()).map(|book| {
        Rc::new(book_variables(source, book))
    });
    store::install_variable_methods(variables::script_get, object, vars.clone(), Some(legacy))?;
    Ok(vars)
}

pub(crate) fn install_chapter_variables(
    object: &Object<'_>, source: &str, book: Option<&str>, chapter: Option<&str>,
) -> rquickjs::Result<Option<Rc<SourceVariables>>> {
    let vars = chapter.filter(|chapter| !chapter.is_empty()).map(|chapter| {
        Rc::new(SourceVariables::new("chapter-variables", serde_json::json!([source, book, chapter]).to_string()))
    });
    store::install_variable_methods(variables::script_get, object, vars.clone(), None)?;
    Ok(vars)
}

// The same JavaScript may run as a parser field, a catalog formatter, or a
// content script. Keep ordinary keys in the nearest available scope.
pub(crate) struct ScriptBindings {
    pub source: Rc<SourceVariables>,
    pub book: Option<Rc<SourceVariables>>,
    pub chapter: Option<Rc<SourceVariables>>,
}

impl ScriptBindings {
    pub(crate) fn get(&self, key: &str) -> String {
        let nonempty = |s: &String| !s.is_empty();
        variables::script_get(key).filter(nonempty)
            .or_else(|| self.chapter.as_ref()?.find(Some(key)).filter(nonempty))
            .or_else(|| self.book.as_ref()?.find(Some(key)).filter(nonempty))
            .or_else(|| self.source.find(Some(key)))
            .unwrap_or_default()
    }

    pub(crate) fn put(&self, key: String, value: &str) {
        if key.is_empty() || key.len() > MAX_KEY || value.len() > MAX_VALUE { return; }
        if variables::script_put(&key, value) { return; }
        let target = self.chapter.as_ref().or(self.book.as_ref()).unwrap_or(&self.source);
        target.put(Some(key), Some(value.to_owned()));
    }
}

struct Cache {
    source: String,
    #[cfg(unix)]
    shared: OnceCell<Option<(SourceFile, SourceFile)>>,
}

impl store::Storage for Cache {
    fn access<T>(&self, apply: impl FnOnce(&mut State, &mut Changes) -> T) -> io::Result<T> {
        #[cfg(unix)]
        if let Some((disk, memory)) = self.shared.get_or_init(|| {
            let disk = SourceFile::open("KL_SOURCE_CACHE", "cache", &self.source)?;
            let memory = SourceFile::open("KL_SOURCE_MEMORY", "cache", &self.source)?;
            Some((disk, memory))
        }) {
            // One lock orders durable writes and session overrides from all workers.
            let _lock = disk.lock()?;
            let mut state = State {
                disk: serde_json::from_slice(&disk.read(MAX_FILE)?).unwrap_or_default(),
                memory: serde_json::from_slice(&memory.read(MAX_FILE)?).unwrap_or_default(),
            };
            state.expire();
            let mut changes = Changes::default();
            let result = apply(&mut state, &mut changes);
            // Validate both writes before touching either file. Remove old memory overrides
            // first so a cancelled or failed disk update cannot leave stale data masking it.
            let disk_data = changes.disk.then(|| encode(&state.disk)).transpose()?;
            let memory_data = changes.memory.then(|| encode(&state.memory)).transpose()?;
            if let Some(data) = memory_data {
                memory.publish(&data)?;
            }
            if let Some(data) = disk_data {
                disk.publish(&data)?;
            }
            if let Some((key, text)) = changes.memo {
                if insert(&mut state.memory, key, Json::String(text)) {
                    // The memo is just an optimization. A failed memo write never invalidates
                    // a successful disk write or lookup.
                    let _ = encode(&state.memory).and_then(|data| memory.publish(&data));
                }
            }
            return Ok(result);
        }

        let mut sources = LOCAL.lock().unwrap_or_else(|e| e.into_inner());
        let state = sources.entry(self.source.clone()).or_default();
        state.expire();
        let mut changes = Changes::default();
        let result = apply(state, &mut changes);
        if let Some((key, text)) = changes.memo {
            insert(&mut state.memory, key, Json::String(text));
        }
        Ok(result)
    }
}

#[cfg(unix)]
fn encode<T: Serialize>(value: &T) -> io::Result<Vec<u8>> {
    let data = serde_json::to_vec(value)?;
    if data.len() > MAX_FILE {
        return Err(io::Error::other("source script cache exceeds its size limit"));
    }
    Ok(data)
}

pub(crate) fn object(ctx: Ctx<'_>, source: String) -> rquickjs::Result<Object<'_>> {
    store::object(ctx, Cache {
        source,
        #[cfg(unix)]
        shared: OnceCell::new(),
    }, js_callback_arg_to_string)
}
