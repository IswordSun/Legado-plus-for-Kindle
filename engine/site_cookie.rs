//! Private web and manual sessions. Only a reference crosses
//! the script boundary. The actual Cookie header is built at dispatch.
use super::{SourceFile, STAGING, VARIABLES_LIMIT};
use crate::kindle_script_cache::SourceValues;
use anyhow::{ensure, Context};
use cookie_store::Cookie;
use reqwest::{
    blocking::{Client, Request},
    header::{HeaderValue, COOKIE, HOST},
    Url,
};
use serde::{Deserialize, Serialize};

const REFERENCE: &str = "KL_BOUND_SESSION";

pub(crate) fn has_reference(bytes: &[u8]) -> bool {
    bytes.windows(REFERENCE.len()).any(|s| s == REFERENCE.as_bytes())
}

// Ordered string pairs, independent of the cookie jar and never included in
// requests or exposed through the source's getVariable()/cookie APIs.
pub(crate) type LocalStorage = Vec<(String, String)>;

pub(crate) fn valid_area(area: &LocalStorage) -> bool {
    let mut keys = std::collections::HashSet::new();
    let mut units = 0;
    area.len() <= 64
        && area.iter().all(|(key, value)| {
            units += key.encode_utf16().count() + value.encode_utf16().count();
            units <= 16384 && keys.insert(key)
        })
}

#[derive(Serialize, Deserialize)]
#[serde(untagged)]
pub(crate) enum Credential {
    // Preserve previously saved manual bindings.
    Manual {
        name: String,
        value: String,
    },
    Web {
        cookies: Vec<Cookie<'static>>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        local: LocalStorage,
        // Only a verified, provider-issued device grant can be used by the
        // declarative personal endpoints. Never promote a legacy web session.
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        device: bool,
    },
}

impl Credential {
    pub(super) fn live(&self) -> bool {
        match self {
            Self::Manual { .. } => true,
            Self::Web { cookies, .. } => cookies.iter().any(|v| !v.is_expired()),
        }
    }

    fn pairs(&self, url: &Url) -> Vec<(&str, &str)> {
        match self {
            Self::Manual { name, value } => vec![(name, value)],
            Self::Web { cookies, .. } => cookies
                .iter()
                .filter(|c| !c.is_expired() && c.matches(url))
                .map(|c| (c.name(), c.value()))
                .collect(),
        }
    }
}

fn origin(url: &Url) -> Option<String> {
    (url.scheme() == "https" && url.username().is_empty() && url.password().is_none())
        .then(|| url.origin().ascii_serialization())
}

fn edit<T>(
    source: &str,
    site: &str,
    update: impl FnOnce(&mut SourceValues) -> Option<T>,
) -> Option<T> {
    // Only a login transaction may add/remove entries. The transaction
    // publishes these with the rule's settings or discards both.
    let file = SourceFile::open("KL_SOURCE_CACHE", "variables", source)?;
    file.pending.as_ref()?;
    let _lock = file.lock().ok()?;
    let data = file.read(VARIABLES_LIMIT).ok()?;
    let mut vars = if data.is_empty() {
        SourceValues::default()
    } else {
        serde_json::from_slice(&data).ok()?
    };
    let result = update(&mut vars)?;
    let bytes = vars.encode_for_file(Some(site)).ok()?;
    file.publish(&bytes).ok()?;
    Some(result)
}

pub(crate) fn stage(url: &str, pair: &str) -> Option<String> {
    let site = origin(&Url::parse(url).ok()?)?;
    let (name, value) = pair.split_once('=')?;
    if !(1..=64).contains(&name.len())
        || pair.len() > 512
        || value.is_empty()
        || !name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
        || matches!(
            name.to_ascii_lowercase().as_str(),
            "password" | "passwd" | "pwd"
        )
        || !value
            .bytes()
            .all(|c| c.is_ascii_graphic() && !b";,\"\\ ".contains(&c))
    {
        return None;
    }
    save(
        site,
        Credential::Manual {
            name: name.into(),
            value: value.into(),
        },
    )
}

// Run on the staging thread, before spawning the isolated browser. The
// account generation and source were pinned at the start of this attempt.
pub(crate) fn window_local(url: &str) -> Option<LocalStorage> {
    let site = origin(&Url::parse(url).ok()?)?;
    let source = STAGING.with(|slot| {
        slot.borrow()
            .as_ref()
            .filter(|s| s.private_sites)
            .map(|s| s.source.clone())
    })?;
    let entry = lookup(&source, &site)?;
    if !entry.live() {
        return None;
    }
    match entry {
        Credential::Web { local, .. } if valid_area(&local) => Some(local),
        _ => None,
    }
}

pub(crate) fn stage_web(
    url: &str,
    cookies: Vec<Cookie<'static>>,
    local: LocalStorage,
) -> Option<String> {
    let site = origin(&Url::parse(url).ok()?)?;
    if !valid_area(&local) {
        return None;
    }
    let entry = Credential::Web {
        cookies,
        local,
        device: false,
    };
    if !entry.live() {
        return None;
    }
    save(site, entry)
}

pub(crate) fn stage_device(url: &str, cookie: Cookie<'static>) -> Option<String> {
    let site = origin(&Url::parse(url).ok()?)?;
    save(
        site,
        Credential::Web {
            cookies: vec![cookie],
            local: Vec::new(),
            device: true,
        },
    )
}

fn save(site: String, entry: Credential) -> Option<String> {
    let source = STAGING.with(|slot| slot.borrow().as_ref().map(|s| s.source.clone()))?;
    edit(&source, &site, |vars| {
        if vars.sites.len() >= 16 && !vars.sites.contains_key(&site) {
            return None;
        }
        vars.sites.insert(site.clone(), entry);
        Some(site.clone())
    })
}

pub(crate) fn remove(source: &str, url: &Url, key: Option<&str>) {
    let Some(site) = origin(url) else { return };
    edit(source, &site, |vars| {
        let item = vars.sites.get_mut(&site)?;
        match (key, item) {
            (Some(name), Credential::Manual { name: old, .. }) if old != name => return None,
            (Some(name), Credential::Web { cookies, local, .. }) => {
                let previous = cookies.len();
                cookies.retain(|c| c.name() != name && !c.is_expired());
                if cookies.len() != previous {
                    local.clear();
                }
                if !cookies.is_empty() {
                    return Some(());
                }
            }
            _ => {}
        }
        vars.sites.remove(&site);
        Some(())
    });
}

fn lookup(source: &str, site: &str) -> Option<Credential> {
    let file = SourceFile::open("KL_SOURCE_CACHE", "variables", source)?;
    let bytes = file.read(VARIABLES_LIMIT).ok()?;
    let mut data: SourceValues = serde_json::from_slice(&bytes).ok()?;
    data.sites.remove(site)
}

pub(crate) fn has_device_grant(source: &str, origin: Option<&str>) -> bool {
    let Some(file) = super::authorization(source) else { return false };
    let Ok(bytes) = file.read(VARIABLES_LIMIT) else { return false };
    let Ok(data) = serde_json::from_slice::<SourceValues>(&bytes) else { return false };
    let mut grants = data.sites.iter().filter(|(site, entry)| {
        origin.is_none_or(|expected| expected == site.as_str())
            && matches!(entry, Credential::Web { device: true, .. }) && entry.live()
    });
    grants.next().is_some() && grants.next().is_none()
}

pub(crate) fn references(source: &str, url: &Url) -> Option<Vec<(String, String)>> {
    let entry = lookup(source, &origin(url)?)?;
    Some(
        entry
            .pairs(url)
            .iter()
            .map(|(name, _)| (name.to_string(), REFERENCE.to_owned()))
            .collect(),
    )
}

// Keep normal TLS verification and never follow a redirect with credentials.
// The form navigator checks each Location before issuing another request.
pub(crate) fn client() -> reqwest::blocking::ClientBuilder {
    Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
}

pub(crate) struct Bound {
    pub site: String,
    pub device: bool,
    secrets: Vec<String>,
}

impl Bound {
    pub fn client(&self) -> anyhow::Result<Client> {
        std::thread::spawn(|| client().build())
            .join()
            .map_err(|_| anyhow::anyhow!("site client unavailable"))?
            .map_err(Into::into)
    }
    pub fn reflected(&self, body: &str) -> bool {
        self.secrets
            .iter()
            .any(|value| body.contains(value) || body.contains(&hex::encode(value)))
    }
}

pub(crate) fn bind(
    source: &str,
    request: &mut Request,
    pending: Option<&str>,
) -> anyhow::Result<Option<Bound>> {
    // A reference is meaningful only in a Cookie header at its own origin.
    // Discovery scripts can also try to include it in a third-party POST.
    ensure!(!has_reference(request.url().as_str().as_bytes()));
    ensure!(!request.body().and_then(|b| b.as_bytes()).is_some_and(has_reference));
    let marker = request
        .headers()
        .get_all(COOKIE)
        .iter()
        .any(|h| h.to_str().is_ok_and(|v| v.contains(REFERENCE)));
    if !marker && pending.is_none() {
        return Ok(None);
    }
    let site = origin(request.url());
    if !marker && site.as_deref() != pending {
        return Ok(None);
    }
    let site = site.context("invalid site origin")?;
    ensure!(!request.headers().contains_key(HOST));
    let entry = lookup(source, &site).context("missing site authorization")?;
    let pairs = entry.pairs(request.url());
    ensure!(!pairs.is_empty());
    if request.headers().contains_key(COOKIE) {
        ensure!(request.headers().get_all(COOKIE).iter().count() == 1);
        let mut found = false;
        for pair in request.headers()[COOKIE]
            .to_str()?
            .split(';')
            .map(str::trim)
        {
            if let Some((key, REFERENCE)) = pair.split_once('=') {
                ensure!(pairs.iter().any(|(name, _)| *name == key));
                found = true;
            } else {
                ensure!(!pair.contains(REFERENCE));
            }
        }
        ensure!(found);
    }
    let raw = pairs
        .iter()
        .map(|(name, value)| format!("{name}={value}"))
        .collect::<Vec<_>>()
        .join("; ");
    ensure!(raw.len() <= super::REQUEST_COOKIE_LIMIT);
    let mut header = HeaderValue::from_str(&raw)?;
    header.set_sensitive(true);
    request.headers_mut().insert(COOKIE, header);
    // A short auxiliary flag such as "1" can occur in any valid JSON body.
    let secrets = pairs
        .iter()
        .filter(|(_, v)| pairs.len() == 1 || v.len() >= 4)
        .map(|(_, v)| v.to_string())
        .collect();
    let device = matches!(entry, Credential::Web { device: true, .. });
    Ok(Some(Bound {
        site,
        secrets,
        device,
    }))
}

#[cfg(test)]
mod window_tests {
    use super::*;
    use crate::kindle_source_session::{forget, login_state, LoginAttempt};

    #[test]
    fn old_sessions_have_no_window_data() {
        let empty = br#"{"cookies":[]}"#;
        let previous: Credential = serde_json::from_slice(empty).unwrap();
        assert_eq!(serde_json::to_vec(&previous).unwrap(), empty);
        let local_only: Credential =
            serde_json::from_str(r#"{"cookies":[],"local":[["layout","rows"]]}"#).unwrap();
        assert!(!local_only.live());
        let manual: Credential = serde_json::from_str(r#"{"name":"ui","value":"rows"}"#).unwrap();
        assert!(matches!(manual, Credential::Manual { .. }));
    }

    #[test]
    fn window_transaction() {
        // The engine takes directory names from the environment. Never
        // modify the environment of concurrently running tests.
        if std::env::var_os("KL_ISOLATED_WINDOW_TEST").is_none() {
            let dir = tempfile::tempdir().unwrap();
            let status = std::process::Command::new(std::env::current_exe().unwrap())
                .arg("--exact")
                .arg(std::thread::current().name().unwrap())
                .env("KL_ISOLATED_WINDOW_TEST", "1")
                .env("KL_SOURCE_AUTH", dir.path().join("private"))
                .env("KL_SOURCE_CACHE", dir.path().join("cache"))
                .env("KL_SOURCE_SESSION", dir.path().join("session"))
                .status()
                .unwrap();
            assert!(status.success());
            return;
        }
        let source = "https://source.example.invalid";
        let page = "https://login.example.invalid/start";
        let local = vec![("layout".to_owned(), "rows".to_owned())];
        let stage = |raw, area| {
            let url = Url::parse(raw).unwrap();
            let cookie = Cookie::parse("ui=test; Secure; Path=/", &url)
                .unwrap()
                .into_owned();
            stage_web(raw, vec![cookie], area).unwrap()
        };
        let publish = |url, area, checked| {
            let attempt = LoginAttempt::begin(source).unwrap();
            let prior = attempt.snapshot();
            let site = stage(url, area);
            attempt
                .commit_phone(checked, &prior, Some(&site), None)
                .unwrap()
        };
        assert_eq!(publish(page, local.clone(), false), "unverified");
        assert_eq!(login_state(source), "signedOut");
        assert_eq!(publish(page, local.clone(), true), "authorized");
        assert_eq!(publish(page, Vec::new(), false), "unverified");
        {
            let _other = LoginAttempt::begin("https://other.example.invalid").unwrap();
            assert!(window_local(page).is_none());
        }
        {
            let attempt = LoginAttempt::begin(source).unwrap();
            assert_eq!(
                window_local("https://LOGIN.example.invalid:443/next"),
                Some(local.clone())
            );
            for url in [
                "http://login.example.invalid/start",
                "https://login.example.invalid:444/",
                "https://asset.example.invalid/",
                "https://test@login.example.invalid/",
            ] {
                assert!(window_local(url).is_none());
            }
            let prior = attempt.snapshot();
            let site = stage(page, Vec::new());
            forget(source);
            assert!(attempt
                .commit_phone(true, &prior, Some(&site), None)
                .is_err());
        }
        assert_eq!(login_state(source), "signedOut");
        // Three heavily escaped, valid per-site areas exceed the shared
        // private-file limit. Preserve prior sites and the new session.
        let full = vec![("a".to_owned(), "\0".repeat(16383))];
        let other = "https://other.example.invalid";
        assert_eq!(publish(page, full.clone(), true), "authorized");
        assert_eq!(publish(other, full.clone(), true), "authorized");
        let third = "https://third.example.invalid";
        assert_eq!(publish(third, full.clone(), true), "authorized");
        let _attempt = LoginAttempt::begin(source).unwrap();
        assert_eq!(window_local(page).unwrap()[0].1.len(), 16383);
        assert_eq!(window_local(other).unwrap()[0].1.len(), 16383);
        assert_eq!(window_local(third), Some(Vec::new()));

        // Later rule writes and new cookies without window data also take
        // precedence. An oversized, mandatory payload must still fail.
        let bytes = super::super::login_snapshot().pop().unwrap();
        let mut settings: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
        settings["named"]["a"] = "a".repeat(64 * 1024).into();
        let mut vars: SourceValues = serde_json::from_value(settings.clone()).unwrap();
        let encoded = vars.encode_for_file(None).unwrap();
        let saved: serde_json::Value = serde_json::from_slice(&encoded).unwrap();
        assert_eq!(saved["named"], settings["named"]);
        assert_eq!(vars.sites.len(), 3);
        assert!(vars.sites.values().all(Credential::live));
        assert_eq!(
            vars.sites
                .values()
                .filter(|c| matches!(c, Credential::Web { local, .. } if !local.is_empty()))
                .count(),
            1
        );
        settings["named"]["b"] = "b".repeat(VARIABLES_LIMIT).into();
        let mut vars: SourceValues = serde_json::from_value(settings).unwrap();
        assert!(vars.encode_for_file(Some(third)).is_err());
    }
}
