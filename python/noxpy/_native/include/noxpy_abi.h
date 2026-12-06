#ifndef NOXPY_ABI_H
#define NOXPY_ABI_H

/*
 * Audited CPython 3.15+ dual-compatible abi3t core shim boundary.
 * See AGENTS.md §5, §8, §9, §10, §11.
 */

#ifndef Py_TARGET_ABI3T
#  define Py_TARGET_ABI3T 0x030F0000
#endif

#if defined(__linux__) && !defined(_GNU_SOURCE)
#  define _GNU_SOURCE
#endif

#include <Python.h>
#ifdef _WIN32
#  ifndef WIN32_LEAN_AND_MEAN
#    define WIN32_LEAN_AND_MEAN
#  endif
#  include <windows.h>
typedef CRITICAL_SECTION noxpy_mutex_t;
typedef DWORD noxpy_thread_id_t;
static inline noxpy_thread_id_t noxpy_thread_self(void) {
    return GetCurrentThreadId();
}
static inline int noxpy_thread_equal(noxpy_thread_id_t a, noxpy_thread_id_t b) {
    return a == b;
}
static inline int noxpy_is_os_main_thread(noxpy_thread_id_t fallback_main_id) {
    return noxpy_thread_equal(noxpy_thread_self(), fallback_main_id);
}
static inline int noxpy_mutex_init(noxpy_mutex_t *m) {
    InitializeCriticalSection(m);
    return 0;
}
static inline void noxpy_mutex_destroy(noxpy_mutex_t *m) {
    DeleteCriticalSection(m);
}
static inline void noxpy_mutex_lock(noxpy_mutex_t *m) {
    EnterCriticalSection(m);
}
static inline void noxpy_mutex_unlock(noxpy_mutex_t *m) {
    LeaveCriticalSection(m);
}
static inline void noxpy_cpu_yield(void) {
    SwitchToThread();
}
#else
#  include <pthread.h>
#  include <sched.h>
#  if defined(__linux__)
#    include <sys/syscall.h>
#    include <unistd.h>
#  endif
typedef pthread_mutex_t noxpy_mutex_t;
typedef pthread_t noxpy_thread_id_t;
static inline noxpy_thread_id_t noxpy_thread_self(void) {
    return pthread_self();
}
static inline int noxpy_thread_equal(noxpy_thread_id_t a, noxpy_thread_id_t b) {
    return pthread_equal(a, b) != 0;
}
static inline int noxpy_is_os_main_thread(noxpy_thread_id_t fallback_main_id) {
#  if defined(__APPLE__)
    (void)fallback_main_id;
    return pthread_main_np() == 1;
#  elif defined(__linux__)
    (void)fallback_main_id;
    return (long)getpid() == syscall(SYS_gettid);
#  else
    return noxpy_thread_equal(noxpy_thread_self(), fallback_main_id);
#  endif
}
static inline int noxpy_mutex_init(noxpy_mutex_t *m) {
    return pthread_mutex_init(m, NULL);
}
static inline void noxpy_mutex_destroy(noxpy_mutex_t *m) {
    pthread_mutex_destroy(m);
}
static inline void noxpy_mutex_lock(noxpy_mutex_t *m) {
    pthread_mutex_lock(m);
}
static inline void noxpy_mutex_unlock(noxpy_mutex_t *m) {
    pthread_mutex_unlock(m);
}
static inline void noxpy_cpu_yield(void) {
    sched_yield();
}
#endif
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>

#include "nox_host.h"

#if PY_VERSION_HEX < 0x030F0000
#  error "NoxPy requires CPython 3.15+ headers (PY_VERSION_HEX >= 0x030F0000)."
#endif

#ifndef _Py_OPAQUE_PYOBJECT
#  error "NoxPy stable path requires _Py_OPAQUE_PYOBJECT via Py_TARGET_ABI3T."
#endif

#ifdef __cplusplus
extern "C" {
#endif

#define NOXPY_CTX_POOL_CAP 64
#define NOXPY_CTX_SHARDS 16
#define NOXPY_CTX_SHARD_CAP 4

#define NOXPY_NATIVE_POLICY_THREAD_SAFE 0u
#define NOXPY_NATIVE_POLICY_SERIALIZED 1u
#define NOXPY_NATIVE_POLICY_MAIN_THREAD_ONLY 2u
#ifndef NOXPY_NATIVE_THREAD_POLICY
#  define NOXPY_NATIVE_THREAD_POLICY NOXPY_NATIVE_POLICY_THREAD_SAFE
#endif

#if defined(_MSC_VER)
#  define NOXPY_THREAD_LOCAL __declspec(thread)
#else
#  define NOXPY_THREAD_LOCAL _Thread_local
#endif

typedef struct NoxPyCtxShard {
    atomic_flag lock;
    size_t count;
    NoxHostContext *slots[NOXPY_CTX_SHARD_CAP];
    uint64_t _cache_pad[2];
} NoxPyCtxShard;

typedef enum NoxPyModuleLifecycle {
    NOXPY_MOD_NEW = 0,
    NOXPY_MOD_INITIALIZING = 1,
    NOXPY_MOD_READY = 2,
    NOXPY_MOD_CLOSING = 3,
    NOXPY_MOD_CLOSED = 4
} NoxPyModuleLifecycle;

/*
 * Per-extension function pointer table binding module-local Nox runtime symbols
 * into the shared shim logic without process-global symbol leakage.
 */
typedef struct NoxPyHostOps {
    uint32_t struct_size;
    uint32_t abi_version;
    NoxHostStatus (*context_create)(const NoxHostContextConfig *config, NoxHostContext **out);
    void (*context_destroy)(NoxHostContext *ctx);
    NoxHostStatus (*module_init)(NoxHostContext *ctx, NoxHostError **err);
    void (*module_fini)(NoxHostContext *ctx);
    void (*buffer_release)(NoxHostBuffer *buf);
    void (*error_release)(NoxHostError *err);
    int64_t (*error_line)(const NoxHostError *err);
    NoxHostStatus (*error_class_name)(const NoxHostError *err, NoxHostSpan *out);
    NoxHostStatus (*error_message)(const NoxHostError *err, NoxHostSpan *out);
    /* ---- ABI v2 (UR-008) value-tree operations ---- */
    NoxHostStatus (*value_none)(NoxHostContext *ctx, NoxHostValue *out);
    NoxHostStatus (*value_int)(NoxHostContext *ctx, int64_t v, NoxHostValue *out);
    NoxHostStatus (*value_float)(NoxHostContext *ctx, double v, NoxHostValue *out);
    NoxHostStatus (*value_bool)(NoxHostContext *ctx, uint8_t v, NoxHostValue *out);
    NoxHostStatus (*value_str)(
        NoxHostContext *ctx, const uint8_t *data, size_t len, int32_t is_bytes, NoxHostValue *out);
    NoxHostStatus (*value_container)(NoxHostContext *ctx, int32_t kind, NoxHostValue *out);
    NoxHostStatus (*value_append)(NoxHostContext *ctx, NoxHostValue container, NoxHostValue item);
    NoxHostStatus (*value_dict_set)(
        NoxHostContext *ctx, NoxHostValue dict, NoxHostValue key, NoxHostValue value);
    NoxHostStatus (*value_kind)(NoxHostContext *ctx, NoxHostValue v, int32_t *out);
    NoxHostStatus (*value_get_int)(NoxHostContext *ctx, NoxHostValue v, int64_t *out);
    NoxHostStatus (*value_get_float)(NoxHostContext *ctx, NoxHostValue v, double *out);
    NoxHostStatus (*value_get_span)(NoxHostContext *ctx, NoxHostValue v, NoxHostSpan *out);
    NoxHostStatus (*value_len)(NoxHostContext *ctx, NoxHostValue v, size_t *out);
    NoxHostStatus (*value_item)(NoxHostContext *ctx, NoxHostValue v, size_t index, NoxHostValue *out);
    NoxHostStatus (*value_dict_entry)(
        NoxHostContext *ctx, NoxHostValue v, size_t index, NoxHostValue *key_out, NoxHostValue *value_out);
    NoxHostStatus (*value_release)(NoxHostContext *ctx, NoxHostValue v);
    /* ---- ABI v1/v2 handle operations (UR-006, Phase 3) ---- */
    NoxHostStatus (*handle_retain)(NoxHostContext *ctx, NoxHostHandle h, NoxHostHandle *out);
    NoxHostStatus (*handle_release)(NoxHostContext *ctx, NoxHostHandle h);
    int32_t (*handle_is_valid)(NoxHostContext *ctx, NoxHostHandle h);
    NoxHostStatus (*handle_type_name)(NoxHostContext *ctx, NoxHostHandle h, NoxHostSpan *out);
    NoxHostStatus (*value_get_handle)(NoxHostContext *ctx, NoxHostValue v, NoxHostHandle *out);
    /* ---- ABI v3 (UR-010) external refs & reentrant callbacks ---- */
    NoxHostStatus (*context_set_callbacks)(NoxHostContext *ctx, const NoxHostCallbackOps *ops);
    uint64_t (*error_host_token)(const NoxHostError *err);
    NoxHostStatus (*value_external_ref)(NoxHostContext *ctx, NoxHostExternalRef ref, NoxHostValue *out);
    NoxHostStatus (*value_get_external_ref)(NoxHostContext *ctx, NoxHostValue v, NoxHostExternalRef *out);
    /* ---- ABI v3 (UR-011) async tasks ---- */
    NoxHostStatus (*task_cancel)(NoxHostContext *ctx, NoxHostTask task);
    NoxHostStatus (*task_take_result)(
        NoxHostContext *ctx, NoxHostTask task, NoxHostValue *out_val, NoxHostError **out_err);
    NoxHostStatus (*task_release)(NoxHostContext *ctx, NoxHostTask task);
    /* ---- ABI v3 (UR-012, UR-013) buffers, typed arrays & capabilities ---- */
    NoxHostStatus (*handle_pin_buffer)(
        NoxHostContext *ctx, NoxHostHandle h, uint32_t req_flags, NoxHostBufferView *out_view, NoxHostError **err);
    NoxHostStatus (*buffer_unpin)(NoxHostContext *ctx, uint64_t pin_id);
    NoxHostStatus (*value_typed_array)(
        NoxHostContext *ctx, int32_t dtype, const void *data, size_t count, NoxHostValue *out);
    NoxHostStatus (*value_get_typed_array)(
        NoxHostContext *ctx, NoxHostValue v, int32_t *out_dtype, const void **out_data, size_t *out_count);
    uint64_t (*capabilities)(void);
} NoxPyHostOps;

typedef struct NoxPyExtRefTable NoxPyExtRefTable;

typedef struct NoxPyRetiredCtx {
    const NoxPyHostOps *ops;
    NoxHostContext *ctx;
    struct NoxPyRetiredCtx *next;
} NoxPyRetiredCtx;

/*
 * Interpreter-local per-module state stored in CPython module state (`PyModule_GetState`).
 * Contains zero process-global invocation locks; caches up to NOXPY_CTX_POOL_CAP independent
 * `NoxHostContext` instances so concurrent 3.15t threads execute without serialization.
 */
typedef struct NoxPyModuleState {
    uint32_t struct_size;
    _Atomic int32_t lifecycle;
    _Atomic uint64_t active_calls;
    _Atomic uint64_t current_in_flight;
    _Atomic uint64_t peak_in_flight;
    const NoxPyHostOps *host_ops;
    NoxPyCtxShard pool_shards[NOXPY_CTX_SHARDS];
    NoxPyExtRefTable *ext_refs;
    PyObject *async_op_type;
    PyObject *buf_types[4];
    PyObject *writable_proxy_type;
    int64_t owner_interp_id;
    PyInterpreterState *owner_interp;
    noxpy_mutex_t retired_mu;
    int retired_mu_ready;
    NoxPyRetiredCtx *retired_head;
    uint32_t native_thread_policy;
    noxpy_thread_id_t main_thread_id;
    noxpy_mutex_t native_serial_mu;
    int native_serial_mu_ready;
} NoxPyModuleState;

/*
 * Initialize per-module state during Py_mod_exec and warm one NoxHostContext.
 * Returns 0 on success, -1 with Python exception set on failure.
 */
int noxpy_module_state_init(NoxPyModuleState *st, const NoxPyHostOps *ops);

/*
 * Acquire an invocation lease while lifecycle == NOXPY_MOD_READY.
 * Lock-free atomic check-and-increment; returns 0 on success, -1 with RuntimeError on failure.
 */
int noxpy_module_lease_acquire(NoxPyModuleState *st);
void noxpy_module_lease_release(NoxPyModuleState *st);

/*
 * Acquire an initialized per-thread NoxHostContext from the module pool (or create one outside locks).
 * Must be paired with noxpy_module_ctx_release(st, ctx). Returns 0 on success, -1 with exception set.
 */
int noxpy_module_ctx_acquire(NoxPyModuleState *st, NoxHostContext **out_ctx);
void noxpy_module_ctx_release(NoxPyModuleState *st, NoxHostContext *ctx);
/* Release ctx back to pool unless rc indicates a poisoned context (NOMEM/STATE),
 * in which case destroy ctx cleanly instead of returning it to the pool (UR-015). */
void noxpy_module_ctx_release_status(NoxPyModuleState *st, NoxHostContext *ctx, NoxHostStatus rc);

/*
 * Transition module state to CLOSING, drain active_calls, destroy all cached contexts, mark CLOSED.
 */
void noxpy_module_state_close(NoxPyModuleState *st);

/*
 * Concurrency instrumentation helpers on per-module state (atomic max tracking).
 */
void noxpy_module_inflight_enter(NoxPyModuleState *st);
void noxpy_module_inflight_exit(NoxPyModuleState *st);
uint64_t noxpy_module_peak_in_flight(const NoxPyModuleState *st);
void noxpy_module_reset_peak_in_flight(NoxPyModuleState *st);

/*
 * Strict Python <-> Nox primitive converters (AGENTS.md §8).
 */
int noxpy_py_to_i64_strict(PyObject *obj, int64_t *out, const char *arg_name);
PyObject *noxpy_i64_to_py(int64_t val);

int noxpy_py_to_bool_strict(PyObject *obj, uint8_t *out, const char *arg_name);
PyObject *noxpy_bool_to_py(uint8_t val);

int noxpy_py_to_f64_strict(PyObject *obj, double *out, const char *arg_name);
PyObject *noxpy_f64_to_py(double val);

int noxpy_py_to_utf8_span_strict(PyObject *obj, NoxHostSpan *out, const char *arg_name);
PyObject *noxpy_utf8_span_to_py(NoxHostSpan span);
PyObject *noxpy_utf8_buffer_to_py(const NoxPyHostOps *ops, NoxHostBuffer *buf);

int noxpy_py_to_bytes_span_strict(PyObject *obj, NoxHostSpan *out, const char *arg_name);
PyObject *noxpy_bytes_span_to_py(NoxHostSpan span);
PyObject *noxpy_bytes_buffer_to_py(const NoxPyHostOps *ops, NoxHostBuffer *buf);

typedef struct NoxPyCustomExc {
    const char *name;
    PyObject *exc_type;
} NoxPyCustomExc;

/*
 * Map NoxHostStatus + optional NoxHostError to a Python exception and ALWAYS release `err`.
 * Must be called while the owning `ctx` is still alive.
 */
void noxpy_set_exception_from_host(const NoxPyHostOps *ops, NoxHostStatus status, NoxHostError *err);
void noxpy_set_exception_from_host_ex(
    const NoxPyHostOps *ops,
    NoxHostStatus status,
    NoxHostError *err,
    const NoxPyCustomExc *custom_excs,
    size_t n_custom_excs);

#define NOXPY_PARAM_POS_ONLY 0u
#define NOXPY_PARAM_POS_OR_KW 1u
#define NOXPY_PARAM_KW_ONLY 2u

typedef struct NoxPyParamSpec {
    const char *name;
    uint8_t kind;
    uint8_t has_default;
} NoxPyParamSpec;

/*
 * Bind METH_FASTCALL | METH_KEYWORDS positional and keyword arguments into `bound_out`.
 * Enforces positional-only (`/`), positional-or-keyword, and keyword-only (`*`) constraints
 * with borrowed strong-for-call `PyObject*` references. Returns 0 on success, -1 on TypeError.
 */
int noxpy_bind_fastcall_kwargs(
    const char *fn_name,
    const NoxPyParamSpec *specs,
    Py_ssize_t nparams,
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *kwnames,
    PyObject **bound_out);

int noxpy_bind_tuple_kwargs(
    const char *fn_name,
    const NoxPyParamSpec *specs,
    Py_ssize_t nparams,
    PyObject *args_tuple,
    PyObject *kwds_dict,
    PyObject **bound_out);

/*
 * Phase 2 bounded container/optional snapshot converters with cycle detection & depth limits.
 */
#define NOXPY_MAX_CONV_DEPTH 32u
#define NOXPY_DEFAULT_MAX_ITEMS 1000000u

typedef struct NoxPyConvGuard {
    size_t depth;
    size_t max_depth;
    size_t items;
    size_t max_items;
    const void *visited[NOXPY_MAX_CONV_DEPTH];
} NoxPyConvGuard;

void noxpy_conv_guard_init(NoxPyConvGuard *g, size_t max_depth, size_t max_items);
int noxpy_conv_guard_enter(NoxPyConvGuard *g, const void *container_ptr, const char *arg_name);
void noxpy_conv_guard_leave(NoxPyConvGuard *g);
int noxpy_conv_guard_account(NoxPyConvGuard *g, size_t add_items, const char *arg_name);

int noxpy_py_to_opt_i64_strict(PyObject *obj, int *has_value, int64_t *out, const char *arg_name);
PyObject *noxpy_opt_i64_to_py(int has_value, int64_t val);

int noxpy_py_validate_acyclic_tree(PyObject *obj, NoxPyConvGuard *g, const char *arg_name);
int noxpy_py_list_i64_snapshot_strict(
    PyObject *obj, NoxPyConvGuard *g, int64_t **out_buf, size_t *out_len, const char *arg_name);
PyObject *noxpy_i64_array_to_py_list(const int64_t *buf, size_t len);
void noxpy_free_buffer(void *p);
PyObject *noxpy_py_dict_str_i64_roundtrip_strict(PyObject *obj, NoxPyConvGuard *g, const char *arg_name);

/*
 * ABI v2 (UR-008) recursive NoxHostValue <-> PyObject marshalers.
 */
int noxpy_py_to_host_value(
    const NoxPyHostOps *ops,
    NoxHostContext *ctx,
    PyObject *obj,
    const char *type_spec,
    NoxHostValue *out_val,
    const char *arg_name);
PyObject *noxpy_host_value_to_py(
    const NoxPyHostOps *ops,
    NoxHostContext *ctx,
    NoxHostValue val);

/*
 * Phase 3 (0.3) Heap-Type Object Data & Thread-Policy Handle Runtime (`ADR-0005`).
 */
#define NOXPY_POLICY_PARALLEL 0u
#define NOXPY_POLICY_INSTANCE_LOCKED 1u
#define NOXPY_POLICY_THREAD_AFFINE 2u

typedef struct NoxPySharedCtx NoxPySharedCtx;

typedef struct NoxPyObjectData {
    PyObject *owner_module;
    const NoxPyHostOps *host_ops;
    NoxHostContext *owner_ctx;
    NoxPySharedCtx *shared_ctx;
    NoxHostHandle handle;
    uint64_t type_tag;
    uint64_t instance_gen;
    uint64_t owner_tid;
    int64_t owner_interp_id;
    uint8_t thread_policy;
    uint8_t closed;
    uint8_t initialized;
    uint8_t lock_ready;
    noxpy_mutex_t lock;
    _Atomic uint32_t pending_async;
    _Atomic uint8_t has_deferred_close;
    NoxPySharedCtx *deferred_sc;
    NoxHostHandle deferred_handle;
    _Atomic uint32_t active_pins;
    int64_t cached_len;
    uint8_t buf_kind;
} NoxPyObjectData;

/*
 * Phase 5 (0.5) Zero-Copy PEP 3118 Pinnable Buffers (`UR-012`).
 */
#define NOXPY_BUF_F64 0u
#define NOXPY_BUF_I64 1u
#define NOXPY_BUF_I32 2u
#define NOXPY_BUF_U8  3u

int noxpy_buffers_init_module(PyObject *module, NoxPyModuleState *st);
PyObject *noxpy_buf_get_type(PyObject *module, uint8_t buf_kind);
PyObject *noxpy_buf_new_from_handle(
    PyObject *module,
    const NoxPyHostOps *ops,
    NoxHostContext *owner_ctx,
    NoxHostHandle handle,
    uint8_t buf_kind);
PyObject *noxpy_buf_new_from_shared_handle(
    PyObject *module,
    NoxPySharedCtx *shared_ctx,
    NoxHostHandle handle,
    uint8_t buf_kind);
NoxPyObjectData *noxpy_buf_extract_data(
    PyObject *module,
    PyObject *obj,
    uint8_t expected_kind,
    const char *arg_name);

uint64_t noxpy_current_tid(void);
int noxpy_host_context_create_and_init(const NoxPyHostOps *ops, NoxHostContext **out_ctx);
void noxpy_host_context_fini_and_destroy(const NoxPyHostOps *ops, NoxHostContext *ctx);
int noxpy_host_context_create_for_module(
    PyObject *module, const NoxPyHostOps *ops, NoxHostContext **out_ctx);

/*
 * Phase 4 (0.4) Module GC hooks, HostObject ExternalRef table, Reentrant Callbacks & Async Futures.
 */
PyObject *noxpy_obj_new_from_shared_handle(
    PyTypeObject *cls,
    PyObject *owner_module,
    NoxPySharedCtx *shared_ctx,
    NoxHostHandle handle,
    uint64_t type_tag,
    uint8_t thread_policy);
int noxpy_module_state_init_mod(PyObject *module, NoxPyModuleState *st, const NoxPyHostOps *ops);
int noxpy_module_state_traverse(NoxPyModuleState *st, visitproc visit, void *arg);
int noxpy_module_state_clear(NoxPyModuleState *st);
int noxpy_context_install_callbacks(PyObject *module, const NoxPyHostOps *ops, NoxHostContext *ctx);

NoxHostExternalRef noxpy_extref_intern(PyObject *module, PyObject *obj);
PyObject *noxpy_extref_take_returned(PyObject *module, NoxHostExternalRef ref);
void noxpy_extref_release_token(PyObject *module, NoxHostExternalRef ref);

int noxpy_py_to_host_value_ex(
    PyObject *module,
    const NoxPyHostOps *ops,
    NoxHostContext *ctx,
    PyObject *obj,
    const char *type_spec,
    NoxHostValue *out_val,
    const char *arg_name);
PyObject *noxpy_host_value_to_py_ex(
    PyObject *module,
    const NoxPyHostOps *ops,
    NoxHostContext *ctx,
    NoxHostValue val);

void noxpy_set_exception_from_host_mod(
    PyObject *module,
    const NoxPyHostOps *ops,
    NoxHostStatus status,
    NoxHostError *err,
    const NoxPyCustomExc *custom_excs,
    size_t n_custom_excs);
int noxpy_error_is_stop_iteration(const NoxPyHostOps *ops, const NoxHostError *err);

int noxpy_async_init_module(PyObject *module, NoxPyModuleState *st);

typedef struct NoxPyAsyncOp NoxPyAsyncOp;
int noxpy_async_op_prepare(
    PyObject *module,
    const NoxPyHostOps *ops,
    NoxHostContext *ctx,
    int owns_ctx,
    NoxPyObjectData *owner_obj_data,
    PyObject *owner_self,
    const char *return_type,
    const char *return_marshal,
    PyObject *ret_cls,
    uint64_t ret_tag,
    uint8_t ret_policy,
    const NoxPyCustomExc *custom_excs,
    size_t n_custom_excs,
    const NoxHostExternalRef *kept_extrefs,
    size_t n_kept_extrefs,
    NoxPyAsyncOp **out_op,
    PyObject **out_future);
void noxpy_async_on_done(
    void *user_data, NoxHostContext *ctx, NoxHostTask task, NoxHostStatus final_status);
PyObject *noxpy_async_op_finish_start(NoxPyAsyncOp *op, NoxHostStatus start_rc, NoxHostTask task, NoxHostError *err);

int noxpy_obj_init(
    NoxPyObjectData *data,
    PyObject *owner_module,
    const NoxPyHostOps *ops,
    NoxHostContext *owner_ctx,
    NoxHostHandle handle,
    uint64_t type_tag,
    uint8_t thread_policy);
PyObject *noxpy_obj_new_from_handle(
    PyTypeObject *cls,
    PyObject *owner_module,
    const NoxPyHostOps *ops,
    NoxHostContext *owner_ctx,
    NoxHostHandle handle,
    uint64_t type_tag,
    uint8_t thread_policy);
int noxpy_obj_enter_call(
    NoxPyObjectData *data,
    uint64_t expected_type_tag,
    NoxHostContext **out_ctx,
    NoxHostHandle *out_handle);
void noxpy_obj_leave_call(NoxPyObjectData *data);
int noxpy_obj_is_closed(NoxPyObjectData *data);
void noxpy_obj_close(NoxPyObjectData *data);

int noxpy_obj_traverse(PyObject *self, visitproc visit, void *arg);
int noxpy_obj_clear(PyObject *self);
void noxpy_obj_dealloc(PyObject *self);
PyObject *noxpy_obj_enter_cm(PyObject *self, PyObject *ignored);
PyObject *noxpy_obj_exit_cm(PyObject *self, PyObject *const *args, Py_ssize_t nargs);
PyObject *noxpy_obj_close_method(PyObject *self, PyObject *ignored);

#ifdef __cplusplus
}
#endif

#endif /* NOXPY_ABI_H */
