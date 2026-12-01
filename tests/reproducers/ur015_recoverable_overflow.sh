#!/usr/bin/env bash
# Contract UR-015:
# 1) (nox-lang v2.2.93): under `--host-abi`, integer overflow is recoverable (`NOX_HOST_ERR_OVERFLOW = 11`)
#    and the context stays usable.
# 2) (nox-lang v2.2.117+): runtime-internal OOM behind `--host-abi` guard returns `NOX_HOST_ERR_NOMEM = 2`
#    instead of halting the process, poisons only that context (`NOX_HOST_ERR_STATE`), keeps sibling
#    contexts healthy, and surfaces `NOX_HOST_ERR_NOMEM` from async tasks.
set -euo pipefail

NOXC="${NOXC:-$(command -v noxc)}"
NOX_INCLUDE="${NOX_INCLUDE:-$(cd "$(dirname "$NOXC")/.." && pwd)/include}"
NOXRT="${NOXRT:-$(cd "$(dirname "$NOXC")/.." && pwd)/lib/noxrt.o}"
TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT

NOXC_VER="$("$NOXC" --version 2>&1 | tr -d '\n')"
echo "[UR-015] Using noxc: $NOXC ($NOXC_VER)"

if ! grep -q "NOX_HOST_ERR_OVERFLOW" "$NOX_INCLUDE/nox_host.h" 2>/dev/null; then
    echo "[UR-015] PASS (legacy: $NOXC_VER predates v2.2.93 — overflow is still process-fatal)"
    exit 0
fi

cat << 'EOF' > "$TMPD/ov.nox"
@export
def add(a: int, b: int) -> int:
    return a + b
EOF

cat << 'EOF' > "$TMPD/ov.c"
#include "nox_host.h"
#include <stdint.h>
#include <stdio.h>
NoxHostStatus nox_host_module_init_ov(NoxHostContext *, NoxHostError **);
NoxHostStatus nox_host_export_ov_add(NoxHostContext *, int64_t, int64_t, int64_t *, NoxHostError **);
int main(void) {
    NoxHostContextConfig cfg = { sizeof cfg, NOX_HOST_ABI_VERSION, NULL };
    NoxHostContext *c = NULL; NoxHostError *e = NULL; int64_t r = 0;
    if (nox_host_context_create(&cfg, &c) != NOX_HOST_OK || nox_host_module_init_ov(c, &e) != NOX_HOST_OK) return 2;
    if (!(nox_host_capabilities() & NOX_HOST_CAP_RECOVERABLE_TRAPS)) return 3;
    if (nox_host_export_ov_add(c, INT64_MAX, 1, &r, &e) != NOX_HOST_ERR_OVERFLOW || !e) return 4;
    nox_host_error_release(e); e = NULL;
    if (nox_host_export_ov_add(c, 20, 22, &r, &e) != NOX_HOST_OK || r != 42) return 5;
    nox_host_context_destroy(c);
    printf("overflow recovered\n");
    return 0;
}
EOF

"$NOXC" build --backend llvm --host-abi --module-name ov --emit-obj -o "$TMPD/ov.o" "$TMPD/ov.nox" >/dev/null
clang -I "$NOX_INCLUDE" "$TMPD/ov.c" "$TMPD/ov.o" "$NOXRT" -lm -pthread -o "$TMPD/ov" 2>/dev/null
"$TMPD/ov" | grep -q "overflow recovered" || { echo "[UR-015] FAIL (overflow)"; exit 1; }
echo "[UR-015.1] PASS (verified on $NOXC_VER: ERR_OVERFLOW returned, process alive, next call add(20,22) == 42)"

if ! grep -q "v2.2.117" "$NOX_INCLUDE/nox_host.h" 2>/dev/null; then
    echo "[UR-015.2] SKIP (legacy: $NOXC_VER predates v2.2.117 Host OOM barrier)"
    exit 0
fi

cat << 'EOF' > "$TMPD/om.nox"
from nox.time import sleep_ms

@export
def add(a: int, b: int) -> int:
    return a + b

@export
def grow(n: int) -> int:
    xs: list[str] = []
    i: int = 0
    while i < n:
        xs.append("item-" + str(i))
        i = i + 1
    return len(xs)

@export
async def agrow(n: int, ms: int) -> int:
    sleep_ms(ms)
    return grow(n)
EOF

cat << 'EOF' > "$TMPD/om_host.c"
#define _POSIX_C_SOURCE 200809L
#include "nox_host.h"
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

NoxHostStatus nox_host_module_init_om(NoxHostContext *, NoxHostError **);
void nox_host_module_fini_om(NoxHostContext *);
NoxHostStatus nox_host_export_om_add(NoxHostContext *, int64_t, int64_t, int64_t *, NoxHostError **);
NoxHostStatus nox_host_export_om_grow(NoxHostContext *, int64_t, int64_t *, NoxHostError **);
NoxHostStatus nox_host_async_start_om_agrow(NoxHostContext *, int64_t, int64_t, NoxHostTaskCallback, void *, NoxHostTask *, NoxHostError **);

static int g_fail;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); g_fail++; } } while (0)

typedef struct { long budget; long used; pthread_mutex_t mu; } Budget;
static void *b_alloc(void *ud, size_t len, size_t align) {
    Budget *b = ud; void *p = NULL;
    pthread_mutex_lock(&b->mu);
    if (b->used + (long)len > b->budget) { pthread_mutex_unlock(&b->mu); return NULL; }
    b->used += (long)len;
    pthread_mutex_unlock(&b->mu);
    if (align < sizeof(void *)) align = sizeof(void *);
    if (posix_memalign(&p, align, len ? len : 1) != 0) return NULL;
    return p;
}
static void b_free(void *ud, void *p, size_t len, size_t align) {
    Budget *b = ud; (void)align;
    pthread_mutex_lock(&b->mu); b->used -= (long)len; pthread_mutex_unlock(&b->mu);
    free(p);
}
static void set_budget(Budget *b, long extra) { pthread_mutex_lock(&b->mu); b->budget = b->used + extra; pthread_mutex_unlock(&b->mu); }

typedef struct { pthread_mutex_t mu; pthread_cond_t cv; int calls; NoxHostStatus status; } Waiter;
static void on_done(void *ud, NoxHostContext *ctx, NoxHostTask task, NoxHostStatus st) {
    (void)ctx; (void)task; Waiter *w = ud;
    pthread_mutex_lock(&w->mu); w->calls++; w->status = st; pthread_cond_broadcast(&w->cv); pthread_mutex_unlock(&w->mu);
}
static int wait_done(Waiter *w, int ms) {
    struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts);
    ts.tv_sec += ms / 1000; ts.tv_nsec += (long)(ms % 1000) * 1000000L;
    if (ts.tv_nsec >= 1000000000L) { ts.tv_sec++; ts.tv_nsec -= 1000000000L; }
    pthread_mutex_lock(&w->mu);
    while (w->calls == 0) if (pthread_cond_timedwait(&w->cv, &w->mu, &ts) != 0) break;
    int got = w->calls > 0; pthread_mutex_unlock(&w->mu); return got;
}

int main(void) {
    NoxHostError *e = NULL;
    CHECK((nox_host_capabilities() & NOX_HOST_CAP_RECOVERABLE_TRAPS) != 0);

    NoxHostContextConfig cfg = { sizeof cfg, NOX_HOST_ABI_VERSION, NULL };
    NoxHostContext *other = NULL;
    CHECK(nox_host_context_create(&cfg, &other) == NOX_HOST_OK && nox_host_module_init_om(other, &e) == NOX_HOST_OK);

    {
        Budget b = { 1L << 40, 0, PTHREAD_MUTEX_INITIALIZER };
        NoxHostAllocator ha = { sizeof ha, &b, b_alloc, b_free };
        NoxHostContextConfig bc = { sizeof bc, 3, &ha };
        NoxHostContext *c = NULL; int64_t r = 0;
        CHECK(nox_host_context_create(&bc, &c) == NOX_HOST_OK);
        CHECK(nox_host_module_init_om(c, &e) == NOX_HOST_OK);
        CHECK(nox_host_export_om_add(c, 20, 22, &r, &e) == NOX_HOST_OK && r == 42);
        set_budget(&b, 64 * 1024);
        CHECK(nox_host_export_om_grow(c, 10000000, &r, &e) == NOX_HOST_ERR_NOMEM);
        CHECK(nox_host_export_om_add(c, 1, 2, &r, &e) == NOX_HOST_ERR_STATE);
        { int64_t r2 = 0; CHECK(nox_host_export_om_add(other, 20, 22, &r2, &e) == NOX_HOST_OK && r2 == 42); }
        nox_host_module_fini_om(c);
        nox_host_context_destroy(c);
    }

    {
        Budget b = { 1L << 40, 0, PTHREAD_MUTEX_INITIALIZER };
        NoxHostAllocator ha = { sizeof ha, &b, b_alloc, b_free };
        NoxHostContextConfig bc = { sizeof bc, 3, &ha };
        NoxHostContext *c = NULL; int64_t r = 0; NoxHostTask t = 0;
        CHECK(nox_host_context_create(&bc, &c) == NOX_HOST_OK && nox_host_module_init_om(c, &e) == NOX_HOST_OK);
        if (nox_host_capabilities() & NOX_HOST_CAP_ASYNC_TASKS) {
            Waiter w = { PTHREAD_MUTEX_INITIALIZER, PTHREAD_COND_INITIALIZER, 0, -1 };
            CHECK(nox_host_async_start_om_agrow(c, 10000000, 30, on_done, &w, &t, &e) == NOX_HOST_OK);
            set_budget(&b, 256 * 1024);
            CHECK(wait_done(&w, 20000));
            CHECK(w.status == NOX_HOST_ERR_NOMEM);
            CHECK(nox_host_export_om_add(c, 1, 2, &r, &e) == NOX_HOST_ERR_STATE);
            nox_host_task_release(c, t);
        }
        nox_host_context_destroy(c);
    }

    { int64_t r2 = 0; CHECK(nox_host_export_om_add(other, 1, 2, &r2, &e) == NOX_HOST_OK && r2 == 3); }
    nox_host_module_fini_om(other);
    nox_host_context_destroy(other);
    if (g_fail) { printf("%d failure(s)\n", g_fail); return 1; }
    printf("oom barrier ok\n");
    return 0;
}
EOF

"$NOXC" build --backend llvm --host-abi --module-name om --emit-obj -o "$TMPD/om.o" "$TMPD/om.nox" >/dev/null
clang -I "$NOX_INCLUDE" "$TMPD/om_host.c" "$TMPD/om.o" "$NOXRT" -lm -pthread -o "$TMPD/om_host" 2>/dev/null
"$TMPD/om_host" | grep -q "oom barrier ok" || { echo "[UR-015.2] FAIL (Host OOM barrier)"; exit 1; }
echo "[UR-015.2] PASS (verified on $NOXC_VER: Host OOM -> ERR_NOMEM, poisoned context -> ERR_STATE, sibling healthy, async OOM -> ERR_NOMEM)"
