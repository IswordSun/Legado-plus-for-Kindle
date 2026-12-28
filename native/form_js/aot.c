// One instance for the lifetime of this single-page, single-threaded helper.
// Never longjmp across a Rust frame. Any trap poisons the instance permanently.
#include "kl.h"
#include "wasm-rt-impl.h"
#include "wasm-rt-exceptions.h"
#include <string.h>

typedef struct w2c_wasi__snapshot__preview1 Wasi;
u32 w2c_wasi__snapshot__preview1_fd_close(Wasi *s, u32 fd) { return 76; }
u32 w2c_wasi__snapshot__preview1_fd_fdstat_get(Wasi *s, u32 fd, u32 addr) { return 76; }
u32 w2c_wasi__snapshot__preview1_fd_seek(Wasi *s, u32 fd, u64 pos, u32 mode, u32 out) { return 76; }
u32 w2c_wasi__snapshot__preview1_fd_write(Wasi *s, u32 fd, u32 vec, u32 len, u32 out) { return 76; }

static w2c_kl page;
static u32 scratch;
static int started, trapped;

int kl_start(u64 fuel) {
    if (started) return -1;
    started = 1;
    wasm_rt_init();
    if (wasm_rt_impl_try()) return -1;
    wasm2c_kl_instantiate(&page, NULL);
    *w2c_kl_fuel(&page) = fuel;
    w2c_kl_0x5Finitialize(&page);
    scratch = w2c_kl_init_js(&page);
    return (int32_t)scratch > 0 ? 0 : -1;
}

u64 kl_get_fuel(void) { return trapped ? 0 : *w2c_kl_fuel(&page); }
void kl_set_fuel(u64 fuel) { *w2c_kl_fuel(&page) = fuel; }

// The base can change at memory.grow. Never keep it over a guest call.
u8 *kl_scratch(u32 len) {
    wasm_rt_memory_t *mem = w2c_kl_memory(&page);
    if (trapped || (u64)scratch + len > mem->size) return NULL;
    return mem->data + scratch;
}

int32_t kl_invoke(const char *name, int32_t arg) {
    if (trapped) return -1;
    if (wasm_rt_impl_try()) {
        trapped = 1;
        return -1;
    }
#define CALL(x) if (!strcmp(name, #x)) return w2c_kl_##x(&page, arg)
#define DOM(x) if (!strcmp(name, "__" #x)) return w2c_kl_0x5F_##x(&page, arg)
    CALL(seed_storage);
    CALL(install_dom);
    CALL(compile_js);
    CALL(run_js);
    DOM(beginDeferred);
    DOM(enterScript);
    DOM(leaveScript);
    DOM(loadedScript);
    DOM(finishForm);
    DOM(formStorage);
    DOM(formHTML);
    DOM(nextJSON);
    DOM(cookieWrite);
    DOM(replyJSON);
    DOM(cookieRefresh);
    DOM(panelAssets);
    DOM(panelLoaded);
    DOM(panelEvent);
    return -1;
}
