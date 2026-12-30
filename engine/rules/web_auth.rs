// SPDX-License-Identifier: AGPL-3.0-only
//! A source initiates and completes its own authorization-code flow.
//! Neither reader redeems a code or asks the provider for credentials.
use anyhow::{ensure, Context, Result};
use serde_json::Value;
use url::Url;

pub(crate) struct Plan {
    pub start: Url,
    pub providers: Vec<String>,
    pub callback: Url,
    pub check: Url,
}

fn clean(value: &str) -> bool {
    value.len() <= 4096
        && !value.contains('\\')
        && !value.chars().any(|c| c.is_whitespace() || c.is_control())
}

fn address(url: &Url, lab: bool) -> bool {
    clean(url.as_str())
        && url.username().is_empty()
        && url.password().is_none()
        && url.fragment().is_none()
        && url.port() != Some(0)
        && (url.scheme() == "https"
            && url.domain().is_some_and(|host| {
                host.contains('.')
                    && host.len() <= 253
                    && host.split('.').all(|p| {
                        !p.is_empty()
                            && p.len() <= 63
                            && !p.starts_with('-')
                            && !p.ends_with('-')
                            && p.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
                    })
            })
            || lab
                && url.scheme() == "http"
                && url.host_str() == Some("127.0.0.1")
                && url.port().is_some_and(|p| p > 1024))
}

fn one(url: &Url, field: &str) -> Result<Option<String>> {
    let mut matches = url.query_pairs().filter(|(key, _)| key == field);
    let result = matches.next().map(|(_, v)| v.into_owned());
    ensure!(matches.next().is_none(), "ambiguous authorization field");
    Ok(result)
}

fn endpoint(start: &Url, field: &Value) -> Result<Url> {
    let path = field.as_str().context("missing authorization path")?;
    ensure!(
        path.starts_with('/')
            && !path.starts_with("//")
            && path.len() > 1
            && path
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"/-._~".contains(&b))
    );
    let target = start.join(path)?;
    ensure!(target.origin() == start.origin() && target.path() == path);
    Ok(target)
}

impl Plan {
    pub fn new(site: &str, login: &str, config: &Value, lab: bool) -> Result<Self> {
        ensure!(clean(site) && clean(login) && !login.is_empty());
        let root = Url::parse(site)?;
        let start = root.join(login)?;
        ensure!(address(&root, lab) && address(&start, lab) && start.origin() == root.origin());
        let callback = endpoint(&start, &config["callback"])?;
        let check = endpoint(&start, &config["check"])?;
        ensure!(
            callback != check && start.path() != callback.path() && start.path() != check.path()
        );
        let list = config["providers"]
            .as_array()
            .context("missing providers")?;
        ensure!((1..=4).contains(&list.len()));
        let mut providers = Vec::new();
        for spec in list {
            let raw = spec.as_str().context("invalid provider")?;
            ensure!(clean(raw));
            let url = Url::parse(raw)?;
            ensure!(
                address(&url, lab)
                    && url.path() == "/"
                    && url.query().is_none()
                    && url.origin() != start.origin()
            );
            let origin = url.origin().ascii_serialization();
            ensure!(!providers.contains(&origin));
            providers.push(origin);
        }
        Ok(Self {
            start,
            providers,
            callback,
            check,
        })
    }

    pub fn provider(&self, url: &Url) -> bool {
        self.providers.contains(&url.origin().ascii_serialization())
            && address(url, self.start.scheme() == "http")
    }

    pub fn begin(&self, request: &Url) -> Result<String> {
        ensure!(self.provider(request));
        if let Some(redirect) = one(request, "redirect_uri")? {
            ensure!(redirect == self.callback.as_str());
        }
        if let Some(mode) = one(request, "response_type")? {
            ensure!(mode == "code");
        }
        if let Some(mode) = one(request, "response_mode")? {
            ensure!(mode == "query");
        }
        let state = one(request, "state")?.context("missing state")?;
        ensure!((8..=1024).contains(&state.len()) && state.bytes().all(|b| b.is_ascii_graphic()));
        Ok(state)
    }

    pub fn returned(&self, link: &Url, state: &str) -> Result<()> {
        ensure!(
            address(link, self.start.scheme() == "http")
                && link.origin() == self.start.origin()
                && link.path() == self.callback.path()
                && !state.is_empty()
                && one(link, "state")?.as_deref() == Some(state)
                && one(link, "code")?.is_some_and(|v| !v.is_empty() && v.len() <= 2048)
                && one(link, "error")?.is_none()
                && one(link, "access_token")?.is_none()
                && one(link, "id_token")?.is_none()
        );
        Ok(())
    }
}

// A redirect, a cookie or an HTTP 200 on its own proves nothing.
pub(crate) fn status(bytes: &[u8]) -> Option<bool> {
    #[derive(serde::Deserialize)]
    struct Status {
        authenticated: bool,
    }
    if bytes.len() > 8192 {
        return None;
    }
    Some(serde_json::from_slice::<Status>(bytes).ok()?.authenticated)
}

#[cfg(test)]
fn confirmed(bytes: &[u8]) -> bool {
    status(bytes) == Some(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn plan() -> Plan {
        Plan::new(
            "https://reader.example",
            "/sign-in",
            &json!({"providers":["https://id.example","https://consent.example"],
              "callback":"/oauth/cb","check":"/status"}),
            false,
        )
        .unwrap()
    }
    #[test]
    fn flow_checks_origin_random_state_and_positive_status() {
        let p = plan();
        let state=p.begin(&Url::parse("https://id.example/authorize?response_type=code&state=unique123&redirect_uri=https%3A%2F%2Freader.example%2Foauth%2Fcb").unwrap()).unwrap();
        assert!(p.provider(&Url::parse("https://consent.example/next").unwrap()));
        assert!(p
            .returned(
                &Url::parse("https://reader.example/oauth/cb?code=t&state=unique123").unwrap(),
                &state
            )
            .is_ok());
        assert!(confirmed(br#"{"authenticated":true}"#));
        assert_eq!(status(br#"{"authenticated":false}"#), Some(false));
        assert_eq!(status(br#"{"authenticated":"true"}"#), None);
        assert_eq!(
            status(br#"{"authenticated":true,"authenticated":false}"#),
            None
        );
        for bad in [
            r#"{"authenticated":"true"}"#,
            r#"{"authenticated":false,"authenticated":true}"#,
            "{}",
            "<html>",
        ] {
            assert!(!confirmed(bad.as_bytes()));
        }
    }

    #[test]
    fn denied_redirects_and_callbacks() {
        let p = plan();
        for bad in [
            "https://id.example/login",
            "https://id.example.other/?state=test12345",
            "http://id.example/?state=test12345",
            "https://id.example/?state=test12345&state=test12345",
            "https://id.example/?state=test12345&redirect_uri=https://reader.example/other",
            "https://id.example/?state=test12345&response_type=token",
        ] {
            assert!(p.begin(&Url::parse(bad).unwrap()).is_err());
        }
        for bad in [
            "oauth/cb?state=test12345",
            "oauth/cb?state=test12345&code=t&error=denied",
            "oauth/cb?state=other1234&code=t",
            "oauth/cb?state=test12345&code=t&code=b",
            "oauth/cb?state=test12345&code=t#fragment",
            "other?state=test12345&code=t",
        ] {
            assert!(p
                .returned(&p.start.join(bad).unwrap(), "test12345")
                .is_err());
        }
    }

    #[test]
    fn never_enable_loopback_or_wildcard_from_a_rule() {
        let site = "http://127.0.0.1:12121";
        let config =
            json!({"providers":["http://127.0.0.1:12122"],"callback":"/cb","check":"/check"});
        assert!(Plan::new(site, "/login", &config, false).is_err());
        assert!(Plan::new(site, "/login", &config, true).is_ok());
        for bad in [
            "https://reader.example",
            "https://*.example",
            "https://id.example/link",
            "https://u@id.example",
            "https://id.example?redirect=x",
            "https://id.example/#anything",
        ] {
            let cfg = json!({"providers":[bad],"callback":"/cb","check":"/check"});
            assert!(Plan::new("https://reader.example", "/sign-in", &cfg, false).is_err());
        }
    }
}
