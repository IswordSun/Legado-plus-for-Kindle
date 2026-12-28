//! Build-time metering of the fixed QuickJS image before wasm2c translation.
//! This is deliberately restricted to the instruction set emitted by our build.
use wasmparser::{FunctionBody, Operator, Parser, Payload, TypeRef, Validator, WasmFeatures};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn leb(out: &mut Vec<u8>, mut n: u32) {
    while n >= 128 {
        out.push(n as u8 | 128);
        n >>= 7;
    }
    out.push(n as u8);
}

fn sized(out: &mut Vec<u8>, bytes: &[u8]) {
    leb(out, bytes.len() as u32);
    out.extend_from_slice(bytes);
}

// The stack contains remaining fuel and an unsigned cost (both i64). Fuel
// starts nonnegative, and even a grow by u32::MAX pages costs less than 2^48.
fn debit(out: &mut Vec<u8>, fuel: u8) {
    out.extend([
        0x7d, 0x24, fuel, // i64.sub; global.set
        0x23, fuel, 0x42, 0, 0x53, // global.get; i64.const 0; i64.lt_s
        0x04, 0x40, 0x00, 0x0b, // if void; unreachable; end
    ]);
}

fn function(image: &[u8], body: FunctionBody, params: u32, fuel: u8) -> Result<Vec<u8>> {
    let locals = body.get_locals_reader()?;
    let groups = locals.get_count();
    let decl = locals.original_position();
    let mut tmp = params;
    for local in locals {
        tmp += local?.0;
    }
    let mut ops = body.get_operators_reader()?;
    let first = ops.original_position();
    let mut start = first;
    let mut count = 0u32;
    let mut bulk = false;
    let mut code = Vec::new();
    while !ops.eof() {
        use Operator::*;
        let pos = ops.original_position();
        let op = ops.read()?;
        count += 1;
        // Loop branches target the first instruction *after* loop. All
        // other structured branches resume after else/end. A plain block
        // has no entry edge, so it can share the preceding charge.
        let dynamic = match op {
            MemoryCopy { .. } | MemoryFill { .. } | MemoryInit { .. } | MemoryGrow { .. } => true,
            TableCopy { .. } | TableFill { .. } | TableInit { .. } | TableGrow { .. } => {
                return Err("unsupported table operation".into())
            }
            Loop { .. }
            | If { .. }
            | Else
            | End
            | Br { .. }
            | BrIf { .. }
            | BrTable { .. }
            | Return
            | Unreachable => false,
            _ => continue,
        };
        let end = ops.original_position();
        code.extend([0x23, fuel, 0x42]); // global.get; i64.const (positive signed LEB)
        while count >= 64 {
            code.push(count as u8 | 128);
            count >>= 7;
        }
        code.push(count as u8);
        debit(&mut code, fuel);
        code.extend_from_slice(&image[start..pos]);
        if dynamic {
            // Keep all operands intact. The top i32 is a byte count, or
            // a page count for memory.grow. Charge before touching memory.
            bulk = true;
            code.push(0x22); // local.tee
            leb(&mut code, tmp);
            code.extend([0x23, fuel, 0x20]); // global.get; local.get
            leb(&mut code, tmp);
            code.push(0xad); // i64.extend_i32_u
            if matches!(op, MemoryGrow { .. }) {
                code.extend([0x42, 16, 0x86]); // i64.const 16; i64.shl
            }
            debit(&mut code, fuel);
        }
        code.extend_from_slice(&image[pos..end]);
        start = end;
        count = 0;
    }
    let mut out = Vec::new();
    leb(&mut out, groups + u32::from(bulk));
    out.extend_from_slice(&image[decl..first]);
    if bulk {
        out.extend([1, 0x7f]); // one extra i32, after all existing locals
    }
    out.extend(code);
    Ok(out)
}

pub fn instrument(image: &[u8]) -> Result<Vec<u8>> {
    // Zig emits a padded LEB table index on call_indirect (reference types).
    let features = WasmFeatures::WASM2 - WasmFeatures::SIMD;
    // In particular, original code cannot already refer to the added global.
    Validator::new_with_features(features).validate_all(image)?;
    let mut out = image[..8].to_vec();
    let mut params = Vec::new();
    let mut functions = Vec::new();
    let mut fuel = None;
    let mut memory = false;
    let mut exported = false;
    let mut code = Vec::new();
    let mut index = 0;
    for payload in Parser::new(0).parse_all(image) {
        let payload = payload?;
        let section = payload.as_section();
        match payload {
            Payload::TypeSection(types) => {
                for ty in types.into_iter_err_on_gc_types() {
                    params.push(ty?.params().len() as u32);
                }
            }
            Payload::ImportSection(imports) => {
                for import in imports {
                    let i = import?;
                    if !matches!(i.ty, TypeRef::Func(_))
                        || i.module != "wasi_snapshot_preview1"
                        || !matches!(
                            i.name,
                            "fd_close" | "fd_fdstat_get" | "fd_seek" | "fd_write"
                        )
                    {
                        return Err("unexpected QuickJS import".into());
                    }
                }
            }
            Payload::FunctionSection(funcs) => {
                for ty in funcs {
                    functions.push(params[ty? as usize]);
                }
            }
            Payload::MemorySection(memories) => {
                for m in memories {
                    memory = matches!(m?.maximum, Some(1..=192));
                }
            }
            Payload::StartSection { .. } => return Err("unexpected start function".into()),
            Payload::GlobalSection(s) => {
                if s.count() >= 128 {
                    return Err("fuel index exceeds single byte".into());
                }
                fuel = Some(s.count() as u8);
                let mut globals = Vec::new();
                leb(&mut globals, s.count() + 1);
                globals.extend_from_slice(&image[s.original_position()..s.range().end]);
                globals.extend([0x7e, 1, 0x42, 0, 0x0b]); // (mut i64) (i64.const 0)
                out.push(6);
                sized(&mut out, &globals);
                continue;
            }
            Payload::ExportSection(s) => {
                let mut exports = Vec::new();
                leb(&mut exports, s.count() + 1);
                exports.extend_from_slice(&image[s.original_position()..s.range().end]);
                exports.extend_from_slice(b"\x04fuel\x03");
                exports.push(fuel.ok_or("missing globals")?);
                out.push(7);
                sized(&mut out, &exports);
                exported = true;
                continue;
            }
            Payload::CodeSectionStart { count, .. } => {
                leb(&mut code, count);
                continue;
            }
            Payload::CodeSectionEntry(body) => {
                let f = function(
                    image,
                    body,
                    functions[index],
                    fuel.ok_or("missing globals")?,
                )?;
                sized(&mut code, &f);
                index += 1;
                if index == functions.len() {
                    out.push(10);
                    sized(&mut out, &code);
                }
                continue;
            }
            _ => {}
        }
        if let Some((id, range)) = section {
            out.push(id);
            sized(&mut out, &image[range]);
        }
    }
    if !memory || !exported || index == 0 {
        return Err("missing bounded memory, exports, or code".into());
    }
    Validator::new_with_features(features).validate_all(&out)?;
    Ok(out)
}
