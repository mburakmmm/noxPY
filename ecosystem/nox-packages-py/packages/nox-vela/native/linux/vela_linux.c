/*
 * Vela Linux Leaf Platform Shim (GTK3 + WebKitGTK 4.1) — ABI v1
 *
 * Strictly OS/ABI adaptation only (AGENTS.md §2, §6):
 * - Zero permission checks, zero JSON parsing, zero IPC routing, zero business logic.
 * - Reports host-observed URI origin and monotonic nav_gen.
 * - Fails closed on non-vela:// navigation (including iframes/popups).
 * - Queues events in a bounded mutex-guarded ring buffer drained on the GTK main thread.
 */
#include <gtk/gtk.h>
#include <webkit2/webkit2.h>
#include "vela_platform.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <pty.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/wait.h>
#include <unistd.h>

#define VELA_EVENT_QUEUE_CAP 1024u
#define VELA_MAX_WINDOWS 128u
#define VELA_MAX_PENDING_REQS 512u
#define VELA_MAX_PTYS 16u
#define VELA_HOST_MAGIC 0x56454C414C494E58ULL

static int32_t g_last_err_code = VELA_OK;
static char g_last_err_msg[256] = "";
static pthread_mutex_t g_host_lock = PTHREAD_MUTEX_INITIALIZER;
static uint64_t g_next_host_id = 1;

static int32_t fail_err(int32_t code, const char *msg) {
    g_last_err_code = code;
    snprintf(g_last_err_msg, sizeof(g_last_err_msg), "%s", msg ? msg : "");
    return code;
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
    int32_t last_x, last_y, last_w, last_h;
    GtkWidget *window;
    GtkWidget *vbox;
    GtkWidget *fixed;
    GtkWidget *menubar;
    WebKitWebView *webview;
    struct VelaHostState *host;
} VelaWinSlot;

typedef struct {
    uint64_t child_id;
    uint64_t parent_window_id;
    int32_t active;
    GtkWidget *webview;
} VelaChildWebViewSlot;

typedef struct {
    uint32_t shortcut_id;
    uint32_t modifiers;
    uint32_t key_code;
    int32_t active;
} VelaShortcutSlot;

typedef struct {
    uint64_t pty_id;
    int32_t active;
    int32_t exited;
    int master_fd;
    pid_t pid;
} VelaPtySlot;

typedef struct VelaHostState {
    uint64_t magic, handle_id, next_window_id, next_request_id, next_pty_id, next_child_id;
    int32_t closed, has_current, gtk_ready, gtk_thread_started;
    int32_t call_pending, call_done, stop_thread;
    pthread_t main_thread, gtk_thread;
    pthread_mutex_t lock, call_lock;
    pthread_cond_t call_cond, done_cond;
    void (*call_fn)(void *);
    void *call_arg;
    VelaWinSlot windows[VELA_MAX_WINDOWS];
    VelaChildWebViewSlot children[32];
    VelaPtySlot ptys[VELA_MAX_PTYS];
    VelaPendingReq pending[VELA_MAX_PENDING_REQS];
    VelaQueuedEvent queue[VELA_EVENT_QUEUE_CAP], current_event;
    uint32_t q_head, q_tail, q_count;
    char *service_str;
    int lock_fd;
    VelaShortcutSlot shortcuts[32];
} VelaHostState;

static VelaHostState *g_host = NULL;
static void destroy_slot_locked(VelaHostState *host, VelaWinSlot *slot);

static void *gtk_thread_main(void *arg) {
    VelaHostState *host = (VelaHostState *)arg;
    pthread_mutex_lock(&host->call_lock);
    for (;;) {
        while (!host->call_pending && !host->stop_thread) {
            pthread_cond_wait(&host->call_cond, &host->call_lock);
        }
        if (host->stop_thread && !host->call_pending) {
            pthread_mutex_unlock(&host->call_lock);
            return NULL;
        }
        void (*fn)(void *) = host->call_fn;
        void *carg = host->call_arg;
        host->call_pending = 0;
        pthread_mutex_unlock(&host->call_lock);

        if (fn) fn(carg);

        pthread_mutex_lock(&host->call_lock);
        host->call_done = 1;
        pthread_cond_signal(&host->done_cond);
    }
}

static void gtk_run_sync(VelaHostState *host, void (*fn)(void *), void *arg) {
    if (!host->gtk_thread_started || pthread_equal(pthread_self(), host->gtk_thread)) {
        fn(arg);
        return;
    }
    pthread_mutex_lock(&host->call_lock);
    host->call_fn = fn;
    host->call_arg = arg;
    host->call_done = 0;
    host->call_pending = 1;
    pthread_cond_signal(&host->call_cond);
    while (!host->call_done) {
        pthread_cond_wait(&host->done_cond, &host->call_lock);
    }
    pthread_mutex_unlock(&host->call_lock);
}

static void do_gtk_init(void *arg) {
    VelaHostState *host = (VelaHostState *)arg;
    host->gtk_ready = gtk_init_check(0, NULL) ? 1 : 0;
}

static void do_destroy_all_windows(void *arg) {
    VelaHostState *host = (VelaHostState *)arg;
    pthread_mutex_lock(&host->lock);
    for (uint32_t i = 0; i < VELA_MAX_WINDOWS; i++) destroy_slot_locked(host, &host->windows[i]);
    pthread_mutex_unlock(&host->lock);
}

static VelaHostState *lookup_host(uint64_t h) {
    if (!h) return NULL;
    pthread_mutex_lock(&g_host_lock);
    VelaHostState *res = (g_host && g_host->magic == VELA_HOST_MAGIC && g_host->handle_id == h && !g_host->closed) ? g_host : NULL;
    pthread_mutex_unlock(&g_host_lock);
    return res;
}

static void free_ev(VelaQueuedEvent *ev) {
    free(ev->origin);
    free(ev->payload);
    memset(ev, 0, sizeof(*ev));
}

static int32_t is_main_thread(const VelaHostState *host) {
    return pthread_equal(pthread_self(), host->main_thread) != 0;
}

static int32_t push_ev(VelaHostState *host, int32_t kind, uint64_t wid, uint64_t rid, uint64_t ng, int32_t main_f, const char *orig, const char *pay) {
    pthread_mutex_lock(&host->lock);
    if (host->q_count >= VELA_EVENT_QUEUE_CAP) {
        pthread_mutex_unlock(&host->lock);
        return VELA_ERR_QUEUE_FULL;
    }
    VelaQueuedEvent *s = &host->queue[host->q_tail];
    s->kind = kind;
    s->window_id = wid;
    s->request_id = rid;
    s->nav_gen = ng;
    s->is_main_frame = main_f;
    s->origin = strdup(orig ? orig : "");
    s->payload = strdup(pay ? pay : "");
    host->q_tail = (host->q_tail + 1u) % VELA_EVENT_QUEUE_CAP;
    host->q_count++;
    pthread_mutex_unlock(&host->lock);
    g_main_context_wakeup(NULL);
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
            host->pending[i] = (VelaPendingReq){rid, wid, ng, is_res, obj};
            return rid;
        }
    }
    return 0;
}

static void *pop_pending(VelaHostState *host, uint64_t rid, int32_t is_res, uint64_t *out_ng) {
    pthread_mutex_lock(&host->lock);
    for (uint32_t i = 0; i < VELA_MAX_PENDING_REQS; i++) {
        VelaPendingReq *r = &host->pending[i];
        if (r->request_id == rid && r->is_resource == is_res) {
            if (out_ng) {
                VelaWinSlot *slot = find_win_locked(host, r->window_id);
                *out_ng = slot ? slot->nav_gen : 0;
            }
            void *ret = r->obj_ref;
            memset(r, 0, sizeof(*r));
            pthread_mutex_unlock(&host->lock);
            return ret;
        }
    }
    pthread_mutex_unlock(&host->lock);
    return NULL;
}

static void destroy_slot_locked(VelaHostState *host, VelaWinSlot *slot) {
    if (!slot || !slot->active) return;
    uint64_t wid = slot->window_id;
    slot->active = 0;
    for (uint32_t i = 0; i < VELA_MAX_PENDING_REQS; i++) {
        VelaPendingReq *p = &host->pending[i];
        if (p->request_id != 0 && p->window_id == wid) {
            if (p->is_resource) {
                WebKitURISchemeRequest *req = (WebKitURISchemeRequest *)p->obj_ref;
                if (req) g_object_unref(req);
            } else {
                WebKitScriptMessageReply *rep = (WebKitScriptMessageReply *)p->obj_ref;
                if (rep) {
                    webkit_script_message_reply_return_error_message(rep, "window closed");
                    webkit_script_message_reply_unref(rep);
                }
            }
            memset(p, 0, sizeof(*p));
        }
    }
    for (uint32_t ci = 0; ci < 32; ci++) {
        if (host->children[ci].active && host->children[ci].parent_window_id == wid) {
            GtkWidget *cw = host->children[ci].webview;
            host->children[ci].active = 0;
            host->children[ci].webview = NULL;
            if (cw) gtk_widget_destroy(cw);
        }
    }
    GtkWidget *win = slot->window;
    slot->window = NULL;
    slot->vbox = NULL;
    slot->fixed = NULL;
    slot->menubar = NULL;
    slot->webview = NULL;
    if (win) gtk_widget_destroy(win);
}

static void extract_origin(const char *uri, char *buf, size_t cap) {
    if (!uri || !uri[0]) {
        snprintf(buf, cap, "%s", "");
        return;
    }
    const char *scheme_end = strstr(uri, "://");
    if (!scheme_end) {
        snprintf(buf, cap, "%s", uri);
        return;
    }
    const char *path_start = strchr(scheme_end + 3, '/');
    size_t len = path_start ? (size_t)(path_start - uri) : strlen(uri);
    if (len >= cap) len = cap - 1;
    memcpy(buf, uri, len);
    buf[len] = '\0';
}

/* GTK / WebKitGTK callbacks */
static gboolean on_delete_event(GtkWidget *widget, GdkEvent *event, gpointer user_data) {
    (void)widget;
    (void)event;
    VelaWinSlot *slot = (VelaWinSlot *)user_data;
    if (!slot || !slot->active || !slot->host) return FALSE;
    push_ev(slot->host, VELA_EVENT_WINDOW_CLOSE_REQUESTED, slot->window_id, 0, slot->nav_gen, 1, "", "");
    return TRUE;
}

static gboolean on_configure_event(GtkWidget *widget, GdkEventConfigure *ce, gpointer user_data) {
    (void)widget;
    VelaWinSlot *slot = (VelaWinSlot *)user_data;
    if (!slot || !slot->active || !slot->host || !ce) return FALSE;
    if (ce->width != slot->last_w || ce->height != slot->last_h) {
        slot->last_w = ce->width;
        slot->last_h = ce->height;
        char buf[64];
        snprintf(buf, sizeof(buf), "{\"width\":%d,\"height\":%d}", ce->width, ce->height);
        push_ev(slot->host, VELA_EVENT_WINDOW_RESIZED, slot->window_id, 0, slot->nav_gen, 1, "", buf);
    }
    if (ce->x != slot->last_x || ce->y != slot->last_y) {
        slot->last_x = ce->x;
        slot->last_y = ce->y;
        char buf[64];
        snprintf(buf, sizeof(buf), "{\"x\":%d,\"y\":%d}", ce->x, ce->y);
        push_ev(slot->host, VELA_EVENT_WINDOW_MOVED, slot->window_id, 0, slot->nav_gen, 1, "", buf);
    }
    return FALSE;
}

static gboolean on_focus_in_event(GtkWidget *widget, GdkEventFocus *ev, gpointer user_data) {
    (void)widget; (void)ev;
    VelaWinSlot *slot = (VelaWinSlot *)user_data;
    if (slot && slot->active && slot->host) push_ev(slot->host, VELA_EVENT_WINDOW_FOCUSED, slot->window_id, 0, slot->nav_gen, 1, "", "{}");
    return FALSE;
}

static gboolean on_focus_out_event(GtkWidget *widget, GdkEventFocus *ev, gpointer user_data) {
    (void)widget; (void)ev;
    VelaWinSlot *slot = (VelaWinSlot *)user_data;
    if (slot && slot->active && slot->host) push_ev(slot->host, VELA_EVENT_WINDOW_BLURRED, slot->window_id, 0, slot->nav_gen, 1, "", "{}");
    return FALSE;
}

static gboolean on_key_press_event(GtkWidget *widget, GdkEventKey *ev, gpointer user_data) {
    (void)widget;
    VelaWinSlot *slot = (VelaWinSlot *)user_data;
    if (!slot || !slot->active || !slot->host || !ev) return FALSE;
    VelaHostState *host = slot->host;
    uint32_t mods = (uint32_t)(ev->state & (GDK_CONTROL_MASK | GDK_MOD1_MASK | GDK_SHIFT_MASK | GDK_SUPER_MASK));
    uint32_t matched_id = 0;
    pthread_mutex_lock(&host->lock);
    for (int i = 0; i < 32; i++) {
        if (host->shortcuts[i].active && host->shortcuts[i].key_code == (uint32_t)ev->keyval &&
            (host->shortcuts[i].modifiers == 0 || (mods & host->shortcuts[i].modifiers) == host->shortcuts[i].modifiers)) {
            matched_id = host->shortcuts[i].shortcut_id;
            break;
        }
    }
    pthread_mutex_unlock(&host->lock);
    if (matched_id != 0 && !host->closed) {
        char buf[48];
        snprintf(buf, sizeof(buf), "{\"shortcut_id\":%u}", matched_id);
        push_ev(host, VELA_EVENT_SHORTCUT, slot->window_id, 0, slot->nav_gen, 1, "", buf);
        return TRUE;
    }
    return FALSE;
}

static void on_menu_item_activate(GtkMenuItem *mi, gpointer user_data) {
    VelaHostState *host = (VelaHostState *)user_data;
    if (!host || host->closed) return;
    const char *item_id = (const char *)g_object_get_data(G_OBJECT(mi), "vela_item_id");
    if (item_id && item_id[0]) {
        push_ev(host, VELA_EVENT_MENU_CLICK, 0, 0, 0, 1, "", item_id);
    }
}

static void on_drag_data_received(GtkWidget *widget, GdkDragContext *ctx, gint x, gint y, GtkSelectionData *data, guint info, guint time_val, gpointer user_data) {
    (void)widget; (void)ctx; (void)x; (void)y; (void)info; (void)time_val;
    VelaWinSlot *slot = (VelaWinSlot *)user_data;
    if (!slot || !slot->active || !slot->host || !data) return;
    gchar **uris = gtk_selection_data_get_uris(data);
    if (!uris) return;
    GString *joined = g_string_new("");
    for (gint i = 0; uris[i] != NULL && i < 64; i++) {
        gchar *fp = g_filename_from_uri(uris[i], NULL, NULL);
        if (fp) {
            if (joined->len > 0) g_string_append_c(joined, '\n');
            g_string_append(joined, fp);
            g_free(fp);
        }
    }
    if (joined->len > 0) {
        push_ev(slot->host, VELA_EVENT_FILE_DROP, slot->window_id, 0, slot->nav_gen, 1, "", joined->str);
    }
    g_string_free(joined, TRUE);
    g_strfreev(uris);
}

static gboolean on_decide_policy(WebKitWebView *wv, WebKitPolicyDecision *decision, WebKitPolicyDecisionType type, gpointer user_data) {
    (void)wv;
    (void)user_data;
    if (type == WEBKIT_POLICY_DECISION_TYPE_NAVIGATION_ACTION || type == WEBKIT_POLICY_DECISION_TYPE_NEW_WINDOW_ACTION) {
        WebKitNavigationAction *act = webkit_navigation_policy_decision_get_navigation_action(WEBKIT_NAVIGATION_POLICY_DECISION(decision));
        WebKitURIRequest *req = act ? webkit_navigation_action_get_request(act) : NULL;
        const char *uri = req ? webkit_uri_request_get_uri(req) : NULL;
        if (!uri || !g_str_has_prefix(uri, "vela://")) {
            webkit_policy_decision_ignore(decision);
            return TRUE;
        }
    }
    return FALSE;
}

static void on_load_changed(WebKitWebView *wv, WebKitLoadEvent load_event, gpointer user_data) {
    VelaWinSlot *slot = (VelaWinSlot *)user_data;
    if (!slot || !slot->active || !slot->host || load_event != WEBKIT_LOAD_COMMITTED) return;
    pthread_mutex_lock(&slot->host->lock);
    uint64_t ng = ++slot->nav_gen;
    uint64_t wid = slot->window_id;
    pthread_mutex_unlock(&slot->host->lock);
    char orig[256];
    extract_origin(webkit_web_view_get_uri(wv), orig, sizeof(orig));
    push_ev(slot->host, VELA_EVENT_NAV_COMMITTED, wid, 0, ng, 1, orig, "");
}

static gboolean on_web_process_terminated(WebKitWebView *wv, WebKitWebProcessTerminationReason reason, gpointer user_data) {
    (void)wv;
    (void)reason;
    VelaWinSlot *slot = (VelaWinSlot *)user_data;
    if (slot && slot->active && slot->host) {
        push_ev(slot->host, VELA_EVENT_RENDERER_CRASHED, slot->window_id, 0, slot->nav_gen, 1, "", "renderer terminated");
    }
    return TRUE;
}

static void on_uri_scheme(WebKitURISchemeRequest *request, gpointer user_data) {
    VelaWinSlot *slot = (VelaWinSlot *)user_data;
    if (!slot || !slot->active || !slot->host) return;
    const char *raw_path = webkit_uri_scheme_request_get_path(request);
    char path_buf[1024];
    if (!raw_path || !raw_path[0]) {
        snprintf(path_buf, sizeof(path_buf), "/");
    } else if (raw_path[0] == '/') {
        snprintf(path_buf, sizeof(path_buf), "%s", raw_path);
    } else {
        snprintf(path_buf, sizeof(path_buf), "/%s", raw_path);
    }
    char orig[256];
    extract_origin(webkit_uri_scheme_request_get_uri(request), orig, sizeof(orig));

    pthread_mutex_lock(&slot->host->lock);
    g_object_ref(request);
    uint64_t rid = add_pending_locked(slot->host, slot->window_id, slot->nav_gen, 1, (void *)request);
    uint64_t wid = slot->window_id;
    uint64_t ng = slot->nav_gen;
    pthread_mutex_unlock(&slot->host->lock);

    if (!rid) {
        g_object_unref(request);
        return;
    }
    if (push_ev(slot->host, VELA_EVENT_RESOURCE_REQUEST, wid, rid, ng, 1, orig, path_buf) != VELA_OK) {
        g_object_unref(pop_pending(slot->host, rid, 1, NULL));
    }
}

static gboolean on_script_message_with_reply(WebKitUserContentManager *ucm, JSCValue *value, WebKitScriptMessageReply *reply, gpointer user_data) {
    (void)ucm;
    VelaWinSlot *slot = (VelaWinSlot *)user_data;
    if (!slot || !slot->active || !slot->host) {
        webkit_script_message_reply_return_error_message(reply, "window closed");
        return TRUE;
    }
    char *body = jsc_value_is_string(value) ? jsc_value_to_string(value) : strdup("");
    const char *cur_uri = slot->webview ? webkit_web_view_get_uri(slot->webview) : "";
    char orig[256];
    extract_origin(cur_uri, orig, sizeof(orig));
    int32_t main_f = (cur_uri && g_str_has_prefix(cur_uri, "vela://")) ? 1 : 0;

    pthread_mutex_lock(&slot->host->lock);
    webkit_script_message_reply_ref(reply);
    uint64_t rid = add_pending_locked(slot->host, slot->window_id, slot->nav_gen, 0, (void *)reply);
    uint64_t wid = slot->window_id;
    uint64_t ng = slot->nav_gen;
    pthread_mutex_unlock(&slot->host->lock);

    if (!rid) {
        webkit_script_message_reply_return_error_message(reply, "request table full");
        webkit_script_message_reply_unref(reply);
        free(body);
        return TRUE;
    }
    if (push_ev(slot->host, VELA_EVENT_IPC_MESSAGE, wid, rid, ng, main_f, orig, body) != VELA_OK) {
        WebKitScriptMessageReply *r = (WebKitScriptMessageReply *)pop_pending(slot->host, rid, 0, NULL);
        if (r) {
            webkit_script_message_reply_return_error_message(r, "event queue full");
            webkit_script_message_reply_unref(r);
        }
    }
    free(body);
    return TRUE;
}

static gboolean on_pump_timeout(gpointer user_data) {
    int32_t *fired = (int32_t *)user_data;
    if (fired) *fired = 1;
    return G_SOURCE_REMOVE;
}

/* Public C ABI v1 */
uint32_t vela_platform_abi_version(void) { return VELA_PLATFORM_ABI_VERSION; }

uint32_t vela_platform_probe_capabilities_u32(void) {
    return VELA_CAP_CUSTOM_SCHEME | VELA_CAP_SCRIPT_MESSAGE_REPLY | VELA_CAP_CUSTOM_CHROME | VELA_CAP_MULTI_WINDOW | VELA_CAP_HI_DPI;
}

int32_t vela_platform_probe_capabilities(uint32_t *out) {
    if (!out) return fail_err(VELA_ERR_INVALID_ARG, "out_flags is NULL");
    *out = vela_platform_probe_capabilities_u32();
    return fail_err(VELA_OK, "");
}

int32_t vela_last_error_code(void) { return g_last_err_code; }
const char *vela_last_error_message(void) { return g_last_err_msg; }

uint64_t vela_platform_create(uint32_t expected_abi) {
    if (expected_abi != VELA_PLATFORM_ABI_VERSION) {
        fail_err(VELA_ERR_ABI_MISMATCH, "ABI mismatch");
        return 0;
    }
    pthread_mutex_lock(&g_host_lock);
    if (g_host && !g_host->closed) {
        pthread_mutex_unlock(&g_host_lock);
        fail_err(VELA_ERR_INVALID_ARG, "host active");
        return 0;
    }
    free(g_host);
    g_host = calloc(1, sizeof(VelaHostState));
    if (!g_host) {
        pthread_mutex_unlock(&g_host_lock);
        fail_err(VELA_ERR_PLATFORM, "oom");
        return 0;
    }
    g_host->magic = VELA_HOST_MAGIC;
    g_host->handle_id = g_next_host_id++;
    g_host->next_window_id = 1;
    g_host->next_request_id = 1;
    g_host->next_pty_id = 1;
    g_host->next_child_id = 1;
    g_host->lock_fd = -1;
    g_host->main_thread = pthread_self();
    pthread_mutex_init(&g_host->lock, NULL);
    pthread_mutex_init(&g_host->call_lock, NULL);
    pthread_cond_init(&g_host->call_cond, NULL);
    pthread_cond_init(&g_host->done_cond, NULL);

    pthread_attr_t attr;
    if (pthread_attr_init(&attr) == 0) {
        pthread_attr_setstacksize(&attr, 8u * 1024u * 1024u);
        if (pthread_create(&g_host->gtk_thread, &attr, gtk_thread_main, g_host) == 0) {
            g_host->gtk_thread_started = 1;
        }
        pthread_attr_destroy(&attr);
    }
    if (!g_host->gtk_thread_started && pthread_create(&g_host->gtk_thread, NULL, gtk_thread_main, g_host) == 0) {
        g_host->gtk_thread_started = 1;
    }
    gtk_run_sync(g_host, do_gtk_init, g_host);
    uint64_t id = g_host->handle_id;
    pthread_mutex_unlock(&g_host_lock);
    fail_err(VELA_OK, "");
    return id;
}

int32_t vela_platform_destroy(uint64_t h) {
    if (!h) return fail_err(VELA_ERR_INVALID_HANDLE, "null host");
    pthread_mutex_lock(&g_host_lock);
    if (!g_host || g_host->magic != VELA_HOST_MAGIC || g_host->handle_id != h) {
        pthread_mutex_unlock(&g_host_lock);
        return fail_err(VELA_ERR_INVALID_HANDLE, "unknown host");
    }
    if (g_host->closed) {
        pthread_mutex_unlock(&g_host_lock);
        return fail_err(VELA_OK, "");
    }
    g_host->closed = 1;
    VelaHostState *host = g_host;
    pthread_mutex_unlock(&g_host_lock);

    gtk_run_sync(host, do_destroy_all_windows, host);
    if (host->gtk_thread_started) {
        pthread_mutex_lock(&host->call_lock);
        host->stop_thread = 1;
        pthread_cond_signal(&host->call_cond);
        pthread_mutex_unlock(&host->call_lock);
        pthread_join(host->gtk_thread, NULL);
        host->gtk_thread_started = 0;
    }

    pthread_mutex_lock(&host->lock);
    for (uint32_t pi = 0; pi < VELA_MAX_PTYS; pi++) {
        VelaPtySlot *ps = &host->ptys[pi];
        if (ps->active) {
            if (ps->master_fd >= 0) close(ps->master_fd);
            if (!ps->exited && ps->pid > 0) {
                kill(ps->pid, SIGHUP);
                waitpid(ps->pid, NULL, WNOHANG);
            }
            memset(ps, 0, sizeof(*ps));
            ps->master_fd = -1;
            ps->pid = -1;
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
    int lfd = host->lock_fd;
    host->lock_fd = -1;
    pthread_mutex_unlock(&host->lock);
    if (lfd >= 0) {
        flock(lfd, LOCK_UN);
        close(lfd);
    }
    pthread_cond_destroy(&host->call_cond);
    pthread_cond_destroy(&host->done_cond);
    pthread_mutex_destroy(&host->call_lock);
    return fail_err(VELA_OK, "");
}

typedef struct {
    VelaHostState *host;
    uint64_t wid, rid, ng;
    int32_t i1, i2, i3, i4, status, rc;
    uint32_t u1;
    uint64_t out_u64, len;
    const char *s1, *s2, *s3, *out_s;
    const uint8_t *bytes;
} VelaLinuxCall;

static void do_window_create(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    VelaHostState *host = c->host;
    pthread_mutex_lock(&host->lock);
    VelaWinSlot *slot = NULL;
    for (uint32_t i = 0; i < VELA_MAX_WINDOWS; i++) {
        if (!host->windows[i].active) { slot = &host->windows[i]; break; }
    }
    if (!slot) {
        pthread_mutex_unlock(&host->lock);
        fail_err(VELA_ERR_PLATFORM, "max windows");
        c->out_u64 = 0;
        return;
    }
    uint64_t wid = host->next_window_id++;
    memset(slot, 0, sizeof(*slot));
    slot->window_id = wid;
    slot->nav_gen = 1;
    slot->active = 1;
    slot->host = host;
    pthread_mutex_unlock(&host->lock);

    WebKitWebContext *ctx = (c->u1 & VELA_WIN_EPHEMERAL_PROFILE) ? webkit_web_context_new_ephemeral() : webkit_web_context_new();
    webkit_web_context_register_uri_scheme(ctx, "vela", on_uri_scheme, slot, NULL);
    WebKitSecurityManager *sm = webkit_web_context_get_security_manager(ctx);
    if (sm) {
        webkit_security_manager_register_uri_scheme_as_secure(sm, "vela");
        webkit_security_manager_register_uri_scheme_as_cors_enabled(sm, "vela");
    }

    WebKitUserContentManager *ucm = webkit_user_content_manager_new();
    webkit_user_content_manager_register_script_message_handler_with_reply(ucm, "vela", NULL);
    g_signal_connect(ucm, "script-message-with-reply-received::vela", G_CALLBACK(on_script_message_with_reply), slot);

    GtkWidget *win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(win), c->s1 ? c->s1 : "Vela");
    gtk_window_set_default_size(GTK_WINDOW(win), c->i1, c->i2);
    gtk_window_set_resizable(GTK_WINDOW(win), (c->u1 & VELA_WIN_RESIZABLE) ? TRUE : FALSE);
    if (c->u1 & VELA_WIN_CUSTOM_CHROME) gtk_window_set_decorated(GTK_WINDOW(win), FALSE);

    WebKitWebView *wv = WEBKIT_WEB_VIEW(g_object_new(WEBKIT_TYPE_WEB_VIEW, "web-context", ctx, "user-content-manager", ucm, NULL));
    g_object_unref(ctx);
    g_object_unref(ucm);

    g_signal_connect(win, "delete-event", G_CALLBACK(on_delete_event), slot);
    g_signal_connect(win, "configure-event", G_CALLBACK(on_configure_event), slot);
    g_signal_connect(win, "focus-in-event", G_CALLBACK(on_focus_in_event), slot);
    g_signal_connect(win, "focus-out-event", G_CALLBACK(on_focus_out_event), slot);
    g_signal_connect(win, "key-press-event", G_CALLBACK(on_key_press_event), slot);
    g_signal_connect(wv, "decide-policy", G_CALLBACK(on_decide_policy), slot);
    g_signal_connect(wv, "load-changed", G_CALLBACK(on_load_changed), slot);
    g_signal_connect(wv, "web-process-terminated", G_CALLBACK(on_web_process_terminated), slot);

    GtkWidget *vbox = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
    gtk_box_pack_end(GTK_BOX(vbox), GTK_WIDGET(wv), TRUE, TRUE, 0);
    GtkWidget *overlay = gtk_overlay_new();
    GtkWidget *fixed = gtk_fixed_new();
    gtk_container_add(GTK_CONTAINER(overlay), vbox);
    gtk_overlay_add_overlay(GTK_OVERLAY(overlay), fixed);
    gtk_overlay_set_overlay_pass_through(GTK_OVERLAY(overlay), fixed, TRUE);
    gtk_container_add(GTK_CONTAINER(win), overlay);
    if (!(c->u1 & VELA_WIN_HIDDEN)) {
        gtk_widget_show_all(win);
    } else {
        gtk_widget_show(overlay);
        gtk_widget_show(vbox);
        gtk_widget_show(fixed);
        gtk_widget_show(GTK_WIDGET(wv));
        gtk_widget_realize(win);
    }

    pthread_mutex_lock(&host->lock);
    slot->window = win;
    slot->vbox = vbox;
    slot->fixed = fixed;
    slot->menubar = NULL;
    slot->webview = wv;
    pthread_mutex_unlock(&host->lock);
    fail_err(VELA_OK, "");
    c->out_u64 = wid;
}

uint64_t vela_window_create(uint64_t h, const char *title, int32_t w, int32_t ht, uint32_t flags) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return 0; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return 0; }
    if (!host->gtk_ready) { fail_err(VELA_ERR_PLATFORM, "GTK display unavailable"); return 0; }
    if (w <= 0 || ht <= 0) { fail_err(VELA_ERR_INVALID_ARG, "dimensions <= 0"); return 0; }
    VelaLinuxCall c = {0};
    c.host = host; c.s1 = title; c.i1 = w; c.i2 = ht; c.u1 = flags;
    gtk_run_sync(host, do_window_create, &c);
    return c.out_u64;
}

static void do_window_destroy(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    if (!s) {
        pthread_mutex_unlock(&c->host->lock);
        c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
        return;
    }
    destroy_slot_locked(c->host, s);
    pthread_mutex_unlock(&c->host->lock);
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_window_destroy(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread");
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid;
    gtk_run_sync(host, do_window_destroy, &c);
    return c.rc;
}

static void do_window_set_title(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    GtkWidget *w = s ? s->window : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!w) { c->rc = VELA_ERR_INVALID_HANDLE; return; }
    gtk_window_set_title(GTK_WINDOW(w), c->s1);
    c->rc = VELA_OK;
}

int32_t vela_window_set_title(uint64_t h, uint64_t wid, const char *title) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (!title) return VELA_ERR_INVALID_ARG;
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid; c.s1 = title;
    gtk_run_sync(host, do_window_set_title, &c);
    return c.rc;
}

static void do_window_set_bounds(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    GtkWidget *win = s ? s->window : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!win) { c->rc = VELA_ERR_INVALID_HANDLE; return; }
    gtk_window_move(GTK_WINDOW(win), c->i1, c->i2);
    gtk_window_resize(GTK_WINDOW(win), c->i3, c->i4);
    c->rc = VELA_OK;
}

int32_t vela_window_set_bounds(uint64_t h, uint64_t wid, int32_t x, int32_t y, int32_t w, int32_t ht) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (w <= 0 || ht <= 0) return VELA_ERR_INVALID_ARG;
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid; c.i1 = x; c.i2 = y; c.i3 = w; c.i4 = ht;
    gtk_run_sync(host, do_window_set_bounds, &c);
    return c.rc;
}

uint64_t vela_window_nav_generation(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return 0;
    pthread_mutex_lock(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    uint64_t ng = s ? s->nav_gen : 0;
    pthread_mutex_unlock(&host->lock);
    return ng;
}

static void do_webview_load_url(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    WebKitWebView *wv = s ? s->webview : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!wv) { c->rc = VELA_ERR_INVALID_HANDLE; return; }
    webkit_web_view_load_uri(wv, c->s1);
    c->rc = VELA_OK;
}

int32_t vela_webview_load_url(uint64_t h, uint64_t wid, const char *url) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (!url) return VELA_ERR_INVALID_ARG;
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid; c.s1 = url;
    gtk_run_sync(host, do_webview_load_url, &c);
    return c.rc;
}

static void do_webview_eval_bridge_event(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    if (!s || !s->webview) { pthread_mutex_unlock(&c->host->lock); c->rc = VELA_ERR_INVALID_HANDLE; return; }
    if (s->nav_gen != c->ng) { pthread_mutex_unlock(&c->host->lock); c->rc = VELA_ERR_STALE_GENERATION; return; }
    WebKitWebView *wv = s->webview;
    pthread_mutex_unlock(&c->host->lock);

    GString *js = g_string_new("if (window.__vela_dispatch_event) { window.__vela_dispatch_event(\"");
    for (const char *p = c->s1; *p; p++) {
        if (*p == '\\') g_string_append(js, "\\\\");
        else if (*p == '\"') g_string_append(js, "\\\"");
        else if (*p == '\n') g_string_append(js, "\\n");
        else if (*p == '\r') g_string_append(js, "\\r");
        else if (*p == '<') g_string_append(js, "\\u003c");
        else g_string_append_c(js, *p);
    }
    g_string_append(js, "\"); }");
#if WEBKIT_CHECK_VERSION(2, 40, 0)
    webkit_web_view_evaluate_javascript(wv, js->str, (gssize)js->len, NULL, NULL, NULL, NULL, NULL);
#else
    webkit_web_view_run_javascript(wv, js->str, NULL, NULL, NULL);
#endif
    g_string_free(js, TRUE);
    c->rc = VELA_OK;
}

int32_t vela_webview_eval_bridge_event(uint64_t h, uint64_t wid, uint64_t expected_ng, const char *json) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (!json) return VELA_ERR_INVALID_ARG;
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid; c.ng = expected_ng; c.s1 = json;
    gtk_run_sync(host, do_webview_eval_bridge_event, &c);
    return c.rc;
}

static void do_webview_message_reply(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    uint64_t cur_ng = 0;
    WebKitScriptMessageReply *rep = (WebKitScriptMessageReply *)pop_pending(c->host, c->rid, 0, &cur_ng);
    if (!rep) { c->rc = VELA_ERR_INVALID_HANDLE; return; }
    if (cur_ng != c->ng) {
        webkit_script_message_reply_return_error_message(rep, "stale navigation generation");
        webkit_script_message_reply_unref(rep);
        c->rc = VELA_ERR_STALE_GENERATION;
        return;
    }
    JSCContext *ctx = jsc_context_new();
    JSCValue *val = jsc_value_new_string(ctx, c->s1);
    webkit_script_message_reply_return_value(rep, val);
    g_object_unref(val);
    g_object_unref(ctx);
    webkit_script_message_reply_unref(rep);
    c->rc = VELA_OK;
}

int32_t vela_webview_message_reply(uint64_t h, uint64_t rid, uint64_t expected_ng, const char *reply) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (!reply) return VELA_ERR_INVALID_ARG;
    VelaLinuxCall c = {0};
    c.host = host; c.rid = rid; c.ng = expected_ng; c.s1 = reply;
    gtk_run_sync(host, do_webview_message_reply, &c);
    return c.rc;
}

static int32_t send_scheme_bytes(WebKitURISchemeRequest *req, int32_t status, const char *mime, const char *csp, GBytes *bytes) {
    gsize sz = 0;
    (void)g_bytes_get_data(bytes, &sz);
    GInputStream *stream = g_memory_input_stream_new_from_bytes(bytes);
    WebKitURISchemeResponse *resp = webkit_uri_scheme_response_new(stream, (gint64)sz);
    webkit_uri_scheme_response_set_status(resp, (guint)(status > 0 ? status : 200), NULL);
    webkit_uri_scheme_response_set_content_type(resp, mime ? mime : "application/octet-stream");
    SoupMessageHeaders *hdrs = soup_message_headers_new(SOUP_MESSAGE_HEADERS_RESPONSE);
    if (csp && csp[0]) soup_message_headers_append(hdrs, "Content-Security-Policy", csp);
    soup_message_headers_append(hdrs, "Cache-Control", "no-store");
    webkit_uri_scheme_response_set_http_headers(resp, hdrs);
    webkit_uri_scheme_request_finish_with_response(req, resp);
    g_object_unref(resp);
    g_object_unref(stream);
    g_bytes_unref(bytes);
    g_object_unref(req);
    return VELA_OK;
}

static void do_webview_resource_reply(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    WebKitURISchemeRequest *req = (WebKitURISchemeRequest *)pop_pending(c->host, c->rid, 1, NULL);
    if (!req) { c->rc = VELA_ERR_INVALID_HANDLE; return; }
    GBytes *bytes = g_bytes_new((c->bytes && c->len > 0) ? c->bytes : (const uint8_t *)"", (c->bytes && c->len > 0) ? (gsize)c->len : 0);
    c->rc = send_scheme_bytes(req, c->status, c->s1, c->s2, bytes);
}

int32_t vela_webview_resource_reply(uint64_t h, uint64_t rid, int32_t status, const char *mime, const char *csp, const uint8_t *body, uint64_t len) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    VelaLinuxCall c = {0};
    c.host = host; c.rid = rid; c.status = status; c.s1 = mime; c.s2 = csp; c.bytes = body; c.len = len;
    gtk_run_sync(host, do_webview_resource_reply, &c);
    return c.rc;
}

static void do_webview_resource_reply_file(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    WebKitURISchemeRequest *req = (WebKitURISchemeRequest *)pop_pending(c->host, c->rid, 1, NULL);
    if (!req) { c->rc = VELA_ERR_INVALID_HANDLE; return; }
    gchar *contents = NULL;
    gsize len = 0;
    if (!g_file_get_contents(c->s3, &contents, &len, NULL)) {
        GBytes *nf = g_bytes_new_static("Not Found", 9);
        c->rc = send_scheme_bytes(req, 404, "text/plain; charset=utf-8", c->s2, nf);
        return;
    }
    GBytes *bytes = g_bytes_new_take(contents, len);
    c->rc = send_scheme_bytes(req, c->status, c->s1, c->s2, bytes);
}

int32_t vela_webview_resource_reply_file(uint64_t h, uint64_t rid, int32_t status, const char *mime, const char *csp, const char *path) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    if (!path) return VELA_ERR_INVALID_ARG;
    VelaLinuxCall c = {0};
    c.host = host; c.rid = rid; c.status = status; c.s1 = mime; c.s2 = csp; c.s3 = path;
    gtk_run_sync(host, do_webview_resource_reply_file, &c);
    return c.rc;
}

typedef struct {
    int32_t done;
    int32_t rc;
    cairo_surface_t *surface;
} VelaLinuxSnapCtx;

static void on_snapshot_ready(GObject *src, GAsyncResult *res, gpointer user_data) {
    VelaLinuxSnapCtx *sc = (VelaLinuxSnapCtx *)user_data;
    GError *err = NULL;
    sc->surface = webkit_web_view_get_snapshot_finish(WEBKIT_WEB_VIEW(src), res, &err);
    if (err) {
        g_error_free(err);
        sc->rc = VELA_ERR_PLATFORM;
    } else {
        sc->rc = sc->surface ? VELA_OK : VELA_ERR_PLATFORM;
    }
    sc->done = 1;
}

static void do_webview_snapshot_png(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    WebKitWebView *wv = (s && s->active) ? s->webview : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!wv) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "invalid window"); return; }
    VelaLinuxSnapCtx sc = {0, VELA_ERR_PLATFORM, NULL};
    webkit_web_view_get_snapshot(wv, WEBKIT_SNAPSHOT_REGION_VISIBLE, WEBKIT_SNAPSHOT_OPTIONS_NONE, NULL, on_snapshot_ready, &sc);
    GMainContext *ctx = g_main_context_default();
    int it = 0;
    while (!sc.done && it < 400) {
        if (g_main_context_pending(ctx)) {
            g_main_context_iteration(ctx, FALSE);
        } else {
            g_usleep(5000);
            g_main_context_iteration(ctx, FALSE);
        }
        it++;
    }
    if (!sc.done || !sc.surface || sc.rc != VELA_OK) {
        if (sc.surface) cairo_surface_destroy(sc.surface);
        c->rc = fail_err(VELA_ERR_PLATFORM, "snapshot capture failed");
        return;
    }
    cairo_status_t st = cairo_surface_write_to_png(sc.surface, c->s1);
    cairo_surface_destroy(sc.surface);
    c->rc = (st == CAIRO_STATUS_SUCCESS) ? fail_err(VELA_OK, "") : fail_err(VELA_ERR_PLATFORM, "cairo PNG write failed");
}

int32_t vela_webview_snapshot_png(uint64_t h, uint64_t wid, const char *png_path) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!host->gtk_ready) return fail_err(VELA_ERR_UNSUPPORTED, "GTK display unavailable");
    if (!png_path || !png_path[0]) return fail_err(VELA_ERR_INVALID_ARG, "png_path required");
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid; c.s1 = png_path;
    gtk_run_sync(host, do_webview_snapshot_png, &c);
    return c.rc;
}

int32_t vela_platform_wake(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    g_main_context_wakeup(NULL);
    return VELA_OK;
}

static void do_platform_pump_once(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    GMainContext *ctx = g_main_context_default();
    if (c->i1 <= 0) {
        while (g_main_context_pending(ctx)) g_main_context_iteration(ctx, FALSE);
        c->rc = VELA_OK;
        return;
    }
    int32_t timed_out = 0;
    guint tid = g_timeout_add((guint)c->i1, on_pump_timeout, &timed_out);
    g_main_context_iteration(ctx, TRUE);
    if (!timed_out) g_source_remove(tid);
    while (g_main_context_pending(ctx)) g_main_context_iteration(ctx, FALSE);
    c->rc = VELA_OK;
}

int32_t vela_platform_pump_once(uint64_t h, int32_t timeout_ms) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (!is_main_thread(host)) return VELA_ERR_NOT_MAIN_THREAD;
    VelaLinuxCall c = {0};
    c.host = host; c.i1 = timeout_ms;
    gtk_run_sync(host, do_platform_pump_once, &c);
    return c.rc;
}

int32_t vela_platform_poll_event(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) return 0;
    pthread_mutex_lock(&host->lock);
    if (host->has_current) { free_ev(&host->current_event); host->has_current = 0; }
    if (host->q_count == 0) { pthread_mutex_unlock(&host->lock); return 0; }
    host->current_event = host->queue[host->q_head];
    memset(&host->queue[host->q_head], 0, sizeof(VelaQueuedEvent));
    host->q_head = (host->q_head + 1u) % VELA_EVENT_QUEUE_CAP;
    host->q_count--;
    host->has_current = 1;
    pthread_mutex_unlock(&host->lock);
    return 1;
}

int32_t vela_event_kind(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current) ? s->current_event.kind : VELA_EVENT_NONE; }
uint64_t vela_event_window_id(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current) ? s->current_event.window_id : 0; }
uint64_t vela_event_request_id(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current) ? s->current_event.request_id : 0; }
uint64_t vela_event_nav_gen(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current) ? s->current_event.nav_gen : 0; }
int32_t vela_event_is_main_frame(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current) ? s->current_event.is_main_frame : 0; }
const char *vela_event_origin(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current && s->current_event.origin) ? s->current_event.origin : ""; }
const char *vela_event_payload(uint64_t h) { VelaHostState *s = lookup_host(h); return (s && s->has_current && s->current_event.payload) ? s->current_event.payload : ""; }
int32_t vela_event_ack(uint64_t h) {
    VelaHostState *s = lookup_host(h);
    if (!s) return VELA_ERR_INVALID_HANDLE;
    pthread_mutex_lock(&s->lock);
    if (s->has_current) { free_ev(&s->current_event); s->has_current = 0; }
    pthread_mutex_unlock(&s->lock);
    return VELA_OK;
}

static const char *set_linux_service_str(VelaHostState *host, const char *s);

static GtkWindow *first_active_gtk_win(VelaHostState *host) {
    pthread_mutex_lock(&host->lock);
    GtkWindow *w = NULL;
    for (uint32_t i = 0; i < VELA_MAX_WINDOWS; i++) {
        if (host->windows[i].active && host->windows[i].window) {
            w = GTK_WINDOW(host->windows[i].window);
            break;
        }
    }
    pthread_mutex_unlock(&host->lock);
    return w;
}

static void do_clipboard_get_text(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    GtkClipboard *cb = gtk_clipboard_get(GDK_SELECTION_CLIPBOARD);
    gchar *txt = cb ? gtk_clipboard_wait_for_text(cb) : NULL;
    c->out_s = set_linux_service_str(c->host, txt ? txt : "");
    if (txt) g_free(txt);
    c->rc = fail_err(VELA_OK, "");
}

const char *vela_clipboard_get_text(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    if (!host->gtk_ready) { fail_err(VELA_ERR_UNSUPPORTED, "GTK display unavailable for clipboard"); return ""; }
    VelaLinuxCall c = {0};
    c.host = host;
    gtk_run_sync(host, do_clipboard_get_text, &c);
    return c.out_s ? c.out_s : "";
}

static void do_clipboard_set_text(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    GtkClipboard *cb = gtk_clipboard_get(GDK_SELECTION_CLIPBOARD);
    if (!cb) { c->rc = fail_err(VELA_ERR_UNSUPPORTED, "GTK clipboard unavailable"); return; }
    gtk_clipboard_set_text(cb, c->s1, -1);
    gtk_clipboard_store(cb);
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_clipboard_set_text(uint64_t h, const char *utf8_text) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!utf8_text) return fail_err(VELA_ERR_INVALID_ARG, "utf8_text NULL");
    if (!host->gtk_ready) return fail_err(VELA_ERR_UNSUPPORTED, "GTK display unavailable for clipboard");
    VelaLinuxCall c = {0};
    c.host = host; c.s1 = utf8_text;
    gtk_run_sync(host, do_clipboard_set_text, &c);
    return c.rc;
}

static void do_dialog_open_file(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    GtkFileChooserNative *dlg = gtk_file_chooser_native_new(
        c->s1 && c->s1[0] ? c->s1 : "Open File",
        first_active_gtk_win(c->host),
        GTK_FILE_CHOOSER_ACTION_OPEN,
        "_Open", "_Cancel");
    if (!dlg) { c->out_s = ""; c->rc = fail_err(VELA_ERR_PLATFORM, "gtk_file_chooser_native_new failed"); return; }
    gtk_file_chooser_set_select_multiple(GTK_FILE_CHOOSER(dlg), c->i1 ? TRUE : FALSE);
    gint res = gtk_native_dialog_run(GTK_NATIVE_DIALOG(dlg));
    if (res == GTK_RESPONSE_ACCEPT) {
        GSList *files = gtk_file_chooser_get_filenames(GTK_FILE_CHOOSER(dlg));
        size_t total = 1;
        for (GSList *it = files; it; it = it->next) {
            const char *fp = (const char *)it->data;
            if (fp) total += strlen(fp) + 1;
        }
        char *joined = (char *)malloc(total);
        if (joined) {
            joined[0] = '\0';
            size_t off = 0;
            for (GSList *it = files; it; it = it->next) {
                const char *fp = (const char *)it->data;
                if (!fp || !fp[0]) continue;
                if (off > 0) joined[off++] = '\n';
                size_t fl = strlen(fp);
                memcpy(joined + off, fp, fl);
                off += fl;
            }
            joined[off] = '\0';
            c->out_s = set_linux_service_str(c->host, joined);
            free(joined);
        } else {
            c->out_s = "";
        }
        g_slist_free_full(files, g_free);
    } else {
        c->out_s = "";
    }
    g_object_unref(dlg);
    c->rc = fail_err(VELA_OK, "");
}

const char *vela_dialog_open_file(uint64_t h, const char *title, int32_t multiple) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    if (!host->gtk_ready) { fail_err(VELA_ERR_UNSUPPORTED, "GTK display unavailable for dialog"); return ""; }
    VelaLinuxCall c = {0};
    c.host = host; c.s1 = title; c.i1 = multiple;
    gtk_run_sync(host, do_dialog_open_file, &c);
    return c.out_s ? c.out_s : "";
}

static void do_dialog_open_folder(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    GtkFileChooserNative *dlg = gtk_file_chooser_native_new(
        c->s1 && c->s1[0] ? c->s1 : "Open Folder",
        first_active_gtk_win(c->host),
        GTK_FILE_CHOOSER_ACTION_SELECT_FOLDER,
        "_Open", "_Cancel");
    if (!dlg) { c->out_s = ""; c->rc = fail_err(VELA_ERR_PLATFORM, "gtk_file_chooser_native_new failed"); return; }
    gint res = gtk_native_dialog_run(GTK_NATIVE_DIALOG(dlg));
    if (res == GTK_RESPONSE_ACCEPT) {
        gchar *fp = gtk_file_chooser_get_filename(GTK_FILE_CHOOSER(dlg));
        c->out_s = set_linux_service_str(c->host, fp ? fp : "");
        if (fp) g_free(fp);
    } else {
        c->out_s = "";
    }
    g_object_unref(dlg);
    c->rc = fail_err(VELA_OK, "");
}

const char *vela_dialog_open_folder(uint64_t h, const char *title) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    if (!host->gtk_ready) { fail_err(VELA_ERR_UNSUPPORTED, "GTK display unavailable for dialog"); return ""; }
    VelaLinuxCall c = {0};
    c.host = host; c.s1 = title;
    gtk_run_sync(host, do_dialog_open_folder, &c);
    return c.out_s ? c.out_s : "";
}

static void do_dialog_save_file(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    GtkFileChooserNative *dlg = gtk_file_chooser_native_new(
        c->s1 && c->s1[0] ? c->s1 : "Save File",
        first_active_gtk_win(c->host),
        GTK_FILE_CHOOSER_ACTION_SAVE,
        "_Save", "_Cancel");
    if (!dlg) { c->out_s = ""; c->rc = fail_err(VELA_ERR_PLATFORM, "gtk_file_chooser_native_new failed"); return; }
    gtk_file_chooser_set_do_overwrite_confirmation(GTK_FILE_CHOOSER(dlg), TRUE);
    if (c->s2 && c->s2[0]) gtk_file_chooser_set_current_name(GTK_FILE_CHOOSER(dlg), c->s2);
    gint res = gtk_native_dialog_run(GTK_NATIVE_DIALOG(dlg));
    if (res == GTK_RESPONSE_ACCEPT) {
        gchar *fp = gtk_file_chooser_get_filename(GTK_FILE_CHOOSER(dlg));
        c->out_s = set_linux_service_str(c->host, fp ? fp : "");
        if (fp) g_free(fp);
    } else {
        c->out_s = "";
    }
    g_object_unref(dlg);
    c->rc = fail_err(VELA_OK, "");
}

const char *vela_dialog_save_file(uint64_t h, const char *title, const char *default_name) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    if (!host->gtk_ready) { fail_err(VELA_ERR_UNSUPPORTED, "GTK display unavailable for dialog"); return ""; }
    VelaLinuxCall c = {0};
    c.host = host; c.s1 = title; c.s2 = default_name;
    gtk_run_sync(host, do_dialog_save_file, &c);
    return c.out_s ? c.out_s : "";
}

static void do_dialog_message_box(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    GtkMessageType mtype = GTK_MESSAGE_INFO;
    if (c->s3 && strcmp(c->s3, "warning") == 0) mtype = GTK_MESSAGE_WARNING;
    else if (c->s3 && strcmp(c->s3, "error") == 0) mtype = GTK_MESSAGE_ERROR;
    GtkWidget *dlg = gtk_message_dialog_new(
        first_active_gtk_win(c->host),
        GTK_DIALOG_MODAL,
        mtype,
        GTK_BUTTONS_OK,
        "%s",
        c->s2 ? c->s2 : "");
    if (!dlg) { c->rc = fail_err(VELA_ERR_PLATFORM, "gtk_message_dialog_new failed"); return; }
    gtk_window_set_title(GTK_WINDOW(dlg), c->s1 && c->s1[0] ? c->s1 : "Vela");
    gtk_dialog_run(GTK_DIALOG(dlg));
    gtk_widget_destroy(dlg);
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_dialog_message_box(uint64_t h, const char *title, const char *body, const char *kind) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!host->gtk_ready) return fail_err(VELA_ERR_UNSUPPORTED, "GTK display unavailable for dialog");
    VelaLinuxCall c = {0};
    c.host = host; c.s1 = title; c.s2 = body; c.s3 = kind;
    gtk_run_sync(host, do_dialog_message_box, &c);
    return c.rc;
}

static void do_window_set_state(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    GtkWidget *w = s ? s->window : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!w) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "unknown window"); return; }
    switch (c->i1) {
        case VELA_WIN_OP_MINIMIZE: gtk_window_iconify(GTK_WINDOW(w)); break;
        case VELA_WIN_OP_MAXIMIZE: gtk_window_maximize(GTK_WINDOW(w)); break;
        case VELA_WIN_OP_RESTORE: gtk_window_deiconify(GTK_WINDOW(w)); gtk_window_unmaximize(GTK_WINDOW(w)); break;
        case VELA_WIN_OP_FULLSCREEN_ENTER: gtk_window_fullscreen(GTK_WINDOW(w)); break;
        case VELA_WIN_OP_FULLSCREEN_EXIT: gtk_window_unfullscreen(GTK_WINDOW(w)); break;
        case VELA_WIN_OP_FOCUS: gtk_window_present(GTK_WINDOW(w)); break;
        case VELA_WIN_OP_ALWAYS_ON_TOP_ON: gtk_window_set_keep_above(GTK_WINDOW(w), TRUE); break;
        case VELA_WIN_OP_ALWAYS_ON_TOP_OFF: gtk_window_set_keep_above(GTK_WINDOW(w), FALSE); break;
        default: c->rc = fail_err(VELA_ERR_INVALID_ARG, "invalid state_op"); return;
    }
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_window_set_state(uint64_t h, uint64_t wid, int32_t state_op) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (state_op < VELA_WIN_OP_MINIMIZE || state_op > VELA_WIN_OP_ALWAYS_ON_TOP_OFF) {
        return fail_err(VELA_ERR_INVALID_ARG, "invalid window state_op");
    }
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid; c.i1 = state_op;
    gtk_run_sync(host, do_window_set_state, &c);
    return c.rc;
}

int32_t vela_window_set_effect(uint64_t h, uint64_t wid, int32_t effect_kind) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    pthread_mutex_lock(&host->lock);
    VelaWinSlot *s = find_win_locked(host, wid);
    pthread_mutex_unlock(&host->lock);
    if (!s) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
    if (effect_kind == VELA_EFFECT_NONE) return fail_err(VELA_OK, "");
    if (effect_kind < VELA_EFFECT_NONE || effect_kind > VELA_EFFECT_ACRYLIC) {
        return fail_err(VELA_ERR_INVALID_ARG, "unknown effect_kind");
    }
    return fail_err(VELA_ERR_UNSUPPORTED, "blur/vibrancy/mica effects unsupported on Linux GTK3 leaf shim");
}

static void do_platform_system_theme(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    gboolean prefer_dark = FALSE;
    GtkSettings *settings = gtk_settings_get_default();
    if (settings) g_object_get(settings, "gtk-application-prefer-dark-theme", &prefer_dark, NULL);
    fail_err(VELA_OK, "");
    c->rc = prefer_dark ? 1 : 0;
}

int32_t vela_platform_system_theme(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return -VELA_ERR_INVALID_HANDLE; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return -VELA_ERR_NOT_MAIN_THREAD; }
    if (!host->gtk_ready) { fail_err(VELA_OK, ""); return 0; }
    VelaLinuxCall c = {0};
    c.host = host;
    gtk_run_sync(host, do_platform_system_theme, &c);
    return c.rc;
}

static void do_webview_set_zoom(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    WebKitWebView *wv = s ? s->webview : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!wv) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "unknown window"); return; }
    webkit_web_view_set_zoom_level(wv, (gdouble)c->i1 / 100.0);
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_webview_set_zoom(uint64_t h, uint64_t wid, int32_t zoom_pct) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (zoom_pct < 25 || zoom_pct > 500) {
        return fail_err(VELA_ERR_INVALID_ARG, "zoom_pct must be between 25 and 500");
    }
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid; c.i1 = zoom_pct;
    gtk_run_sync(host, do_webview_set_zoom, &c);
    return c.rc;
}

static void do_webview_nav_action(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    WebKitWebView *wv = s ? s->webview : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!wv) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "unknown window"); return; }
    switch (c->i1) {
        case VELA_WEBVIEW_NAV_RELOAD: webkit_web_view_reload(wv); break;
        case VELA_WEBVIEW_NAV_BACK:
            if (webkit_web_view_can_go_back(wv)) webkit_web_view_go_back(wv);
            break;
        case VELA_WEBVIEW_NAV_FORWARD:
            if (webkit_web_view_can_go_forward(wv)) webkit_web_view_go_forward(wv);
            break;
        case VELA_WEBVIEW_NAV_STOP: webkit_web_view_stop_loading(wv); break;
        default: c->rc = fail_err(VELA_ERR_INVALID_ARG, "invalid webview nav action"); return;
    }
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_webview_nav_action(uint64_t h, uint64_t wid, int32_t action) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (action < VELA_WEBVIEW_NAV_RELOAD || action > VELA_WEBVIEW_NAV_STOP) {
        return fail_err(VELA_ERR_INVALID_ARG, "invalid webview nav action");
    }
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid; c.i1 = action;
    gtk_run_sync(host, do_webview_nav_action, &c);
    return c.rc;
}

static const char *set_linux_service_str(VelaHostState *host, const char *s) {
    pthread_mutex_lock(&host->lock);
    free(host->service_str);
    host->service_str = strdup(s ? s : "");
    const char *res = host->service_str ? host->service_str : "";
    pthread_mutex_unlock(&host->lock);
    return res;
}

static void do_webview_clear_data(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    WebKitWebView *wv = s ? s->webview : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!wv) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "unknown window"); return; }
    WebKitWebsiteDataManager *dm = webkit_web_view_get_website_data_manager(wv);
    if (dm) webkit_website_data_manager_clear(dm, WEBKIT_WEBSITE_DATA_ALL, 0, NULL, NULL, NULL);
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_webview_clear_data(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid;
    gtk_run_sync(host, do_webview_clear_data, &c);
    return c.rc;
}

static void do_webview_print_pdf(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    WebKitWebView *wv = s ? s->webview : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!wv) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "unknown window"); return; }
    gchar *abs_path = g_canonicalize_filename(c->s1, NULL);
    gchar *uri = abs_path ? g_filename_to_uri(abs_path, NULL, NULL) : NULL;
    g_free(abs_path);
    if (!uri) { c->rc = fail_err(VELA_ERR_INVALID_ARG, "invalid pdf_path"); return; }
    WebKitPrintOperation *op = webkit_print_operation_new(wv);
    GtkPrintSettings *ps = gtk_print_settings_new();
    gtk_print_settings_set_printer(ps, "Print to File");
    gtk_print_settings_set(ps, GTK_PRINT_SETTINGS_OUTPUT_URI, uri);
    webkit_print_operation_set_print_settings(op, ps);
    webkit_print_operation_print(op);
    g_object_unref(ps);
    g_object_unref(op);
    g_free(uri);
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_webview_print_pdf(uint64_t h, uint64_t wid, const char *pdf_path) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!pdf_path || !pdf_path[0]) return fail_err(VELA_ERR_INVALID_ARG, "pdf_path required");
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid; c.s1 = pdf_path;
    gtk_run_sync(host, do_webview_print_pdf, &c);
    return c.rc;
}

static void do_window_set_drag_drop(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    WebKitWebView *wv = s ? s->webview : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!wv) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "unknown window"); return; }
    if (c->i1) {
        GtkTargetEntry targets[] = {{(gchar *)"text/uri-list", 0, 0}};
        gtk_drag_dest_set(GTK_WIDGET(wv), GTK_DEST_DEFAULT_ALL, targets, 1, GDK_ACTION_COPY);
        g_signal_handlers_disconnect_by_func(wv, (gpointer)on_drag_data_received, s);
        g_signal_connect(wv, "drag-data-received", G_CALLBACK(on_drag_data_received), s);
    } else {
        gtk_drag_dest_unset(GTK_WIDGET(wv));
    }
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_window_set_drag_drop(uint64_t h, uint64_t wid, int32_t enabled) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid; c.i1 = enabled;
    gtk_run_sync(host, do_window_set_drag_drop, &c);
    return c.rc;
}

static void do_screen_get_monitors_json(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    GdkDisplay *disp = gdk_display_get_default();
    if (!disp) { fail_err(VELA_OK, ""); c->out_s = set_linux_service_str(c->host, "[]"); return; }
    int n = gdk_display_get_n_monitors(disp);
    char buf[2048];
    size_t off = 0;
    off += (size_t)snprintf(buf + off, sizeof(buf) - off, "[");
    for (int i = 0; i < n && off + 160 < sizeof(buf); i++) {
        GdkMonitor *m = gdk_display_get_monitor(disp, i);
        GdkRectangle geom = {0, 0, 0, 0};
        if (m) gdk_monitor_get_geometry(m, &geom);
        int scale = m ? gdk_monitor_get_scale_factor(m) : 1;
        gboolean prim = m ? gdk_monitor_is_primary(m) : (i == 0);
        off += (size_t)snprintf(buf + off, sizeof(buf) - off,
            "%s{\"id\":%d,\"name\":\"Monitor %d\",\"x\":%d,\"y\":%d,\"width\":%d,\"height\":%d,\"scale_pct\":%d,\"primary\":%s}",
            (i > 0) ? "," : "", i, i + 1, geom.x, geom.y, geom.width, geom.height, (scale > 0 ? scale * 100 : 100), prim ? "true" : "false");
    }
    snprintf(buf + off, sizeof(buf) - off, "]");
    fail_err(VELA_OK, "");
    c->out_s = set_linux_service_str(c->host, buf);
}

const char *vela_screen_get_monitors_json(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return "[]"; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return "[]"; }
    if (!host->gtk_ready) { fail_err(VELA_OK, ""); return set_linux_service_str(host, "[]"); }
    VelaLinuxCall c = {0};
    c.host = host;
    gtk_run_sync(host, do_screen_get_monitors_json, &c);
    return c.out_s ? c.out_s : "[]";
}

static void do_screen_cursor_pos_json(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    int x = 0, y = 0;
    GdkDisplay *disp = gdk_display_get_default();
    GdkSeat *seat = disp ? gdk_display_get_default_seat(disp) : NULL;
    GdkDevice *ptr_dev = seat ? gdk_seat_get_pointer(seat) : NULL;
    if (ptr_dev) gdk_device_get_position(ptr_dev, NULL, &x, &y);
    char buf[64];
    snprintf(buf, sizeof(buf), "{\"x\":%d,\"y\":%d}", x, y);
    fail_err(VELA_OK, "");
    c->out_s = set_linux_service_str(c->host, buf);
}

const char *vela_screen_cursor_pos_json(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return "{\"x\":0,\"y\":0}"; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return "{\"x\":0,\"y\":0}"; }
    if (!host->gtk_ready) { fail_err(VELA_OK, ""); return set_linux_service_str(host, "{\"x\":0,\"y\":0}"); }
    VelaLinuxCall c = {0};
    c.host = host;
    gtk_run_sync(host, do_screen_cursor_pos_json, &c);
    return c.out_s ? c.out_s : "{\"x\":0,\"y\":0}";
}

static void do_menu_set_app_menu(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    VelaHostState *host = c->host;
    pthread_mutex_lock(&host->lock);
    VelaWinSlot *slot = NULL;
    for (uint32_t i = 0; i < VELA_MAX_WINDOWS; i++) {
        if (host->windows[i].active && host->windows[i].vbox) { slot = &host->windows[i]; break; }
    }
    pthread_mutex_unlock(&host->lock);
    if (!slot) {
        c->rc = fail_err(VELA_OK, "");
        return;
    }
    if (slot->menubar) {
        gtk_widget_destroy(slot->menubar);
        slot->menubar = NULL;
    }
    GtkWidget *bar = gtk_menu_bar_new();
    GtkWidget *root_item = gtk_menu_item_new_with_label("Menu");
    GtkWidget *submenu = gtk_menu_new();
    gtk_menu_item_set_submenu(GTK_MENU_ITEM(root_item), submenu);
    gtk_menu_shell_append(GTK_MENU_SHELL(bar), root_item);

    gchar **lines = g_strsplit(c->s1 ? c->s1 : "", "\n", 128);
    int added = 0;
    for (int i = 0; lines && lines[i] != NULL; i++) {
        if (!lines[i][0]) continue;
        gchar **cols = g_strsplit(lines[i], "\t", 4);
        const char *item_id = (cols && cols[0]) ? cols[0] : "";
        const char *label = (cols && cols[0] && cols[1]) ? cols[1] : "";
        gboolean enabled = (cols && cols[0] && cols[1] && cols[2] && cols[3]) ? (strcmp(cols[3], "1") == 0) : TRUE;
        if (strcmp(item_id, "---") == 0 || !label[0]) {
            GtkWidget *sep = gtk_separator_menu_item_new();
            gtk_menu_shell_append(GTK_MENU_SHELL(submenu), sep);
        } else {
            GtkWidget *mi = gtk_menu_item_new_with_label(label);
            g_object_set_data_full(G_OBJECT(mi), "vela_item_id", g_strdup(item_id), g_free);
            gtk_widget_set_sensitive(mi, enabled);
            g_signal_connect(mi, "activate", G_CALLBACK(on_menu_item_activate), host);
            gtk_menu_shell_append(GTK_MENU_SHELL(submenu), mi);
            added++;
        }
        if (cols) g_strfreev(cols);
    }
    if (lines) g_strfreev(lines);

    if (added > 0) {
        gtk_box_pack_start(GTK_BOX(slot->vbox), bar, FALSE, FALSE, 0);
        gtk_widget_show_all(bar);
        slot->menubar = bar;
    } else {
        gtk_widget_destroy(bar);
    }
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_menu_set_app_menu(uint64_t h, const char *items_spec) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!items_spec) return fail_err(VELA_ERR_INVALID_ARG, "items_spec NULL");
    if (!host->gtk_ready) return fail_err(VELA_OK, "");
    VelaLinuxCall c = {0};
    c.host = host; c.s1 = items_spec;
    gtk_run_sync(host, do_menu_set_app_menu, &c);
    return c.rc;
}

int32_t vela_tray_set(uint64_t h, int32_t visible, const char *tooltip) {
    (void)visible; (void)tooltip;
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    return fail_err(VELA_ERR_UNSUPPORTED, "tray unsupported without AppIndicator portal");
}

static void do_window_get_bounds_json(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    GtkWidget *win = s ? s->window : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!win) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid window"); c->out_s = "{}"; return; }
    gint x = 0, y = 0, w = 0, h = 0;
    gtk_window_get_position(GTK_WINDOW(win), &x, &y);
    gtk_window_get_size(GTK_WINDOW(win), &w, &h);
    char buf[128];
    snprintf(buf, sizeof(buf), "{\"x\":%d,\"y\":%d,\"width\":%d,\"height\":%d}", (int)x, (int)y, (int)w, (int)h);
    fail_err(VELA_OK, "");
    c->out_s = set_linux_service_str(c->host, buf);
}

const char *vela_window_get_bounds_json(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return "{}"; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return "{}"; }
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid;
    gtk_run_sync(host, do_window_get_bounds_json, &c);
    return c.out_s ? c.out_s : "{}";
}

static VelaPtySlot *find_pty_locked(VelaHostState *host, uint64_t pid_id) {
    if (!pid_id) return NULL;
    for (uint32_t i = 0; i < VELA_MAX_PTYS; i++) {
        if (host->ptys[i].active && host->ptys[i].pty_id == pid_id) return &host->ptys[i];
    }
    return NULL;
}

uint64_t vela_pty_spawn(uint64_t h, const char *shell_path, const char *cwd, int32_t cols, int32_t rows) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return 0; }
    if (!shell_path || !shell_path[0]) { fail_err(VELA_ERR_INVALID_ARG, "shell_path required"); return 0; }
    if (cols < 10 || cols > 500 || rows < 4 || rows > 200) { fail_err(VELA_ERR_INVALID_ARG, "cols/rows out of range"); return 0; }

    pthread_mutex_lock(&host->lock);
    VelaPtySlot *free_slot = NULL;
    for (uint32_t i = 0; i < VELA_MAX_PTYS; i++) {
        if (!host->ptys[i].active) { free_slot = &host->ptys[i]; break; }
    }
    pthread_mutex_unlock(&host->lock);
    if (!free_slot) { fail_err(VELA_ERR_QUEUE_FULL, "pty slot limit reached"); return 0; }

    struct winsize ws;
    memset(&ws, 0, sizeof(ws));
    ws.ws_row = (unsigned short)rows;
    ws.ws_col = (unsigned short)cols;
    int master_fd = -1;
    pid_t pid = forkpty(&master_fd, NULL, NULL, &ws);
    if (pid < 0) {
        fail_err(VELA_ERR_PLATFORM, "forkpty failed");
        return 0;
    }
    if (pid == 0) {
        if (cwd && cwd[0]) {
            if (chdir(cwd) != 0) _exit(126);
        }
        setenv("TERM", "xterm-256color", 1);
        execl(shell_path, shell_path, (char *)NULL);
        _exit(127);
    }
    int flags = fcntl(master_fd, F_GETFL, 0);
    if (flags >= 0) fcntl(master_fd, F_SETFL, flags | O_NONBLOCK);

    pthread_mutex_lock(&host->lock);
    uint64_t new_id = 0;
    VelaPtySlot *slot = NULL;
    for (uint32_t i = 0; i < VELA_MAX_PTYS; i++) {
        if (!host->ptys[i].active) { slot = &host->ptys[i]; break; }
    }
    if (slot) {
        new_id = host->next_pty_id++;
        slot->active = 1;
        slot->exited = 0;
        slot->pty_id = new_id;
        slot->master_fd = master_fd;
        slot->pid = pid;
    }
    pthread_mutex_unlock(&host->lock);
    if (!new_id) {
        close(master_fd);
        kill(pid, SIGHUP);
        waitpid(pid, NULL, 0);
        fail_err(VELA_ERR_QUEUE_FULL, "pty slot limit reached");
        return 0;
    }
    fail_err(VELA_OK, "");
    return new_id;
}

int32_t vela_pty_write(uint64_t h, uint64_t pty_id, const char *utf8_data, int32_t data_len) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!utf8_data || data_len < 0) return fail_err(VELA_ERR_INVALID_ARG, "invalid pty write data");
    if (data_len == 0) return fail_err(VELA_OK, "");
    pthread_mutex_lock(&host->lock);
    VelaPtySlot *s = find_pty_locked(host, pty_id);
    int fd = s ? s->master_fd : -1;
    pthread_mutex_unlock(&host->lock);
    if (fd < 0) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid pty id");
    ssize_t wr = write(fd, utf8_data, (size_t)data_len);
    if (wr < 0) return fail_err(VELA_ERR_PLATFORM, "pty write failed");
    return fail_err(VELA_OK, "");
}

const char *vela_pty_read(uint64_t h, uint64_t pty_id, int32_t max_bytes) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (max_bytes <= 0) { fail_err(VELA_ERR_INVALID_ARG, "max_bytes must be positive"); return ""; }
    int32_t cap = max_bytes > 65536 ? 65536 : max_bytes;
    pthread_mutex_lock(&host->lock);
    VelaPtySlot *s = find_pty_locked(host, pty_id);
    int fd = s ? s->master_fd : -1;
    pthread_mutex_unlock(&host->lock);
    if (fd < 0) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid pty id"); return ""; }
    char *buf = (char *)malloc((size_t)cap + 1u);
    if (!buf) { fail_err(VELA_ERR_PLATFORM, "oom"); return ""; }
    ssize_t n = read(fd, buf, (size_t)cap);
    if (n < 0) {
        free(buf);
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EIO) {
            fail_err(VELA_OK, "");
            return set_linux_service_str(host, "");
        }
        fail_err(VELA_ERR_PLATFORM, "pty read failed");
        return "";
    }
    buf[n] = '\0';
    for (ssize_t i = 0; i < n; i++) {
        if (buf[i] == '\0') buf[i] = ' ';
    }
    fail_err(VELA_OK, "");
    const char *res = set_linux_service_str(host, buf);
    free(buf);
    return res;
}

int32_t vela_pty_resize(uint64_t h, uint64_t pty_id, int32_t cols, int32_t rows) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (cols < 10 || cols > 500 || rows < 4 || rows > 200) return fail_err(VELA_ERR_INVALID_ARG, "cols/rows out of range");
    pthread_mutex_lock(&host->lock);
    VelaPtySlot *s = find_pty_locked(host, pty_id);
    int fd = s ? s->master_fd : -1;
    pthread_mutex_unlock(&host->lock);
    if (fd < 0) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid pty id");
    struct winsize ws;
    memset(&ws, 0, sizeof(ws));
    ws.ws_row = (unsigned short)rows;
    ws.ws_col = (unsigned short)cols;
    if (ioctl(fd, TIOCSWINSZ, &ws) != 0) return fail_err(VELA_ERR_PLATFORM, "TIOCSWINSZ failed");
    return fail_err(VELA_OK, "");
}

int32_t vela_pty_is_alive(uint64_t h, uint64_t pty_id) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return 0; }
    pthread_mutex_lock(&host->lock);
    VelaPtySlot *s = find_pty_locked(host, pty_id);
    if (!s) { pthread_mutex_unlock(&host->lock); fail_err(VELA_OK, ""); return 0; }
    int32_t alive = 0;
    if (!s->exited && s->pid > 0) {
        int st = 0;
        pid_t r = waitpid(s->pid, &st, WNOHANG);
        if (r == 0) {
            alive = 1;
        } else {
            s->exited = 1;
            s->pid = -1;
            alive = 0;
        }
    }
    pthread_mutex_unlock(&host->lock);
    fail_err(VELA_OK, "");
    return alive;
}

int32_t vela_pty_close(uint64_t h, uint64_t pty_id) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    pthread_mutex_lock(&host->lock);
    VelaPtySlot *s = find_pty_locked(host, pty_id);
    if (!s) { pthread_mutex_unlock(&host->lock); return fail_err(VELA_ERR_INVALID_HANDLE, "invalid pty id"); }
    int fd = s->master_fd;
    pid_t pid = s->exited ? -1 : s->pid;
    memset(s, 0, sizeof(*s));
    s->master_fd = -1;
    s->pid = -1;
    pthread_mutex_unlock(&host->lock);
    if (fd >= 0) close(fd);
    if (pid > 0) {
        kill(pid, SIGHUP);
        waitpid(pid, NULL, WNOHANG);
    }
    return fail_err(VELA_OK, "");
}

static void do_window_start_drag(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    GtkWidget *win = s ? s->window : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!win) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "unknown window"); return; }
    GdkEvent *ev = gtk_get_current_event();
    if (ev && ev->type == GDK_BUTTON_PRESS) {
        gtk_window_begin_move_drag(GTK_WINDOW(win), (gint)ev->button.button, (gint)ev->button.x_root, (gint)ev->button.y_root, ev->button.time);
    }
    if (ev) gdk_event_free(ev);
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_window_start_drag(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid;
    gtk_run_sync(host, do_window_start_drag, &c);
    return c.rc;
}

static void do_webview_open_devtools(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    WebKitWebView *wv = s ? s->webview : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!wv) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "unknown window"); return; }
    WebKitSettings *st = webkit_web_view_get_settings(wv);
    if (st) webkit_settings_set_enable_developer_extras(st, TRUE);
    WebKitWebInspector *insp = webkit_web_view_get_inspector(wv);
    if (insp) webkit_web_inspector_show(insp);
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_webview_open_devtools(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid;
    gtk_run_sync(host, do_webview_open_devtools, &c);
    return c.rc;
}

typedef struct {
    VelaHostState *host;
    uint64_t wid;
    char id[64];
} VelaLinuxMenuAct;

static void on_linux_menu_activate(GtkMenuItem *mi, gpointer user_data) {
    (void)mi;
    VelaLinuxMenuAct *act = (VelaLinuxMenuAct *)user_data;
    if (act && act->host && !act->host->closed) {
        push_ev(act->host, VELA_EVENT_MENU_CLICK, act->wid, 0, 0, 1, "", act->id);
    }
}

static void on_linux_menu_act_free(gpointer data, GClosure *closure) {
    (void)closure;
    free(data);
}

static void do_menu_popup(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    pthread_mutex_lock(&c->host->lock);
    VelaWinSlot *s = find_win_locked(c->host, c->wid);
    GtkWidget *win = s ? s->window : NULL;
    pthread_mutex_unlock(&c->host->lock);
    if (!win) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "unknown window"); return; }
    GtkWidget *menu = gtk_menu_new();
    const char *p = c->s1;
    while (p && *p) {
        const char *nl = strchr(p, '\n');
        size_t len = nl ? (size_t)(nl - p) : strlen(p);
        if (len > 0) {
            char *line = g_strndup(p, len);
            gchar **cols = g_strsplit(line, "\t", 4);
            const char *id = (cols && cols[0]) ? cols[0] : "";
            const char *lbl = (cols && cols[0] && cols[1]) ? cols[1] : "";
            gboolean enabled = (cols && cols[0] && cols[1] && cols[2] && cols[3]) ? (strcmp(cols[3], "1") == 0) : TRUE;
            if (strcmp(id, "---") == 0 || !lbl[0]) {
                gtk_menu_shell_append(GTK_MENU_SHELL(menu), gtk_separator_menu_item_new());
            } else {
                GtkWidget *mi = gtk_menu_item_new_with_label(lbl);
                gtk_widget_set_sensitive(mi, enabled);
                VelaLinuxMenuAct *act = (VelaLinuxMenuAct *)calloc(1, sizeof(VelaLinuxMenuAct));
                if (act) {
                    act->host = c->host;
                    act->wid = c->wid;
                    snprintf(act->id, sizeof(act->id), "%s", id);
                    g_signal_connect_data(mi, "activate", G_CALLBACK(on_linux_menu_activate), act, on_linux_menu_act_free, 0);
                }
                gtk_menu_shell_append(GTK_MENU_SHELL(menu), mi);
            }
            g_strfreev(cols);
            g_free(line);
        }
        if (!nl) break;
        p = nl + 1;
    }
    gtk_widget_show_all(menu);
    gtk_menu_popup_at_pointer(GTK_MENU(menu), NULL);
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_menu_popup(uint64_t h, uint64_t wid, const char *items_spec) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!items_spec) return fail_err(VELA_ERR_INVALID_ARG, "items_spec NULL");
    VelaLinuxCall c = {0};
    c.host = host; c.wid = wid; c.s1 = items_spec;
    gtk_run_sync(host, do_menu_popup, &c);
    return c.rc;
}

int32_t vela_single_instance_try_lock(uint64_t h, const char *lock_id) {
    VelaHostState *host = lookup_host(h);
    if (!host) return -fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!lock_id || !lock_id[0]) return -fail_err(VELA_ERR_INVALID_ARG, "lock_id required");
    char safe[96];
    size_t si = 0;
    for (size_t i = 0; lock_id[i] && si + 1 < sizeof(safe); i++) {
        char ch = lock_id[i];
        int ok = (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9') || ch == '_' || ch == '-' || ch == '.';
        safe[si++] = ok ? ch : '_';
    }
    safe[si] = '\0';
    char path[160];
    snprintf(path, sizeof(path), "/tmp/vela_lock_%s.lock", safe);
    int fd = open(path, O_CREAT | O_RDWR, 0600);
    if (fd < 0) return -fail_err(VELA_ERR_PLATFORM, "open lock file failed");
    if (flock(fd, LOCK_EX | LOCK_NB) != 0) {
        close(fd);
        fail_err(VELA_OK, "");
        return 0;
    }
    pthread_mutex_lock(&host->lock);
    if (host->lock_fd >= 0) {
        flock(host->lock_fd, LOCK_UN);
        close(host->lock_fd);
    }
    host->lock_fd = fd;
    pthread_mutex_unlock(&host->lock);
    fail_err(VELA_OK, "");
    return 1;
}

int32_t vela_single_instance_unlock(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    pthread_mutex_lock(&host->lock);
    int fd = host->lock_fd;
    host->lock_fd = -1;
    pthread_mutex_unlock(&host->lock);
    if (fd >= 0) {
        flock(fd, LOCK_UN);
        close(fd);
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_notification_send(uint64_t h, const char *title, const char *body, int32_t silent) {
    (void)silent;
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!title || !title[0]) return fail_err(VELA_ERR_INVALID_ARG, "title required");
    gchar *bin = g_find_program_in_path("notify-send");
    if (!bin) return fail_err(VELA_ERR_UNSUPPORTED, "notify-send unavailable on Linux host");
    gchar *argv[4] = {bin, (gchar *)title, (gchar *)(body ? body : ""), NULL};
    GError *err = NULL;
    gboolean ok = g_spawn_async(NULL, argv, NULL, G_SPAWN_DEFAULT, NULL, NULL, NULL, &err);
    if (err) g_error_free(err);
    g_free(bin);
    if (!ok) return fail_err(VELA_ERR_PLATFORM, "notify-send spawn failed");
    return fail_err(VELA_OK, "");
}

static int run_secret_tool(const char *const argv[], const char *stdin_data) {
    int pfd[2] = {-1, -1};
    if (stdin_data) {
        if (pipe(pfd) != 0) return -1;
    }
    pid_t pid = fork();
    if (pid < 0) {
        if (stdin_data) { close(pfd[0]); close(pfd[1]); }
        return -1;
    }
    if (pid == 0) {
        if (stdin_data) {
            dup2(pfd[0], STDIN_FILENO);
            close(pfd[0]);
            close(pfd[1]);
        } else {
            int dn = open("/dev/null", O_RDONLY);
            if (dn >= 0) { dup2(dn, STDIN_FILENO); close(dn); }
        }
        int dn_out = open("/dev/null", O_WRONLY);
        if (dn_out >= 0) { dup2(dn_out, STDOUT_FILENO); dup2(dn_out, STDERR_FILENO); close(dn_out); }
        execvp(argv[0], (char *const *)argv);
        _exit(127);
    }
    if (stdin_data) {
        close(pfd[0]);
        size_t slen = strlen(stdin_data);
        ssize_t wn = write(pfd[1], stdin_data, slen);
        (void)wn;
        close(pfd[1]);
    }
    int st = 0;
    if (waitpid(pid, &st, 0) < 0) return -1;
    return (WIFEXITED(st) && WEXITSTATUS(st) == 0) ? 0 : 1;
}

int32_t vela_keychain_set(uint64_t h, const char *service, const char *account, const char *secret) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!service || !service[0] || !account || !account[0] || !secret) return fail_err(VELA_ERR_INVALID_ARG, "service/account/secret required");
    gchar *bin = g_find_program_in_path("secret-tool");
    if (!bin) return fail_err(VELA_ERR_UNSUPPORTED, "secret-tool unavailable on Linux host");
    const char *argv[9] = {bin, "store", "--label=Vela", "service", service, "account", account, NULL, NULL};
    int rc = run_secret_tool(argv, secret);
    g_free(bin);
    if (rc != 0) return fail_err(VELA_ERR_PLATFORM, "secret-tool store failed");
    return fail_err(VELA_OK, "");
}

int32_t vela_keychain_has(uint64_t h, const char *service, const char *account) {
    VelaHostState *host = lookup_host(h);
    if (!host) return -fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!service || !service[0] || !account || !account[0]) return -fail_err(VELA_ERR_INVALID_ARG, "service/account required");
    gchar *bin = g_find_program_in_path("secret-tool");
    if (!bin) return -fail_err(VELA_ERR_UNSUPPORTED, "secret-tool unavailable on Linux host");
    const char *argv[7] = {bin, "lookup", "service", service, "account", account, NULL};
    int rc = run_secret_tool(argv, NULL);
    g_free(bin);
    if (rc < 0) return -fail_err(VELA_ERR_PLATFORM, "secret-tool lookup failed");
    fail_err(VELA_OK, "");
    return (rc == 0) ? 1 : 0;
}

int32_t vela_keychain_delete(uint64_t h, const char *service, const char *account) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!service || !service[0] || !account || !account[0]) return fail_err(VELA_ERR_INVALID_ARG, "service/account required");
    gchar *bin = g_find_program_in_path("secret-tool");
    if (!bin) return fail_err(VELA_ERR_UNSUPPORTED, "secret-tool unavailable on Linux host");
    const char *argv[7] = {bin, "clear", "service", service, "account", account, NULL};
    int rc = run_secret_tool(argv, NULL);
    g_free(bin);
    if (rc < 0) return fail_err(VELA_ERR_PLATFORM, "secret-tool clear failed");
    return fail_err(VELA_OK, "");
}

int32_t vela_shortcut_register(uint64_t h, uint32_t shortcut_id, uint32_t modifiers, uint32_t key_code) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (shortcut_id == 0 || key_code == 0) return fail_err(VELA_ERR_INVALID_ARG, "shortcut_id and key_code required");
    int slot_idx = -1;
    pthread_mutex_lock(&host->lock);
    for (int i = 0; i < 32; i++) {
        if (host->shortcuts[i].active && host->shortcuts[i].shortcut_id == shortcut_id) { slot_idx = i; break; }
        if (!host->shortcuts[i].active && slot_idx < 0) slot_idx = i;
    }
    if (slot_idx >= 0) {
        host->shortcuts[slot_idx].shortcut_id = shortcut_id;
        host->shortcuts[slot_idx].modifiers = modifiers;
        host->shortcuts[slot_idx].key_code = key_code;
        host->shortcuts[slot_idx].active = 1;
    }
    pthread_mutex_unlock(&host->lock);
    if (slot_idx < 0) return fail_err(VELA_ERR_QUEUE_FULL, "shortcut slots full");
    return fail_err(VELA_OK, "");
}

int32_t vela_shortcut_unregister(uint64_t h, uint32_t shortcut_id) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    pthread_mutex_lock(&host->lock);
    for (int i = 0; i < 32; i++) {
        if (host->shortcuts[i].active && host->shortcuts[i].shortcut_id == shortcut_id) {
            host->shortcuts[i].active = 0;
        }
    }
    pthread_mutex_unlock(&host->lock);
    return fail_err(VELA_OK, "");
}

int32_t vela_platform_emit_deep_link(uint64_t h, const char *utf8_url) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!utf8_url || !utf8_url[0]) return fail_err(VELA_ERR_INVALID_ARG, "url required");
    if (push_ev(host, VELA_EVENT_DEEP_LINK, 0, 0, 0, 1, "", utf8_url) != VELA_OK) {
        return fail_err(VELA_ERR_QUEUE_FULL, "event queue full");
    }
    vela_platform_wake(h);
    return fail_err(VELA_OK, "");
}

int32_t vela_platform_emit_second_instance(uint64_t h, const char *utf8_args) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    const char *args = utf8_args ? utf8_args : "";
    if (push_ev(host, VELA_EVENT_SECOND_INSTANCE, 0, 0, 0, 1, "", args) != VELA_OK) {
        return fail_err(VELA_ERR_QUEUE_FULL, "event queue full");
    }
    vela_platform_wake(h);
    return fail_err(VELA_OK, "");
}

static void do_child_webview_attach(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    VelaHostState *host = c->host;
    pthread_mutex_lock(&host->lock);
    VelaWinSlot *parent = find_win_locked(host, c->wid);
    GtkWidget *fixed = (parent && parent->active) ? parent->fixed : NULL;
    VelaChildWebViewSlot *slot = NULL;
    if (fixed) {
        for (uint32_t i = 0; i < 32; i++) {
            if (!host->children[i].active) { slot = &host->children[i]; break; }
        }
    }
    if (!fixed) {
        pthread_mutex_unlock(&host->lock);
        fail_err(VELA_ERR_INVALID_HANDLE, "invalid parent window");
        c->out_u64 = 0;
        return;
    }
    if (!slot) {
        pthread_mutex_unlock(&host->lock);
        fail_err(VELA_ERR_QUEUE_FULL, "max child webviews reached");
        c->out_u64 = 0;
        return;
    }
    uint64_t cid = host->next_child_id++;
    slot->child_id = cid;
    slot->parent_window_id = c->wid;
    slot->active = 1;
    slot->webview = NULL;
    pthread_mutex_unlock(&host->lock);

    WebKitWebContext *ctx = webkit_web_context_new_ephemeral();
    GtkWidget *cwv = GTK_WIDGET(g_object_new(WEBKIT_TYPE_WEB_VIEW, "web-context", ctx, NULL));
    g_object_unref(ctx);
    gtk_widget_set_size_request(cwv, c->i3, c->i4);
    gtk_fixed_put(GTK_FIXED(fixed), cwv, c->i1, c->i2);
    gtk_widget_show(cwv);
    if (c->s1 && (strncmp(c->s1, "about:blank", 11) == 0 || strncmp(c->s1, "vela://", 7) == 0)) {
        webkit_web_view_load_uri(WEBKIT_WEB_VIEW(cwv), c->s1);
    }
    pthread_mutex_lock(&host->lock);
    slot->webview = cwv;
    pthread_mutex_unlock(&host->lock);
    fail_err(VELA_OK, "");
    c->out_u64 = cid;
}

uint64_t vela_child_webview_attach(uint64_t h, uint64_t parent_wid, int32_t x, int32_t y, int32_t w, int32_t ht, const char *url) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return 0; }
    if (!is_main_thread(host)) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return 0; }
    if (!host->gtk_ready) { fail_err(VELA_ERR_UNSUPPORTED, "GTK display unavailable"); return 0; }
    if (w <= 0 || ht <= 0) { fail_err(VELA_ERR_INVALID_ARG, "child dimensions <= 0"); return 0; }
    VelaLinuxCall c = {0};
    c.host = host; c.wid = parent_wid; c.i1 = x; c.i2 = y; c.i3 = w; c.i4 = ht; c.s1 = url;
    gtk_run_sync(host, do_child_webview_attach, &c);
    return c.out_u64;
}

static void do_child_webview_set_bounds(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    VelaHostState *host = c->host;
    pthread_mutex_lock(&host->lock);
    GtkWidget *cwv = NULL;
    uint64_t pwid = 0;
    for (uint32_t i = 0; i < 32; i++) {
        if (host->children[i].active && host->children[i].child_id == c->wid) {
            cwv = host->children[i].webview;
            pwid = host->children[i].parent_window_id;
            break;
        }
    }
    VelaWinSlot *parent = find_win_locked(host, pwid);
    GtkWidget *fixed = (parent && parent->active) ? parent->fixed : NULL;
    pthread_mutex_unlock(&host->lock);
    if (!cwv || !fixed) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "invalid child webview"); return; }
    gtk_fixed_move(GTK_FIXED(fixed), cwv, c->i1, c->i2);
    gtk_widget_set_size_request(cwv, c->i3, c->i4);
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_child_webview_set_bounds(uint64_t h, uint64_t cid, int32_t x, int32_t y, int32_t w, int32_t ht) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (w <= 0 || ht <= 0) return fail_err(VELA_ERR_INVALID_ARG, "child dimensions <= 0");
    VelaLinuxCall c = {0};
    c.host = host; c.wid = cid; c.i1 = x; c.i2 = y; c.i3 = w; c.i4 = ht;
    gtk_run_sync(host, do_child_webview_set_bounds, &c);
    return c.rc;
}

static void do_child_webview_detach(void *arg) {
    VelaLinuxCall *c = (VelaLinuxCall *)arg;
    VelaHostState *host = c->host;
    pthread_mutex_lock(&host->lock);
    GtkWidget *cwv = NULL;
    for (uint32_t i = 0; i < 32; i++) {
        if (host->children[i].active && host->children[i].child_id == c->wid) {
            host->children[i].active = 0;
            cwv = host->children[i].webview;
            host->children[i].webview = NULL;
            break;
        }
    }
    pthread_mutex_unlock(&host->lock);
    if (!cwv) { c->rc = fail_err(VELA_ERR_INVALID_HANDLE, "invalid child webview"); return; }
    gtk_widget_destroy(cwv);
    c->rc = fail_err(VELA_OK, "");
}

int32_t vela_child_webview_detach(uint64_t h, uint64_t cid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!is_main_thread(host)) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    VelaLinuxCall c = {0};
    c.host = host; c.wid = cid;
    gtk_run_sync(host, do_child_webview_detach, &c);
    return c.rc;
}
