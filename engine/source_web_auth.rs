// SPDX-License-Identifier: AGPL-3.0-only
//! Direct source authorization. Each origin owns an in-memory HTTP jar.
//! An authorization server can never set or receive the reader's cookies.
use super::*;
use crate::parser::js::source_login::web_auth::{status, Plan};
use std::collections::HashMap;

fn client(plan: &Plan, interactive: bool) -> anyhow::Result<Client> {
    let mut builder = session::site_cookie::client()
        .user_agent("Mozilla/5.0 (Kindle; Mobile) LegadoPlus")
        .timeout(Duration::from_secs(if interactive { 16 } else { 8 }));
    for origin in plan
        .providers
        .iter()
        .filter(|_| interactive)
        .map(|v| v.as_str())
        .chain([plan.start.as_str()])
    {
        let url = Url::parse(origin)?;
        let host = url.domain().context("origin")?;
        let mut addr = public_script_addr(host).context("unavailable host")?;
        addr.set_port(0);
        builder = builder.resolve(host, addr);
    }
    Ok(builder.build()?)
}

fn bounded(response: Response, limit: u64) -> anyhow::Result<Vec<u8>> {
    ensure!(response.status() == 200 && !response.headers().contains_key("content-range"));
    ensure!(response.content_length().is_none_or(|n| n <= limit));
    let mut body = Vec::new();
    response.take(limit + 1).read_to_end(&mut body)?;
    ensure!(body.len() as u64 <= limit);
    Ok(body)
}

fn verify(
    plan: &Plan,
    client: &Client,
    mut jar: CookieStore,
) -> anyhow::Result<Option<CookieStore>> {
    if !jar
        .matches(&plan.check)
        .iter()
        .any(|c| !c.value().is_empty())
    {
        return Ok(None);
    }
    let response = with_cookies(
        client
            .get(plan.check.clone())
            .header("Accept", "application/json"),
        &jar,
        &plan.check,
    )?
    .send()?;
    if response.status() == 429 {
        return Err(
            crate::crawler::fetcher::SourceHttpRateLimited::from_headers(response.headers()).into(),
        );
    }
    if response.status() == 401 {
        return Ok(None);
    }
    let headers = response.headers().clone();
    if !status(&bounded(response, 8192)?).context("invalid source login status")? {
        return Ok(None);
    }
    store_cookies(&mut jar, &plan.check, &headers)?;
    ensure!(jar
        .matches(&plan.check)
        .iter()
        .any(|c| !c.value().is_empty()));
    Ok(Some(jar))
}

// Only the relying party may extend its own login. Never revisit a provider,
// follow redirects, submit a form or pass the original request to a script.
pub(in crate::parser::js::source_login) fn recheck(
    plan: &Plan,
    jar: CookieStore,
) -> anyhow::Result<Option<CookieStore>> {
    verify(plan, &client(plan, false)?, jar)
}

pub(in crate::parser::js::source_login::phone) fn run(plan: Plan) -> anyhow::Result<CookieStore> {
    let mut channel = side_channel(180)?;
    let client = client(&plan, true)?;
    let site = plan.start.origin();
    let mut jars = HashMap::new();
    let mut url = plan.start.clone();
    let mut state = None;
    let mut submitted = None;
    let mut returned = false;
    let mut forms = 0;
    let mut consent = false;
    let mut before = Vec::new();
    for _ in 0..20 {
        let at_site = url.origin() == site;
        let origin = url.origin().ascii_serialization();
        let jar = jars
            .entry(origin.clone())
            .or_insert_with(CookieStore::default);
        let posting = submitted.is_some();
        let request = match submitted.take() {
            Some(fields) => client
                .post(url.clone())
                .header(ORIGIN, &origin)
                .form(&fields),
            None => client.get(url.clone()),
        };
        let response = with_cookies(request, jar, &url)?.send()?;
        store_cookies(jar, &url, response.headers())?;
        let status = response.status().as_u16();
        if matches!(status, 301 | 302 | 303 | 307 | 308) {
            ensure!(!posting || !matches!(status, 307 | 308));
            let location = response
                .headers()
                .get(LOCATION)
                .context("missing redirect")?
                .to_str()?;
            ensure!(
                location.len() <= 4096
                    && !location.contains('\\')
                    && !location.chars().any(char::is_control)
            );
            let next = url.join(location)?;
            ensure!(
                next.username().is_empty()
                    && next.password().is_none()
                    && next.fragment().is_none()
            );
            if at_site && next.origin() != site {
                ensure!(state.is_none() && !returned);
                state = Some(plan.begin(&next)?);
                before = jar.iter_unexpired().cloned().collect();
            } else if !at_site && next.origin() == site {
                ensure!(consent && !returned);
                plan.returned(
                    &next,
                    state.take().context("missing authorization")?.as_str(),
                )?;
                returned = true;
            } else if !at_site {
                ensure!(plan.provider(&next));
            } else {
                // A source redirect cannot replace the provider callback.
                ensure!(next.path() != plan.callback.path());
            }
            url = next;
            continue;
        }
        if returned {
            ensure!(at_site && (200..=299).contains(&status));
            ensure!(jar
                .iter_unexpired()
                .any(|c| !c.value().is_empty() && !before.contains(c)));
            return verify(
                &plan,
                &client,
                jars.remove(&origin).context("missing session")?,
            )?
            .context("source did not confirm login");
        }
        ensure!(forms < 6);
        let resources = script_page_allowed(response.headers());
        let peer = response.remote_addr();
        let bytes = bounded(response, MAX_BODY)?;
        ensure!(
            bytes.iter().filter(|&&c| c == b'<').count() <= 8192,
            Unsupported
        );
        let html = std::str::from_utf8(&bytes)?;
        let mut document = login_form(html, &url);
        if document.is_none() && !at_site {
            // Consent-only POSTs need an explicit tap. Do not surface arbitrary
            // buttons from a document with multiple candidate forms.
            let page = Html::parse_document(html);
            let selector = Selector::parse("form").unwrap();
            let mut candidates = page.select(&selector);
            if let Some(el) = candidates.next().filter(|_| candidates.next().is_none()) {
                if let Some(form) = parse_form_inner(&url, el, true) {
                    let title = page
                        .select(&Selector::parse("title").unwrap())
                        .next()
                        .map(|e| caption(&e.text().collect::<String>(), 96))
                        .unwrap_or_default();
                    document = Some((title, form));
                }
            }
        }
        // Only render scripts before any input on the first page. Never feed
        // the provider's response to the source VM or replay submitted fields.
        if document.is_none() && forms == 0 && resources {
            if let Some(browser::Document::Content(form, _)) =
                script_form(&channel, html, &url, peer, &client, jar, br#"[[],[]]"#)
            {
                document = Some(form);
            }
        }
        let (title, form) = document.ok_or(Unsupported)?;
        validate_embeds(html, Some(&form), resources)?;
        ensure!(form.widget.is_none(), Unsupported);
        let host = origin.strip_prefix("https://").context("HTTPS required")?;
        ensure!(host.len() <= 48, Unsupported);
        let preview = if let Some(src) = form.challenge.as_deref() {
            Some(Preview::Picture {
                background: image_data(&client, jar, &url, src)?,
                overlay: None,
            })
        } else {
            None
        };
        let (next, fields) = ask(&mut channel, host, &title, form, preview)?;
        ensure!(next.origin() == url.origin());
        consent |= !at_site;
        submitted = Some(fields);
        url = next;
        forms += 1;
    }
    anyhow::bail!("authorization redirect limit")
}
