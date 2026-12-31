//! Source-scoped request state. Only explicitly authenticated sessions survive app restarts.
use crate::model::{book::Book, book_source::BookSource};
use cookie_store::CookieStore;
use reqwest::{cookie::CookieStore as HttpCookies, header::HeaderValue, Url};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs::{self, DirBuilder, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::PathBuf;
use std::sync::{Arc, LazyLock, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};
use uuid::Uuid;

const JAR_LIMIT: usize = 64 * 1024;
const COOKIE_LIMIT: usize = 4096;
const COOKIE_COUNT_LIMIT: usize = 128;
const REQUEST_COOKIE_LIMIT: usize = 16 * 1024;
const SEARCH_DETAIL_LIMIT: usize = 64 * 1024;
const SEARCH_DETAIL_TTL: u64 = 300;

#[path = "kindle_login_response.rs"]
mod login_response;
pub(crate) use login_response::login_error_body;

#[path = "kindle_site_cookie.rs"]
pub(crate) mod site_cookie;

#[path = "kindle_script_cookies.rs"]
pub(crate) mod script_cookies;

#[path = "kindle_login_headers.rs"]
pub(crate) mod login_headers;

pub(crate) enum SessionJar {
    Session(SourceFile),
    Web(SourceFile, url::Origin),
    Worker(Mutex<CookieStore>),
}

pub(crate) struct SourceFile {
    file: PathBuf,
    lock: PathBuf,
    pending: Option<Pending>,
}

// The HTTP clients and script API must still agree within a worker when the
// source opts out of session persistence or no private directory is available.
pub(crate) fn jar(transport: &'static str, source: &str, reuse: bool) -> Option<Arc<SessionJar>> {
    if source.is_empty() { return None; }
    if reuse {
        // The website may rotate its session on any request. Both transports
        // share one HTTP-only jar restricted to the exact relying party.
        if matches!(transport, "page" | "javascript") && !STAGING.with(|s| s.borrow().is_some()) {
            if let Some((dir, key)) = active_account(source) {
                let web = SourceFile::private(dir, "web", &key)?;
                if web.file.is_file() {
                    let site = Url::parse(source).ok()?;
                    return Some(Arc::new(SessionJar::Web(web, site.origin())));
                }
            }
        }
        if let Some(storage) = SourceFile::open("KL_SOURCE_SESSION", transport, source) {
            return Some(Arc::new(SessionJar::Session(storage)));
        }
    }
    type Jars = HashMap<(&'static str, String, bool), Arc<SessionJar>>;
    static LOCAL: LazyLock<Mutex<Jars>> = LazyLock::new(Mutex::default);
    let mut jars = LOCAL.lock().ok()?;
    Some(jars.entry((transport, source.to_owned(), reuse))
        .or_insert_with(|| Arc::new(SessionJar::Worker(Mutex::default()))).clone())
}

#[derive(serde::Serialize, serde::Deserialize)]
struct SearchDetail {
    revision: String,
    saved: u64,
    book: Book,
}

fn detail_file(user: &str, source: &BookSource) -> Option<(SourceFile, String, u64)> {
    let key = format!("{user}\0{}", source.book_source_url);
    let file = SourceFile::open("KL_SOURCE_SESSION", "search-detail", &key)?;
    let revision = format!("{:x}", Sha256::digest(serde_json::to_vec(source).ok()?));
    Some((file, revision, SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs()))
}

pub(crate) fn remember_search_detail(user: &str, source: &BookSource, book: Book) -> Option<()> {
    let (file, revision, saved) = detail_file(user, source)?;
    let data = serde_json::to_vec(&SearchDetail { revision, saved, book }).ok()?;
    if data.len() > SEARCH_DETAIL_LIMIT { return None; }
    let _lock = file.lock().ok()?;
    file.publish(&data).ok()
}

pub(crate) fn recent_search_detail(user: &str, source: &BookSource, url: &str) -> Option<Book> {
    let (file, revision, now) = detail_file(user, source)?;
    let data: SearchDetail = serde_json::from_slice(&file.read(SEARCH_DETAIL_LIMIT).ok()?).ok()?;
    (data.revision == revision && data.book.book_url == url && now.checked_sub(data.saved)? < SEARCH_DETAIL_TTL)
        .then_some(data.book)
}

impl SourceFile {
    pub(crate) fn open(variable: &str, namespace: &str, source: &str) -> Option<Self> {
        // Login scripts may use cache.put* during a challenge. Keep a lazy
        // copy per attempt, even when the user cancels by killing the worker.
        if namespace == "cache" && matches!(variable, "KL_SOURCE_CACHE" | "KL_SOURCE_MEMORY") {
            let mut file = Self::private(variable, namespace, source)?;
            file.pending = STAGING.with(|slot| {
                let mut slot = slot.borrow_mut();
                let stage = slot.as_mut().filter(|stage| stage.source == source)?;
                let name = if variable == "KL_SOURCE_CACHE" { "cache" } else { "memory" };
                Some(stage.files.entry(name).or_insert_with(|| {
                    Arc::new(Mutex::new(file.read(VARIABLES_LIMIT).unwrap_or_default()))
                }).clone())
            });
            return Some(file);
        }
        let auth = variable == "KL_SOURCE_SESSION" && AUTH_FILES.contains(&namespace);
        if auth || (variable == "KL_SOURCE_CACHE" && namespace == "variables") {
            let pending = STAGING.with(|slot| {
                let stage = slot.borrow();
                let stage = stage.as_ref().filter(|stage| stage.source == source)?;
                stage.files.get(namespace).cloned()
            });
            if pending.is_some() {
                let mut file = Self::private(variable, namespace, source)?;
                file.pending = pending;
                return Some(file);
            }
        }
        if variable == "KL_SOURCE_CACHE" && namespace == "variables" { return variables(source); }
        if auth {
            if let Some((variable, key)) = active_account(source) {
                return Self::private(variable, namespace, &key);
            }
        }
        Self::private(variable, namespace, source)
    }

    fn private(variable: &str, namespace: &str, source: &str) -> Option<Self> {
        if source.is_empty() { return None; }
        let directory = PathBuf::from(std::env::var_os(variable)?);
        if !directory.is_absolute() { return None; }
        match DirBuilder::new().mode(0o700).create(&directory) {
            Ok(()) => (),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => (),
            Err(_) => return None,
        }
        let metadata = fs::symlink_metadata(&directory).ok()?;
        if !metadata.is_dir() || metadata.permissions().mode() & 0o077 != 0 { return None; }
        let key = format!("{namespace}-{:x}", Sha256::digest(source.as_bytes()));
        Some(Self {
            file: directory.join(format!("{key}.json")),
            lock: directory.join(format!("{key}.lock")),
            pending: None,
        })
    }

    pub(crate) fn open_read(&self) -> io::Result<Option<File>> {
        match OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW).open(&self.file) {
            Ok(file) => Ok(Some(file)),
            Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
            Err(error) => Err(error),
        }
    }

    pub(crate) fn read(&self, limit: usize) -> io::Result<Vec<u8>> {
        if let Some(pending) = &self.pending {
            let data = pending.lock().unwrap_or_else(|e| e.into_inner());
            return Ok(if data.len() > limit { Vec::new() } else { data.clone() });
        }
        let Some(file) = self.open_read()? else { return Ok(Vec::new()) };
        let mut data = Vec::new();
        file.take((limit + 1) as u64).read_to_end(&mut data)?;
        if data.len() > limit { data.clear(); }
        Ok(data)
    }

    pub(crate) fn lock(&self) -> io::Result<File> {
        let lock = OpenOptions::new().read(true).write(true).create(true).truncate(false)
            .mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&self.lock)?;
        lock.lock()?;
        Ok(lock)
    }

    // The caller holds a lock during replacement. Readers only open the published file.
    pub(crate) fn publish(&self, data: &[u8]) -> io::Result<()> {
        if let Some(pending) = &self.pending {
            *pending.lock().unwrap_or_else(|e| e.into_inner()) = data.to_vec();
            return Ok(());
        }
        let staged = self.file.with_extension("new");
        let result = (|| {
            let mut file = OpenOptions::new().write(true).create(true).truncate(true)
                .mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&staged)?;
            file.write_all(data)?;
            // A rename is only a directory-entry update. Without syncing the
            // staged data and the parent directory a power cut can publish a
            // truncated or empty jar over a good one.
            file.sync_all()?;
            fs::rename(&staged, &self.file)?;
            let parent = self.file.parent()
                .ok_or_else(|| io::Error::other("session file has no parent directory"))?;
            File::open(parent)?.sync_all()
        })();
        if result.is_err() { let _ = fs::remove_file(&staged); }
        result
    }
}

impl SessionJar {
    fn read(&self) -> io::Result<CookieStore> {
        match self {
            Self::Session(file) | Self::Web(file, _) => Self::load(file),
            Self::Worker(store) => Ok(store.lock().map_err(|_| io::Error::other("cookie lock"))?.clone()),
        }
    }

    fn load(file: &SourceFile) -> io::Result<CookieStore> {
        let data = file.read(JAR_LIMIT)?;
        // A corrupt volatile jar starts empty. Expired cookies are dropped during deserialization.
        Ok(cookie_store::serde::json::load(data.as_slice()).unwrap_or_default())
    }

    fn update(&self, edit: impl FnOnce(&mut CookieStore) -> io::Result<bool>) -> io::Result<()> {
        match self {
            Self::Session(file) | Self::Web(file, _) => {
                let _lock = file.lock()?;
                let mut store = Self::load(file)?;
                if edit(&mut store)? { file.publish(&Self::encode(&store)?)?; }
            }
            Self::Worker(store) => {
                let mut store = store.lock().map_err(|_| io::Error::other("cookie lock"))?;
                let mut updated = store.clone();
                if edit(&mut updated)? {
                    Self::encode(&updated)?;
                    *store = updated;
                }
            }
        }
        Ok(())
    }

    fn encode(store: &CookieStore) -> io::Result<Vec<u8>> {
        let cookies: Vec<_> = store.iter_unexpired().take(COOKIE_COUNT_LIMIT + 1).collect();
        if cookies.len() > COOKIE_COUNT_LIMIT { return Err(io::Error::other("too many source cookies")); }
        let data = serde_json::to_vec(&cookies)?;
        if data.len() > JAR_LIMIT { return Err(io::Error::other("source cookies exceed the session limit")); }
        Ok(data)
    }
}

// cookie_store treats loopback as a secure origin, including plain HTTP.
// Use the same strict HTTPS rule for script lookups and outgoing requests.
fn request_cookies<'a>(
    store: &'a CookieStore, url: &Url,
) -> impl Iterator<Item = &'a cookie_store::Cookie<'static>> {
    let https = url.scheme() == "https";
    store.matches(url).into_iter().filter(move |c| https || c.secure() != Some(true))
}

impl HttpCookies for SessionJar {
    fn set_cookies(&self, headers: &mut dyn Iterator<Item = &HeaderValue>, url: &Url) {
        if matches!(self, Self::Web(_, site) if *site != url.origin()) { return; }
        let mut incoming = headers.filter(|value| value.len() <= COOKIE_LIMIT)
            .filter_map(|value| std::str::from_utf8(value.as_bytes()).ok()).peekable();
        if incoming.peek().is_none() { return; }
        let _ = self.update(|store| {
            let mut changed = false;
            for value in incoming {
                changed |= store.parse(value, url).is_ok();
            }
            Ok(changed)
        });
    }

    fn cookies(&self, url: &Url) -> Option<HeaderValue> {
        if matches!(self, Self::Web(_, site) if *site != url.origin()) { return None; }
        let store = self.read().ok()?;
        let value = request_cookies(&store, url).map(|c| format!("{}={}", c.name(), c.value()))
            .collect::<Vec<_>>().join("; ");
        if value.is_empty() || value.len() > REQUEST_COOKIE_LIMIT { return None; }
        let mut value = HeaderValue::from_str(&value).ok()?;
        value.set_sensitive(true);
        Some(value)
    }
}

// The UI can kill a login worker on cancel or sleep, without running Drop.
// Never write tentative credentials to the filesystem. HTTP clients keep
// the same in-memory slots when reqwest invokes its cookie jar on another thread.
const AUTH_FILES: [&str; 3] = ["login", "page", "javascript"];
const VARIABLES_LIMIT: usize = 256 * 1024;
type Pending = Arc<Mutex<Vec<u8>>>;
struct Staging {
    source: String,
    private_sites: bool,
    files: HashMap<&'static str, Pending>,
}
thread_local! {
    static STAGING: std::cell::RefCell<Option<Staging>> = const { std::cell::RefCell::new(None) };
}
fn account_dir() -> &'static str {
    if std::env::var_os("KL_SOURCE_AUTH").is_some() { "KL_SOURCE_AUTH" } else { "KL_SOURCE_SESSION" }
}

// A login, search and each downloaded chapter can run in different processes.
// Share a single local seed, never a hardware identifier or a value from a
// synced source. The first two workers may reach this code concurrently.
fn installation_id() -> Option<Uuid> {
    let file = SourceFile::private(account_dir(), "device", "installation")?;
    let read = || -> io::Result<Option<Uuid>> {
        let bytes = file.read(64)?;
        Ok(serde_json::from_slice::<String>(&bytes).ok()
            .and_then(|text| Uuid::try_parse(&text).ok())
            .filter(|id| id.get_version_num() == 4))
    };
    if let Some(id) = read().ok()? { return Some(id); }
    let _lock = file.lock().ok()?;
    if let Some(id) = read().ok()? { return Some(id); }
    let id = Uuid::new_v4();
    file.publish(&serde_json::to_vec(&id.to_string()).ok()?).ok()?;
    Some(id)
}

pub(crate) fn device_id(source: &str) -> String {
    static SEED: LazyLock<Uuid> = LazyLock::new(|| installation_id().unwrap_or_else(Uuid::new_v4));
    // Unbound scripts should not obtain a persistent identifier.
    static UNBOUND: LazyLock<Uuid> = LazyLock::new(Uuid::new_v4);
    if source.is_empty() { return UNBOUND.to_string(); }
    let digest = Sha256::new().chain_update(SEED.as_bytes()).chain_update(source.as_bytes()).finalize();
    let mut bytes = [0; 16];
    bytes.copy_from_slice(&digest[..16]);
    uuid::Builder::from_custom_bytes(bytes).into_uuid().to_string()
}

fn account(source: &str) -> Option<SourceFile> {
    SourceFile::private(account_dir(), "account", source)
}
fn account_generation(source: &str) -> Option<String> {
    let id = account(source)?.read(64).ok()?;
    if id.len() != 64 || !id.iter().all(u8::is_ascii_hexdigit) { return None; }
    String::from_utf8(id).ok()
}
fn active_account(source: &str) -> Option<(&'static str, String)> {
    let id = account_generation(source)?;
    Some((account_dir(), format!("{source}\0{id}")))
}
// Subsite credentials belong to this generation, not the regular script cache.
fn authorization(source: &str) -> Option<SourceFile> {
    let key = active_account(source).map(|(_, key)| key).unwrap_or_else(|| source.to_owned());
    SourceFile::private(account_dir(), "authorization", &key)
}
fn variables(source: &str) -> Option<SourceFile> {
    authorization(source).filter(|file| file.file.is_file())
        .or_else(|| SourceFile::private("KL_SOURCE_CACHE", "variables", source))
}
pub(crate) fn login_snapshot() -> Vec<Vec<u8>> {
    STAGING.with(|slot| {
        let slot = slot.borrow();
        let Some(stage) = slot.as_ref() else { return Vec::new() };
        AUTH_FILES.into_iter().chain(["variables"]).filter_map(|name| stage.files.get(name))
            .map(|v| v.lock().unwrap_or_else(|e| e.into_inner()).clone()).collect()
    })
}
// Snapshot before header scripts run. A delayed 401 may only invalidate this
// login, never a subsequent sign-in (even if the username stayed the same).
pub(crate) fn request_generation(source: &BookSource) -> Option<String> {
    if source.login_ui.is_none() && source.login_url.is_none() { return None; }
    account_generation(&source.book_source_url)
}
fn discard(variable: &str, key: &str) {
    for name in AUTH_FILES.into_iter().chain(["authorization", "web", "renew"]) {
        if let Some(file) = SourceFile::private(variable, name, key) {
            let _ = fs::remove_file(file.file);
            if key.contains('\0') { let _ = fs::remove_file(file.lock); }
        }
    }
}
pub(crate) fn managed(source: &str) -> bool {
    account(source).is_some_and(|file| file.file.is_file())
        || authorization(source).is_some_and(|file| file.file.is_file())
}
pub(crate) fn forget(source: &str) {
    clear_account(source, None);
}
// The snapshot is local to one read. A fresh cookie name may just be a
// challenge or a preference, so only a replacement for the same cookie
// actually sent with this GET can trigger a transparent repeat.
pub(crate) struct LoginRead {
    source: String,
    generation: String,
    requested: Url,
    file: SourceFile,
    web: bool,
    before: Vec<u8>,
}

impl LoginRead {
    pub(crate) fn begin(source: &BookSource, spec: &crate::crawler::fetcher::RequestSpec) -> Option<Self> {
        use crate::crawler::fetcher::HttpMethod;
        let generation = spec.login_generation.as_ref()?;
        if spec.method != HttpMethod::GET || spec.body.is_some() || spec.web_view
            || source.enabled_cookie_jar == Some(false)
            || spec.headers.iter().any(|(k,_)| k.eq_ignore_ascii_case("Cookie") || k.eq_ignore_ascii_case("Range")) {
            return None;
        }
        let site = &source.book_source_url;
        let requested = Url::parse(&spec.url).ok()?;
        if requested.origin() != Url::parse(site).ok()?.origin() || requested.fragment().is_some()
            || !requested.username().is_empty() || requested.password().is_some() { return None; }
        let key = format!("{site}\0{generation}");
        let web = source.login_web_auth.is_some();
        let file = SourceFile::private(account_dir(), if web { "web" } else { "page" }, &key)?;
        let before = if web {
            if !file.file.is_file() { return None; }
            Vec::new()
        } else {
            let bytes = file.read(JAR_LIMIT).ok()?;
            if bytes.is_empty() { return None; }
            bytes
        };
        Some(Self { source: site.clone(), generation: generation.clone(), requested, file, web, before })
    }

    fn current(&self) -> bool {
        account_generation(&self.source).as_ref() == Some(&self.generation)
    }

    fn replaced(&self) -> bool {
        let Ok(after) = self.file.read(JAR_LIMIT) else { return false };
        if after == self.before { return false; }
        let (Ok(old), Ok(new)) = (cookie_store::serde::json::load(self.before.as_slice()),
                                   cookie_store::serde::json::load(after.as_slice())) else { return false };
        let changed = request_cookies(&old, &self.requested).any(|a| {
            !a.value().is_empty() && request_cookies(&new, &self.requested).any(|b| {
                a.name() == b.name() && a.domain == b.domain && a.path == b.path
                    && !b.value().is_empty() && a.value() != b.value()
            })
        });
        changed
    }

    pub(crate) fn recover(
        &self, landed: &str,
        check: impl FnOnce(&Url, CookieStore) -> anyhow::Result<Option<CookieStore>>,
    ) -> anyhow::Result<bool> {
        if Url::parse(landed).ok().as_ref() != Some(&self.requested) || !self.current() { return Ok(false); }
        if !self.web { return Ok(self.replaced() && self.current()); }
        let key = format!("{}\0{}", self.source, self.generation);
        let Some(gate) = SourceFile::private(account_dir(), "renew", &key) else { return Ok(false) };
        // Serialize rechecks only. Logout and a new interactive login never
        // wait for the network, and a delayed reply cannot re-create either.
        let _gate = gate.lock()?;
        if !self.current() { return Ok(false); }
        let snapshot = self.file.read(JAR_LIMIT)?;
        let jar = cookie_store::serde::json::load(snapshot.as_slice()).unwrap_or_default();
        let Some(updated) = check(&self.requested, jar)? else { return Ok(false); };
        let Some(marker) = account(&self.source) else { return Ok(false) };
        let _account = marker.lock()?;
        if !self.current() { return Ok(false); }
        let _lock = self.file.lock()?;
        if self.file.read(JAR_LIMIT)? == snapshot {
            self.file.publish(&SessionJar::encode(&updated)?)?;
            return Ok(true);
        }
        // A different response updated the jar during verification. Never
        // overwrite it, or retry using the result of an obsolete check.
        Err(io::Error::other("source login changed during recheck").into())
    }
}

// A challenge on a linked site must not log out the main account.
pub(crate) fn expire_page(source: &str, generation: &str, requested: &str, landed: &str, login_headers: bool) {
    let (Ok(base), Ok(initial), Ok(url)) = (Url::parse(source), Url::parse(requested), Url::parse(landed)) else { return };
    if initial.origin() != base.origin() || url.origin() != base.origin() { return; }
    if !login_headers {
        let key = format!("{source}\0{generation}");
        let sent = ["page", "web"].iter().any(|name| SourceFile::private(account_dir(), name, &key)
            .and_then(|file| SessionJar::load(&file).ok())
            .is_some_and(|store| request_cookies(&store, &url).next().is_some()));
        if !sent { return; }
    }
    clear_account(source, Some(generation));
}
fn clear_account(source: &str, expected: Option<&str>) {
    let Some(marker) = account(source) else { return };
    let Ok(_lock) = marker.lock() else { return };
    let current = account_generation(source);
    if let Some(generation) = expected {
        if current.as_deref() != Some(generation) { return; }
        let _ = marker.publish(b"expired");
    } else {
        let _ = fs::remove_file(marker.file);
    }
    if let Some(id) = current {
        discard(account_dir(), &format!("{source}\0{id}"));
    }
    discard("KL_SOURCE_SESSION", source);
    if let Some(file) = authorization(source) { let _ = fs::remove_file(file.file); }
}
pub(crate) fn login_state(source: &str) -> &'static str {
    if account(source).and_then(|file| file.read(64).ok()).as_deref() == Some(b"expired") {
        return "expired";
    }
    if active_account(source).is_some_and(|(dir, key)| AUTH_FILES.iter().chain([&"web"]).any(|name| {
        SourceFile::private(dir, name, &key).is_some_and(|file| {
            if *name == "login" { file.file.is_file() }
            else { SessionJar::load(&file).is_ok_and(|store| store.iter_unexpired().next().is_some()) }
        })
    }) || SourceFile::private(dir, "authorization", &key)
        .and_then(|file| file.read(VARIABLES_LIMIT).ok())
        .and_then(|bytes| serde_json::from_slice::<crate::kindle_script_cache::SourceValues>(&bytes).ok())
        .is_some_and(|vars| vars.sites.values().any(site_cookie::Credential::live))) { "signedIn" } else { "signedOut" }
}

pub(crate) struct LoginAttempt {
    source: String,
    original: Vec<u8>,
    before: Vec<Vec<u8>>,
    pending: Vec<Pending>,
    variables: Option<SourceFile>,
}

impl LoginAttempt {
    pub(crate) fn begin(source: &str) -> io::Result<Self> {
        let marker = account(source).ok_or_else(|| io::Error::other("private storage unavailable"))?;
        let _guard = marker.lock()?;
        let original = marker.read(64)?;
        let mut before = Vec::new();
        for name in AUTH_FILES {
            let file = SourceFile::open("KL_SOURCE_SESSION", name, source)
                .ok_or_else(|| io::Error::other("session unavailable"))?;
            before.push(file.read(JAR_LIMIT)?);
        }
        let variables = variables(source);
        if let Some(file) = &variables { before.push(file.read(VARIABLES_LIMIT)?); }
        let pending: Vec<_> = before.iter().map(|v| Arc::new(Mutex::new(v.clone()))).collect();
        let files = AUTH_FILES.into_iter().chain(["variables"]).zip(pending.iter().cloned()).collect();
        // Only the active account's private snapshot may seed a new window.
        // A legacy variables file can hold settings, never browser state.
        let private_sites = original.len() == 64 && original.iter().all(u8::is_ascii_hexdigit)
            && variables.as_ref().zip(authorization(source)).is_some_and(|(v, a)| v.file == a.file);
        STAGING.with(|slot| *slot.borrow_mut() = Some(Staging { source: source.into(), private_sites, files }));
        Ok(Self { source: source.into(), original, before, pending, variables })
    }

    pub(crate) fn snapshot(&self) -> Vec<Vec<u8>> {
        self.pending.iter().map(|v| v.lock().unwrap_or_else(|e| e.into_inner()).clone()).collect()
    }

    pub(crate) fn restore(&self, snapshot: Vec<Vec<u8>>) {
        for (slot, data) in self.pending.iter().zip(snapshot) {
            *slot.lock().unwrap_or_else(|e| e.into_inner()) = data;
        }
    }

    // Only count credentials produced after the user returned from the phone.
    // A subsite token must not replace the primary login or its cookie jars.
    pub(crate) fn commit_phone(&self, confirmed: bool, prior: &[Vec<u8>], site: Option<&str>, token: Option<&str>) -> io::Result<&'static str> {
        let after = self.snapshot();
        let n = AUTH_FILES.len();
        if prior.len() != after.len() { return Ok("unverified"); }
        if let Some(site) = site {
            if !confirmed || after.len() <= n || after[0] != prior[0] { return Ok("unverified"); }
            let data: crate::kindle_script_cache::SourceValues = serde_json::from_slice(&after[n])?;
            if !data.sites.contains_key(site) { return Ok("unverified"); }
        }
        let fresh_token = after.len() > n && token.is_some_and(|value| {
            let has = |data: &[u8]| data.windows(value.len()).any(|s| s == value.as_bytes());
            has(&after[n]) && !has(&prior[n])
        });
        // Ordinary script settings do not prove authorization. If a new
        // primary session arrives with preferences, commit both together.
        // A verified, separate site or scan token must preserve the primary.
        if after[0] == prior[0] && (site.is_some() || fresh_token) {
            let marker = account(&self.source).ok_or_else(|| io::Error::other("private storage unavailable"))?;
            let _guard = marker.lock()?;
            if marker.read(64)? != self.original { return Err(io::Error::other("session changed")); }
            let current = variables(&self.source).ok_or_else(|| io::Error::other("variables unavailable"))?;
            let _lock = current.lock()?;
            if current.read(VARIABLES_LIMIT)? != self.before[n] { return Err(io::Error::other("variables changed")); }
            // Standalone sites have no primary login header or cookie jar.
            // Give them a generation too, so status, expiry and logout work.
            if active_account(&self.source).is_none() {
                self.publish_account(&marker, &[], Some(&after[n]), None)?;
                return Ok("authorized");
            }
            let file = authorization(&self.source).ok_or_else(|| io::Error::other("authorization unavailable"))?;
            file.publish(&after[n])?;
            return Ok("authorized");
        }
        if (!after[0].is_empty() && prior[0] != after[0]) || (confirmed && prior[1..n] != after[1..n]) {
            if self.commit(confirmed, prior, false)? == "success" { return Ok("success"); }
        }
        Ok("unverified")
    }

    pub(crate) fn commit(&self, confirmed: bool, prior: &[Vec<u8>], settings: bool) -> io::Result<&'static str> {
        let marker = account(&self.source).ok_or_else(|| io::Error::other("private storage unavailable"))?;
        let _lock = marker.lock()?;
        if marker.read(64)? != self.original { return Err(io::Error::other("session changed")); }
        let mut after = self.snapshot();
        let n = AUTH_FILES.len();
        // A settings button can change the source's own preferences without
        // logging in. Do not interpret cookies on a failed login page as proof.
        let header = !after[0].is_empty() && prior[0] != after[0];
        let auth = (confirmed || header) && self.before[..n] != after[..n]
            && after[..n].iter().any(|v| !v.is_empty() && v != b"[]");
        let vars = self.variables.as_ref().filter(|_| {
            (auth || (settings && prior[..n] == after[..n])) && prior[n] != after[n]
        });
        let _var_lock = vars.map(SourceFile::lock).transpose()?;
        if let Some(file) = vars {
            if file.read(VARIABLES_LIMIT)? != self.before[n] { return Err(io::Error::other("variables changed")); }
        }
        if !auth {
            if let Some(file) = vars {
                file.publish(&after[n])?;
                return Ok("updated");
            }
            return Ok("unchanged");
        }
        // An account change via a new login header must not re-publish the
        // previous account's unchanged page or script cookies.
        if header && !self.before[0].is_empty() && after[0] != self.before[0] {
            for (jar, old) in after[1..n].iter_mut().zip(&self.before[1..n]) {
                if jar == old { jar.clear(); }
            }
        }
        if after[2] != self.before[2] && (after[1].is_empty() || after[1] == self.before[1]) {
            after[1] = after[2].clone();
        }
        let variables = if vars.is_some() {
            let mut data: crate::kindle_script_cache::SourceValues = serde_json::from_slice(&after[n])?;
            data.sites.clear();
            Some(serde_json::to_vec(&data)?)
        } else { None };
        self.publish_account(&marker, &after[..n], variables.as_deref(), None)?;
        Ok("success")
    }

    pub(crate) fn commit_web(&self, store: &CookieStore) -> io::Result<()> {
        let marker = account(&self.source).ok_or_else(|| io::Error::other("private storage unavailable"))?;
        let _lock = marker.lock()?;
        if marker.read(64)? != self.original { return Err(io::Error::other("session changed")); }
        let bytes = SessionJar::encode(store)?;
        self.publish_account(&marker, &[], None, Some(&bytes))
    }

    // Caller holds the account lock. Publish the generation marker last.
    fn publish_account(&self, marker: &SourceFile, files: &[Vec<u8>],
        variables: Option<&[u8]>, web: Option<&[u8]>) -> io::Result<()> {
        let old = active_account(&self.source);
        let id = format!("{:x}", Sha256::digest(format!("{}-{:?}", std::process::id(), SystemTime::now())));
        let key = format!("{}\0{id}", self.source);
        let publish = || {
            for (name, bytes) in AUTH_FILES.iter().zip(files) {
                if !bytes.is_empty() {
                    let file = SourceFile::private(account_dir(), name, &key)
                        .ok_or_else(|| io::Error::other("private storage unavailable"))?;
                    file.publish(bytes)?;
                }
            }
            // A login rule may write a token both to its header and its
            // variables. Publish both with this generation so logout or a
            // failed commit cannot leave a token in the source settings.
            if let Some(bytes) = variables {
                let file = SourceFile::private(account_dir(), "authorization", &key)
                    .ok_or_else(|| io::Error::other("authorization unavailable"))?;
                file.publish(bytes)?;
            }
            if let Some(bytes) = web {
                SourceFile::private(account_dir(), "web", &key)
                    .ok_or_else(|| io::Error::other("web session unavailable"))?.publish(bytes)?;
            }
            marker.publish(id.as_bytes())
        };
        if let Err(error) = publish() {
            if account_generation(&self.source).as_deref() != Some(&id) {
                discard(account_dir(), &key);
            }
            return Err(error);
        }
        if let Some((dir, key)) = old { discard(dir, &key); }
        discard("KL_SOURCE_SESSION", &self.source);
        if let Some(file) = SourceFile::private(account_dir(), "authorization", &self.source) {
            let _ = fs::remove_file(file.file);
        }
        Ok(())
    }
}
impl Drop for LoginAttempt {
    fn drop(&mut self) {
        STAGING.with(|slot| *slot.borrow_mut() = None);
    }
}
