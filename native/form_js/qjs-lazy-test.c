// Standalone host check. Link with the same QuickJS sources as build-form-wasm.sh.
// Use -DEXPECT_LAZY for the patched copy. The baseline runs the same benchmark.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "quickjs.h"

#define CHECK(cond) do { if (!(cond)) { \
    fprintf(stderr, "failed at line %d: %s\n", __LINE__, #cond); \
    exit(1); \
} } while (0)

static JSValue compile(JSContext *ctx, const char *s) {
    return JS_Eval(ctx, s, strlen(s), "<form>",
                   JS_EVAL_TYPE_GLOBAL | JS_EVAL_FLAG_COMPILE_ONLY);
}

static void check_forms(int roundtrip) {
    JSRuntime *rt = JS_NewRuntime();
    JSContext *ctx = JS_NewContext(rt);
    CHECK(rt && ctx);
    JSValue bad = compile(ctx, "globalThis.started=1; function cold(){let x;let x}");
    CHECK(JS_IsException(bad));
    JS_FreeValue(ctx, JS_GetException(ctx));
    const char *source =
        "if(globalThis.started)throw Error('early side effect');"
        "let n=0, box={value:1,inc(){this.value++;return this.value}};"
        "function make(x){return function step(y=1){return x+=y}}"
        "let a=make(1),b=make(10);"
        "if(a()!==2||b(2)!==12||a(3)!==5||a.length!==0) throw Error('closure');"
        "function cold(){n++}"
        "function sum(x){if(!x)return 0;return x+sum(x-1)}"
        "class A{constructor(){this.v=2}get value(){return this.v}}"
        "class B extends A{get value(){return super.value*2}}"
        "let o=new B;"
        "function* seq(){try{yield* [1,2]}finally{n+=10}}"
        "for(let i of seq()){n+=i;if(i===1)break}"
        "function bump(q){return q.inc()}"
        "if(bump(box)!==2||bump(box)!==3||sum(6)!==21||o.value!==4||n!==11)"
        "throw Error('execution');"
        "async function later(){return (await Promise.resolve(box)).value}"
        "later().then(v=>{n+=v});"
        "async function* stream(){yield 5}"
        "stream().next().then(r=>{n+=r.value});";
    JSValue program = compile(ctx, source);
    CHECK(!JS_IsException(program));
    if (roundtrip) {
        size_t size;
        uint8_t *bytes = JS_WriteObject(ctx, &size, program, JS_WRITE_OBJ_BYTECODE |
                                         JS_WRITE_OBJ_STRIP_DEBUG | JS_WRITE_OBJ_STRIP_SOURCE);
        CHECK(bytes && size);
        JS_FreeValue(ctx, program);
        program = JS_ReadObject(ctx, bytes, size, JS_READ_OBJ_BYTECODE);
        js_free(ctx, bytes);
        CHECK(!JS_IsException(program));
    }
    JS_RunGC(rt);
    JSValue result = JS_EvalFunction(ctx, program);
    CHECK(!JS_IsException(result));
    JS_FreeValue(ctx, result);
    JSContext *job_ctx;
    int status;
    while ((status = JS_ExecutePendingJob(rt, &job_ctx)) > 0) JS_RunGC(rt);
    CHECK(status == 0);
    result = JS_EvalFunction(ctx, compile(ctx, "n===19"));
    CHECK(JS_IsBool(result) && JS_ToBool(ctx, result));
    JS_FreeValue(ctx, result);
    JS_FreeContext(ctx);
    JS_FreeRuntime(rt);
}

#ifdef EXPECT_LAZY
static void check_failure(void) {
    JSRuntime *rt = JS_NewRuntime();
    JSContext *ctx = JS_NewContext(rt);
    JSValue fn = JS_EvalFunction(ctx, compile(ctx, "(function(){return 7})"));
    CHECK(JS_IsFunction(ctx, fn));
    JS_SetMemoryLimit(rt, 1); // zero means unlimited
    CHECK(JS_IsException(JS_Call(ctx, fn, JS_UNDEFINED, 0, NULL)));
    JS_SetMemoryLimit(rt, 0);
    JS_FreeValue(ctx, JS_GetException(ctx));
    // A failed walk must never allow a placeholder frame to execute.
    CHECK(JS_IsException(JS_Call(ctx, fn, JS_UNDEFINED, 0, NULL)));
    JS_FreeValue(ctx, JS_GetException(ctx));
    JS_FreeValue(ctx, fn);
    JS_FreeContext(ctx);
    JS_FreeRuntime(rt);
}

// Fail the large, zero-initialized IC ring allocation, after the frame
// analysis, hash growth and atom copies have already succeeded.
static void *test_calloc(void *opaque, size_t n, size_t size) {
    int *armed = opaque;
    if (*armed && n*size >= 1024) {
        *armed = 0;
        return NULL;
    }
    return calloc(n, size);
}
static void *test_malloc(void *opaque, size_t n) { (void)opaque; return malloc(n); }
static void test_free(void *opaque, void *p) { (void)opaque; free(p); }
static void *test_realloc(void *opaque, void *p, size_t n) {
    (void)opaque;
    return realloc(p, n);
}
static void check_cache_failure(const char *kind) {
    static const JSMallocFunctions allocator = {
        test_calloc, test_malloc, test_free, test_realloc, NULL
    };
    int armed = 0;
    JSRuntime *rt = JS_NewRuntime2(&allocator, &armed);
    JSContext *ctx = JS_NewContext(rt);
    char source[1024];
    size_t used = snprintf(source, sizeof(source), "(%s(q){", kind);
    for (int i=0; i<48; i++) {
        CHECK(used < sizeof(source));
        used += snprintf(source+used, sizeof(source)-used, "q.field%d;", i);
    }
    CHECK(used <= sizeof(source)-sizeof("return 7})"));
    strcpy(source+used, "return 7})");
    JSValue fn = JS_EvalFunction(ctx, compile(ctx, source));
    CHECK(JS_IsFunction(ctx, fn));
    JSValue arg = JS_NewObject(ctx);
    armed = 1;
    CHECK(JS_IsException(JS_Call(ctx, fn, JS_UNDEFINED, 1, &arg)));
    CHECK(!armed);
    JS_FreeValue(ctx, JS_GetException(ctx));
    JS_RunGC(rt);
    CHECK(JS_IsException(JS_Call(ctx, fn, JS_UNDEFINED, 1, &arg)));
    JS_FreeValue(ctx, JS_GetException(ctx));
    JS_FreeValue(ctx, arg);
    JS_FreeValue(ctx, fn);
    JS_FreeContext(ctx);
    JS_FreeRuntime(rt);
}
#endif

static void benchmark(void) {
    enum { FUNCTIONS = 1800, RUNS = 16 };
    const char body[] =
        "function(o){let t=0;for(let i=0;i<o.count;i++){"
        "if(i%2)t+=o.a+o.b;else t+=o.c+o.d}o.total=t;return o.total},";
    char *script = malloc(FUNCTIONS * sizeof(body) + 256);
    CHECK(script);
    char *p = script;
    *p++ = '[';
    for (int i=0; i<FUNCTIONS; i++) {
        memcpy(p, body, sizeof(body)-1);
        p += sizeof(body)-1;
    }
    strcpy(p, "][17]({count:2,a:1,b:2,c:3,d:4})===10");
    double compile_ms = 0, run_ms = 0;
    JSMemoryUsage stats;
    for (int i=0; i<=RUNS; i++) {
        JSRuntime *rt = JS_NewRuntime();
        JSContext *ctx = JS_NewContext(rt);
        clock_t t = clock();
        JSValue program = compile(ctx, script);
        CHECK(!JS_IsException(program));
        if (i) compile_ms += (double)(clock()-t) * 1000 / CLOCKS_PER_SEC;
        JS_ComputeMemoryUsage(rt, &stats);
        t = clock();
        JSValue val = JS_EvalFunction(ctx, program);
        CHECK(JS_IsBool(val) && JS_ToBool(ctx,val));
        if (i) run_ms += (double)(clock()-t) * 1000 / CLOCKS_PER_SEC;
        JS_FreeValue(ctx, val);
        JS_FreeContext(ctx);
        JS_FreeRuntime(rt);
    }
    printf("%d synthetic functions (%zu bytes), %d runs: %.2f ms compile, "
           "%.2f ms execute, %lld bytes allocated after compile\n", FUNCTIONS,
           strlen(script), RUNS, compile_ms/RUNS, run_ms/RUNS, (long long)stats.malloc_size);
    free(script);
}

int main(void) {
    check_forms(0);
    check_forms(1);
#ifdef EXPECT_LAZY
    check_failure();
    check_cache_failure("function");
    check_cache_failure("function*");
    check_cache_failure("async function");
    check_cache_failure("async function*");
#endif
    benchmark();
    return 0;
}
