use std::{env, fs, path::PathBuf};

#[cfg(feature = "aot")]
mod aot;
#[cfg(feature = "aot")]
mod meter;
#[path = "src/vm.rs"]
mod vm;

fn precompile(image: &[u8], source: &str) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    // Build host only. Covers both trusted DOM variants, including classic
    // document interfaces. This is never the budget for untrusted scripts.
    let (mut store, instance, memory, scratch) = vm::start(image, 350_000_000)?;
    let compile = instance.get_typed_func::<i32, i32>(&store, "compile_dom")?;
    memory.write(&mut store, scratch, source.as_bytes())?;
    let n = compile.call(&mut store, source.len().try_into()?)?;
    if !(1..=256 * 1024).contains(&n) {
        return Err("could not compile built-in DOM".into());
    }
    let mut code = vec![0; n as usize];
    memory.read(&store, scratch, &mut code)?;
    Ok(code)
}

// Each page gets a fresh VM on the reader. Keep the graphics and message
// implementation out of the script compiled on ordinary form startup.
fn main() -> Result<(), Box<dyn std::error::Error>> {
    println!("cargo:rerun-if-changed=dom.js");
    println!("cargo:rerun-if-changed=src/vm.rs");
    println!("cargo:rerun-if-env-changed=KL_JS_WASM");
    let wasm = env::var("KL_JS_WASM")?;
    println!("cargo:rerun-if-changed={wasm}");
    let image = fs::read(wasm)?;
    let dom = fs::read_to_string("dom.js").unwrap();
    let (before, rest) = dom.split_once("// @panel-start").unwrap();
    let (_, after) = rest.split_once("// @panel-end").unwrap();
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let form = format!("{before}const parent = null;{after}");
    fs::write(out.join("form.qbc"), precompile(&image, &form)?)?;
    fs::write(out.join("panel.qbc"), precompile(&image, &dom)?)?;
    #[cfg(feature = "aot")]
    aot::build(&image, &out)?;
    Ok(())
}
