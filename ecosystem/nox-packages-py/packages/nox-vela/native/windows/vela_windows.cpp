/*
 * Vela Windows Leaf Platform Shim (Win32 HWND + COM STA + WebView2) — ABI v1
 *
 * Strictly OS/ABI adaptation only (AGENTS.md §2, §6):
 * - Zero permission checks, zero JSON parsing, zero IPC routing, zero business logic.
 * - Reports host-observed navigation source URI/origin and monotonic nav_gen.
 * - Fails closed on non-vela:// / non-vela.app navigation requests.
 * - Uses official WebView2.h + dynamic WebView2Loader.dll lookup.
 */
#define VELA_BUILDING_DLL 1
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0A00
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <objbase.h>
#include <shlwapi.h>
#include <shellapi.h>
#include <commdlg.h>
#include <dwmapi.h>
#include <shobjidl.h>
#include <wincred.h>
#include "vela_platform.h"

#ifdef VELA_HAS_WEBVIEW2
#include "WebView2.h"
#endif

#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

#pragma comment(lib, "user32.lib")
#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "shell32.lib")
#pragma comment(lib, "shlwapi.lib")
#pragma comment(lib, "comdlg32.lib")
#pragma comment(lib, "dwmapi.lib")
#pragma comment(lib, "advapi32.lib")
#pragma comment(lib, "uuid.lib")

#ifndef DWMWA_SYSTEMBACKDROP_TYPE
#define DWMWA_SYSTEMBACKDROP_TYPE 38
#endif
#define VELA_WM_WAKEUP (WM_APP + 17)
#define VELA_WM_TRAY (WM_APP + 18)

#define VELA_EVENT_QUEUE_CAP 1024u
#define VELA_MAX_WINDOWS 128u
#define VELA_MAX_PENDING_REQS 512u
#define VELA_MAX_PTYS 16u
#define VELA_HOST_MAGIC 0x56454C4157494E31ULL

static int32_t g_last_err_code = VELA_OK;
static char g_last_err_msg[256] = "";
static INIT_ONCE g_host_init_once = INIT_ONCE_STATIC_INIT;
static CRITICAL_SECTION g_host_lock;
static uint64_t g_next_host_id = 1;

static BOOL CALLBACK init_host_cs(PINIT_ONCE, PVOID, PVOID *) {
    InitializeCriticalSection(&g_host_lock);
    return TRUE;
}

static void lock_global(void) {
    InitOnceExecuteOnce(&g_host_init_once, init_host_cs, NULL, NULL);
    EnterCriticalSection(&g_host_lock);
}

static int32_t fail_err(int32_t code, const char *msg) {
    g_last_err_code = code;
    snprintf(g_last_err_msg, sizeof(g_last_err_msg), "%s", msg ? msg : "");
    return code;
}

static std::wstring utf8_to_wide(const char *s) {
    if (!s || !s[0]) return L"";
    int needed = MultiByteToWideChar(CP_UTF8, 0, s, -1, NULL, 0);
    if (needed <= 0) return L"";
    std::wstring out((size_t)needed, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s, -1, &out[0], needed);
    if (!out.empty() && out.back() == L'\0') out.pop_back();
    return out;
}

static std::string wide_to_utf8(const wchar_t *w) {
    if (!w || !w[0]) return "";
    int needed = WideCharToMultiByte(CP_UTF8, 0, w, -1, NULL, 0, NULL, NULL);
    if (needed <= 0) return "";
    std::string out((size_t)needed, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w, -1, &out[0], needed, NULL, NULL);
    if (!out.empty() && out.back() == '\0') out.pop_back();
    return out;
}

typedef struct {
    int32_t kind, is_main_frame;
    uint64_t window_id, request_id, nav_gen;
    char *origin, *payload;
} VelaQueuedEvent;

typedef struct {
    uint64_t request_id, window_id, nav_gen;
    int32_t is_resource;
    void *obj_ref;
} VelaPendingReq;

struct VelaHostState;

typedef struct {
    uint64_t window_id, nav_gen;
    int32_t active;
    HWND hwnd;
    struct VelaHostState *host;
#ifdef VELA_HAS_WEBVIEW2
    ICoreWebView2Controller *controller;
    ICoreWebView2 *webview;
    ICoreWebView2Environment *env;
    ICoreWebView2Deferral *pending_res_deferrals[VELA_MAX_PENDING_REQS];
#endif
    char pending_url[1024];
} VelaWinSlot;

typedef struct {
    uint64_t pty_id;
    int32_t active;
    HPCON hpc;
    HANDLE in_write;
    HANDLE out_read;
    HANDLE h_process;
    HANDLE h_thread;
} VelaPtySlot;

typedef struct {
    uint64_t child_id;
    uint64_t parent_window_id;
    int32_t active;
    HWND child_hwnd;
} VelaChildWebViewSlot;

typedef struct VelaHostState {
    uint64_t magic, handle_id, next_window_id, next_request_id, next_pty_id, next_child_id;
    int32_t closed, has_current, com_inited;
    DWORD main_thread_id;
    CRITICAL_SECTION lock;
    HMODULE wv2_loader;
    VelaWinSlot windows[VELA_MAX_WINDOWS];
    VelaChildWebViewSlot children[32];
    VelaPtySlot ptys[VELA_MAX_PTYS];
    VelaPendingReq pending[VELA_MAX_PENDING_REQS];
    VelaQueuedEvent queue[VELA_EVENT_QUEUE_CAP], current_event;
    uint32_t q_head, q_tail, q_count;
    char *service_str;
    HMENU app_menu;
    char menu_item_ids[64][64];
    int32_t menu_item_count;
    char popup_item_ids[64][64];
    int32_t popup_item_count;
    int32_t tray_active;
    HWND tray_hwnd;
    HANDLE instance_mutex;
    PVOID dbg_veh;
} VelaHostState;

static VelaHostState *g_host = NULL;

static LONG CALLBACK vela_win_dbg_print_veh(EXCEPTION_POINTERS *ep) {
    if (ep && ep->ExceptionRecord) {
        DWORD code = ep->ExceptionRecord->ExceptionCode;
        if (code == 0x40010006u || code == 0x4001000Au) {
            return EXCEPTION_CONTINUE_EXECUTION;
        }
    }
    return EXCEPTION_CONTINUE_SEARCH;
}

static VelaHostState *lookup_host(uint64_t h) {
    if (!h) return NULL;
    lock_global();
    VelaHostState *res = (g_host && g_host->magic == VELA_HOST_MAGIC && g_host->handle_id == h && !g_host->closed) ? g_host : NULL;
    LeaveCriticalSection(&g_host_lock);
    return res;
}

static void free_ev(VelaQueuedEvent *ev) {
    free(ev->origin);
    free(ev->payload);
    memset(ev, 0, sizeof(*ev));
}

static int32_t is_main_thread(const VelaHostState *host) {
    return GetCurrentThreadId() == host->main_thread_id;
}

static int32_t push_ev(VelaHostState *host, int32_t kind, uint64_t wid, uint64_t rid, uint64_t ng, int32_t main_f, const char *orig, const char *pay) {
    EnterCriticalSection(&host->lock);
    if (host->q_count >= VELA_EVENT_QUEUE_CAP) {
        LeaveCriticalSection(&host->lock);
        return VELA_ERR_QUEUE_FULL;
    }
    VelaQueuedEvent *s = &host->queue[host->q_tail];
    s->kind = kind;
    s->window_id = wid;
    s->request_id = rid;
    s->nav_gen = ng;
    s->is_main_frame = main_f;
    s->origin = _strdup(orig ? orig : "");
    s->payload = _strdup(pay ? pay : "");
    host->q_tail = (host->q_tail + 1u) % VELA_EVENT_QUEUE_CAP;
    host->q_count++;
    DWORD tid = host->main_thread_id;
    LeaveCriticalSection(&host->lock);
    PostThreadMessageW(tid, VELA_WM_WAKEUP, 0, 0);
    return VELA_OK;
}

static VelaWinSlot *find_win_locked(VelaHostState *host, uint64_t wid) {
    for (uint32_t i = 0; i < VELA_MAX_WINDOWS; i++) {
        if (host->windows[i].active && host->windows[i].window_id == wid) return &host->windows[i];
    }
    return NULL;
}

static uint64_t add_pending_locked(VelaHostState *host, uint64_t wid, uint64_t ng, int32_t is_res, void *obj) {
    for (uint32_t i = 0; i < VELA_MAX_PENDING_REQS; i++) {
        if (host->pending[i].request_id == 0) {
            uint64_t rid = host->next_request_id++;
            host->pending[i].request_id = rid;
            host->pending[i].window_id = wid;
            host->pending[i].nav_gen = ng;
            host->pending[i].is_resource = is_res;
            host->pending[i].obj_ref = obj;
            return rid;
        }
    }
    return 0;
}

static void *pop_pending(VelaHostState *host, uint64_t rid, int32_t is_res, uint64_t *out_ng, uint64_t *out_wid) {
    EnterCriticalSection(&host->lock);
    for (uint32_t i = 0; i < VELA_MAX_PENDING_REQS; i++) {
        VelaPendingReq *r = &host->pending[i];
        if (r->request_id == rid && r->is_resource == is_res) {
            if (out_ng) {
                VelaWinSlot *slot = find_win_locked(host, r->window_id);
                *out_ng = slot ? slot->nav_gen : 0;
            }
            if (out_wid) *out_wid = r->window_id;
            void *ret = r->obj_ref;
            memset(r, 0, sizeof(*r));
            LeaveCriticalSection(&host->lock);
            return ret;
        }
    }
    LeaveCriticalSection(&host->lock);
    return NULL;
}

static void extract_origin(const std::string &uri, char *buf, size_t cap) {
    size_t pos = uri.find("://");
    if (pos == std::string::npos) {
        snprintf(buf, cap, "%s", uri.c_str());
        return;
    }
    size_t slash = uri.find('/', pos + 3);
    std::string orig = (slash == std::string::npos) ? uri : uri.substr(0, slash);
    if (orig == "https://vela.app") orig = "vela://app";
    snprintf(buf, cap, "%s", orig.c_str());
}

#ifdef VELA_HAS_WEBVIEW2
struct VelaPendingWebRes {
    ICoreWebView2WebResourceRequestedEventArgs *args;
    ICoreWebView2Deferral *deferral;
    ICoreWebView2Environment *env;
};

static void release_pending_res(VelaPendingWebRes *pr) {
    if (!pr) return;
    if (pr->deferral) { pr->deferral->Complete(); pr->deferral->Release(); }
    if (pr->args) pr->args->Release();
    if (pr->env) pr->env->Release();
    delete pr;
}
#endif

static void destroy_slot_locked(VelaHostState *host, VelaWinSlot *slot) {
    if (!slot || !slot->active) return;
    uint64_t wid = slot->window_id;
    slot->active = 0;
    for (uint32_t i = 0; i < VELA_MAX_PENDING_REQS; i++) {
        VelaPendingReq *p = &host->pending[i];
        if (p->request_id != 0 && p->window_id == wid) {
#ifdef VELA_HAS_WEBVIEW2
            if (p->is_resource && p->obj_ref) {
                release_pending_res((VelaPendingWebRes *)p->obj_ref);
            }
#endif
            memset(p, 0, sizeof(*p));
        }
    }
#ifdef VELA_HAS_WEBVIEW2
    if (slot->webview) { slot->webview->Release(); slot->webview = NULL; }
    if (slot->controller) { slot->controller->Close(); slot->controller->Release(); slot->controller = NULL; }
    if (slot->env) { slot->env->Release(); slot->env = NULL; }
#endif
    for (uint32_t ci = 0; ci < 32; ci++) {
        if (host->children[ci].active && host->children[ci].parent_window_id == wid) {
            HWND chw = host->children[ci].child_hwnd;
            host->children[ci].active = 0;
            host->children[ci].child_hwnd = NULL;
            if (chw) DestroyWindow(chw);
        }
    }
    HWND hwnd = slot->hwnd;
    slot->hwnd = NULL;
    if (hwnd) {
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
        DestroyWindow(hwnd);
    }
}

static LRESULT CALLBACK vela_wnd_proc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    VelaWinSlot *slot = (VelaWinSlot *)GetWindowLongPtrW(hwnd, GWLP_USERDATA);
    switch (msg) {
        case WM_CLOSE:
            if (slot && slot->active && slot->host) {
                push_ev(slot->host, VELA_EVENT_WINDOW_CLOSE_REQUESTED, slot->window_id, 0, slot->nav_gen, 1, "", "");
                return 0;
            }
            break;
        case WM_SIZE:
#ifdef VELA_HAS_WEBVIEW2
            if (slot && slot->controller) {
                RECT rc;
                GetClientRect(hwnd, &rc);
                slot->controller->put_Bounds(rc);
            }
#endif
            if (slot && slot->active && slot->host) {
                RECT wr{};
                GetWindowRect(hwnd, &wr);
                char buf[64];
                snprintf(buf, sizeof(buf), "{\"width\":%ld,\"height\":%ld}", (long)(wr.right - wr.left), (long)(wr.bottom - wr.top));
                push_ev(slot->host, VELA_EVENT_WINDOW_RESIZED, slot->window_id, 0, slot->nav_gen, 1, "", buf);
            }
            break;
        case WM_MOVE:
            if (slot && slot->active && slot->host) {
                RECT wr{};
                GetWindowRect(hwnd, &wr);
                char buf[64];
                snprintf(buf, sizeof(buf), "{\"x\":%ld,\"y\":%ld}", (long)wr.left, (long)wr.top);
                push_ev(slot->host, VELA_EVENT_WINDOW_MOVED, slot->window_id, 0, slot->nav_gen, 1, "", buf);
            }
            break;
        case WM_ACTIVATE:
            if (slot && slot->active && slot->host) {
                int32_t evk = (LOWORD(wParam) != WA_INACTIVE) ? VELA_EVENT_WINDOW_FOCUSED : VELA_EVENT_WINDOW_BLURRED;
                push_ev(slot->host, evk, slot->window_id, 0, slot->nav_gen, 1, "", "{}");
            }
            break;
        case WM_HOTKEY:
            if (slot && slot->active && slot->host) {
                char buf[48];
                snprintf(buf, sizeof(buf), "{\"shortcut_id\":%u}", (unsigned)wParam);
                push_ev(slot->host, VELA_EVENT_SHORTCUT, slot->window_id, 0, slot->nav_gen, 1, "", buf);
                return 0;
            }
            break;
        case VELA_WM_TRAY:
            if (slot && slot->active && slot->host && (lParam == WM_LBUTTONUP || lParam == WM_RBUTTONUP)) {
                const char *btn = (lParam == WM_RBUTTONUP) ? "{\"button\":\"right\"}" : "{\"button\":\"left\"}";
                push_ev(slot->host, VELA_EVENT_TRAY_CLICK, slot->window_id, 0, slot->nav_gen, 1, "", btn);
                return 0;
            }
            break;
        case WM_COMMAND:
            if (slot && slot->active && slot->host) {
                uint32_t cmd_id = (uint32_t)LOWORD(wParam);
                if (cmd_id >= 1000u && cmd_id < 2000u && (int32_t)(cmd_id - 1000u) < slot->host->menu_item_count) {
                    const char *id_str = slot->host->menu_item_ids[cmd_id - 1000u];
                    push_ev(slot->host, VELA_EVENT_MENU_CLICK, slot->window_id, 0, slot->nav_gen, 1, "", id_str);
                    return 0;
                }
                if (cmd_id >= 2000u && (int32_t)(cmd_id - 2000u) < slot->host->popup_item_count) {
                    const char *id_str = slot->host->popup_item_ids[cmd_id - 2000u];
                    push_ev(slot->host, VELA_EVENT_MENU_CLICK, slot->window_id, 0, slot->nav_gen, 1, "", id_str);
                    return 0;
                }
            }
            break;
        case WM_DROPFILES:
            if (slot && slot->active && slot->host) {
                HDROP hdrop = (HDROP)wParam;
                UINT cnt = DragQueryFileW(hdrop, 0xFFFFFFFFu, NULL, 0);
                std::string joined;
                wchar_t wpath[MAX_PATH];
                for (UINT di = 0; di < cnt && di < 64u; di++) {
                    if (DragQueryFileW(hdrop, di, wpath, MAX_PATH) > 0) {
                        if (!joined.empty()) joined += "\n";
                        joined += wide_to_utf8(wpath);
                    }
                }
                DragFinish(hdrop);
                if (!joined.empty()) {
                    push_ev(slot->host, VELA_EVENT_FILE_DROP, slot->window_id, 0, slot->nav_gen, 1, "", joined.c_str());
                }
                return 0;
            }
            break;
        default:
            break;
    }
    return DefWindowProcW(hwnd, msg, wParam, lParam);
}

#ifdef VELA_HAS_WEBVIEW2
typedef HRESULT (STDAPICALLTYPE *PFN_CreateCoreWebView2EnvironmentWithOptions)(
    PCWSTR browserExecutableFolder,
    PCWSTR userDataFolder,
    ICoreWebView2EnvironmentOptions *environmentOptions,
    ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler *environmentCreatedHandler);

class VelaNavigationStartingHandler : public ICoreWebView2NavigationStartingEventHandler {
    std::atomic<ULONG> ref_{1};
    VelaWinSlot *slot_;
public:
    explicit VelaNavigationStartingHandler(VelaWinSlot *s) : slot_(s) {}
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_ICoreWebView2NavigationStartingEventHandler) { *ppv = this; AddRef(); return S_OK; }
        *ppv = NULL; return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++ref_; }
    ULONG STDMETHODCALLTYPE Release() override { ULONG r = --ref_; if (r == 0) delete this; return r; }
    HRESULT STDMETHODCALLTYPE Invoke(ICoreWebView2 *, ICoreWebView2NavigationStartingEventArgs *args) override {
        LPWSTR uri_w = NULL;
        if (SUCCEEDED(args->get_Uri(&uri_w)) && uri_w) {
            std::string uri = wide_to_utf8(uri_w);
            CoTaskMemFree(uri_w);
            if (uri.rfind("vela://", 0) != 0 && uri.rfind("https://vela.app/", 0) != 0) {
                args->put_Cancel(TRUE);
            } else if (slot_ && slot_->active && slot_->host) {
                EnterCriticalSection(&slot_->host->lock);
                uint64_t ng = ++slot_->nav_gen;
                uint64_t wid = slot_->window_id;
                LeaveCriticalSection(&slot_->host->lock);
                char orig[256] = "";
                extract_origin(uri, orig, sizeof(orig));
                push_ev(slot_->host, VELA_EVENT_NAV_COMMITTED, wid, 0, ng, 1, orig, "");
            }
        } else {
            args->put_Cancel(TRUE);
        }
        return S_OK;
    }
};

class VelaNavigationCompletedHandler : public ICoreWebView2NavigationCompletedEventHandler {
    std::atomic<ULONG> ref_{1};
    VelaWinSlot *slot_;
public:
    explicit VelaNavigationCompletedHandler(VelaWinSlot *s) : slot_(s) {}
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_ICoreWebView2NavigationCompletedEventHandler) { *ppv = this; AddRef(); return S_OK; }
        *ppv = NULL; return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++ref_; }
    ULONG STDMETHODCALLTYPE Release() override { ULONG r = --ref_; if (r == 0) delete this; return r; }
    HRESULT STDMETHODCALLTYPE Invoke(ICoreWebView2 *, ICoreWebView2NavigationCompletedEventArgs *) override {
        return S_OK;
    }
};

class VelaProcessFailedHandler : public ICoreWebView2ProcessFailedEventHandler {
    std::atomic<ULONG> ref_{1};
    VelaWinSlot *slot_;
public:
    explicit VelaProcessFailedHandler(VelaWinSlot *s) : slot_(s) {}
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_ICoreWebView2ProcessFailedEventHandler) { *ppv = this; AddRef(); return S_OK; }
        *ppv = NULL; return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++ref_; }
    ULONG STDMETHODCALLTYPE Release() override { ULONG r = --ref_; if (r == 0) delete this; return r; }
    HRESULT STDMETHODCALLTYPE Invoke(ICoreWebView2 *, ICoreWebView2ProcessFailedEventArgs *) override {
        if (slot_ && slot_->active && slot_->host) {
            push_ev(slot_->host, VELA_EVENT_RENDERER_CRASHED, slot_->window_id, 0, slot_->nav_gen, 1, "", "renderer crashed");
        }
        return S_OK;
    }
};

class VelaWebMessageHandler : public ICoreWebView2WebMessageReceivedEventHandler {
    std::atomic<ULONG> ref_{1};
    VelaWinSlot *slot_;
public:
    explicit VelaWebMessageHandler(VelaWinSlot *s) : slot_(s) {}
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_ICoreWebView2WebMessageReceivedEventHandler) { *ppv = this; AddRef(); return S_OK; }
        *ppv = NULL; return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++ref_; }
    ULONG STDMETHODCALLTYPE Release() override { ULONG r = --ref_; if (r == 0) delete this; return r; }
    HRESULT STDMETHODCALLTYPE Invoke(ICoreWebView2 *, ICoreWebView2WebMessageReceivedEventArgs *args) override {
        if (!slot_ || !slot_->active || !slot_->host) return S_OK;
        LPWSTR src_w = NULL, msg_w = NULL;
        char orig[256] = "";
        if (SUCCEEDED(args->get_Source(&src_w)) && src_w) {
            extract_origin(wide_to_utf8(src_w), orig, sizeof(orig));
            CoTaskMemFree(src_w);
        }
        std::string payload;
        if (SUCCEEDED(args->TryGetWebMessageAsString(&msg_w)) && msg_w) {
            payload = wide_to_utf8(msg_w);
            CoTaskMemFree(msg_w);
        }
        int32_t main_f = (strncmp(orig, "vela://", 7) == 0 || strcmp(orig, "https://vela.app") == 0) ? 1 : 0;
        EnterCriticalSection(&slot_->host->lock);
        uint64_t wid = slot_->window_id;
        uint64_t ng = slot_->nav_gen;
        uint64_t rid = add_pending_locked(slot_->host, wid, ng, 0, (void *)(uintptr_t)1);
        LeaveCriticalSection(&slot_->host->lock);
        if (rid) {
            push_ev(slot_->host, VELA_EVENT_IPC_MESSAGE, wid, rid, ng, main_f, orig, payload.c_str());
        }
        return S_OK;
    }
};

class VelaWebResourceHandler : public ICoreWebView2WebResourceRequestedEventHandler {
    std::atomic<ULONG> ref_{1};
    VelaWinSlot *slot_;
public:
    explicit VelaWebResourceHandler(VelaWinSlot *s) : slot_(s) {}
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_ICoreWebView2WebResourceRequestedEventHandler) { *ppv = this; AddRef(); return S_OK; }
        *ppv = NULL; return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++ref_; }
    ULONG STDMETHODCALLTYPE Release() override { ULONG r = --ref_; if (r == 0) delete this; return r; }
    HRESULT STDMETHODCALLTYPE Invoke(ICoreWebView2 *, ICoreWebView2WebResourceRequestedEventArgs *args) override {
        if (!slot_ || !slot_->active || !slot_->host || !slot_->env) return S_OK;
        ICoreWebView2WebResourceRequest *req = NULL;
        if (FAILED(args->get_Request(&req)) || !req) return S_OK;
        LPWSTR uri_w = NULL;
        std::string path = "/";
        char orig[256] = "https://vela.app";
        if (SUCCEEDED(req->get_Uri(&uri_w)) && uri_w) {
            std::string uri = wide_to_utf8(uri_w);
            CoTaskMemFree(uri_w);
            extract_origin(uri, orig, sizeof(orig));
            size_t pos = uri.find("://");
            if (pos != std::string::npos) {
                size_t slash = uri.find('/', pos + 3);
                if (slash != std::string::npos) path = uri.substr(slash);
            }
        }
        req->Release();

        ICoreWebView2Deferral *def = NULL;
        if (FAILED(args->GetDeferral(&def)) || !def) return S_OK;
        VelaPendingWebRes *pr = new VelaPendingWebRes{args, def, slot_->env};
        args->AddRef();
        slot_->env->AddRef();

        EnterCriticalSection(&slot_->host->lock);
        uint64_t wid = slot_->window_id;
        uint64_t ng = slot_->nav_gen;
        uint64_t rid = add_pending_locked(slot_->host, wid, ng, 1, pr);
        LeaveCriticalSection(&slot_->host->lock);
        if (!rid) {
            release_pending_res(pr);
            return S_OK;
        }
        if (push_ev(slot_->host, VELA_EVENT_RESOURCE_REQUEST, wid, rid, ng, 1, orig, path.c_str()) != VELA_OK) {
            pop_pending(slot_->host, rid, 1, NULL, NULL);
            release_pending_res(pr);
        }
        return S_OK;
    }
};

class VelaControllerCompletedHandler : public ICoreWebView2CreateCoreWebView2ControllerCompletedHandler {
    std::atomic<ULONG> ref_{1};
    VelaWinSlot *slot_;
    ICoreWebView2Environment *env_;
public:
    VelaControllerCompletedHandler(VelaWinSlot *s, ICoreWebView2Environment *e) : slot_(s), env_(e) { if (env_) env_->AddRef(); }
    ~VelaControllerCompletedHandler() { if (env_) env_->Release(); }
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_ICoreWebView2CreateCoreWebView2ControllerCompletedHandler) { *ppv = this; AddRef(); return S_OK; }
        *ppv = NULL; return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++ref_; }
    ULONG STDMETHODCALLTYPE Release() override { ULONG r = --ref_; if (r == 0) delete this; return r; }
    HRESULT STDMETHODCALLTYPE Invoke(HRESULT res, ICoreWebView2Controller *controller) override {
        if (FAILED(res) || !controller || !slot_ || !slot_->active) return S_OK;
        ICoreWebView2 *wv = NULL;
        if (FAILED(controller->get_CoreWebView2(&wv)) || !wv) return S_OK;

        controller->AddRef();
        slot_->controller = controller;
        slot_->webview = wv;
        if (env_) { env_->AddRef(); slot_->env = env_; }

        RECT rc;
        GetClientRect(slot_->hwnd, &rc);
        controller->put_Bounds(rc);

        EventRegistrationToken tok{};
        auto *ns = new VelaNavigationStartingHandler(slot_);
        wv->add_NavigationStarting(ns, &tok); ns->Release();
        auto *nc = new VelaNavigationCompletedHandler(slot_);
        wv->add_NavigationCompleted(nc, &tok); nc->Release();
        auto *pf = new VelaProcessFailedHandler(slot_);
        wv->add_ProcessFailed(pf, &tok); pf->Release();
        auto *wm = new VelaWebMessageHandler(slot_);
        wv->add_WebMessageReceived(wm, &tok); wm->Release();
        wv->AddWebResourceRequestedFilter(L"https://vela.app/*", COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL);
        auto *wr = new VelaWebResourceHandler(slot_);
        wv->add_WebResourceRequested(wr, &tok); wr->Release();

        if (slot_->pending_url[0]) {
            std::wstring wurl = utf8_to_wide(slot_->pending_url);
            wv->Navigate(wurl.c_str());
        }
        return S_OK;
    }
};

class VelaEnvironmentCompletedHandler : public ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler {
    std::atomic<ULONG> ref_{1};
    VelaWinSlot *slot_;
public:
    explicit VelaEnvironmentCompletedHandler(VelaWinSlot *s) : slot_(s) {}
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler) { *ppv = this; AddRef(); return S_OK; }
        *ppv = NULL; return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++ref_; }
    ULONG STDMETHODCALLTYPE Release() override { ULONG r = --ref_; if (r == 0) delete this; return r; }
    HRESULT STDMETHODCALLTYPE Invoke(HRESULT res, ICoreWebView2Environment *env) override {
        if (FAILED(res) || !env || !slot_ || !slot_->active) return S_OK;
        auto *ch = new VelaControllerCompletedHandler(slot_, env);
        env->CreateCoreWebView2Controller(slot_->hwnd, ch);
        ch->Release();
        return S_OK;
    }
};
#endif

extern "C" {

VELA_API uint32_t vela_platform_abi_version(void) { return VELA_PLATFORM_ABI_VERSION; }

VELA_API uint32_t vela_platform_probe_capabilities_u32(void) {
    return VELA_CAP_CUSTOM_SCHEME | VELA_CAP_SCRIPT_MESSAGE_REPLY | VELA_CAP_CUSTOM_CHROME | VELA_CAP_MULTI_WINDOW | VELA_CAP_HI_DPI;
}

VELA_API int32_t vela_platform_probe_capabilities(uint32_t *out) {
    if (!out) return fail_err(VELA_ERR_INVALID_ARG, "out_flags is NULL");
    *out = vela_platform_probe_capabilities_u32();
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_last_error_code(void) { return g_last_err_code; }
VELA_API const char *vela_last_error_message(void) { return g_last_err_msg; }

VELA_API uint64_t vela_platform_create(uint32_t expected_abi) {
    if (expected_abi != VELA_PLATFORM_ABI_VERSION) {
        fail_err(VELA_ERR_ABI_MISMATCH, "ABI mismatch");
        return 0;
    }
    lock_global();
    if (g_host && !g_host->closed) {
        LeaveCriticalSection(&g_host_lock);
        fail_err(VELA_ERR_INVALID_ARG, "host active");
        return 0;
    }
    if (g_host) {
        DeleteCriticalSection(&g_host->lock);
        free(g_host);
        g_host = NULL;
    }
    g_host = (VelaHostState *)calloc(1, sizeof(VelaHostState));
    if (!g_host) {
        LeaveCriticalSection(&g_host_lock);
        fail_err(VELA_ERR_PLATFORM, "oom");
        return 0;
    }
    HRESULT hr_com = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    g_host->com_inited = (hr_com == S_OK || hr_com == S_FALSE) ? 1 : 0;
    g_host->magic = VELA_HOST_MAGIC;
    g_host->handle_id = g_next_host_id++;
    g_host->next_window_id = 1;
    g_host->next_request_id = 1;
    g_host->next_pty_id = 1;
    g_host->next_child_id = 1;
    g_host->main_thread_id = GetCurrentThreadId();
    g_host->dbg_veh = AddVectoredExceptionHandler(1, vela_win_dbg_print_veh);
    InitializeCriticalSection(&g_host->lock);
    uint64_t id = g_host->handle_id;
    LeaveCriticalSection(&g_host_lock);
    fail_err(VELA_OK, "");
    return id;
}

VELA_API int32_t vela_platform_destroy(uint64_t h) {
    if (!h) return fail_err(VELA_ERR_INVALID_HANDLE, "null host");
    lock_global();
    if (!g_host || g_host->magic != VELA_HOST_MAGIC || g_host->handle_id != h) {
        LeaveCriticalSection(&g_host_lock);
        return fail_err(VELA_ERR_INVALID_HANDLE, "unknown host");
    }
    if (g_host->closed) {
        LeaveCriticalSection(&g_host_lock);
        return fail_err(VELA_OK, "");
    }
    g_host->closed = 1;
    VelaHostState *host = g_host;
    LeaveCriticalSection(&g_host_lock);

    EnterCriticalSection(&host->lock);
    for (uint32_t i = 0; i < VELA_MAX_WINDOWS; i++) destroy_slot_locked(host, &host->windows[i]);
    for (uint32_t pi = 0; pi < VELA_MAX_PTYS; pi++) {
        VelaPtySlot *ps = &host->ptys[pi];
        if (ps->active) {
            if (ps->in_write) CloseHandle(ps->in_write);
            if (ps->out_read) CloseHandle(ps->out_read);
            if (ps->hpc) ClosePseudoConsole(ps->hpc);
            if (ps->h_process) {
                TerminateProcess(ps->h_process, 0);
                CloseHandle(ps->h_process);
            }
            if (ps->h_thread) CloseHandle(ps->h_thread);
            memset(ps, 0, sizeof(*ps));
        }
    }
    while (host->q_count > 0) {
        free_ev(&host->queue[host->q_head]);
        host->q_head = (host->q_head + 1u) % VELA_EVENT_QUEUE_CAP;
        host->q_count--;
    }
    if (host->has_current) {
        free_ev(&host->current_event);
        host->has_current = 0;
    }
    free(host->service_str);
    host->service_str = NULL;
    if (host->tray_active && host->tray_hwnd) {
        NOTIFYICONDATAW nid{};
        nid.cbSize = sizeof(nid);
        nid.hWnd = host->tray_hwnd;
        nid.uID = 1;
        Shell_NotifyIconW(NIM_DELETE, &nid);
        host->tray_active = 0;
        host->tray_hwnd = NULL;
    }
    if (host->app_menu) {
        DestroyMenu(host->app_menu);
        host->app_menu = NULL;
    }
    if (host->instance_mutex) {
        ReleaseMutex(host->instance_mutex);
        CloseHandle(host->instance_mutex);
        host->instance_mutex = NULL;
    }
    if (host->wv2_loader) { FreeLibrary(host->wv2_loader); host->wv2_loader = NULL; }
    if (host->dbg_veh) { RemoveVectoredExceptionHandler(host->dbg_veh); host->dbg_veh = NULL; }
    LeaveCriticalSection(&host->lock);
    if (host->com_inited) { CoUninitialize(); host->com_inited = 0; }
    return fail_err(VELA_OK, "");
}

VELA_API uint64_t vela_window_create(uint64_t h, const char *title, int32_t w, int32_t ht, uint32_t flags) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return 0; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return 0; }
    if (w <= 0 || ht <= 0) { fail_err(VELA_ERR_INVALID_ARG, "dimensions <= 0"); return 0; }

#ifdef VELA_HAS_WEBVIEW2
    if (!host->wv2_loader) host->wv2_loader = LoadLibraryW(L"WebView2Loader.dll");
    PFN_CreateCoreWebView2EnvironmentWithOptions pfn_create_env =
        host->wv2_loader ? (PFN_CreateCoreWebView2EnvironmentWithOptions)GetProcAddress(host->wv2_loader, "CreateCoreWebView2EnvironmentWithOptions") : NULL;
    if (!pfn_create_env) {
        fail_err(VELA_ERR_UNSUPPORTED, "WebView2Loader.dll / WebView2 Runtime unavailable");
        return 0;
    }

    static const wchar_t *kClass = L"VelaWindowClass";
    WNDCLASSEXW wc{};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = vela_wnd_proc;
    wc.hInstance = GetModuleHandleW(NULL);
    wc.lpszClassName = kClass;
    RegisterClassExW(&wc);

    EnterCriticalSection(&host->lock);
    VelaWinSlot *slot = NULL;
    for (uint32_t i = 0; i < VELA_MAX_WINDOWS; i++) {
        if (!host->windows[i].active) { slot = &host->windows[i]; break; }
    }
    if (!slot) { LeaveCriticalSection(&host->lock); fail_err(VELA_ERR_PLATFORM, "max windows"); return 0; }
    uint64_t wid = host->next_window_id++;
    memset(slot, 0, sizeof(*slot));
    slot->window_id = wid;
    slot->nav_gen = 1;
    slot->active = 1;
    slot->host = host;
    LeaveCriticalSection(&host->lock);

    DWORD style = (flags & VELA_WIN_CUSTOM_CHROME) ? WS_POPUP : WS_OVERLAPPEDWINDOW;
    if (!(flags & VELA_WIN_RESIZABLE) && style == WS_OVERLAPPEDWINDOW) style &= ~(WS_THICKFRAME | WS_MAXIMIZEBOX);
    std::wstring wtitle = utf8_to_wide(title ? title : "Vela");
    HWND hwnd = CreateWindowExW(0, kClass, wtitle.c_str(), style, CW_USEDEFAULT, CW_USEDEFAULT, w, ht, NULL, NULL, wc.hInstance, NULL);
    if (!hwnd) { slot->active = 0; fail_err(VELA_ERR_PLATFORM, "CreateWindowExW failed"); return 0; }
    SetWindowLongPtrW(hwnd, GWLP_USERDATA, (LONG_PTR)slot);
    slot->hwnd = hwnd;
    if (!(flags & VELA_WIN_HIDDEN)) ShowWindow(hwnd, SW_SHOW);

    auto *eh = new VelaEnvironmentCompletedHandler(slot);
    wchar_t udf_buf[MAX_PATH] = {0};
    PCWSTR udf_ptr = NULL;
    if (flags & VELA_WIN_EPHEMERAL_PROFILE) {
        DWORD tlen = GetTempPathW(MAX_PATH, udf_buf);
        if (tlen > 0 && tlen + 48 < MAX_PATH) {
            swprintf(udf_buf + tlen, MAX_PATH - tlen, L"vela_wv2_%lu_%llu", (unsigned long)GetCurrentProcessId(), (unsigned long long)wid);
            udf_ptr = udf_buf;
        }
    }
    HRESULT hr = pfn_create_env(NULL, udf_ptr, NULL, eh);
    eh->Release();
    if (FAILED(hr)) {
        EnterCriticalSection(&host->lock);
        destroy_slot_locked(host, slot);
        LeaveCriticalSection(&host->lock);
        char emsg[128];
        snprintf(emsg, sizeof(emsg), "CreateCoreWebView2EnvironmentWithOptions failed hr=0x%08lx", (unsigned long)hr);
        if (hr == HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND)) {
            fail_err(VELA_ERR_UNSUPPORTED, emsg);
        } else {
            fail_err(VELA_ERR_PLATFORM, emsg);
        }
        return 0;
    }
    fail_err(VELA_OK, "");
    return wid;
#else
    (void)title; (void)flags;
    fail_err(VELA_ERR_UNSUPPORTED, "built without VELA_HAS_WEBVIEW2");
    return 0;
#endif
}

VELA_API int32_t vela_window_destroy(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread");
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    if (!s) { LeaveCriticalSection(&host->lock); return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window"); }
    destroy_slot_locked(host, s);
    LeaveCriticalSection(&host->lock);
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_window_set_title(uint64_t h, uint64_t wid, const char *title) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (!title) return VELA_ERR_INVALID_ARG;
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    HWND hwnd = s ? s->hwnd : NULL;
    LeaveCriticalSection(&host->lock);
    if (!hwnd) return VELA_ERR_INVALID_HANDLE;
    SetWindowTextW(hwnd, utf8_to_wide(title).c_str());
    return VELA_OK;
}

VELA_API int32_t vela_window_set_bounds(uint64_t h, uint64_t wid, int32_t x, int32_t y, int32_t w, int32_t ht) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (w <= 0 || ht <= 0) return VELA_ERR_INVALID_ARG;
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    HWND hwnd = s ? s->hwnd : NULL;
    LeaveCriticalSection(&host->lock);
    if (!hwnd) return VELA_ERR_INVALID_HANDLE;
    SetWindowPos(hwnd, NULL, x, y, w, ht, SWP_NOZORDER | SWP_NOACTIVATE);
    return VELA_OK;
}

VELA_API uint64_t vela_window_nav_generation(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return 0;
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    uint64_t ng = s ? s->nav_gen : 0;
    LeaveCriticalSection(&host->lock);
    return ng;
}

VELA_API int32_t vela_webview_load_url(uint64_t h, uint64_t wid, const char *url) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (!url) return VELA_ERR_INVALID_ARG;
#ifdef VELA_HAS_WEBVIEW2
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    if (!s) { LeaveCriticalSection(&host->lock); return VELA_ERR_INVALID_HANDLE; }
    std::string mapped = url;
    if (mapped.rfind("vela://app/", 0) == 0) mapped = "https://vela.app/" + mapped.substr(11);
    else if (mapped == "vela://app") mapped = "https://vela.app/index.html";
    else if (mapped.rfind("vela://", 0) == 0) mapped = "https://vela.app/" + mapped.substr(7);
    snprintf(s->pending_url, sizeof(s->pending_url), "%s", mapped.c_str());
    ICoreWebView2 *wv = s->webview;
    LeaveCriticalSection(&host->lock);
    if (wv) wv->Navigate(utf8_to_wide(mapped.c_str()).c_str());
    return VELA_OK;
#else
    (void)wid;
    return fail_err(VELA_ERR_UNSUPPORTED, "built without VELA_HAS_WEBVIEW2");
#endif
}

VELA_API int32_t vela_webview_eval_bridge_event(uint64_t h, uint64_t wid, uint64_t expected_ng, const char *json) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (!json) return VELA_ERR_INVALID_ARG;
#ifdef VELA_HAS_WEBVIEW2
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    if (!s) { LeaveCriticalSection(&host->lock); return VELA_ERR_INVALID_HANDLE; }
    if (s->nav_gen != expected_ng) { LeaveCriticalSection(&host->lock); return VELA_ERR_STALE_GENERATION; }
    ICoreWebView2 *wv = s->webview;
    LeaveCriticalSection(&host->lock);
    if (!wv) return VELA_ERR_INVALID_HANDLE;
    wv->PostWebMessageAsString(utf8_to_wide(json).c_str());
    return VELA_OK;
#else
    (void)wid; (void)expected_ng;
    return fail_err(VELA_ERR_UNSUPPORTED, "built without VELA_HAS_WEBVIEW2");
#endif
}

VELA_API int32_t vela_webview_message_reply(uint64_t h, uint64_t rid, uint64_t expected_ng, const char *reply) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (!reply) return VELA_ERR_INVALID_ARG;
#ifdef VELA_HAS_WEBVIEW2
    uint64_t cur_ng = 0, wid = 0;
    void *tok = pop_pending(host, rid, 0, &cur_ng, &wid);
    if (!tok) return VELA_ERR_INVALID_HANDLE;
    if (cur_ng != expected_ng) return VELA_ERR_STALE_GENERATION;
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    ICoreWebView2 *wv = s ? s->webview : NULL;
    LeaveCriticalSection(&host->lock);
    if (!wv) return VELA_ERR_INVALID_HANDLE;
    wv->PostWebMessageAsString(utf8_to_wide(reply).c_str());
    return VELA_OK;
#else
    (void)rid; (void)expected_ng;
    return fail_err(VELA_ERR_UNSUPPORTED, "built without VELA_HAS_WEBVIEW2");
#endif
}

VELA_API int32_t vela_webview_resource_reply(uint64_t h, uint64_t rid, int32_t status, const char *mime, const char *csp, const uint8_t *body, uint64_t len) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
#ifdef VELA_HAS_WEBVIEW2
    VelaPendingWebRes *pr = (VelaPendingWebRes *)pop_pending(host, rid, 1, NULL, NULL);
    if (!pr) return VELA_ERR_INVALID_HANDLE;
    IStream *stream = SHCreateMemStream(body, (UINT)len);
    std::string headers = "Content-Type: " + std::string(mime ? mime : "application/octet-stream") + "\r\nCache-Control: no-store";
    if (csp && csp[0]) headers += "\r\nContent-Security-Policy: " + std::string(csp);
    ICoreWebView2WebResourceResponse *resp = NULL;
    HRESULT hr = pr->env->CreateWebResourceResponse(stream, status > 0 ? status : 200, L"OK", utf8_to_wide(headers.c_str()).c_str(), &resp);
    if (SUCCEEDED(hr) && resp) {
        pr->args->put_Response(resp);
        resp->Release();
    }
    if (stream) stream->Release();
    release_pending_res(pr);
    return SUCCEEDED(hr) ? VELA_OK : fail_err(VELA_ERR_PLATFORM, "CreateWebResourceResponse failed");
#else
    (void)rid; (void)status; (void)mime; (void)csp; (void)body; (void)len;
    return fail_err(VELA_ERR_UNSUPPORTED, "built without VELA_HAS_WEBVIEW2");
#endif
}

VELA_API int32_t vela_webview_resource_reply_file(uint64_t h, uint64_t rid, int32_t status, const char *mime, const char *csp, const char *path) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (!path) return VELA_ERR_INVALID_ARG;
    FILE *f = fopen(path, "rb");
    if (!f) {
        static const uint8_t nf[] = "Not Found";
        return vela_webview_resource_reply(h, rid, 404, "text/plain; charset=utf-8", csp, nf, sizeof(nf) - 1);
    }
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    uint8_t *buf = (sz > 0) ? (uint8_t *)malloc((size_t)sz) : NULL;
    size_t got = (buf && sz > 0) ? fread(buf, 1, (size_t)sz, f) : 0;
    fclose(f);
    int32_t rc = vela_webview_resource_reply(h, rid, status, mime, csp, buf, (uint64_t)got);
    free(buf);
    return rc;
}

VELA_API int32_t vela_webview_snapshot_png(uint64_t h, uint64_t wid, const char *png_path) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!png_path || !png_path[0]) return fail_err(VELA_ERR_INVALID_ARG, "png_path required");
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
#ifdef VELA_HAS_WEBVIEW2
    ICoreWebView2 *wv = s ? s->webview : NULL;
#endif
    LeaveCriticalSection(&host->lock);
    if (!s) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
#ifdef VELA_HAS_WEBVIEW2
    if (!wv) return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 view not yet initialized");
    IStream *stream = NULL;
    std::wstring wp = utf8_to_wide(png_path);
    HRESULT hr = SHCreateStreamOnFileEx(wp.c_str(), STGM_CREATE | STGM_WRITE | STGM_SHARE_DENY_WRITE, FILE_ATTRIBUTE_NORMAL, TRUE, NULL, &stream);
    if (FAILED(hr) || !stream) return fail_err(VELA_ERR_PLATFORM, "SHCreateStreamOnFileEx failed");
    class SnapCb : public ICoreWebView2CapturePreviewCompletedHandler {
        std::atomic<ULONG> ref_{1};
        IStream *st_;
    public:
        explicit SnapCb(IStream *st) : st_(st) {}
        HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
            if (!ppv) return E_POINTER;
            if (riid == IID_IUnknown || riid == IID_ICoreWebView2CapturePreviewCompletedHandler) { *ppv = this; AddRef(); return S_OK; }
            *ppv = NULL; return E_NOINTERFACE;
        }
        ULONG STDMETHODCALLTYPE AddRef() override { return ++ref_; }
        ULONG STDMETHODCALLTYPE Release() override { ULONG r = --ref_; if (r == 0) { if (st_) st_->Release(); delete this; } return r; }
        HRESULT STDMETHODCALLTYPE Invoke(HRESULT) override { return S_OK; }
    };
    SnapCb *cb = new SnapCb(stream);
    hr = wv->CapturePreview(COREWEBVIEW2_CAPTURE_PREVIEW_IMAGE_FORMAT_PNG, stream, cb);
    cb->Release();
    if (FAILED(hr)) return fail_err(VELA_ERR_PLATFORM, "CapturePreview failed");
    return fail_err(VELA_OK, "");
#else
    return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 headers unavailable");
#endif
}

VELA_API int32_t vela_platform_wake(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    PostThreadMessageW(host->main_thread_id, VELA_WM_WAKEUP, 0, 0);
    return VELA_OK;
}

VELA_API int32_t vela_platform_pump_once(uint64_t h, int32_t timeout_ms) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (timeout_ms > 0) MsgWaitForMultipleObjects(0, NULL, FALSE, (DWORD)timeout_ms, QS_ALLINPUT);
    MSG msg;
    while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) {
        if (msg.message != VELA_WM_WAKEUP) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
    return VELA_OK;
}

VELA_API int32_t vela_platform_poll_event(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) return 0;
    EnterCriticalSection(&host->lock);
    if (host->has_current) { free_ev(&host->current_event); host->has_current = 0; }
    if (host->q_count == 0) { LeaveCriticalSection(&host->lock); return 0; }
    host->current_event = host->queue[host->q_head];
    memset(&host->queue[host->q_head], 0, sizeof(VelaQueuedEvent));
    host->q_head = (host->q_head + 1u) % VELA_EVENT_QUEUE_CAP;
    host->q_count--;
    host->has_current = 1;
    LeaveCriticalSection(&host->lock);
    return 1;
}

VELA_API int32_t vela_event_kind(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current) ? s->current_event.kind : VELA_EVENT_NONE; }
VELA_API uint64_t vela_event_window_id(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current) ? s->current_event.window_id : 0; }
VELA_API uint64_t vela_event_request_id(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current) ? s->current_event.request_id : 0; }
VELA_API uint64_t vela_event_nav_gen(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current) ? s->current_event.nav_gen : 0; }
VELA_API int32_t vela_event_is_main_frame(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current) ? s->current_event.is_main_frame : 0; }
VELA_API const char *vela_event_origin(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current && s->current_event.origin) ? s->current_event.origin : ""; }
VELA_API const char *vela_event_payload(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current && s->current_event.payload) ? s->current_event.payload : ""; }

VELA_API int32_t vela_event_ack(uint64_t h) {
    VelaHostState *s = lookup_host(h);
    if (!s) return VELA_ERR_INVALID_HANDLE;
    EnterCriticalSection(&s->lock);
    if (s->has_current) { free_ev(&s->current_event); s->has_current = 0; }
    LeaveCriticalSection(&s->lock);
    return VELA_OK;
}

static const char *set_win_service_str(VelaHostState *host, const char *s);

static HWND first_active_hwnd(VelaHostState *host) {
    EnterCriticalSection(&host->lock);
    HWND hwnd = NULL;
    for (uint32_t i = 0; i < VELA_MAX_WINDOWS; i++) {
        if (host->windows[i].active && host->windows[i].hwnd) {
            hwnd = host->windows[i].hwnd;
            break;
        }
    }
    LeaveCriticalSection(&host->lock);
    return hwnd;
}

VELA_API const char *vela_clipboard_get_text(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    if (!OpenClipboard(first_active_hwnd(host))) {
        fail_err(VELA_ERR_PLATFORM, "OpenClipboard failed");
        return "";
    }
    std::string utf8;
    HANDLE hdata = GetClipboardData(CF_UNICODETEXT);
    if (hdata) {
        const wchar_t *wptr = (const wchar_t *)GlobalLock(hdata);
        if (wptr) {
            utf8 = wide_to_utf8(wptr);
            GlobalUnlock(hdata);
        }
    }
    CloseClipboard();
    fail_err(VELA_OK, "");
    return set_win_service_str(host, utf8.c_str());
}

VELA_API int32_t vela_clipboard_set_text(uint64_t h, const char *utf8_text) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!utf8_text) return fail_err(VELA_ERR_INVALID_ARG, "utf8_text NULL");
    std::wstring wtext = utf8_to_wide(utf8_text);
    size_t bytes = (wtext.size() + 1) * sizeof(wchar_t);
    HGLOBAL hmem = GlobalAlloc(GMEM_MOVEABLE, bytes);
    if (!hmem) return fail_err(VELA_ERR_PLATFORM, "GlobalAlloc failed");
    void *dst = GlobalLock(hmem);
    if (!dst) { GlobalFree(hmem); return fail_err(VELA_ERR_PLATFORM, "GlobalLock failed"); }
    memcpy(dst, wtext.c_str(), bytes);
    GlobalUnlock(hmem);
    if (!OpenClipboard(first_active_hwnd(host))) {
        GlobalFree(hmem);
        return fail_err(VELA_ERR_PLATFORM, "OpenClipboard failed");
    }
    EmptyClipboard();
    if (!SetClipboardData(CF_UNICODETEXT, hmem)) {
        CloseClipboard();
        GlobalFree(hmem);
        return fail_err(VELA_ERR_PLATFORM, "SetClipboardData failed");
    }
    CloseClipboard();
    return fail_err(VELA_OK, "");
}

VELA_API const char *vela_dialog_open_file(uint64_t h, const char *title, int32_t multiple) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    wchar_t buf[4096];
    buf[0] = L'\0';
    std::wstring wtitle = utf8_to_wide(title ? title : "Open File");
    OPENFILENAMEW ofn{};
    ofn.lStructSize = sizeof(ofn);
    ofn.hwndOwner = first_active_hwnd(host);
    ofn.lpstrFile = buf;
    ofn.nMaxFile = (DWORD)(sizeof(buf) / sizeof(buf[0]));
    ofn.lpstrTitle = wtitle.c_str();
    ofn.Flags = OFN_EXPLORER | OFN_FILEMUSTEXIST | OFN_NOCHANGEDIR | (multiple ? OFN_ALLOWMULTISELECT : 0);
    if (!GetOpenFileNameW(&ofn)) {
        fail_err(VELA_OK, "");
        return "";
    }
    std::string out;
    if (multiple && buf[0] != L'\0') {
        size_t first_len = wcslen(buf);
        if (buf[first_len + 1] != L'\0') {
            std::string dir = wide_to_utf8(buf);
            const wchar_t *cur = buf + first_len + 1;
            while (*cur != L'\0') {
                if (!out.empty()) out += "\n";
                out += dir + "\\" + wide_to_utf8(cur);
                cur += wcslen(cur) + 1;
            }
        } else {
            out = wide_to_utf8(buf);
        }
    } else {
        out = wide_to_utf8(buf);
    }
    fail_err(VELA_OK, "");
    return set_win_service_str(host, out.c_str());
}

VELA_API const char *vela_dialog_open_folder(uint64_t h, const char *title) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    IFileOpenDialog *pfd = NULL;
    HRESULT hr = CoCreateInstance(CLSID_FileOpenDialog, NULL, CLSCTX_ALL, IID_IFileOpenDialog, (void **)&pfd);
    if (FAILED(hr) || !pfd) {
        fail_err(VELA_ERR_PLATFORM, "CoCreateInstance(FileOpenDialog) failed");
        return "";
    }
    DWORD opts = 0;
    pfd->GetOptions(&opts);
    pfd->SetOptions(opts | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_NOCHANGEDIR);
    if (title && title[0]) {
        std::wstring wt = utf8_to_wide(title);
        pfd->SetTitle(wt.c_str());
    }
    std::string out;
    if (SUCCEEDED(pfd->Show(first_active_hwnd(host)))) {
        IShellItem *psi = NULL;
        if (SUCCEEDED(pfd->GetResult(&psi)) && psi) {
            LPWSTR wpath = NULL;
            if (SUCCEEDED(psi->GetDisplayName(SIGDN_FILESYSPATH, &wpath)) && wpath) {
                out = wide_to_utf8(wpath);
                CoTaskMemFree(wpath);
            }
            psi->Release();
        }
    }
    pfd->Release();
    fail_err(VELA_OK, "");
    return set_win_service_str(host, out.c_str());
}

VELA_API const char *vela_dialog_save_file(uint64_t h, const char *title, const char *default_name) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    wchar_t buf[4096];
    buf[0] = L'\0';
    if (default_name && default_name[0]) {
        std::wstring defw = utf8_to_wide(default_name);
        size_t n = defw.size();
        size_t cap = (sizeof(buf) / sizeof(buf[0])) - 1;
        if (n > cap) n = cap;
        memcpy(buf, defw.c_str(), n * sizeof(wchar_t));
        buf[n] = L'\0';
    }
    std::wstring wtitle = utf8_to_wide(title ? title : "Save File");
    OPENFILENAMEW ofn{};
    ofn.lStructSize = sizeof(ofn);
    ofn.hwndOwner = first_active_hwnd(host);
    ofn.lpstrFile = buf;
    ofn.nMaxFile = (DWORD)(sizeof(buf) / sizeof(buf[0]));
    ofn.lpstrTitle = wtitle.c_str();
    ofn.Flags = OFN_EXPLORER | OFN_OVERWRITEPROMPT | OFN_NOCHANGEDIR;
    if (!GetSaveFileNameW(&ofn)) {
        fail_err(VELA_OK, "");
        return "";
    }
    std::string out = wide_to_utf8(buf);
    fail_err(VELA_OK, "");
    return set_win_service_str(host, out.c_str());
}

VELA_API int32_t vela_dialog_message_box(uint64_t h, const char *title, const char *body, const char *kind) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    std::wstring wt = utf8_to_wide(title ? title : "Vela");
    std::wstring wb = utf8_to_wide(body ? body : "");
    UINT utype = MB_OK;
    if (kind && strcmp(kind, "warning") == 0) utype |= MB_ICONWARNING;
    else if (kind && strcmp(kind, "error") == 0) utype |= MB_ICONERROR;
    else utype |= MB_ICONINFORMATION;
    MessageBoxW(first_active_hwnd(host), wb.c_str(), wt.c_str(), utype);
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_window_set_state(uint64_t h, uint64_t wid, int32_t state_op) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (state_op < VELA_WIN_OP_MINIMIZE || state_op > VELA_WIN_OP_ALWAYS_ON_TOP_OFF) {
        return fail_err(VELA_ERR_INVALID_ARG, "invalid window state_op");
    }
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    HWND hwnd = s ? s->hwnd : NULL;
    LeaveCriticalSection(&host->lock);
    if (!hwnd) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
    switch (state_op) {
        case VELA_WIN_OP_MINIMIZE: ShowWindow(hwnd, SW_MINIMIZE); break;
        case VELA_WIN_OP_MAXIMIZE: ShowWindow(hwnd, SW_MAXIMIZE); break;
        case VELA_WIN_OP_RESTORE: ShowWindow(hwnd, SW_RESTORE); break;
        case VELA_WIN_OP_FULLSCREEN_ENTER: ShowWindow(hwnd, SW_MAXIMIZE); break;
        case VELA_WIN_OP_FULLSCREEN_EXIT: ShowWindow(hwnd, SW_RESTORE); break;
        case VELA_WIN_OP_FOCUS: SetForegroundWindow(hwnd); break;
        case VELA_WIN_OP_ALWAYS_ON_TOP_ON: SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE); break;
        case VELA_WIN_OP_ALWAYS_ON_TOP_OFF: SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE); break;
        default: return fail_err(VELA_ERR_INVALID_ARG, "invalid state_op");
    }
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_window_set_effect(uint64_t h, uint64_t wid, int32_t effect_kind) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    HWND hwnd = s ? s->hwnd : NULL;
    LeaveCriticalSection(&host->lock);
    if (!s || !hwnd) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
    if (effect_kind < VELA_EFFECT_NONE || effect_kind > VELA_EFFECT_ACRYLIC) {
        return fail_err(VELA_ERR_INVALID_ARG, "unknown effect_kind");
    }
    int val = 1; /* DWMSBT_DISABLE */
    if (effect_kind == VELA_EFFECT_MICA) val = 2;
    else if (effect_kind == VELA_EFFECT_ACRYLIC) val = 3;
    else if (effect_kind == VELA_EFFECT_VIBRANCY_SIDEBAR || effect_kind == VELA_EFFECT_VIBRANCY_HUD) {
        return fail_err(VELA_ERR_UNSUPPORTED, "macOS vibrancy unsupported on Windows; use MICA/ACRYLIC");
    }
    HRESULT hr = DwmSetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, &val, sizeof(val));
    if (FAILED(hr)) {
        return fail_err(VELA_ERR_UNSUPPORTED, "DWM system backdrop unsupported on this Windows build");
    }
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_platform_system_theme(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return -VELA_ERR_INVALID_HANDLE; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return -VELA_ERR_NOT_MAIN_THREAD; }
    typedef LONG (WINAPI *PFN_RegGetValueW)(HKEY, LPCWSTR, LPCWSTR, DWORD, LPDWORD, PVOID, LPDWORD);
    HMODULE adv = GetModuleHandleW(L"Advapi32.dll");
    if (!adv) adv = LoadLibraryW(L"Advapi32.dll");
    PFN_RegGetValueW pReg = adv ? (PFN_RegGetValueW)GetProcAddress(adv, "RegGetValueW") : NULL;
    DWORD light = 1;
    DWORD sz = sizeof(DWORD);
    if (pReg) {
        pReg(HKEY_CURRENT_USER, L"Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize", L"AppsUseLightTheme", 0x00000010u, NULL, &light, &sz);
    }
    fail_err(VELA_OK, "");
    return (light == 0) ? 1 : 0;
}

VELA_API int32_t vela_webview_set_zoom(uint64_t h, uint64_t wid, int32_t zoom_pct) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (zoom_pct < 25 || zoom_pct > 500) {
        return fail_err(VELA_ERR_INVALID_ARG, "zoom_pct must be between 25 and 500");
    }
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    HWND hwnd = s ? s->hwnd : NULL;
#ifdef VELA_HAS_WEBVIEW2
    ICoreWebView2Controller *ctrl = s ? s->controller : NULL;
#endif
    LeaveCriticalSection(&host->lock);
    if (!hwnd) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
#ifdef VELA_HAS_WEBVIEW2
    if (!ctrl) return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 controller not yet initialized");
    ctrl->put_ZoomFactor((double)zoom_pct / 100.0);
    return fail_err(VELA_OK, "");
#else
    return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 headers unavailable");
#endif
}

VELA_API int32_t vela_webview_nav_action(uint64_t h, uint64_t wid, int32_t action) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (action < VELA_WEBVIEW_NAV_RELOAD || action > VELA_WEBVIEW_NAV_STOP) {
        return fail_err(VELA_ERR_INVALID_ARG, "invalid webview nav action");
    }
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    HWND hwnd = s ? s->hwnd : NULL;
#ifdef VELA_HAS_WEBVIEW2
    ICoreWebView2 *wv = s ? s->webview : NULL;
#endif
    LeaveCriticalSection(&host->lock);
    if (!hwnd) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
#ifdef VELA_HAS_WEBVIEW2
    if (!wv) return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 view not yet initialized");
    BOOL can = FALSE;
    switch (action) {
        case VELA_WEBVIEW_NAV_RELOAD: wv->Reload(); break;
        case VELA_WEBVIEW_NAV_BACK:
            if (SUCCEEDED(wv->get_CanGoBack(&can)) && can) wv->GoBack();
            break;
        case VELA_WEBVIEW_NAV_FORWARD:
            if (SUCCEEDED(wv->get_CanGoForward(&can)) && can) wv->GoForward();
            break;
        case VELA_WEBVIEW_NAV_STOP: wv->Stop(); break;
        default: return fail_err(VELA_ERR_INVALID_ARG, "invalid webview nav action");
    }
    return fail_err(VELA_OK, "");
#else
    return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 headers unavailable");
#endif
}

static const char *set_win_service_str(VelaHostState *host, const char *s) {
    EnterCriticalSection(&host->lock);
    free(host->service_str);
    host->service_str = _strdup(s ? s : "");
    const char *res = host->service_str ? host->service_str : "";
    LeaveCriticalSection(&host->lock);
    return res;
}

VELA_API int32_t vela_webview_clear_data(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
#ifdef VELA_HAS_WEBVIEW2
    ICoreWebView2 *wv = s ? s->webview : NULL;
#endif
    LeaveCriticalSection(&host->lock);
    if (!s) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
#ifdef VELA_HAS_WEBVIEW2
    if (!wv) return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 view not yet initialized");
    ICoreWebView2_13 *wv13 = NULL;
    if (FAILED(wv->QueryInterface(IID_PPV_ARGS(&wv13))) || !wv13) {
        return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 runtime lacks ICoreWebView2_13 profile API");
    }
    ICoreWebView2Profile *prof = NULL;
    ICoreWebView2Profile2 *prof2 = NULL;
    HRESULT hr = wv13->get_Profile(&prof);
    if (SUCCEEDED(hr) && prof) {
        hr = prof->QueryInterface(IID_PPV_ARGS(&prof2));
        if (SUCCEEDED(hr) && prof2) {
            hr = prof2->ClearBrowsingDataAll(NULL);
            prof2->Release();
        }
        prof->Release();
    }
    wv13->Release();
    if (FAILED(hr)) return fail_err(VELA_ERR_UNSUPPORTED, "ClearBrowsingDataAll unsupported on WebView2 profile");
    return fail_err(VELA_OK, "");
#else
    return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 headers unavailable");
#endif
}

VELA_API int32_t vela_webview_print_pdf(uint64_t h, uint64_t wid, const char *pdf_path) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!pdf_path || !pdf_path[0]) return fail_err(VELA_ERR_INVALID_ARG, "pdf_path required");
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
#ifdef VELA_HAS_WEBVIEW2
    ICoreWebView2 *wv = s ? s->webview : NULL;
#endif
    LeaveCriticalSection(&host->lock);
    if (!s) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
#ifdef VELA_HAS_WEBVIEW2
    if (!wv) return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 view not yet initialized");
    ICoreWebView2_7 *wv7 = NULL;
    if (FAILED(wv->QueryInterface(IID_PPV_ARGS(&wv7))) || !wv7) {
        return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 runtime lacks ICoreWebView2_7 PrintToPdf");
    }
    class PdfCb : public ICoreWebView2PrintToPdfCompletedHandler {
        std::atomic<ULONG> ref_{1};
    public:
        HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
            if (!ppv) return E_POINTER;
            if (riid == IID_IUnknown || riid == IID_ICoreWebView2PrintToPdfCompletedHandler) { *ppv = this; AddRef(); return S_OK; }
            *ppv = NULL; return E_NOINTERFACE;
        }
        ULONG STDMETHODCALLTYPE AddRef() override { return ++ref_; }
        ULONG STDMETHODCALLTYPE Release() override { ULONG r = --ref_; if (r == 0) delete this; return r; }
        HRESULT STDMETHODCALLTYPE Invoke(HRESULT, BOOL) override { return S_OK; }
    };
    PdfCb *cb = new PdfCb();
    HRESULT hr = wv7->PrintToPdf(utf8_to_wide(pdf_path).c_str(), NULL, cb);
    cb->Release();
    wv7->Release();
    if (FAILED(hr)) return fail_err(VELA_ERR_PLATFORM, "PrintToPdf failed");
    return fail_err(VELA_OK, "");
#else
    return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 headers unavailable");
#endif
}

VELA_API int32_t vela_window_set_drag_drop(uint64_t h, uint64_t wid, int32_t enabled) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    HWND hwnd = s ? s->hwnd : NULL;
    LeaveCriticalSection(&host->lock);
    if (!hwnd) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
    DragAcceptFiles(hwnd, enabled ? TRUE : FALSE);
    return fail_err(VELA_OK, "");
}

VELA_API const char *vela_screen_get_monitors_json(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return "[]"; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return "[]"; }
    int w = GetSystemMetrics(SM_CXSCREEN);
    int ht = GetSystemMetrics(SM_CYSCREEN);
    char buf[192];
    snprintf(buf, sizeof(buf), "[{\"id\":0,\"name\":\"Primary\",\"x\":0,\"y\":0,\"width\":%d,\"height\":%d,\"scale_pct\":100,\"primary\":true}]", w, ht);
    fail_err(VELA_OK, "");
    return set_win_service_str(host, buf);
}

VELA_API const char *vela_screen_cursor_pos_json(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return "{\"x\":0,\"y\":0}"; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return "{\"x\":0,\"y\":0}"; }
    POINT pt = {0, 0};
    GetCursorPos(&pt);
    char buf[64];
    snprintf(buf, sizeof(buf), "{\"x\":%ld,\"y\":%ld}", (long)pt.x, (long)pt.y);
    fail_err(VELA_OK, "");
    return set_win_service_str(host, buf);
}

VELA_API int32_t vela_menu_set_app_menu(uint64_t h, const char *items_spec) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!items_spec) return fail_err(VELA_ERR_INVALID_ARG, "items_spec NULL");

    HMENU menubar = CreateMenu();
    HMENU popup = CreatePopupMenu();
    if (!menubar || !popup) {
        if (menubar) DestroyMenu(menubar);
        if (popup) DestroyMenu(popup);
        return fail_err(VELA_ERR_PLATFORM, "CreateMenu failed");
    }

    host->menu_item_count = 0;
    const char *p = items_spec;
    while (*p && host->menu_item_count < 64) {
        const char *nl = strchr(p, '\n');
        size_t len = nl ? (size_t)(nl - p) : strlen(p);
        if (len > 0) {
            std::string line(p, len);
            size_t tab = line.find('\t');
            if (tab != std::string::npos && tab > 0) {
                std::string mid = line.substr(0, tab);
                std::string mlabel = line.substr(tab + 1);
                if (mlabel == "---") {
                    AppendMenuW(popup, MF_SEPARATOR, 0, NULL);
                } else {
                    int32_t idx = host->menu_item_count++;
                    snprintf(host->menu_item_ids[idx], sizeof(host->menu_item_ids[idx]), "%s", mid.c_str());
                    std::wstring wlabel = utf8_to_wide(mlabel.c_str());
                    AppendMenuW(popup, MF_STRING, (UINT_PTR)(1000 + idx), wlabel.c_str());
                }
            }
        }
        if (!nl) break;
        p = nl + 1;
    }
    AppendMenuW(menubar, MF_POPUP, (UINT_PTR)popup, L"App");

    HWND hwnd = first_active_hwnd(host);
    if (hwnd) SetMenu(hwnd, menubar);
    if (host->app_menu) DestroyMenu(host->app_menu);
    host->app_menu = menubar;
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_tray_set(uint64_t h, int32_t visible, const char *tooltip) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!visible) {
        if (host->tray_active && host->tray_hwnd) {
            NOTIFYICONDATAW nid{};
            nid.cbSize = sizeof(nid);
            nid.hWnd = host->tray_hwnd;
            nid.uID = 1;
            Shell_NotifyIconW(NIM_DELETE, &nid);
        }
        host->tray_active = 0;
        host->tray_hwnd = NULL;
        return fail_err(VELA_OK, "");
    }
    HWND hwnd = first_active_hwnd(host);
    if (!hwnd) {
        return fail_err(VELA_ERR_UNSUPPORTED, "tray requires an active HWND on Windows");
    }
    NOTIFYICONDATAW nid{};
    nid.cbSize = sizeof(nid);
    nid.hWnd = hwnd;
    nid.uID = 1;
    nid.uFlags = NIF_ICON | NIF_TIP | NIF_MESSAGE;
    nid.uCallbackMessage = VELA_WM_TRAY;
    nid.hIcon = LoadIconW(NULL, MAKEINTRESOURCEW(32512));
    std::wstring wtip = utf8_to_wide(tooltip ? tooltip : "Vela");
    size_t n = wtip.size();
    size_t cap = (sizeof(nid.szTip) / sizeof(nid.szTip[0])) - 1;
    if (n > cap) n = cap;
    memcpy(nid.szTip, wtip.c_str(), n * sizeof(wchar_t));
    nid.szTip[n] = L'\0';
    BOOL ok = Shell_NotifyIconW(host->tray_active ? NIM_MODIFY : NIM_ADD, &nid);
    if (!ok) return fail_err(VELA_ERR_PLATFORM, "Shell_NotifyIconW failed");
    host->tray_active = 1;
    host->tray_hwnd = hwnd;
    return fail_err(VELA_OK, "");
}

VELA_API const char *vela_window_get_bounds_json(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return "{}"; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return "{}"; }
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    HWND hwnd = s ? s->hwnd : NULL;
    LeaveCriticalSection(&host->lock);
    if (!hwnd) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid window"); return "{}"; }
    RECT rc{};
    if (!GetWindowRect(hwnd, &rc)) { fail_err(VELA_ERR_PLATFORM, "GetWindowRect failed"); return "{}"; }
    char buf[128];
    snprintf(buf, sizeof(buf), "{\"x\":%ld,\"y\":%ld,\"width\":%ld,\"height\":%ld}",
             (long)rc.left, (long)rc.top, (long)(rc.right - rc.left), (long)(rc.bottom - rc.top));
    fail_err(VELA_OK, "");
    return set_win_service_str(host, buf);
}

static VelaPtySlot *find_pty_locked(VelaHostState *host, uint64_t pty_id) {
    if (!pty_id) return NULL;
    for (uint32_t i = 0; i < VELA_MAX_PTYS; i++) {
        if (host->ptys[i].active && host->ptys[i].pty_id == pty_id) return &host->ptys[i];
    }
    return NULL;
}

VELA_API uint64_t vela_pty_spawn(uint64_t h, const char *shell_path, const char *cwd, int32_t cols, int32_t rows) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return 0; }
    if (!shell_path || !shell_path[0]) { fail_err(VELA_ERR_INVALID_ARG, "shell_path required"); return 0; }
    if (cols < 10 || cols > 500 || rows < 4 || rows > 200) { fail_err(VELA_ERR_INVALID_ARG, "cols/rows out of range"); return 0; }

    EnterCriticalSection(&host->lock);
    int has_free = 0;
    for (uint32_t i = 0; i < VELA_MAX_PTYS; i++) {
        if (!host->ptys[i].active) { has_free = 1; break; }
    }
    LeaveCriticalSection(&host->lock);
    if (!has_free) { fail_err(VELA_ERR_QUEUE_FULL, "pty slot limit reached"); return 0; }

    HANDLE in_read = NULL, in_write = NULL, out_read = NULL, out_write = NULL;
    if (!CreatePipe(&in_read, &in_write, NULL, 0) || !CreatePipe(&out_read, &out_write, NULL, 0)) {
        if (in_read) CloseHandle(in_read);
        if (in_write) CloseHandle(in_write);
        if (out_read) CloseHandle(out_read);
        if (out_write) CloseHandle(out_write);
        fail_err(VELA_ERR_PLATFORM, "CreatePipe failed");
        return 0;
    }

    COORD size;
    size.X = (SHORT)cols;
    size.Y = (SHORT)rows;
    HPCON hpc = NULL;
    HRESULT hr = CreatePseudoConsole(size, in_read, out_write, 0, &hpc);
    CloseHandle(in_read);
    CloseHandle(out_write);
    if (FAILED(hr) || !hpc) {
        CloseHandle(in_write);
        CloseHandle(out_read);
        fail_err(VELA_ERR_PLATFORM, "CreatePseudoConsole failed");
        return 0;
    }

    SIZE_T attr_size = 0;
    InitializeProcThreadAttributeList(NULL, 1, 0, &attr_size);
    LPPROC_THREAD_ATTRIBUTE_LIST attr_list = (LPPROC_THREAD_ATTRIBUTE_LIST)HeapAlloc(GetProcessHeap(), 0, attr_size);
    if (!attr_list || !InitializeProcThreadAttributeList(attr_list, 1, 0, &attr_size) ||
        !UpdateProcThreadAttribute(attr_list, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, hpc, sizeof(HPCON), NULL, NULL)) {
        if (attr_list) {
            DeleteProcThreadAttributeList(attr_list);
            HeapFree(GetProcessHeap(), 0, attr_list);
        }
        ClosePseudoConsole(hpc);
        CloseHandle(in_write);
        CloseHandle(out_read);
        fail_err(VELA_ERR_PLATFORM, "ProcThreadAttributeList failed");
        return 0;
    }

    STARTUPINFOEXW si{};
    si.StartupInfo.cb = sizeof(STARTUPINFOEXW);
    si.lpAttributeList = attr_list;
    PROCESS_INFORMATION pi{};
    std::wstring wcmd = utf8_to_wide(shell_path);
    std::wstring wcwd = (cwd && cwd[0]) ? utf8_to_wide(cwd) : L"";
    const wchar_t *cwd_ptr = wcwd.empty() ? NULL : wcwd.c_str();
    BOOL ok = CreateProcessW(NULL, &wcmd[0], NULL, NULL, FALSE, EXTENDED_STARTUPINFO_PRESENT, NULL, cwd_ptr, &si.StartupInfo, &pi);
    DeleteProcThreadAttributeList(attr_list);
    HeapFree(GetProcessHeap(), 0, attr_list);
    if (!ok) {
        ClosePseudoConsole(hpc);
        CloseHandle(in_write);
        CloseHandle(out_read);
        fail_err(VELA_ERR_PLATFORM, "CreateProcessW ConPTY failed");
        return 0;
    }

    EnterCriticalSection(&host->lock);
    uint64_t new_id = 0;
    VelaPtySlot *slot = NULL;
    for (uint32_t i = 0; i < VELA_MAX_PTYS; i++) {
        if (!host->ptys[i].active) { slot = &host->ptys[i]; break; }
    }
    if (slot) {
        new_id = host->next_pty_id++;
        slot->active = 1;
        slot->pty_id = new_id;
        slot->hpc = hpc;
        slot->in_write = in_write;
        slot->out_read = out_read;
        slot->h_process = pi.hProcess;
        slot->h_thread = pi.hThread;
    }
    LeaveCriticalSection(&host->lock);
    if (!new_id) {
        ClosePseudoConsole(hpc);
        CloseHandle(in_write);
        CloseHandle(out_read);
        TerminateProcess(pi.hProcess, 0);
        CloseHandle(pi.hProcess);
        CloseHandle(pi.hThread);
        fail_err(VELA_ERR_QUEUE_FULL, "pty slot limit reached");
        return 0;
    }
    fail_err(VELA_OK, "");
    return new_id;
}

VELA_API int32_t vela_pty_write(uint64_t h, uint64_t pty_id, const char *utf8_data, int32_t data_len) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!utf8_data || data_len < 0) return fail_err(VELA_ERR_INVALID_ARG, "invalid pty write data");
    if (data_len == 0) return fail_err(VELA_OK, "");
    EnterCriticalSection(&host->lock);
    VelaPtySlot *s = find_pty_locked(host, pty_id);
    HANDLE h_in = s ? s->in_write : NULL;
    LeaveCriticalSection(&host->lock);
    if (!h_in) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid pty id");
    DWORD written = 0;
    if (!WriteFile(h_in, utf8_data, (DWORD)data_len, &written, NULL)) {
        return fail_err(VELA_ERR_PLATFORM, "WriteFile pty failed");
    }
    return fail_err(VELA_OK, "");
}

VELA_API const char *vela_pty_read(uint64_t h, uint64_t pty_id, int32_t max_bytes) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (max_bytes <= 0) { fail_err(VELA_ERR_INVALID_ARG, "max_bytes must be positive"); return ""; }
    int32_t cap = max_bytes > 65536 ? 65536 : max_bytes;
    EnterCriticalSection(&host->lock);
    VelaPtySlot *s = find_pty_locked(host, pty_id);
    HANDLE h_out = s ? s->out_read : NULL;
    LeaveCriticalSection(&host->lock);
    if (!h_out) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid pty id"); return ""; }
    DWORD avail = 0;
    if (!PeekNamedPipe(h_out, NULL, 0, NULL, &avail, NULL)) {
        fail_err(VELA_OK, "");
        return set_win_service_str(host, "");
    }
    if (avail == 0) {
        fail_err(VELA_OK, "");
        return set_win_service_str(host, "");
    }
    DWORD to_read = avail < (DWORD)cap ? avail : (DWORD)cap;
    char *buf = (char *)malloc((size_t)to_read + 1u);
    if (!buf) { fail_err(VELA_ERR_PLATFORM, "oom"); return ""; }
    DWORD got = 0;
    if (!ReadFile(h_out, buf, to_read, &got, NULL)) {
        free(buf);
        fail_err(VELA_OK, "");
        return set_win_service_str(host, "");
    }
    buf[got] = '\0';
    for (DWORD i = 0; i < got; i++) {
        if (buf[i] == '\0') buf[i] = ' ';
    }
    fail_err(VELA_OK, "");
    const char *res = set_win_service_str(host, buf);
    free(buf);
    return res;
}

VELA_API int32_t vela_pty_resize(uint64_t h, uint64_t pty_id, int32_t cols, int32_t rows) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (cols < 10 || cols > 500 || rows < 4 || rows > 200) return fail_err(VELA_ERR_INVALID_ARG, "cols/rows out of range");
    EnterCriticalSection(&host->lock);
    VelaPtySlot *s = find_pty_locked(host, pty_id);
    HPCON hpc = s ? s->hpc : NULL;
    LeaveCriticalSection(&host->lock);
    if (!hpc) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid pty id");
    COORD sz;
    sz.X = (SHORT)cols;
    sz.Y = (SHORT)rows;
    if (FAILED(ResizePseudoConsole(hpc, sz))) return fail_err(VELA_ERR_PLATFORM, "ResizePseudoConsole failed");
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_pty_is_alive(uint64_t h, uint64_t pty_id) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return 0; }
    EnterCriticalSection(&host->lock);
    VelaPtySlot *s = find_pty_locked(host, pty_id);
    HANDLE h_proc = s ? s->h_process : NULL;
    LeaveCriticalSection(&host->lock);
    if (!h_proc) { fail_err(VELA_OK, ""); return 0; }
    DWORD code = 0;
    int32_t alive = (GetExitCodeProcess(h_proc, &code) && code == STILL_ACTIVE) ? 1 : 0;
    fail_err(VELA_OK, "");
    return alive;
}

VELA_API int32_t vela_pty_close(uint64_t h, uint64_t pty_id) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    EnterCriticalSection(&host->lock);
    VelaPtySlot *s = find_pty_locked(host, pty_id);
    if (!s) { LeaveCriticalSection(&host->lock); return fail_err(VELA_ERR_INVALID_HANDLE, "invalid pty id"); }
    HPCON hpc = s->hpc;
    HANDLE in_w = s->in_write;
    HANDLE out_r = s->out_read;
    HANDLE h_proc = s->h_process;
    HANDLE h_thr = s->h_thread;
    memset(s, 0, sizeof(*s));
    LeaveCriticalSection(&host->lock);
    if (in_w) CloseHandle(in_w);
    if (out_r) CloseHandle(out_r);
    if (hpc) ClosePseudoConsole(hpc);
    if (h_proc) {
        TerminateProcess(h_proc, 0);
        CloseHandle(h_proc);
    }
    if (h_thr) CloseHandle(h_thr);
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_window_start_drag(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    HWND hwnd = s ? s->hwnd : NULL;
    LeaveCriticalSection(&host->lock);
    if (!hwnd) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
    ReleaseCapture();
    SendMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0);
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_webview_open_devtools(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
#ifdef VELA_HAS_WEBVIEW2
    ICoreWebView2 *wv = s ? s->webview : NULL;
#endif
    LeaveCriticalSection(&host->lock);
    if (!s) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
#ifdef VELA_HAS_WEBVIEW2
    if (!wv) return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 view not yet initialized");
    wv->OpenDevToolsWindow();
    return fail_err(VELA_OK, "");
#else
    return fail_err(VELA_ERR_UNSUPPORTED, "WebView2 headers unavailable");
#endif
}

VELA_API int32_t vela_menu_popup(uint64_t h, uint64_t wid, const char *items_spec) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!items_spec) return fail_err(VELA_ERR_INVALID_ARG, "items_spec NULL");
    EnterCriticalSection(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    HWND hwnd = s ? s->hwnd : NULL;
    LeaveCriticalSection(&host->lock);
    if (!hwnd) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");

    HMENU popup = CreatePopupMenu();
    host->popup_item_count = 0;
    const char *p = items_spec;
    while (*p && host->popup_item_count < 64) {
        const char *nl = strchr(p, '\n');
        std::string line = nl ? std::string(p, (size_t)(nl - p)) : std::string(p);
        if (!line.empty()) {
            size_t t1 = line.find('\t');
            std::string mid = (t1 == std::string::npos) ? line : line.substr(0, t1);
            std::string rest = (t1 == std::string::npos) ? "" : line.substr(t1 + 1);
            size_t t2 = rest.find('\t');
            std::string mlabel = (t2 == std::string::npos) ? rest : rest.substr(0, t2);
            if (mid == "---" || mlabel.empty()) {
                AppendMenuW(popup, MF_SEPARATOR, 0, NULL);
            } else {
                int32_t idx = host->popup_item_count++;
                snprintf(host->popup_item_ids[idx], sizeof(host->popup_item_ids[idx]), "%s", mid.c_str());
                AppendMenuW(popup, MF_STRING, (UINT_PTR)(2000 + idx), utf8_to_wide(mlabel.c_str()).c_str());
            }
        }
        if (!nl) break;
        p = nl + 1;
    }
    POINT pt = {0, 0};
    GetCursorPos(&pt);
    TrackPopupMenu(popup, TPM_LEFTALIGN | TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, NULL);
    DestroyMenu(popup);
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_single_instance_try_lock(uint64_t h, const char *lock_id) {
    VelaHostState *host = lookup_host(h);
    if (!host) return -fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!lock_id || !lock_id[0]) return -fail_err(VELA_ERR_INVALID_ARG, "lock_id required");
    std::string mname = "Local\\VelaInstance_";
    for (size_t i = 0; lock_id[i] && mname.size() < 96; i++) {
        char ch = lock_id[i];
        bool ok = (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9') || ch == '_' || ch == '-' || ch == '.';
        mname.push_back(ok ? ch : '_');
    }
    std::wstring wm = utf8_to_wide(mname.c_str());
    HANDLE mtx = CreateMutexW(NULL, TRUE, wm.c_str());
    if (!mtx) return -fail_err(VELA_ERR_PLATFORM, "CreateMutexW failed");
    if (GetLastError() == ERROR_ALREADY_EXISTS) {
        CloseHandle(mtx);
        fail_err(VELA_OK, "");
        return 0;
    }
    EnterCriticalSection(&host->lock);
    if (host->instance_mutex) {
        ReleaseMutex(host->instance_mutex);
        CloseHandle(host->instance_mutex);
    }
    host->instance_mutex = mtx;
    LeaveCriticalSection(&host->lock);
    fail_err(VELA_OK, "");
    return 1;
}

VELA_API int32_t vela_single_instance_unlock(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    EnterCriticalSection(&host->lock);
    HANDLE mtx = host->instance_mutex;
    host->instance_mutex = NULL;
    LeaveCriticalSection(&host->lock);
    if (mtx) {
        ReleaseMutex(mtx);
        CloseHandle(mtx);
    }
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_notification_send(uint64_t h, const char *title, const char *body, int32_t silent) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!title || !title[0]) return fail_err(VELA_ERR_INVALID_ARG, "title required");
    HWND target_hwnd = host->tray_hwnd;
    BOOL ephemeral_tray = FALSE;
    if (!host->tray_active || !target_hwnd) {
        target_hwnd = first_active_hwnd(host);
        if (!target_hwnd) {
            return fail_err(VELA_ERR_UNSUPPORTED, "Windows notification requires an active tray icon or HWND");
        }
        ephemeral_tray = TRUE;
    }
    NOTIFYICONDATAW nid{};
    nid.cbSize = sizeof(nid);
    nid.hWnd = target_hwnd;
    nid.uID = 1;
    nid.uFlags = ephemeral_tray ? (NIF_ICON | NIF_INFO) : NIF_INFO;
    if (ephemeral_tray) nid.hIcon = LoadIconW(NULL, MAKEINTRESOURCEW(32512));
    nid.dwInfoFlags = silent ? (NIIF_INFO | NIIF_NOSOUND) : NIIF_INFO;
    std::wstring wt = utf8_to_wide(title);
    std::wstring wb = utf8_to_wide(body ? body : "");
    wcsncpy_s(nid.szInfoTitle, wt.c_str(), _TRUNCATE);
    wcsncpy_s(nid.szInfo, wb.c_str(), _TRUNCATE);
    if (!Shell_NotifyIconW(ephemeral_tray ? NIM_ADD : NIM_MODIFY, &nid)) {
        return fail_err(VELA_ERR_PLATFORM, "Shell_NotifyIconW notification failed");
    }
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_keychain_set(uint64_t h, const char *service, const char *account, const char *secret) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!service || !service[0] || !account || !account[0] || !secret) return fail_err(VELA_ERR_INVALID_ARG, "service/account/secret required");
    std::string target = std::string(service) + "/" + std::string(account);
    std::wstring wt = utf8_to_wide(target.c_str());
    std::wstring wu = utf8_to_wide(account);
    CREDENTIALW cred{};
    cred.Type = CRED_TYPE_GENERIC;
    cred.TargetName = &wt[0];
    cred.CredentialBlobSize = (DWORD)strlen(secret);
    cred.CredentialBlob = (LPBYTE)secret;
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE;
    cred.UserName = &wu[0];
    if (!CredWriteW(&cred, 0)) return fail_err(VELA_ERR_PLATFORM, "CredWriteW failed");
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_keychain_has(uint64_t h, const char *service, const char *account) {
    VelaHostState *host = lookup_host(h);
    if (!host) return -fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!service || !service[0] || !account || !account[0]) return -fail_err(VELA_ERR_INVALID_ARG, "service/account required");
    std::string target = std::string(service) + "/" + std::string(account);
    std::wstring wt = utf8_to_wide(target.c_str());
    PCREDENTIALW pcred = NULL;
    if (CredReadW(wt.c_str(), CRED_TYPE_GENERIC, 0, &pcred)) {
        CredFree(pcred);
        fail_err(VELA_OK, "");
        return 1;
    }
    if (GetLastError() == ERROR_NOT_FOUND) {
        fail_err(VELA_OK, "");
        return 0;
    }
    return -fail_err(VELA_ERR_PLATFORM, "CredReadW failed");
}

VELA_API int32_t vela_keychain_delete(uint64_t h, const char *service, const char *account) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!service || !service[0] || !account || !account[0]) return fail_err(VELA_ERR_INVALID_ARG, "service/account required");
    std::string target = std::string(service) + "/" + std::string(account);
    std::wstring wt = utf8_to_wide(target.c_str());
    if (!CredDeleteW(wt.c_str(), CRED_TYPE_GENERIC, 0) && GetLastError() != ERROR_NOT_FOUND) {
        return fail_err(VELA_ERR_PLATFORM, "CredDeleteW failed");
    }
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_shortcut_register(uint64_t h, uint32_t shortcut_id, uint32_t modifiers, uint32_t key_code) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    HWND hwnd = first_active_hwnd(host);
    if (!hwnd) return fail_err(VELA_ERR_UNSUPPORTED, "global hotkey requires an active HWND");
    if (!RegisterHotKey(hwnd, (int)shortcut_id, modifiers, key_code)) {
        return fail_err(VELA_ERR_PLATFORM, "RegisterHotKey failed");
    }
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_shortcut_unregister(uint64_t h, uint32_t shortcut_id) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    HWND hwnd = first_active_hwnd(host);
    if (hwnd) UnregisterHotKey(hwnd, (int)shortcut_id);
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_platform_emit_deep_link(uint64_t h, const char *utf8_url) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!utf8_url || !utf8_url[0]) return fail_err(VELA_ERR_INVALID_ARG, "url required");
    if (push_ev(host, VELA_EVENT_DEEP_LINK, 0, 0, 0, 1, "", utf8_url) != VELA_OK) {
        return fail_err(VELA_ERR_QUEUE_FULL, "event queue full");
    }
    vela_platform_wake(h);
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_platform_emit_second_instance(uint64_t h, const char *utf8_args) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    const char *args = utf8_args ? utf8_args : "";
    if (push_ev(host, VELA_EVENT_SECOND_INSTANCE, 0, 0, 0, 1, "", args) != VELA_OK) {
        return fail_err(VELA_ERR_QUEUE_FULL, "event queue full");
    }
    vela_platform_wake(h);
    return fail_err(VELA_OK, "");
}

VELA_API uint64_t vela_child_webview_attach(uint64_t h, uint64_t parent_wid, int32_t x, int32_t y, int32_t w, int32_t ht, const char *url) {
    (void)url;
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return 0; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return 0; }
    if (w <= 0 || ht <= 0) { fail_err(VELA_ERR_INVALID_ARG, "child dimensions <= 0"); return 0; }
    EnterCriticalSection(&host->lock);
    VelaWinSlot *parent = find_win_locked(host, parent_wid);
    HWND phwnd = (parent && parent->hwnd) ? parent->hwnd : NULL;
    VelaChildWebViewSlot *slot = NULL;
    if (phwnd) {
        for (uint32_t i = 0; i < 32; i++) {
            if (!host->children[i].active) { slot = &host->children[i]; break; }
        }
    }
    if (!phwnd) { LeaveCriticalSection(&host->lock); fail_err(VELA_ERR_INVALID_HANDLE, "invalid parent window"); return 0; }
    if (!slot) { LeaveCriticalSection(&host->lock); fail_err(VELA_ERR_QUEUE_FULL, "max child webviews reached"); return 0; }
    uint64_t cid = host->next_child_id++;
    slot->child_id = cid;
    slot->parent_window_id = parent_wid;
    slot->active = 1;
    slot->child_hwnd = NULL;
    LeaveCriticalSection(&host->lock);

    HWND chw = CreateWindowExW(0, L"STATIC", L"VelaChildWebView", WS_CHILD | WS_VISIBLE | WS_CLIPSIBLINGS, x, y, w, ht, phwnd, NULL, GetModuleHandleW(NULL), NULL);
    if (!chw) {
        EnterCriticalSection(&host->lock);
        slot->active = 0;
        LeaveCriticalSection(&host->lock);
        fail_err(VELA_ERR_PLATFORM, "CreateWindowExW child failed");
        return 0;
    }
    EnterCriticalSection(&host->lock);
    slot->child_hwnd = chw;
    LeaveCriticalSection(&host->lock);
    fail_err(VELA_OK, "");
    return cid;
}

VELA_API int32_t vela_child_webview_set_bounds(uint64_t h, uint64_t cid, int32_t x, int32_t y, int32_t w, int32_t ht) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (w <= 0 || ht <= 0) return fail_err(VELA_ERR_INVALID_ARG, "child dimensions <= 0");
    EnterCriticalSection(&host->lock);
    HWND chw = NULL;
    for (uint32_t i = 0; i < 32; i++) {
        if (host->children[i].active && host->children[i].child_id == cid) { chw = host->children[i].child_hwnd; break; }
    }
    LeaveCriticalSection(&host->lock);
    if (!chw) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid child webview");
    MoveWindow(chw, x, y, w, ht, TRUE);
    return fail_err(VELA_OK, "");
}

VELA_API int32_t vela_child_webview_detach(uint64_t h, uint64_t cid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    EnterCriticalSection(&host->lock);
    HWND chw = NULL;
    for (uint32_t i = 0; i < 32; i++) {
        if (host->children[i].active && host->children[i].child_id == cid) {
            host->children[i].active = 0;
            chw = host->children[i].child_hwnd;
            host->children[i].child_hwnd = NULL;
            break;
        }
    }
    LeaveCriticalSection(&host->lock);
    if (!chw) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid child webview");
    DestroyWindow(chw);
    return fail_err(VELA_OK, "");
}

} /* extern "C" */
