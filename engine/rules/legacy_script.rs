// SPDX-License-Identifier: AGPL-3.0-only
// Adapted from Legado Tauri reader-core d9f1890. See LICENSE-MIT.txt.
use std::sync::LazyLock as Lazy;

fn leading_identifier(text: &str) -> String {
    let mut ident = String::new();
    for ch in text.trim_start().chars() {
        if ident.is_empty() {
            if is_identifier_start(ch) {
                ident.push(ch);
                continue;
            }
            break;
        }
        if is_identifier_continue(ch) {
            ident.push(ch);
            continue;
        }
        break;
    }
    ident
}

pub(super) fn prepare_legacy_js_script(script: &str) -> String {
    // Rhino permits `with(javaImport) { ... }`; QuickJS strict eval rejects `with` at parse time.
    // The JavaImporter shim exposes imported helpers as globals, so unwrapping the block preserves
    // Rhino's practical top-level function visibility used by Legado book-source scripts.
    static THIS_DESTRUCTURE_RE: Lazy<regex::Regex> =
        Lazy::new(|| regex::Regex::new(r"\b(const|let|var)\s+\{([^}]*)\}\s*=\s*this\s*;").unwrap());
    let script = strip_with_wrappers(script, 0);
    let script = THIS_DESTRUCTURE_RE
        .replace_all(&script, "$1 {$2} = globalThis;")
        .into_owned();
    replace_this_member_outside_strings(&script)
}

fn strip_with_wrappers(script: &str, depth: u8) -> String {
    if depth >= 32 {
        return script.to_owned();
    }
    static WITH_RE: Lazy<regex::Regex> =
        Lazy::new(|| regex::Regex::new(r"\bwith\s*\([^)]*\)\s*\{").unwrap());

    let mut output = String::with_capacity(script.len());
    let mut pos = 0usize;
    while let Some(open) = WITH_RE.find_at(script, pos) {
        output.push_str(&script[pos..open.start()]);
        let open_brace = open.end() - 1;
        let Some(close_brace) = find_matching_brace(script, open_brace) else {
            output.push_str(&script[open.start()..]);
            return output;
        };
        output.push_str(&strip_with_wrappers(
            &script[open.end()..close_brace],
            depth + 1,
        ));
        pos = close_brace + 1;
    }
    output.push_str(&script[pos..]);
    output
}

fn find_matching_brace(script: &str, open_brace: usize) -> Option<usize> {
    let mut depth = 0usize;
    let mut quote: Option<char> = None;
    let mut escaped = false;
    let mut line_comment = false;
    let mut block_comment = false;

    for (idx, ch) in script[open_brace..].char_indices() {
        let idx = open_brace + idx;
        if line_comment {
            if ch == '\n' {
                line_comment = false;
            }
            continue;
        }
        if block_comment {
            if ch == '/' && script[..idx].ends_with('*') {
                block_comment = false;
            }
            continue;
        }
        if let Some(q) = quote {
            if escaped {
                escaped = false;
            } else if ch == '\\' {
                escaped = true;
            } else if ch == q {
                quote = None;
            }
            continue;
        }

        if ch == '/' {
            let rest = &script[idx..];
            if rest.starts_with("//") {
                line_comment = true;
                continue;
            }
            if rest.starts_with("/*") {
                block_comment = true;
                continue;
            }
        }
        if matches!(ch, '"' | '\'' | '`') {
            quote = Some(ch);
            continue;
        }
        match ch {
            '{' => depth += 1,
            '}' => {
                depth = depth.saturating_sub(1);
                if depth == 0 {
                    return Some(idx);
                }
            }
            _ => {}
        }
    }
    None
}

fn replace_this_member_outside_strings(input: &str) -> String {
    let mut output = String::with_capacity(input.len());
    let mut i = 0usize;
    let mut quote: Option<char> = None;
    let mut escaped = false;
    let mut line_comment = false;
    let mut block_comment = false;

    while i < input.len() {
        let rest = &input[i..];
        if line_comment {
            let ch = rest.chars().next().unwrap();
            output.push(ch);
            i += ch.len_utf8();
            if ch == '\n' {
                line_comment = false;
            }
            continue;
        }
        if block_comment {
            if rest.starts_with("*/") {
                output.push_str("*/");
                i += 2;
                block_comment = false;
            } else {
                let ch = rest.chars().next().unwrap();
                output.push(ch);
                i += ch.len_utf8();
            }
            continue;
        }
        if let Some(current_quote) = quote {
            let ch = rest.chars().next().unwrap();
            output.push(ch);
            i += ch.len_utf8();
            if escaped {
                escaped = false;
            } else if ch == '\\' {
                escaped = true;
            } else if ch == current_quote {
                quote = None;
            }
            continue;
        }

        if rest.starts_with("//") {
            output.push_str("//");
            i += 2;
            line_comment = true;
            continue;
        }
        if rest.starts_with("/*") {
            output.push_str("/*");
            i += 2;
            block_comment = true;
            continue;
        }
        let ch = rest.chars().next().unwrap();
        if matches!(ch, '\'' | '"' | '`') {
            output.push(ch);
            i += ch.len_utf8();
            quote = Some(ch);
            continue;
        }
        if rest.starts_with("this.") {
            output.push_str("globalThis.");
            i += "this.".len();
            continue;
        }
        output.push(ch);
        i += ch.len_utf8();
    }

    output
}

/// Demote GLOBAL-scope `var`/`let`/`const` declarations to bare assignments.
///
/// Rhino (legado) effectively treats top-level lexicals as globals across the
/// rule script and its dynamic `eval(source.loginUrl)`: sources rely on e.g.
/// loginUrl's `let ck = ...` being visible to the rule afterwards. Under
/// QuickJS semantics a global `let` (a) does not leak out of `eval`, and
/// (b) creates a TDZ that breaks `eval(loginUrl)` assigning the same name
/// (番茄 ruleContent declares a global `let result` while loginUrl has
/// `var result = ...`). Demoting them to non-strict global assignments —
/// combined with non-strict evaluation — restores the Rhino behaviour.
///
/// Block/function-scoped declarations (brace depth > 0) keep their keyword.
pub(super) fn demote_global_lexicals(script: &str) -> String {
    let mut output = String::with_capacity(script.len());
    let mut depth = 0usize;
    let mut quote: Option<char> = None;
    let mut escaped = false;
    let mut line_comment = false;
    let mut block_comment = false;
    let mut in_regex = false;
    let mut in_regex_class = false;
    let mut at_line_start = true;
    // last significant char, used to tell a regex literal from division
    let mut prev_sig: Option<char> = None;

    let mut iter = script.char_indices().peekable();
    while let Some((idx, ch)) = iter.next() {
        if line_comment {
            output.push(ch);
            if ch == '\n' {
                line_comment = false;
                at_line_start = true;
            }
            continue;
        }
        if block_comment {
            output.push(ch);
            if ch == '/' && script[..idx].ends_with('*') {
                block_comment = false;
            }
            continue;
        }
        if let Some(q) = quote {
            output.push(ch);
            if escaped {
                escaped = false;
            } else if ch == '\\' {
                escaped = true;
            } else if ch == q {
                quote = None;
            }
            continue;
        }
        if in_regex {
            output.push(ch);
            if escaped {
                escaped = false;
            } else if ch == '\\' {
                escaped = true;
            } else if in_regex_class {
                if ch == ']' {
                    in_regex_class = false;
                }
            } else if ch == '[' {
                in_regex_class = true;
            } else if ch == '/' {
                in_regex = false;
                prev_sig = Some('/');
            }
            continue;
        }

        if ch == '\n' {
            output.push(ch);
            at_line_start = true;
            continue;
        }
        if ch.is_whitespace() {
            output.push(ch);
            continue;
        }

        let rest = &script[idx..];
        if rest.starts_with("//") {
            output.push(ch);
            line_comment = true;
            continue;
        }
        if rest.starts_with("/*") {
            output.push(ch);
            block_comment = true;
            continue;
        }
        if matches!(ch, '"' | '\'' | '`') {
            output.push(ch);
            quote = Some(ch);
            at_line_start = false;
            prev_sig = Some(ch);
            continue;
        }
        if ch == '/' {
            // regex literal vs division: a regex can only follow an operator,
            // an opening bracket, a separator or the start of a statement.
            let is_regex = matches!(
                prev_sig,
                None | Some(
                    '(' | ','
                        | '='
                        | ':'
                        | '['
                        | '!'
                        | '&'
                        | '|'
                        | '?'
                        | '{'
                        | '}'
                        | ';'
                        | '+'
                        | '-'
                        | '*'
                        | '%'
                        | '<'
                        | '>'
                        | '~'
                        | '^'
                )
            );
            output.push(ch);
            if is_regex {
                in_regex = true;
                in_regex_class = false;
                escaped = false;
            } else {
                prev_sig = Some(ch);
            }
            at_line_start = false;
            continue;
        }

        if at_line_start && depth == 0 {
            let line_end = rest.find('\n').map(|p| idx + p).unwrap_or(script.len());
            let line = &script[idx..line_end];
            let keyword_len = ["var ", "let ", "const "]
                .iter()
                .find(|kw| line.starts_with(**kw))
                .map(|kw| kw.len());
            if let Some(keyword_len) = keyword_len {
                let decl = line[keyword_len..].trim_start();
                // 解构声明保留原样（裸 `{a} = b` 会被解析成块语句）；
                // 带初始化的普通声明去掉关键字变成全局赋值；
                // 纯声明（`let a, b;` 整行无 `=`）替换为 globalThis 属性注入。
                if !decl.starts_with('{') && !decl.starts_with('[') {
                    let has_assignment = line_has_top_level_assignment(line);
                    if has_assignment {
                        // drop just the keyword, keep the rest of the line flowing
                        while iter
                            .peek()
                            .map_or(false, |&(next_idx, _)| next_idx < idx + keyword_len)
                        {
                            iter.next();
                        }
                        at_line_start = false;
                        prev_sig = Some(';');
                        continue;
                    }
                    if line.trim_end().ends_with(';') || !line[keyword_len..].contains(',') {
                        let names: Vec<String> = line[keyword_len..]
                            .trim_end()
                            .trim_end_matches(';')
                            .split(',')
                            .map(|part| leading_identifier(part))
                            .filter(|name| !name.is_empty())
                            .collect();
                        if !names.is_empty()
                            && names
                                .iter()
                                .all(|name| is_valid_identifier(name) && !is_keyword(name))
                        {
                            let list = names
                                .iter()
                                .map(|name| format!("\"{name}\""))
                                .collect::<Vec<_>>()
                                .join(",");
                            output.push_str(&format!(
                                ";[{list}].forEach(function(n){{ if (!(n in globalThis)) globalThis[n] = undefined; }});"
                            ));
                            // skip the rest of the original line
                            while iter
                                .peek()
                                .map_or(false, |&(next_idx, _)| next_idx < line_end)
                            {
                                iter.next();
                            }
                            at_line_start = false;
                            prev_sig = Some(';');
                            continue;
                        }
                    }
                }
            }
        }

        match ch {
            '{' => depth += 1,
            '}' => depth = depth.saturating_sub(1),
            _ => {}
        }
        output.push(ch);
        at_line_start = false;
        prev_sig = Some(ch);
    }
    output
}

/// Whether a declaration line contains an actual initializer `=`
/// (not `==`, `===`, `=>`, `<=`, `>=`, `!=`).
fn line_has_top_level_assignment(line: &str) -> bool {
    let bytes = line.as_bytes();
    for (i, &b) in bytes.iter().enumerate() {
        if b != b'=' {
            continue;
        }
        let prev = if i > 0 { bytes[i - 1] } else { 0 };
        let next = if i + 1 < bytes.len() { bytes[i + 1] } else { 0 };
        if matches!(prev, b'=' | b'!' | b'<' | b'>') {
            continue;
        }
        if matches!(next, b'=' | b'>') {
            continue;
        }
        return true;
    }
    false
}

/// Declare bare variable assignments without masking lexical bindings.
pub(super) fn prepend_undeclared_vars(script: &str) -> String {
    let mut declared = std::collections::BTreeSet::new();
    let mut assigned = std::collections::BTreeSet::new();
    for line in script.lines() {
        let trimmed = line.trim();
        let starts_at_column_zero = line == trimmed;
        if trimmed.is_empty() || trimmed.starts_with("//") {
            continue;
        }
        if starts_at_column_zero {
            if let Some(rest) = trimmed
                .strip_prefix("var ")
                .or_else(|| trimmed.strip_prefix("let "))
                .or_else(|| trimmed.strip_prefix("const "))
            {
                // `let a = 1, b = 2` 记录 a、b；表达式内逗号会带来多余候选名，
                // 只会让 declared 集合偏大（少补几个名字），通常无害：补全用的是
                // globalThis 属性注入，对确实未声明的名字漏补才会在运行期报错。
                for part in rest.split(',') {
                    let name = leading_identifier(part);
                    if !name.is_empty() {
                        declared.insert(name);
                    }
                }
                continue;
            }
            if let Some(rest) = trimmed.strip_prefix("function ") {
                let name = leading_identifier(rest);
                if !name.is_empty() {
                    declared.insert(name);
                }
                continue;
            }
        }
        if let Some(name) = legacy_for_loop_identifier(trimmed) {
            assigned.insert(name);
        }
        // Check for bare identifier assignment at line start
        if let Some(eq_pos) = trimmed.find('=') {
            // 跳过 ==、===、=> 等非赋值形态
            if matches!(trimmed[eq_pos + 1..].chars().next(), Some('=') | Some('>')) {
                continue;
            }
            let candidate = trimmed[..eq_pos].trim();
            if is_valid_identifier(candidate) && !is_keyword(candidate) {
                assigned.insert(candidate.to_string());
            }
        }
    }
    let names: Vec<String> = assigned.difference(&declared).cloned().collect();
    if names.is_empty() {
        return script.to_string();
    }
    // 以 globalThis 属性注入代替 `var x;`：严格模式下未声明赋值仍可命中
    // global object 属性，而脚本内任意作用域（含全局、任意缩进）的
    // `let x`/`const x` 与同名 globalThis 属性合法共存——`var x;` 则会与
    // 全局 `let x` 冲突（如番茄 ruleContent 缩进的 `let version, content, result;`
    // 触发 "invalid redefinition of global identifier"）。误补多余名字无害。
    let list = names
        .iter()
        .map(|name| format!("\"{name}\""))
        .collect::<Vec<_>>()
        .join(",");
    format!(
        ";[{list}].forEach(function(n){{ if (!(n in globalThis)) globalThis[n] = undefined; }});\n{script}"
    )
}

fn legacy_for_loop_identifier(line: &str) -> Option<String> {
    let mut rest = line.strip_prefix("for")?.trim_start();
    rest = rest.strip_prefix('(')?.trim_start();
    if rest.starts_with("let ") || rest.starts_with("var ") || rest.starts_with("const ") {
        return None;
    }
    let name = leading_identifier(rest);
    if name.is_empty() {
        return None;
    }
    let after = rest[name.len()..].trim_start();
    if after.starts_with("in ") || after.starts_with("of ") || after.starts_with('=') {
        return Some(name);
    }
    None
}

fn is_valid_identifier(s: &str) -> bool {
    let mut chars = s.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    if !is_identifier_start(first) {
        return false;
    }
    chars.all(is_identifier_continue)
}

fn is_identifier_start(ch: char) -> bool {
    ch == '_' || ch == '$' || ch.is_alphabetic()
}

fn is_identifier_continue(ch: char) -> bool {
    is_identifier_start(ch) || ch.is_ascii_digit() || ch.is_numeric()
}

fn is_keyword(s: &str) -> bool {
    matches!(
        s,
        "if" | "else"
            | "for"
            | "while"
            | "do"
            | "switch"
            | "case"
            | "break"
            | "continue"
            | "return"
            | "throw"
            | "try"
            | "catch"
            | "finally"
            | "new"
            | "delete"
            | "typeof"
            | "instanceof"
            | "in"
            | "of"
            | "this"
            | "super"
            | "class"
            | "function"
            | "var"
            | "let"
            | "const"
            | "import"
            | "export"
            | "default"
            | "void"
            | "yield"
            | "async"
            | "await"
            | "true"
            | "false"
            | "null"
            | "undefined"
    )
}
