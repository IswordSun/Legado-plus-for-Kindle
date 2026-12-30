// SPDX-License-Identifier: AGPL-3.0-only
// Some sources return an authentication error with HTTP 200. Recognize
// only a small, explicit error envelope, never a word in a chapter or a
// status field alongside usable data. Do not store its message or expire
// the session based on an application-level error.
pub(crate) fn login_error_body(body: &str) -> bool {
    use serde_json::Value;
    if body.len() > 8192 || !body.trim_start().starts_with('{') {
        return false;
    }
    let Ok(Value::Object(obj)) = serde_json::from_str(body) else {
        return false;
    };
    let Some(code) = obj.get("code") else {
        return false;
    };
    (code.as_u64() == Some(401) || code.as_str() == Some("401"))
        && obj.keys().all(|k| {
            matches!(
                k.as_str(),
                "code" | "message" | "msg" | "data" | "timestamp"
            )
        })
        && ["message", "msg"].iter().any(|key| {
            obj.get(*key)
                .and_then(Value::as_str)
                .is_some_and(|s| !s.trim().is_empty())
        })
        && match obj.get("data") {
            None | Some(Value::Null) => true,
            Some(Value::String(s)) => s.is_empty(),
            Some(Value::Array(a)) => a.is_empty(),
            Some(Value::Object(o)) => o.is_empty(),
            _ => false,
        }
}

#[cfg(test)]
mod tests {
    use super::login_error_body;

    #[test]
    fn expired_sessions_require_an_unambiguous_envelope() {
        for yes in [
            r#"{"code":401,"message":"请重新登录"}"#,
            r#"{"code":"401","msg":"expired","data":[],"timestamp":0}"#,
            r#"{"code":401,"msg":"过期","data":null}"#,
            r#"{"code":401,"msg":"登入","data":{}}"#,
        ] {
            assert!(login_error_body(yes));
        }
        for no in [
            r#"{"code":401,"message":"请重新登录","data":{"chapter":1}}"#,
            r#"{"code":401,"message":"请重新登录","body":"正文"}"#,
            r#"{"code":401,"message":""}"#,
            r#"{"code":403,"msg":"请重新登录"}"#,
            r#"{"code":401,"message":"过期","data":false}"#,
            "请重新登录 401",
            "<p>401</p>",
            "not-json",
        ] {
            assert!(!login_error_body(no));
        }
        let too_long = format!("{}{}", " ".repeat(8192), r#"{"code":401,"msg":"expired"}"#);
        assert!(!login_error_body(&too_long));
    }
}
