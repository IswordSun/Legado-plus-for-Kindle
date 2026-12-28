// Translate only the fixed reactor. vm::start has already checked its imports.
use std::error::Error;
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::Command,
};

fn checked(command: &mut Command) -> Result<(), Box<dyn Error>> {
    if !command.status()?.success() {
        return Err(format!("failed: {command:?}").into());
    }
    Ok(())
}

pub fn build(image: &[u8], out: &Path) -> Result<(), Box<dyn Error>> {
    println!("cargo:rerun-if-changed=aot.c");
    println!("cargo:rerun-if-env-changed=KL_FORM_WABT");
    let tools = PathBuf::from(env::var("KL_FORM_WABT")?);
    let wasm2c = tools.join("tools/wasm2c");
    let rt = tools.join("wabt/wasm2c");
    println!("cargo:rerun-if-changed={}", wasm2c.display());
    println!("cargo:rerun-if-changed={}", rt.display());
    let version = Command::new(&wasm2c).arg("--version").output()?;
    if !version.status.success() || version.stdout.trim_ascii() != b"1.0.36" {
        return Err("expected WABT 1.0.36".into());
    }
    fs::write(out.join("metered.wasm"), crate::meter::instrument(image)?)?;
    checked(Command::new(wasm2c).current_dir(out).args([
        "metered.wasm",
        "-n",
        "kl",
        "-o",
        "kl.c",
    ]))?;
    let mut archive = Command::new("zig");
    archive.args(["ar", "rcs"]).arg(out.join("libkl_wasm.a"));
    for src in [
        out.join("kl.c"),
        "aot.c".into(),
        rt.join("wasm-rt-impl.c"),
        rt.join("wasm-rt-mem-impl.c"),
        rt.join("wasm-rt-exceptions-impl.c"),
    ] {
        let obj = out.join(src.file_name().unwrap()).with_extension("o");
        let mut cc = Command::new("zig");
        cc.arg("cc");
        if env::var("TARGET")? != env::var("HOST")? {
            if env::var("TARGET")? != "armv7-unknown-linux-musleabi" {
                return Err("unsupported AOT cross target".into());
            }
            cc.args(["-target", "arm-linux-musleabi", "-mcpu=cortex_a9"]);
        }
        checked(
            cc.args([
                "-std=gnu11",
                "-O2",
                "-fno-strict-aliasing",
                "-DNDEBUG",
                "-DWASM_RT_USE_MMAP=0",
                "-DWASM_RT_MEMCHECK_BOUNDS_CHECK=1",
                "-DWASM_RT_STACK_DEPTH_COUNT=1",
                "-DWASM_RT_MAX_CALL_STACK_DEPTH=768",
            ])
            .arg("-I")
            .arg(&rt)
            .arg("-I")
            .arg(out)
            .arg("-c")
            .arg(src)
            .arg("-o")
            .arg(&obj),
        )?;
        archive.arg(obj);
    }
    checked(&mut archive)?;
    println!("cargo:rustc-link-search=native={}", out.display());
    println!("cargo:rustc-link-lib=static=kl_wasm");
    Ok(())
}
