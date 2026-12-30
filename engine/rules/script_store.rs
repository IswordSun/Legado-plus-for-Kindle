// SPDX-License-Identifier: AGPL-3.0-only
//! Shared script variable and cache contract. Each host supplies an isolated
//! store. No HTTP, user inputs, filesystem paths or login state are bound here.
use rquickjs::{
    function::{Func, Opt},
    Ctx, Object, Value,
};
use serde::{Deserialize, Serialize};
use serde_json::Value as Json;
use std::{
    collections::BTreeMap,
    io,
    rc::Rc,
    time::{SystemTime, UNIX_EPOCH},
};

pub(super) const MAX_ENTRIES: usize = 256;
pub(super) const MAX_KEY: usize = 8192;
pub(super) const MAX_VALUE: usize = 64 * 1024;
pub(super) const MAX_FILE: usize = 256 * 1024;

pub(super) type Values<T> = BTreeMap<String, T>;

#[derive(Deserialize, Serialize)]
struct Entry {
    text: String,
    expires_at: Option<u64>,
}

#[derive(Default, Deserialize, Serialize)]
pub(super) struct Persistent {
    values: Values<Entry>,
    files: Values<Entry>,
}

#[derive(Default)]
pub(super) struct State {
    pub(super) disk: Persistent,
    pub(super) memory: Values<Json>,
}

impl State {
    pub(super) fn expire(&mut self) {
        let now = now_ms();
        let live = |_: &String, entry: &mut Entry| entry.expires_at.is_none_or(|end| end > now);
        self.disk.values.retain(live);
        self.disk.files.retain(live);
    }
}

#[derive(Default)]
pub(super) struct Changes {
    pub(super) disk: bool,
    pub(super) memory: bool,
    pub(super) memo: Option<(String, String)>,
}

#[derive(Clone, Copy)]
enum Layer {
    Disk,
    File,
    Memory,
}

pub(super) trait Variables: 'static {
    fn find(&self, key: Option<&str>) -> Option<String>;
    fn put(&self, key: Option<String>, value: Option<String>) -> bool;
}

pub(super) fn install_source<S: Variables>(
    object: &Object<'_>,
    vars: Rc<S>,
) -> rquickjs::Result<()> {
    let store = vars.clone();
    object.set(
        "get",
        Func::new(move |key: String| store.find(Some(&key)).unwrap_or_default()),
    )?;
    let store = vars.clone();
    object.set(
        "put",
        Func::new(move |key: String, value: String| {
            if store.put(Some(key), Some(value.clone())) {
                value
            } else {
                String::new()
            }
        }),
    )?;
    install_variable_methods(|_| None, object, Some(vars), None)
}

pub(super) fn install_variable_methods<S: Variables>(
    local: fn(&str) -> Option<String>,
    object: &Object<'_>,
    vars: Option<Rc<S>>,
    fallback: Option<Rc<S>>,
) -> rquickjs::Result<()> {
    let store = vars.clone();
    object.set(
        "getVariable",
        Func::new(move |key: Opt<Option<String>>| {
            let key = key.0.flatten();
            let key = key.as_deref().filter(|key| !key.trim().is_empty());
            if fallback.is_some() {
                if let Some(value) = key.and_then(local) {
                    return value;
                }
            }
            store
                .as_ref()
                .and_then(|values| values.find(key))
                .or_else(|| fallback.as_ref().and_then(|values| values.find(key)))
                .unwrap_or_default()
        }),
    )?;
    object.set(
        "putVariable",
        Func::new(
            move |key_or_value: Option<String>, value: Opt<Option<String>>| {
                // Keep the existing keyed overload. Android's one-argument API addresses the default.
                let Some(vars) = &vars else {
                    return false;
                };
                match value.0 {
                    Some(value) => {
                        vars.put(key_or_value.filter(|key| !key.trim().is_empty()), value)
                    }
                    None => vars.put(None, key_or_value),
                }
            },
        ),
    )?;
    let setter: rquickjs::Function<'_> = object.get("putVariable")?;
    object.set("setVariable", setter)?;
    Ok(())
}

pub(super) trait Storage: 'static {
    fn access<T>(&self, apply: impl FnOnce(&mut State, &mut Changes) -> T) -> io::Result<T>;
}

struct Cache<S>(S);

impl<S: Storage> Cache<S> {
    fn get(&self, key: String, layer: Layer, only_disk: bool) -> Option<Json> {
        self.0
            .access(|state, changes| {
                if matches!(layer, Layer::Memory) {
                    return state.memory.get(&key).cloned();
                }
                if matches!(layer, Layer::Disk) && !only_disk {
                    if let Some(value @ Json::String(_)) = state.memory.get(&key) {
                        return Some(value.clone());
                    }
                }
                let entries = match layer {
                    Layer::File => &state.disk.files,
                    _ => &state.disk.values,
                };
                let entry = entries.get(&key)?;
                if matches!(layer, Layer::Disk) && !only_disk && entry.expires_at.is_none() {
                    changes.memo = Some((key, entry.text.clone()));
                }
                Some(Json::String(entry.text.clone()))
            })
            .ok()
            .flatten()
    }

    fn put(&self, key: String, text: String, seconds: i32, layer: Layer) -> bool {
        if text.len() > MAX_VALUE {
            return false;
        }
        self.0
            .access(|state, changes| {
                let expires_at = (seconds != 0)
                    .then(|| now_ms().saturating_add_signed(i64::from(seconds) * 1000));
                let entries = match layer {
                    Layer::File => &mut state.disk.files,
                    _ => &mut state.disk.values,
                };
                let saved = insert(entries, key.clone(), Entry { text, expires_at });
                if saved {
                    changes.disk = true;
                    if matches!(layer, Layer::Disk) {
                        changes.memory = state.memory.remove(&key).is_some();
                        if expires_at.is_none() {
                            changes.memo = Some((key.clone(), entries[&key].text.clone()));
                        }
                    }
                }
                saved
            })
            .unwrap_or(false)
    }

    fn put_memory(&self, key: String, value: Json) -> bool {
        self.0
            .access(|state, changes| {
                changes.memory = insert(&mut state.memory, key, value);
                changes.memory
            })
            .unwrap_or(false)
    }

    fn delete(&self, key: &str, memory_only: bool) {
        let _ = self.0.access(|state, changes| {
            changes.memory = state.memory.remove(key).is_some();
            if !memory_only {
                let value = state.disk.values.remove(key);
                let file = state.disk.files.remove(key);
                changes.disk = value.is_some() || file.is_some();
            }
        });
    }
}

pub(super) fn insert<T>(entries: &mut Values<T>, key: String, value: T) -> bool {
    if key.len() > MAX_KEY || (entries.len() >= MAX_ENTRIES && !entries.contains_key(&key)) {
        return false;
    }
    entries.insert(key, value);
    true
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

pub(super) fn object(
    ctx: Ctx<'_>,
    backend: impl Storage,
    stringify: fn(Value<'_>) -> String,
) -> rquickjs::Result<Object<'_>> {
    let cache = Rc::new(Cache(backend));
    let object = Object::new(ctx.clone())?;

    let store = cache.clone();
    object.set(
        "get",
        Func::new(move |key: String, disk: Opt<bool>| -> Option<String> {
            store
                .get(key, Layer::Disk, disk.0.unwrap_or_default())
                .and_then(|value| value.as_str().map(str::to_owned))
        }),
    )?;
    let store = cache.clone();
    object.set(
        "getFile",
        Func::new(move |key: String| -> Option<String> {
            store
                .get(key, Layer::File, true)
                .and_then(|value| value.as_str().map(str::to_owned))
        }),
    )?;
    for (name, layer) in [("put", Layer::Disk), ("putFile", Layer::File)] {
        let store = cache.clone();
        object.set(
            name,
            Func::new(
                move |key: String, value: Value<'_>, seconds: Opt<i32>| -> bool {
                    store.put(key, stringify(value), seconds.0.unwrap_or_default(), layer)
                },
            ),
        )?;
    }
    let store = cache.clone();
    object.set(
        "delete",
        Func::new(move |key: String| {
            store.delete(&key, false);
            String::new()
        }),
    )?;
    let store = cache.clone();
    object.set(
        "deleteMemory",
        Func::new(move |key: String| store.delete(&key, true)),
    )?;

    let store = cache.clone();
    let get_memory = Func::new(move |ctx, key| memory_value(&store, ctx, key));
    object.set("getFromMemory", get_memory)?;
    let getter: rquickjs::Function<'_> = object.get("getFromMemory")?;
    object.set("getMemory", getter)?;

    let put_memory = Func::new(move |key: String, value: Value<'_>| -> bool {
        let Some(text) = value
            .ctx()
            .json_stringify(value.clone())
            .ok()
            .flatten()
            .and_then(|json| json.to_string().ok())
        else {
            return false;
        };
        if text.len() > MAX_VALUE {
            return false;
        }
        let Ok(parsed) = serde_json::from_str(&text) else {
            return false;
        };
        cache.put_memory(key, parsed)
    });
    object.set("putMemory", put_memory)?;
    let setter: rquickjs::Function<'_> = object.get("putMemory")?;
    object.set("putFromMemory", setter)?;
    Ok(object)
}

fn memory_value<'js>(
    cache: &Cache<impl Storage>,
    ctx: Ctx<'js>,
    key: String,
) -> rquickjs::Result<Option<Value<'js>>> {
    cache
        .get(key, Layer::Memory, false)
        .map(|value| ctx.json_parse(value.to_string()))
        .transpose()
}
