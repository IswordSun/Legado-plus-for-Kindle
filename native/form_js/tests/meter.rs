#[path = "../meter.rs"]
mod meter;

use wasmi::{Config, Engine, Linker, Module, Store, TrapCode, Val};

fn run(body: &[u8], arg: i32, budget: i64) -> Result<i32, TrapCode> {
    // One exported f(i32) -> i32, memory of 1..2 pages and an existing global.
    // Keep the synthetic module small enough for single-byte section lengths.
    assert!(body.len() < 125);
    let mut image = b"\0asm\x01\0\0\0\
        \x01\x06\x01\x60\x01\x7f\x01\x7f\
        \x03\x02\x01\0\x05\x04\x01\x01\x01\x02\
        \x06\x06\x01\x7f\x01\x41\0\x0b\
        \x07\x05\x01\x01f\0\0\x0a"
        .to_vec();
    let n = body.len() as u8;
    image.extend([n + 3, 1, n + 1, 0]);
    image.extend_from_slice(body);
    let metered = meter::instrument(&image).unwrap();
    // Bound the test itself if instrumentation ever misses a loop backedge.
    let engine = Engine::new(Config::default().consume_fuel(true));
    let module = Module::new(&engine, &metered[..]).unwrap();
    let mut store = Store::new(&engine, ());
    store.set_fuel(1_000_000).unwrap();
    let instance = Linker::new(&engine)
        .instantiate_and_start(&mut store, &module)
        .unwrap();
    let fuel = instance.get_global(&store, "fuel").unwrap();
    assert_eq!(fuel.get(&store).i64(), Some(0));
    fuel.set(&mut store, Val::I64(budget)).unwrap();
    let f = instance.get_typed_func::<i32, i32>(&store, "f").unwrap();
    let result = f
        .call(&mut store, arg)
        .map_err(|e| e.as_trap_code().unwrap());
    if result.is_ok() {
        assert_eq!(fuel.get(&store).i64(), Some(0));
    }
    result
}

fn exact(body: &[u8], arg: i32, cost: i64, value: i32) {
    assert_eq!(run(body, arg, cost), Ok(value));
    assert_eq!(
        run(body, arg, cost - 1),
        Err(TrapCode::UnreachableCodeReached)
    );
}

#[test]
fn meters_loop_backedges_and_branch_targets() {
    // loop { arg -= 1; br_if 0 }; return arg
    let countdown = [3, 64, 32, 0, 65, 1, 0x6b, 34, 0, 13, 0, 11, 32, 0, 11];
    exact(&countdown, 5, 29, 0);
    assert_eq!(
        run(&countdown, 0, 100),
        Err(TrapCode::UnreachableCodeReached)
    );
    // if arg { 3 } else { 1; nop }
    let choice = [32, 0, 4, 127, 65, 3, 5, 65, 1, 1, 11, 11];
    exact(&choice, 0, 6, 1);
    exact(&choice, 1, 5, 3);
    // block { br_table 0 0 (local.get 0) }; i32.const 1
    exact(&[2, 64, 32, 0, 14, 1, 0, 0, 11, 65, 1, 11], 1, 5, 1);
}

#[test]
fn meters_bytes_before_bulk_operations() {
    let grow = [32, 0, 64, 0, 11];
    exact(&grow, 1, 65536 + 3, 1);
    assert_eq!(run(&grow, -1, 65536), Err(TrapCode::UnreachableCodeReached));
    // Fill from offset 2 with byte 42 and read back the first byte.
    let fill = [65, 2, 65, 42, 32, 0, 0xfc, 11, 0, 65, 2, 0x2d, 0, 0, 11];
    exact(&fill, 24, 24 + 7, 42);
    assert_eq!(run(&fill, 65535, 100000), Err(TrapCode::MemoryOutOfBounds));
    let copy = [65, 1, 65, 0, 32, 0, 0xfc, 10, 0, 0, 65, 2, 11];
    exact(&copy, 1024, 1024 + 6, 2);
}

#[test]
fn block_cost_is_a_positive_signed_leb() {
    let mut body = vec![1; 62]; // 62 nops + local.get + end costs exactly 64.
    body.extend([32, 0, 11]);
    exact(&body, 11, 64, 11);
}
