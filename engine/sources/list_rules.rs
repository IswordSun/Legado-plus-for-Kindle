// SPDX-License-Identifier: AGPL-3.0-only
// Platform adapter. The row types, selector order and script inputs are
// shared with Android. The Kindle context retains its own script budget.
use super::{html, jsonpath, RowDocument, Variables};
use crate::parser::js::{eval_js_list, js_has_timed_out};
use crate::parser::rule_analyzer;

#[path = "kindle_shared_list.rs"]
mod shared;
pub(crate) use shared::{json_links, page_links, ListInput, ListOutput, Rows, Scope};

pub(super) fn select(
    initial: Scope<'_>,
    rule: &str,
    source: &str,
    base: &str,
    ctx: &mut Variables,
) -> anyhow::Result<Rows> {
    shared::select(initial, rule, source, |script, selected, last| {
        let result = ctx.script(|| eval_js_list(script, selected, source, base, last))?;
        anyhow::ensure!(!js_has_timed_out(), "JS execution interrupted");
        Ok(result)
    })
}
