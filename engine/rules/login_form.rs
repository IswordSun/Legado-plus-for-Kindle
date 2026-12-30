// SPDX-License-Identifier: AGPL-3.0-only
//! Native form contract shared by the Kindle worker and the Android parser.
//! This module has no transport or persistent storage. A host supplies the
//! isolated evaluator for a dynamic layout and owns the whole login attempt.
use serde_json::{json, Value};
use std::collections::HashSet;

pub(crate) fn code(s: &str) -> &str {
    let s = s.trim();
    s.strip_prefix("@js:")
        .or_else(|| s.strip_prefix("<js>")?.strip_suffix("</js>"))
        .unwrap_or(s)
}

pub(crate) fn is_v2(ui: &str) -> bool {
    ui.starts_with('{')
        && serde_json::from_str::<Value>(ui)
            .ok()
            .is_some_and(|v| v["version"] == 2)
}

pub(crate) fn controls(
    ui: &str,
    v2: bool,
    evaluate: impl FnOnce(&str) -> anyhow::Result<String>,
) -> anyhow::Result<Vec<Value>> {
    let ui = ui.trim();
    let mut rows = if ui.is_empty() {
        vec![
            json!({"name":"账号","type":"text"}),
            json!({"name":"密码","type":"password"}),
        ]
    } else if let Ok(items) = serde_json::from_str::<Vec<Value>>(ui) {
        items
    } else {
        let body = if ui.starts_with('[') {
            format!("({})", ui.trim_end_matches(';'))
        } else if v2 {
            "loginUi(__loginState)".to_owned()
        } else {
            code(ui).to_owned()
        };
        let raw = evaluate(&format!("eval(String(source.loginUrl));\n{body}"))?;
        anyhow::ensure!(raw.len() <= MAX_FRAME);
        let mut value: Value = serde_json::from_str(&raw)?;
        if value.is_object() {
            value = if value["rows"].is_array() {
                value["rows"].take()
            } else {
                value["items"].take()
            };
        }
        serde_json::from_value(value)?
    };
    anyhow::ensure!(rows.len() <= 95);
    if v2 {
        validate_rows(&rows)?;
    } else if !rows.iter().any(|i| i["type"] == "button") {
        rows.push(json!({"type":"button","name":"登录","action":"login()"}));
    }
    Ok(rows)
}

// Display names identify native inputs, while keys identify the same
// inputs in loginAction. Neither mapping may be ambiguous.
fn validate_rows(rows: &[Value]) -> anyhow::Result<()> {
    let (mut keys, mut actions, mut names) = (HashSet::new(), HashSet::new(), HashSet::new());
    for item in rows {
        let ty = item["type"].as_str().unwrap_or_default();
        match ty {
            "label" => continue,
            "button" => (),
            "text" | "password" | "select" | "toggle" => {
                let key = item["key"].as_str().unwrap_or_default();
                anyhow::ensure!(!key.trim().is_empty() && key.len() <= 180 && keys.insert(key));
                anyhow::ensure!(names.insert(item["name"].as_str()));
                if ty == "select" {
                    anyhow::ensure!(item["options"].as_array().is_some_and(|opts| {
                        (1..=24).contains(&opts.len())
                            && opts
                                .iter()
                                .all(|v| v.as_str().is_some_and(|s| s.len() <= 96))
                    }));
                }
            }
            _ => anyhow::bail!("unknown login control"),
        }
        if ty == "button" || (matches!(ty, "toggle" | "select") && !item["action"].is_null()) {
            let action = item["action"].as_str().unwrap_or_default();
            anyhow::ensure!(!action.trim().is_empty() && actions.insert(action));
        }
    }
    anyhow::ensure!(!actions.is_empty());
    Ok(())
}

pub(crate) fn render(items: &[Value], v2: bool) -> anyhow::Result<Vec<Value>> {
    items
        .iter()
        .map(|item| {
            let name = item["name"].as_str().unwrap_or_default();
            anyhow::ensure!(
                !name.trim().is_empty() && name.len() <= 180 && !name.chars().any(char::is_control)
            );
            let options: Vec<_> = item["options"]
                .as_array()
                .or_else(|| item["chars"].as_array())
                .into_iter()
                .flatten()
                .take(24)
                .filter_map(Value::as_str)
                .filter(|v| v.len() <= 96)
                .collect();
            let field = match item["type"].as_str().unwrap_or("text") {
                "toggle" if !v2 && !options.is_empty() => "select",
                "button" => "button",
                "password" => "password",
                "toggle" | "switch" => "toggle",
                "label" | "textView" => "label",
                "select" => "select",
                _ if name.contains("密码") || ["token", "password", "passwd"].iter().any(|word| name.to_ascii_lowercase().contains(word)) => {
                    "password"
                }
                _ => "text",
            };
            let default = if field == "password" {
                ""
            } else {
                item["default"]
                    .as_str()
                    .or_else(|| item["value"].as_str())
                    .or_else(|| options.first().copied())
                    .unwrap_or(if field == "toggle" { "false" } else { "" })
            };
            let trigger = v2 && matches!(field, "select" | "toggle") && item["action"].is_string();
            // The phone is only a keyboard. Never let it choose a script,
            // register a new account, or answer a later verification step.
            let account_login = !v2 && field == "button" && matches!(
                code(item["action"].as_str().unwrap_or("login()")).trim().trim_end_matches(';').trim(),
                "login()" | "login(true)"
            );
            Ok(
                json!({"name":name,"type":field,"options":options, "trigger":trigger,"accountLogin":account_login,
            "value": if default.len() <= 512 { default } else { "" }}),
            )
        })
        .collect()
}

pub(crate) const MAX_FRAME: usize = 192 * 1024;
pub(crate) const MAX_STEPS: usize = 16;

pub(crate) fn collect_input(
    items: &[Value],
    safe: &[Value],
    form: &Value,
    v2: bool,
    plain: bool,
) -> anyhow::Result<Value> {
    anyhow::ensure!(items.len() == safe.len() && form.is_object());
    let mut fields = serde_json::Map::new();
    for (item, original) in safe.iter().zip(items) {
        if item["type"] == "button" || item["type"] == "label" {
            continue;
        }
        let name = item["name"]
            .as_str()
            .ok_or_else(|| anyhow::anyhow!("missing name"))?;
        let value = form.get(name).and_then(Value::as_str).unwrap_or_default();
        anyhow::ensure!(value.len() <= 1024);
        if v2 && item["type"] == "toggle" {
            anyhow::ensure!(matches!(value, "true" | "false"));
        }
        if v2 && item["type"] == "select" {
            anyhow::ensure!(item["options"]
                .as_array()
                .is_some_and(|opts| opts.iter().any(|opt| opt == value)));
        }
        let key = if v2 {
            original["key"].as_str().unwrap_or(name)
        } else {
            name
        };
        fields.insert(key.to_owned(), json!(value));
    }
    if plain {
        fields.insert("username".into(), fields["账号"].clone());
        fields.insert("password".into(), fields["密码"].clone());
    }
    Ok(Value::Object(fields))
}

pub(crate) enum Action<'a> {
    Link(&'a str),
    Script(String),
}

/// Only resolve the action under a validated control, never accept script
/// text or a destination from a native widget or a form submission.
pub(crate) fn action<'a>(
    items: &'a [Value],
    safe: &[Value],
    index: usize,
    v2: bool,
) -> anyhow::Result<Action<'a>> {
    anyhow::ensure!(items.len() == safe.len());
    let button = items
        .get(index)
        .filter(|b| b["type"] == "button" || safe[index]["trigger"] == true)
        .ok_or_else(|| anyhow::anyhow!("unknown button"))?;
    let name = button["action"].as_str().unwrap_or("login()");
    if name.starts_with("https://") || name.starts_with("http://") {
        return Ok(Action::Link(name));
    }
    let command = if v2 {
        format!(
            "loginAction({}, __loginState, __loginFields)",
            serde_json::to_string(name)?
        )
    } else {
        code(name).to_owned()
    };
    Ok(Action::Script(command))
}

pub(crate) fn submit_script(command: &str) -> String {
    format!(
        r#"
        source.removeLoginInfo();
        source.putLoginInfo(__loginFields);
        var result = source.getLoginInfoMap();
        result.put = function(k,v) {{ source.putLoginInfo(String(k),String(v)); }};
        result.containsKey = function(k) {{ return result.get(k) != null; }};
        eval(String(source.loginUrl));
        source.login = function() {{ return login(); }};
        {command}
    "#
    )
}

pub(crate) fn rejected(value: &Value) -> bool {
    value == false
        || !value["error"].is_null()
        || value["success"] == false
        || value["login"] == false
}

pub(crate) fn parse_result(value: &str, v2: bool) -> anyhow::Result<Value> {
    anyhow::ensure!(value.len() <= MAX_FRAME);
    let result = serde_json::from_str::<Value>(value).unwrap_or_default();
    if v2 {
        anyhow::ensure!(result.is_boolean() || result.is_object() || value.trim().is_empty());
        anyhow::ensure!(result["state"].is_null() || result["state"].is_object());
        anyhow::ensure!(result["close"].is_null() || result["close"].is_boolean());
        anyhow::ensure!(
            result["login"].is_null()
                || result["login"].is_object()
                || result["login"].is_boolean()
        );
    }
    Ok(result)
}

pub(crate) fn confirmed(result: &Value) -> bool {
    result == true || result["success"] == true || result["login"] == true
}
