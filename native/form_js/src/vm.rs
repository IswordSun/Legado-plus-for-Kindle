//! Use the same restricted QuickJS module to compile the built-in DOM at
//! build time and to execute scripts at runtime. No host imports.
use wasmi::{Config, Engine, Instance, Linker, Memory, Module, Store, Val};

pub fn start(
    image: &[u8],
    limit: u64,
) -> Result<(Store<()>, Instance, Memory, usize), Box<dyn std::error::Error>> {
    let mut config = Config::default();
    config.consume_fuel(true);
    let engine = Engine::new(&config);
    let module = Module::new(&engine, image)?;
    let mut linker = Linker::<()>::new(&engine);
    // Only libc stubs. No WASI context, environment, host clock, files, network
    // or callbacks. New dependencies must fail closed, even after a rebuild.
    for import in module.imports() {
        let name = import.name();
        if import.module() != "wasi_snapshot_preview1"
            || !matches!(name, "fd_fdstat_get" | "fd_write" | "fd_seek" | "fd_close")
        {
            return Err("import".into());
        }
        let func = import.ty().func().ok_or("not function")?.clone();
        linker.func_new(import.module(), name, func, |_, _, out| {
            if let [ret] = out {
                *ret = Val::I32(76); // WASI ENOTCAPABLE
                Ok(())
            } else {
                Err(wasmi::Error::new("denied"))
            }
        })?;
    }
    let mut store = Store::new(&engine, ());
    store.set_fuel(limit)?;
    let instance = linker.instantiate_and_start(&mut store, &module)?;
    instance
        .get_typed_func::<(), ()>(&store, "_initialize")?
        .call(&mut store, ())?;
    let memory = instance.get_memory(&store, "memory").ok_or("memory")?;
    let scratch = instance
        .get_typed_func::<(), i32>(&store, "init_js")?
        .call(&mut store, ())?;
    if scratch <= 0 {
        return Err("init".into());
    }
    let scratch = scratch as usize;
    Ok((store, instance, memory, scratch))
}
