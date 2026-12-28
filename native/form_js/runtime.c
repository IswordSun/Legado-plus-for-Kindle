// One disposable QuickJS context per form. No quickjs-libc or host bindings.
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#include <time.h>
#include "quickjs.h"

enum { SOURCE_LIMIT = 768 * 1024, RESULT_LIMIT = 32768, HEAP_LIMIT = 6 * 1024 * 1024,
       STACK_LIMIT = 256 * 1024, JOB_LIMIT = 128 };
static char scratch[SOURCE_LIMIT + 1];
static JSRuntime *runtime;
static JSContext *context;
static int rejected, failed;

// Do not ask the host for time, even while QuickJS initializes Math.random.
int form_gettimeofday(struct timeval *tv, void *tz) {
    *tv = (struct timeval){0};
    return 0;
}

int form_clock_gettime(clockid_t id, struct timespec *ts) {
    *ts = (struct timespec){0};
    return 0;
}

// QuickJS reports zero usable bytes for every allocation on WASI. Provide
// accounting so the heap limit also applies to many small allocations.
typedef union { max_align_t align; size_t size; } Header;
static size_t used;

static size_t usable(const void *p) {
    return p ? ((const Header *)p)[-1].size : 0;
}

static void *resize(void *opaque, void *p, size_t size) {
    Header *old = p ? (Header *)p - 1 : NULL;
    size_t retained = used - (p ? sizeof(Header) + usable(p) : 0);
    if (!size) {
        free(old);
        used = retained;
        return NULL;
    }
    if (size > HEAP_LIMIT || sizeof(Header) + size > HEAP_LIMIT - retained)
        return NULL;
    Header *h = realloc(old, sizeof(Header) + size);
    if (!h) return NULL;
    used = retained + sizeof(Header) + size;
    h->size = size;
    return h + 1;
}

static void *allocate(void *opaque, size_t size) {
    return resize(opaque, NULL, size);
}

static void *allocate_zero(void *opaque, size_t count, size_t size) {
    if (!count || size > HEAP_LIMIT / count) return NULL;
    void *p = allocate(opaque, count * size);
    return p ? memset(p, 0, count * size) : NULL;
}

static void release(void *opaque, void *p) {
    resize(opaque, p, 0);
}

static void rejection(JSContext *ctx, JSValue promise, JSValue reason,
                      JS_BOOL handled, void *opaque) {
    // QuickJS notifies once on rejection and again if a handler is added.
    // Wait until the microtask queue is empty before deciding it escaped.
    rejected += handled ? -1 : 1;
}

static JSModuleDef *deny_module(JSContext *ctx, const char *name, void *opaque) {
    failed = 1;
    JS_ThrowTypeError(ctx, "modules unavailable");
    return NULL;
}

__attribute__((export_name("init_js")))
int32_t init_js(void) {
    static const JSMallocFunctions allocator = {
        allocate_zero, allocate, release, resize, usable
    };
    if (runtime) return -1;
    runtime = JS_NewRuntime2(&allocator, NULL);
    if (!runtime) return -1;
    JS_SetMemoryLimit(runtime, HEAP_LIMIT);
    JS_SetMaxStackSize(runtime, STACK_LIMIT);
    JS_SetModuleLoaderFunc(runtime, NULL, deny_module, NULL);
    JS_SetHostPromiseRejectionTracker(runtime, rejection, NULL);
    context = JS_NewContext(runtime);
    return context ? (int32_t)(uintptr_t)scratch : -1;
}

// The worker supplies a bounded JSON snapshot from the previous document.
// Never evaluate its contents as JavaScript, even for keys such as __proto__.
__attribute__((export_name("seed_storage")))
int32_t seed_storage(int32_t len) {
    if (!context || failed || len <= 0 || len > 200 * 1024) return -1;
    scratch[len] = 0;
    JSValue value = JS_ParseJSON(context, scratch, (size_t)len, "<storage>");
    if (JS_IsException(value)) return -1;
    JSValue global = JS_GetGlobalObject(context);
    int ok = JS_DefinePropertyValueStr(context, global, "__loginStorage", value,
                                       JS_PROP_CONFIGURABLE);
    JS_FreeValue(context, global);
    return ok == 1 ? 0 : -1;
}

// Only build.rs calls this, on the two built-in versions of dom.js.
// Compile using this exact Wasm image so bytecode never depends on the
// build machine's CPU or an independently installed QuickJS version.
__attribute__((export_name("compile_dom")))
int32_t compile_dom(int32_t len) {
    if (!context || len <= 0 || len > SOURCE_LIMIT) return -1;
    scratch[len] = 0;
    JSValue fn = JS_Eval(context, scratch, (size_t)len, "<dom>",
                         JS_EVAL_TYPE_GLOBAL | JS_EVAL_FLAG_COMPILE_ONLY);
    if (JS_IsException(fn)) return -1;
    size_t size = 0;
    uint8_t *bytes = JS_WriteObject(context, &size, fn, JS_WRITE_OBJ_BYTECODE |
                                    JS_WRITE_OBJ_STRIP_SOURCE | JS_WRITE_OBJ_STRIP_DEBUG);
    JS_FreeValue(context, fn);
    if (!bytes) return -1;
    if (size <= SOURCE_LIMIT) memcpy(scratch, bytes, size);
    js_free(context, bytes);
    return size <= SOURCE_LIMIT ? (int32_t)size : -1;
}

// Bind only these immutable functions, before any site code runs. No
// callback name or expression can come from a network response. Definitions
// absent from one DOM variant stay unavailable for the whole document.
#define DOM_HOOKS(X) \
    X(__beginDeferred, NONE, 0) \
    X(__enterScript, INDEX, 0) \
    X(__leaveScript, NONE, 0) \
    X(__loadedScript, NONE, 0) \
    X(__finishForm, NONE, 0) \
    X(__formStorage, NONE, 2) \
    X(__formHTML, NONE, 1) \
    X(__nextJSON, NONE, 1) \
    X(__cookieWrite, NONE, 1) \
    X(__replyJSON, TEXT, 0) \
    X(__cookieRefresh, TEXT, 0) \
    X(__panelAssets, NONE, 1) \
    X(__panelLoaded, TEXT, 0) \
    X(__panelEvent, TEXT, 1)
#define HOOK_ID(name, kind, output) hook_##name,
enum { DOM_HOOKS(HOOK_ID) HOOK_COUNT };
#define HOOK_NAME(name, kind, output) #name,
static const char *const names[] = { DOM_HOOKS(HOOK_NAME) };
static JSValue hooks[HOOK_COUNT];
static JSValue program;
static int compiled;

// Called once with an embedded constant, never for site resources.
__attribute__((export_name("install_dom")))
int32_t install_dom(int32_t len) {
    if (!context || failed || len <= 0 || len > SOURCE_LIMIT) return -1;
    JSValue fn = JS_ReadObject(context, (const uint8_t *)scratch, (size_t)len,
                               JS_READ_OBJ_BYTECODE);
    if (JS_IsException(fn)) return -1;
    JSValue result = JS_EvalFunction(context, fn);
    int ok = !JS_IsException(result) && !JS_IsJobPending(runtime) && !failed && !rejected;
    JS_FreeValue(context, result);
    if (!ok) return -1;
    JSValue global = JS_GetGlobalObject(context);
    for (int i = 0; i < HOOK_COUNT; i++) {
        hooks[i] = JS_GetPropertyStr(context, global, names[i]);
        if (!JS_IsUndefined(hooks[i]) && !JS_IsFunction(context, hooks[i])) {
            JS_FreeValue(context, global);
            return -1;
        }
    }
    JS_FreeValue(context, global);
    return 0;
}

// Preserve the Promise checkpoint and output checks for both page scripts
// and direct DOM callbacks. A failed callback never produces a partial form.
static int32_t finish(JSValue value, int result) {
    int32_t status = -1;
    if (JS_IsException(value)) goto done;
    for (unsigned i = 0; JS_IsJobPending(runtime); ++i) {
        JSContext *job_context = NULL;
        if (failed || i >= JOB_LIMIT || JS_ExecutePendingJob(runtime, &job_context) <= 0)
            goto done;
    }
    if (rejected || failed) goto done;
    if (!result) {
        status = 0;
    } else if (JS_IsString(value)) {
        size_t n;
        const char *bytes = JS_ToCStringLen(context, &n, value);
        if (bytes && n <= (result == 2 ? 200 * 1024 : RESULT_LIMIT)) {
            memcpy(scratch, bytes, n);
            scratch[n] = 0;
            status = (int32_t)n;
        }
        if (bytes) JS_FreeCString(context, bytes);
    }
done:
    JS_FreeValue(context, value);
    if (status < 0) failed = 1;
    return status;
}

// Compile only text received in the current frame. The function is consumed
// immediately below. No site bytecode ever crosses the Wasm boundary.
__attribute__((export_name("compile_js")))
int32_t compile_js(int32_t len) {
    if (!context || failed || compiled || len <= 0 || len > SOURCE_LIMIT) return -1;
    scratch[len] = 0;
    program = JS_Eval(context, scratch, (size_t)len, "<form>",
                      JS_EVAL_TYPE_GLOBAL | JS_EVAL_FLAG_COMPILE_ONLY);
    if (JS_IsException(program)) return -1;
    compiled = 1;
    return 0;
}

__attribute__((export_name("run_js")))
int32_t run_js(int32_t leave) {
    if (!context || failed || !compiled) return -1;
    compiled = 0;
    JSValue value = JS_EvalFunction(context, program);
    if (leave && !JS_IsException(value)) {
        // Clear currentScript before promise handlers can observe it.
        JSValue cleared = JS_Call(context, hooks[hook___leaveScript], JS_UNDEFINED, 0, NULL);
        if (JS_IsException(cleared)) {
            JS_FreeValue(context, value);
            return -1;
        }
        JS_FreeValue(context, cleared);
    }
    return finish(value, 0);
}

enum Arg { NONE, INDEX, TEXT };
static int32_t invoke(int id, enum Arg kind, int32_t n, int output) {
    if (!context || failed || compiled || n < 0 || n > SOURCE_LIMIT) return -1;
    JSValue fn = hooks[id];
    if (JS_IsUndefined(fn)) {
        if (id != hook___panelAssets) return -1;
        scratch[0] = '-'; // A passive panel has no assets to fetch.
        return 1;
    }
    JSValue arg = JS_UNDEFINED;
    if (kind == INDEX) arg = JS_NewInt32(context, n);
    if (kind == TEXT) arg = JS_NewStringLen(context, scratch, (size_t)n);
    if (JS_IsException(arg)) return -1;
    JSValue value = JS_Call(context, fn, JS_UNDEFINED, kind != NONE, &arg);
    JS_FreeValue(context, arg);
    return finish(value, output);
}

#define EXPORT_HOOK(name, kind, output) \
    __attribute__((export_name(#name))) \
    int32_t dom_##name(int32_t n) { return invoke(hook_##name, kind, n, output); }
DOM_HOOKS(EXPORT_HOOK)
