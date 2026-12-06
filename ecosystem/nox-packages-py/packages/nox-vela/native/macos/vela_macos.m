/*
 * Vela macOS Leaf Platform Shim (AppKit + WKWebView) — Minimized Leaf ABI v1
 *
 * Strictly OS/ABI adaptation only:
 * - Zero permission checks, zero JSON parsing, zero IPC routing, zero business logic.
 * - Reports platform-observed isMainFrame, WKSecurityOrigin, and monotonic nav_gen.
 * - Fails closed on non-vela:// navigation requests.
 * - Queues events in a bounded mutex-guarded ring buffer drained on the main thread.
 */
#import <Cocoa/Cocoa.h>
#import <Security/Security.h>
#import <WebKit/WebKit.h>
#include "vela_platform.h"
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/wait.h>
#include <unistd.h>
#include <util.h>

#define VELA_EVENT_QUEUE_CAP 1024u
#define VELA_MAX_WINDOWS 128u
#define VELA_MAX_PENDING_REQS 512u
#define VELA_MAX_PTYS 16u
#define VELA_HOST_MAGIC 0x56454C41484F5354ULL
#define VELA_WAKE_SUBTYPE 0x5645

static const char kVelaOriginApp[] = "vela://app";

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
    void *retained_handler;
} VelaPendingReq;

typedef struct {
    uint64_t window_id, nav_gen;
    int32_t active;
    void *ns_window, *wk_webview, *delegate_bridge;
} VelaWinSlot;

typedef struct {
    uint64_t pty_id;
    int32_t active;
    int32_t exited;
    int master_fd;
    pid_t pid;
} VelaPtySlot;

typedef struct {
    uint32_t shortcut_id;
    uint32_t modifiers;
    uint32_t key_code;
    int32_t active;
} VelaShortcutSlot;

typedef struct {
    uint64_t child_id;
    uint64_t parent_window_id;
    int32_t active;
    void *wk_webview;
} VelaChildWebViewSlot;

typedef struct {
    uint64_t magic, handle_id, next_window_id, next_request_id, next_pty_id, next_child_id;
    int32_t closed, has_current, wake_posted;
    pthread_mutex_t lock;
    VelaWinSlot windows[VELA_MAX_WINDOWS];
    VelaChildWebViewSlot children[32];
    VelaPtySlot ptys[VELA_MAX_PTYS];
    VelaPendingReq pending[VELA_MAX_PENDING_REQS];
    VelaQueuedEvent queue[VELA_EVENT_QUEUE_CAP];
    uint32_t q_head, q_tail, q_count;
    VelaQueuedEvent current_event;
    char *service_str;
    void *status_item;
    void *action_target;
    void *shortcut_monitor;
    VelaShortcutSlot shortcuts[32];
    int lock_fd;
} VelaHostState;

static VelaHostState *g_host = NULL;

static VelaHostState *lookup_host(uint64_t h) {
    if (!h) return NULL;
    pthread_mutex_lock(&g_host_lock);
    VelaHostState *res = (g_host && g_host->magic == VELA_HOST_MAGIC && g_host->handle_id == h && !g_host->closed) ? g_host : NULL;
    pthread_mutex_unlock(&g_host_lock);
    return res;
}

static inline VelaHostState *lookup_host_main(uint64_t h) {
    if (!h) return NULL;
    VelaHostState *res = g_host;
    return (res && res->magic == VELA_HOST_MAGIC && res->handle_id == h && !res->closed) ? res : NULL;
}

static void free_ev(VelaQueuedEvent *ev) {
    if (ev->origin != (char *)kVelaOriginApp) free(ev->origin);
    free(ev->payload);
    memset(ev, 0, sizeof(*ev));
}

static int32_t push_ev(VelaHostState *host, int32_t kind, uint64_t wid, uint64_t rid, uint64_t ng, int32_t main_f, const char *orig, const char *pay) {
    int32_t need_wake = 0;
    pthread_mutex_lock(&host->lock);
    if (host->q_count >= VELA_EVENT_QUEUE_CAP) { pthread_mutex_unlock(&host->lock); return VELA_ERR_QUEUE_FULL; }
    VelaQueuedEvent *s = &host->queue[host->q_tail];
    s->kind = kind; s->window_id = wid; s->request_id = rid; s->nav_gen = ng; s->is_main_frame = main_f;
    s->origin = (orig && strcmp(orig, kVelaOriginApp) == 0) ? (char *)kVelaOriginApp : strdup(orig ? orig : "");
    s->payload = strdup(pay ? pay : "");
    host->q_tail = (host->q_tail + 1u) % VELA_EVENT_QUEUE_CAP;
    host->q_count++;
    if (!host->wake_posted) {
        host->wake_posted = 1;
        need_wake = 1;
    }
    pthread_mutex_unlock(&host->lock);
    if (need_wake) {
        if ([NSThread isMainThread]) {
            NSEvent *wake = [NSEvent otherEventWithType:NSEventTypeApplicationDefined
                                               location:NSZeroPoint modifierFlags:0 timestamp:0
                                           windowNumber:0 context:nil subtype:VELA_WAKE_SUBTYPE data1:0 data2:0];
            if (wake) [NSApp postEvent:wake atStart:NO];
        } else {
            CFRunLoopWakeUp(CFRunLoopGetMain());
        }
    }
    return VELA_OK;
}

static VelaWinSlot *find_win_locked(VelaHostState *host, uint64_t wid) {
    for (uint32_t i = 0; i < VELA_MAX_WINDOWS; i++)
        if (host->windows[i].active && host->windows[i].window_id == wid) return &host->windows[i];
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
            void *ret = r->retained_handler;
            memset(r, 0, sizeof(*r));
            pthread_mutex_unlock(&host->lock);
            return ret;
        }
    }
    pthread_mutex_unlock(&host->lock);
    return NULL;
}

static NSString *fmt_origin(WKSecurityOrigin *o) {
    if (!o) return @"";
    if (!o.protocol.length) return @"null";
    return o.port ? [NSString stringWithFormat:@"%@://%@:%ld", o.protocol, o.host ?: @"", (long)o.port]
                  : [NSString stringWithFormat:@"%@://%@", o.protocol, o.host ?: @""];
}

@interface VelaHostActionTarget : NSObject <NSApplicationDelegate>
@property (nonatomic, assign) VelaHostState *host;
@end

@implementation VelaHostActionTarget
- (void)onTrayClick:(id)sender {
    (void)sender;
    if (self.host && !self.host->closed) {
        push_ev(self.host, VELA_EVENT_TRAY_CLICK, 0, 0, 0, 1, "", "{\"button\":\"left\"}");
    }
}
- (void)onMenuItemClick:(id)sender {
    NSMenuItem *mi = (NSMenuItem *)sender;
    if (self.host && !self.host->closed && [mi.representedObject isKindOfClass:[NSString class]]) {
        push_ev(self.host, VELA_EVENT_MENU_CLICK, 0, 0, 0, 1, "", ((NSString *)mi.representedObject).UTF8String);
    }
}
- (void)application:(NSApplication *)application openURLs:(NSArray<NSURL *> *)urls {
    (void)application;
    if (!self.host || self.host->closed) return;
    for (NSURL *u in urls) {
        NSString *abs = u.absoluteString;
        if (abs.length > 0) {
            push_ev(self.host, VELA_EVENT_DEEP_LINK, 0, 0, 0, 1, "", abs.UTF8String);
        }
    }
}
@end

@interface VelaBridge : NSObject <NSWindowDelegate, WKNavigationDelegate, WKURLSchemeHandler, WKScriptMessageHandlerWithReply>
@property (nonatomic, assign) VelaHostState *host;
@property (nonatomic, assign) uint64_t wid;
@end

@implementation VelaBridge
- (uint64_t)currentGen {
    pthread_mutex_lock(&self.host->lock);
    VelaWinSlot *s = find_win_locked(self.host, self.wid);
    uint64_t ng = s ? s->nav_gen : 0;
    pthread_mutex_unlock(&self.host->lock);
    return ng;
}
- (BOOL)windowShouldClose:(NSWindow *)sender {
    (void)sender;
    if (self.host && !self.host->closed) push_ev(self.host, VELA_EVENT_WINDOW_CLOSE_REQUESTED, self.wid, 0, [self currentGen], 1, "", "");
    return NO;
}
- (void)windowDidResize:(NSNotification *)note {
    NSWindow *w = (NSWindow *)note.object;
    if (!self.host || self.host->closed || !w) return;
    NSRect f = w.frame;
    char buf[64];
    snprintf(buf, sizeof(buf), "{\"width\":%d,\"height\":%d}", (int)f.size.width, (int)f.size.height);
    push_ev(self.host, VELA_EVENT_WINDOW_RESIZED, self.wid, 0, [self currentGen], 1, "", buf);
}
- (void)windowDidMove:(NSNotification *)note {
    NSWindow *w = (NSWindow *)note.object;
    if (!self.host || self.host->closed || !w) return;
    NSRect f = w.frame;
    char buf[64];
    snprintf(buf, sizeof(buf), "{\"x\":%d,\"y\":%d}", (int)f.origin.x, (int)f.origin.y);
    push_ev(self.host, VELA_EVENT_WINDOW_MOVED, self.wid, 0, [self currentGen], 1, "", buf);
}
- (void)windowDidBecomeKey:(NSNotification *)note {
    (void)note;
    if (self.host && !self.host->closed) push_ev(self.host, VELA_EVENT_WINDOW_FOCUSED, self.wid, 0, [self currentGen], 1, "", "{}");
}
- (void)windowDidResignKey:(NSNotification *)note {
    (void)note;
    if (self.host && !self.host->closed) push_ev(self.host, VELA_EVENT_WINDOW_BLURRED, self.wid, 0, [self currentGen], 1, "", "{}");
}
- (void)webView:(WKWebView *)wv decidePolicyForNavigationAction:(WKNavigationAction *)act decisionHandler:(void (^)(WKNavigationActionPolicy))cb {
    (void)wv;
    NSString *sch = act.request.URL.scheme ?: @"";
    if ([sch isEqualToString:@"vela"] || [sch isEqualToString:@"about"]) {
        if ([sch isEqualToString:@"vela"] && act.targetFrame.isMainFrame && self.host && !self.host->closed) {
            pthread_mutex_lock(&self.host->lock);
            VelaWinSlot *s = find_win_locked(self.host, self.wid);
            if (s) s->nav_gen++;
            pthread_mutex_unlock(&self.host->lock);
        }
        cb(WKNavigationActionPolicyAllow);
    } else {
        cb(WKNavigationActionPolicyCancel);
    }
}
- (void)webView:(WKWebView *)wv didCommitNavigation:(WKNavigation *)nav {
    (void)nav;
    if (self.host && !self.host->closed) push_ev(self.host, VELA_EVENT_NAV_COMMITTED, self.wid, 0, [self currentGen], 1, (wv.URL.absoluteString ?: @"").UTF8String, "");
}
- (void)webViewWebContentProcessDidTerminate:(WKWebView *)wv {
    (void)wv;
    if (self.host && !self.host->closed) push_ev(self.host, VELA_EVENT_RENDERER_CRASHED, self.wid, 0, [self currentGen], 1, "", "WebContent terminated");
}
- (void)webView:(WKWebView *)wv startURLSchemeTask:(id<WKURLSchemeTask>)task {
    (void)wv;
    if (!self.host || self.host->closed) return;
    pthread_mutex_lock(&self.host->lock);
    VelaWinSlot *s = find_win_locked(self.host, self.wid);
    uint64_t ng = s ? s->nav_gen : 0;
    void *ret = (void *)CFBridgingRetain(task);
    uint64_t rid = add_pending_locked(self.host, self.wid, ng, 1, ret);
    pthread_mutex_unlock(&self.host->lock);
    if (!rid) { CFRelease(ret); return; }
    NSString *path = task.request.URL.path.length ? task.request.URL.path : @"/";
    NSString *orig = [NSString stringWithFormat:@"%@://%@", task.request.URL.scheme ?: @"", task.request.URL.host ?: @""];
    push_ev(self.host, VELA_EVENT_RESOURCE_REQUEST, self.wid, rid, ng, 1, orig.UTF8String, path.UTF8String);
}
- (void)webView:(WKWebView *)wv stopURLSchemeTask:(id<WKURLSchemeTask>)task {
    (void)wv;
    if (!self.host) return;
    pthread_mutex_lock(&self.host->lock);
    for (uint32_t i = 0; i < VELA_MAX_PENDING_REQS; i++) {
        if (self.host->pending[i].request_id && self.host->pending[i].is_resource && self.host->pending[i].retained_handler == (__bridge void *)task) {
            CFRelease(self.host->pending[i].retained_handler);
            memset(&self.host->pending[i], 0, sizeof(self.host->pending[i]));
            break;
        }
    }
    pthread_mutex_unlock(&self.host->lock);
}
- (void)userContentController:(WKUserContentController *)ucc didReceiveScriptMessage:(WKScriptMessage *)msg replyHandler:(void (^)(id, NSString *))reply {
    (void)ucc;
    if (!self.host || self.host->closed) { reply(nil, @"host closed"); return; }
    if (![msg.body isKindOfClass:[NSString class]]) { reply(nil, @"wire must be UTF-8 string"); return; }
    pthread_mutex_lock(&self.host->lock);
    VelaWinSlot *s = find_win_locked(self.host, self.wid);
    uint64_t ng = s ? s->nav_gen : 0;
    void *ret = (void *)CFBridgingRetain([reply copy]);
    uint64_t rid = add_pending_locked(self.host, self.wid, ng, 0, ret);
    pthread_mutex_unlock(&self.host->lock);
    if (!rid) { CFRelease(ret); reply(nil, @"pending table full"); return; }
    if (push_ev(self.host, VELA_EVENT_IPC_MESSAGE, self.wid, rid, ng, msg.frameInfo.isMainFrame ? 1 : 0, fmt_origin(msg.frameInfo.securityOrigin).UTF8String, ((NSString *)msg.body).UTF8String) != VELA_OK) {
        void *popped = pop_pending(self.host, rid, 0, NULL);
        if (popped) CFRelease(popped);
        reply(nil, @"event queue full");
    }
}
@end

static void destroy_slot_locked(VelaHostState *host, VelaWinSlot *s) {
    if (!s->active) return;
    uint64_t wid = s->window_id; s->active = 0;
    for (uint32_t i = 0; i < VELA_MAX_PENDING_REQS; i++) {
        if (host->pending[i].request_id && host->pending[i].window_id == wid && host->pending[i].retained_handler) {
            if (!host->pending[i].is_resource) ((__bridge void (^)(id, NSString *))host->pending[i].retained_handler)(nil, @"window destroyed");
            CFRelease(host->pending[i].retained_handler);
            memset(&host->pending[i], 0, sizeof(host->pending[i]));
        }
    }
    for (uint32_t ci = 0; ci < 32; ci++) {
        if (host->children[ci].active && host->children[ci].parent_window_id == wid) {
            void *cw = host->children[ci].wk_webview;
            host->children[ci].active = 0;
            host->children[ci].wk_webview = NULL;
            if (cw) {
                WKWebView *cwv = (__bridge_transfer WKWebView *)cw;
                if ([NSThread isMainThread]) [cwv removeFromSuperview];
            }
        }
    }
    if (s->wk_webview) { WKWebView *w = (__bridge_transfer WKWebView *)s->wk_webview; [w.configuration.userContentController removeScriptMessageHandlerForName:@"vela"]; w.navigationDelegate = nil; s->wk_webview = NULL; }
    if (s->ns_window) { NSWindow *w = (__bridge_transfer NSWindow *)s->ns_window; w.delegate = nil; [w orderOut:nil]; [w close]; s->ns_window = NULL; }
    if (s->delegate_bridge) { VelaBridge *b = (__bridge_transfer VelaBridge *)s->delegate_bridge; b.host = NULL; s->delegate_bridge = NULL; }
}

static int32_t send_scheme_data(id<WKURLSchemeTask> task, int32_t status, const char *mime, const char *csp, NSData *data) {
    NSMutableDictionary *hdr = [NSMutableDictionary dictionaryWithDictionary:@{
        @"Content-Type": (mime && mime[0]) ? [NSString stringWithUTF8String:mime] : @"application/octet-stream",
        @"X-Content-Type-Options": @"nosniff",
        @"Content-Length": [NSString stringWithFormat:@"%lu", (unsigned long)data.length]
    }];
    if (csp && csp[0]) hdr[@"Content-Security-Policy"] = [NSString stringWithUTF8String:csp];
    NSHTTPURLResponse *resp = [[NSHTTPURLResponse alloc] initWithURL:task.request.URL statusCode:status HTTPVersion:@"HTTP/1.1" headerFields:hdr];
    [task didReceiveResponse:resp];
    [task didReceiveData:data];
    [task didFinish];
    return VELA_OK;
}

uint32_t vela_platform_abi_version(void) { return VELA_PLATFORM_ABI_VERSION; }
uint32_t vela_platform_probe_capabilities_u32(void) {
    uint32_t f = VELA_CAP_CUSTOM_SCHEME | VELA_CAP_SCRIPT_MESSAGE_REPLY | VELA_CAP_CONTENT_WORLDS | VELA_CAP_VIBRANCY | VELA_CAP_CUSTOM_CHROME | VELA_CAP_MULTI_WINDOW | VELA_CAP_HI_DPI;
    return NSClassFromString(@"NSStatusBar") ? (f | VELA_CAP_TRAY) : f;
}
int32_t vela_platform_probe_capabilities(uint32_t *out_flags) {
    if (!out_flags) return fail_err(VELA_ERR_INVALID_ARG, "out_flags NULL");
    *out_flags = vela_platform_probe_capabilities_u32();
    return fail_err(VELA_OK, "");
}
int32_t vela_last_error_code(void) { return g_last_err_code; }
const char *vela_last_error_message(void) { return g_last_err_msg; }

uint64_t vela_platform_create(uint32_t abi) {
    if (abi != VELA_PLATFORM_ABI_VERSION) { fail_err(VELA_ERR_ABI_MISMATCH, "ABI mismatch"); return 0; }
    pthread_mutex_lock(&g_host_lock);
    if (g_host && !g_host->closed) { pthread_mutex_unlock(&g_host_lock); fail_err(VELA_ERR_PLATFORM, "host active"); return 0; }
    VelaHostState *h = (VelaHostState *)calloc(1, sizeof(VelaHostState));
    if (!h) { pthread_mutex_unlock(&g_host_lock); fail_err(VELA_ERR_PLATFORM, "oom"); return 0; }
    h->magic = VELA_HOST_MAGIC; h->handle_id = g_next_host_id++; h->next_window_id = 1; h->next_request_id = 1; h->next_pty_id = 1; h->next_child_id = 1; h->lock_fd = -1;
    pthread_mutex_init(&h->lock, NULL);
    free(g_host); g_host = h;
    uint64_t id = h->handle_id;
    pthread_mutex_unlock(&g_host_lock);
    fail_err(VELA_OK, "");
    return id;
}

int32_t vela_platform_destroy(uint64_t h) {
    if (!h) return fail_err(VELA_ERR_INVALID_HANDLE, "handle 0");
    pthread_mutex_lock(&g_host_lock);
    if (!g_host || g_host->magic != VELA_HOST_MAGIC || g_host->handle_id != h) { pthread_mutex_unlock(&g_host_lock); return fail_err(VELA_ERR_INVALID_HANDLE, "unknown host"); }
    if (g_host->closed) { pthread_mutex_unlock(&g_host_lock); return fail_err(VELA_OK, ""); }
    g_host->closed = 1;
    VelaHostState *host = g_host;
    pthread_mutex_unlock(&g_host_lock);
    pthread_mutex_lock(&host->lock);
    for (uint32_t i = 0; i < VELA_MAX_WINDOWS; i++) destroy_slot_locked(host, &host->windows[i]);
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
    while (host->q_count > 0) { free_ev(&host->queue[host->q_head]); host->q_head = (host->q_head + 1u) % VELA_EVENT_QUEUE_CAP; host->q_count--; }
    if (host->has_current) { free_ev(&host->current_event); host->has_current = 0; }
    free(host->service_str);
    host->service_str = NULL;
    void *si = host->status_item;
    host->status_item = NULL;
    void *at = host->action_target;
    host->action_target = NULL;
    void *sm = host->shortcut_monitor;
    host->shortcut_monitor = NULL;
    int lfd = host->lock_fd;
    host->lock_fd = -1;
    pthread_mutex_unlock(&host->lock);
    if (lfd >= 0) {
        flock(lfd, LOCK_UN);
        close(lfd);
    }
    if (sm) {
        @autoreleasepool {
            id mon = CFBridgingRelease(sm);
            [NSEvent removeMonitor:mon];
        }
    }
    if (at) {
        @autoreleasepool {
            id tgt = CFBridgingRelease(at);
            if ([NSThread isMainThread] && NSApp && [NSApp delegate] == tgt) {
                [NSApp setDelegate:nil];
            }
        }
    }
    if (si) {
        @autoreleasepool {
            if ([NSThread isMainThread]) {
                [[NSStatusBar systemStatusBar] removeStatusItem:(__bridge NSStatusItem *)si];
            }
            CFBridgingRelease(si);
        }
    }
    return fail_err(VELA_OK, "");
}

uint64_t vela_window_create(uint64_t h, const char *title, int32_t w, int32_t ht, uint32_t flags) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return 0; }
    if (![NSThread isMainThread]) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return 0; }
    if (w <= 0 || ht <= 0) { fail_err(VELA_ERR_INVALID_ARG, "dimensions <= 0"); return 0; }
    @autoreleasepool {
        [NSApplication sharedApplication];
        if (![NSApp delegate]) {
            if (!host->action_target) {
                VelaHostActionTarget *tgt = [[VelaHostActionTarget alloc] init];
                tgt.host = host;
                host->action_target = (void *)CFBridgingRetain(tgt);
            }
            [NSApp setDelegate:(__bridge id)host->action_target];
        }
        if (!(flags & VELA_WIN_HIDDEN)) {
            [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
        }
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *slot = NULL;
        for (uint32_t i = 0; i < VELA_MAX_WINDOWS; i++) if (!host->windows[i].active) { slot = &host->windows[i]; break; }
        if (!slot) { pthread_mutex_unlock(&host->lock); fail_err(VELA_ERR_PLATFORM, "max windows"); return 0; }
        uint64_t wid = host->next_window_id++;
        *slot = (VelaWinSlot){wid, 1, 1, NULL, NULL, NULL};
        pthread_mutex_unlock(&host->lock);

        VelaBridge *br = [[VelaBridge alloc] init]; br.host = host; br.wid = wid;
        WKWebViewConfiguration *cfg = [[WKWebViewConfiguration alloc] init];
        if (flags & VELA_WIN_EPHEMERAL_PROFILE) cfg.websiteDataStore = [WKWebsiteDataStore nonPersistentDataStore];
        [cfg setURLSchemeHandler:br forURLScheme:@"vela"];
        [cfg.userContentController addScriptMessageHandlerWithReply:br contentWorld:WKContentWorld.pageWorld name:@"vela"];

        NSUInteger style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable
            | ((flags & VELA_WIN_RESIZABLE) ? NSWindowStyleMaskResizable : 0)
            | ((flags & VELA_WIN_CUSTOM_CHROME) ? NSWindowStyleMaskFullSizeContentView : 0);
        NSRect rect = NSMakeRect(0, 0, (CGFloat)w, (CGFloat)ht);
        NSWindow *win = [[NSWindow alloc] initWithContentRect:rect styleMask:style backing:NSBackingStoreBuffered defer:NO];
        [win setReleasedWhenClosed:NO];
        [win setTitle:[NSString stringWithUTF8String:title ? title : "Vela"]];
        [win center]; win.delegate = br;
        WKWebView *wv = [[WKWebView alloc] initWithFrame:rect configuration:cfg];
        wv.navigationDelegate = br;
        [win setContentView:wv];
        if (!(flags & VELA_WIN_HIDDEN)) { [win makeKeyAndOrderFront:nil]; [NSApp activateIgnoringOtherApps:YES]; }

        pthread_mutex_lock(&host->lock);
        slot->delegate_bridge = (void *)CFBridgingRetain(br);
        slot->ns_window = (void *)CFBridgingRetain(win);
        slot->wk_webview = (void *)CFBridgingRetain(wv);
        pthread_mutex_unlock(&host->lock);
        fail_err(VELA_OK, "");
        return wid;
    }
}

int32_t vela_window_destroy(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread");
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        if (!s) { pthread_mutex_unlock(&host->lock); return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window"); }
        destroy_slot_locked(host, s);
        pthread_mutex_unlock(&host->lock);
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_window_set_title(uint64_t h, uint64_t wid, const char *title) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (![NSThread isMainThread]) return VELA_ERR_NOT_MAIN_THREAD;
    if (!title) return VELA_ERR_INVALID_ARG;
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        NSWindow *w = (s && s->ns_window) ? (__bridge NSWindow *)s->ns_window : nil;
        pthread_mutex_unlock(&host->lock);
        if (!w) return VELA_ERR_INVALID_HANDLE;
        [w setTitle:[NSString stringWithUTF8String:title]];
    }
    return VELA_OK;
}

int32_t vela_window_set_bounds(uint64_t h, uint64_t wid, int32_t x, int32_t y, int32_t w, int32_t ht) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (![NSThread isMainThread]) return VELA_ERR_NOT_MAIN_THREAD;
    if (w <= 0 || ht <= 0) return VELA_ERR_INVALID_ARG;
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        NSWindow *win = (s && s->ns_window) ? (__bridge NSWindow *)s->ns_window : nil;
        pthread_mutex_unlock(&host->lock);
        if (!win) return VELA_ERR_INVALID_HANDLE;
        [win setFrame:NSMakeRect((CGFloat)x, (CGFloat)y, (CGFloat)w, (CGFloat)ht) display:YES];
    }
    return VELA_OK;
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

int32_t vela_webview_load_url(uint64_t h, uint64_t wid, const char *url) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (![NSThread isMainThread]) return VELA_ERR_NOT_MAIN_THREAD;
    if (!url) return VELA_ERR_INVALID_ARG;
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        WKWebView *wv = (s && s->wk_webview) ? (__bridge WKWebView *)s->wk_webview : nil;
        pthread_mutex_unlock(&host->lock);
        if (!wv) return VELA_ERR_INVALID_HANDLE;
        NSURL *u = [NSURL URLWithString:[NSString stringWithUTF8String:url]];
        if (!u) return VELA_ERR_INVALID_ARG;
        [wv loadRequest:[NSURLRequest requestWithURL:u]];
    }
    return VELA_OK;
}

int32_t vela_webview_eval_bridge_event(uint64_t h, uint64_t wid, uint64_t expected_ng, const char *json) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (![NSThread isMainThread]) return VELA_ERR_NOT_MAIN_THREAD;
    if (!json) return VELA_ERR_INVALID_ARG;
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        if (!s || !s->wk_webview) { pthread_mutex_unlock(&host->lock); return VELA_ERR_INVALID_HANDLE; }
        if (s->nav_gen != expected_ng) { pthread_mutex_unlock(&host->lock); return VELA_ERR_STALE_GENERATION; }
        WKWebView *wv = (__bridge WKWebView *)s->wk_webview;
        pthread_mutex_unlock(&host->lock);
        [wv callAsyncJavaScript:@"if (window.__vela_dispatch_event) { window.__vela_dispatch_event(payload); }"
                      arguments:@{@"payload": [NSString stringWithUTF8String:json] ?: @""}
                        inFrame:nil inContentWorld:WKContentWorld.pageWorld completionHandler:nil];
    }
    return VELA_OK;
}

int32_t vela_webview_message_reply(uint64_t h, uint64_t rid, uint64_t expected_ng, const char *reply) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (![NSThread isMainThread]) return VELA_ERR_NOT_MAIN_THREAD;
    if (!reply) return VELA_ERR_INVALID_ARG;
    @autoreleasepool {
        uint64_t cur_ng = 0;
        void *ret = pop_pending(host, rid, 0, &cur_ng);
        if (!ret) return VELA_ERR_INVALID_HANDLE;
        void (^cb)(id, NSString *) = (__bridge_transfer void (^)(id, NSString *))ret;
        if (cur_ng != expected_ng) { cb(nil, @"stale navigation generation"); return VELA_ERR_STALE_GENERATION; }
        cb([NSString stringWithUTF8String:reply], nil);
    }
    return VELA_OK;
}

int32_t vela_webview_resource_reply(uint64_t h, uint64_t rid, int32_t status, const char *mime, const char *csp, const uint8_t *body, uint64_t len) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (![NSThread isMainThread]) return VELA_ERR_NOT_MAIN_THREAD;
    @autoreleasepool {
        void *ret = pop_pending(host, rid, 1, NULL);
        if (!ret) return VELA_ERR_INVALID_HANDLE;
        id<WKURLSchemeTask> task = (__bridge_transfer id<WKURLSchemeTask>)ret;
        NSData *data = (body && len > 0) ? [NSData dataWithBytes:body length:(NSUInteger)len] : [NSData data];
        return send_scheme_data(task, status, mime, csp, data);
    }
}

int32_t vela_webview_resource_reply_file(uint64_t h, uint64_t rid, int32_t status, const char *mime, const char *csp, const char *path) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (![NSThread isMainThread]) return VELA_ERR_NOT_MAIN_THREAD;
    if (!path) return VELA_ERR_INVALID_ARG;
    @autoreleasepool {
        void *ret = pop_pending(host, rid, 1, NULL);
        if (!ret) return VELA_ERR_INVALID_HANDLE;
        id<WKURLSchemeTask> task = (__bridge_transfer id<WKURLSchemeTask>)ret;
        NSData *data = [NSData dataWithContentsOfFile:[NSString stringWithUTF8String:path]];
        if (!data) return send_scheme_data(task, 404, "text/plain; charset=utf-8", csp, [@"Not Found" dataUsingEncoding:NSUTF8StringEncoding]);
        return send_scheme_data(task, status, mime, csp, data);
    }
}

int32_t vela_webview_snapshot_png(uint64_t h, uint64_t wid, const char *png_path) {
    VelaHostState *host = lookup_host(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (![NSThread isMainThread]) return VELA_ERR_NOT_MAIN_THREAD;
    if (!png_path || !png_path[0]) return VELA_ERR_INVALID_ARG;
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        WKWebView *wv = (s && s->wk_webview) ? (__bridge WKWebView *)s->wk_webview : nil;
        pthread_mutex_unlock(&host->lock);
        if (!wv) return VELA_ERR_INVALID_HANDLE;
        __block BOOL done = NO;
        __block NSImage *snapImg = nil;
        __block NSError *snapErr = nil;
        [wv takeSnapshotWithConfiguration:nil completionHandler:^(NSImage *img, NSError *err) {
            snapImg = img; snapErr = err; done = YES;
        }];
        NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:5.0];
        while (!done && [deadline timeIntervalSinceNow] > 0.0) {
            NSEvent *ev = [NSApp nextEventMatchingMask:NSEventMaskAny untilDate:[NSDate dateWithTimeIntervalSinceNow:0.01] inMode:NSDefaultRunLoopMode dequeue:YES];
            if (ev) [NSApp sendEvent:ev];
        }
        if (!done || snapErr || !snapImg) return fail_err(VELA_ERR_PLATFORM, snapErr ? snapErr.localizedDescription.UTF8String : "snapshot timeout");
        NSData *tiff = [snapImg TIFFRepresentation];
        NSBitmapImageRep *rep = tiff ? [NSBitmapImageRep imageRepWithData:tiff] : nil;
        NSData *png = rep ? [rep representationUsingType:NSBitmapImageFileTypePNG properties:@{}] : nil;
        if (!png || ![png writeToFile:[NSString stringWithUTF8String:png_path] atomically:YES]) return fail_err(VELA_ERR_PLATFORM, "snapshot png write failed");
    }
    return VELA_OK;
}

int32_t vela_platform_wake(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    int32_t need_wake = 0;
    pthread_mutex_lock(&host->lock);
    if (!host->wake_posted) {
        host->wake_posted = 1;
        need_wake = 1;
    }
    pthread_mutex_unlock(&host->lock);
    if (need_wake) {
        if ([NSThread isMainThread]) {
            if (NSApp) {
                @autoreleasepool {
                    NSEvent *wake = [NSEvent otherEventWithType:NSEventTypeApplicationDefined
                                                       location:NSZeroPoint modifierFlags:0 timestamp:0
                                                   windowNumber:0 context:nil subtype:VELA_WAKE_SUBTYPE data1:0 data2:0];
                    if (wake) [NSApp postEvent:wake atStart:NO];
                }
            }
        } else {
            CFRunLoopWakeUp(CFRunLoopGetMain());
        }
    }
    return VELA_OK;
}

int32_t vela_platform_pump_once(uint64_t h, int32_t timeout_ms) {
    VelaHostState *host = lookup_host_main(h);
    if (!host) return VELA_ERR_INVALID_HANDLE;
    if (![NSThread isMainThread]) return VELA_ERR_NOT_MAIN_THREAD;
    pthread_mutex_lock(&host->lock);
    uint32_t queued = host->q_count;
    host->wake_posted = 0;
    pthread_mutex_unlock(&host->lock);
    if (queued > 0) return VELA_OK;
    @autoreleasepool {
        NSDate *until = (timeout_ms > 0) ? [NSDate dateWithTimeIntervalSinceNow:((double)timeout_ms / 1000.0)] : [NSDate distantPast];
        NSEvent *ev = [NSApp nextEventMatchingMask:NSEventMaskAny untilDate:until inMode:NSDefaultRunLoopMode dequeue:YES];
        if (ev) {
            if (!(ev.type == NSEventTypeApplicationDefined && ev.subtype == VELA_WAKE_SUBTYPE)) {
                [NSApp sendEvent:ev];
                [NSApp updateWindows];
            }
        }
    }
    return VELA_OK;
}

int32_t vela_platform_poll_event(uint64_t h) {
    VelaHostState *host = lookup_host_main(h);
    if (!host) return 0;
    pthread_mutex_lock(&host->lock);
    if (host->has_current) { free_ev(&host->current_event); host->has_current = 0; }
    if (host->q_count == 0) { pthread_mutex_unlock(&host->lock); return 0; }
    host->current_event = host->queue[host->q_head];
    memset(&host->queue[host->q_head], 0, sizeof(VelaQueuedEvent));
    host->q_head = (host->q_head + 1u) % VELA_EVENT_QUEUE_CAP;
    host->q_count--; host->has_current = 1;
    pthread_mutex_unlock(&host->lock);
    return 1;
}

int32_t vela_event_kind(uint64_t h) { VelaHostState *s = lookup_host_main(h); return (s && s->has_current) ? s->current_event.kind : VELA_EVENT_NONE; }
uint64_t vela_event_window_id(uint64_t h) { VelaHostState *s = lookup_host_main(h); return (s && s->has_current) ? s->current_event.window_id : 0; }
uint64_t vela_event_request_id(uint64_t h) { VelaHostState *s = lookup_host_main(h); return (s && s->has_current) ? s->current_event.request_id : 0; }
uint64_t vela_event_nav_gen(uint64_t h) { VelaHostState *s = lookup_host_main(h); return (s && s->has_current) ? s->current_event.nav_gen : 0; }
int32_t vela_event_is_main_frame(uint64_t h) { VelaHostState *s = lookup_host_main(h); return (s && s->has_current) ? s->current_event.is_main_frame : 0; }
const char *vela_event_origin(uint64_t h) { VelaHostState *s = lookup_host_main(h); return (s && s->has_current && s->current_event.origin) ? s->current_event.origin : ""; }
const char *vela_event_payload(uint64_t h) { VelaHostState *s = lookup_host_main(h); return (s && s->has_current && s->current_event.payload) ? s->current_event.payload : ""; }
int32_t vela_event_ack(uint64_t h) {
    VelaHostState *s = lookup_host_main(h);
    if (!s) return VELA_ERR_INVALID_HANDLE;
    pthread_mutex_lock(&s->lock);
    if (s->has_current) { free_ev(&s->current_event); s->has_current = 0; }
    pthread_mutex_unlock(&s->lock);
    return VELA_OK;
}

static const char *set_service_str(VelaHostState *host, const char *s) {
    pthread_mutex_lock(&host->lock);
    free(host->service_str);
    host->service_str = strdup(s ? s : "");
    const char *res = host->service_str ? host->service_str : "";
    pthread_mutex_unlock(&host->lock);
    return res;
}

const char *vela_clipboard_get_text(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (![NSThread isMainThread]) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    @autoreleasepool {
        NSString *s = [[NSPasteboard generalPasteboard] stringForType:NSPasteboardTypeString];
        fail_err(VELA_OK, "");
        return set_service_str(host, s ? s.UTF8String : "");
    }
}

int32_t vela_clipboard_set_text(uint64_t h, const char *utf8_text) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!utf8_text) return fail_err(VELA_ERR_INVALID_ARG, "utf8_text NULL");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    @autoreleasepool {
        NSString *ns = [NSString stringWithUTF8String:utf8_text];
        if (!ns) return fail_err(VELA_ERR_INVALID_ARG, "invalid UTF-8");
        NSPasteboard *pb = [NSPasteboard generalPasteboard];
        [pb clearContents];
        BOOL ok = [pb setString:ns forType:NSPasteboardTypeString];
        if (!ok) return fail_err(VELA_ERR_PLATFORM, "NSPasteboard setString failed");
    }
    return fail_err(VELA_OK, "");
}

const char *vela_dialog_open_file(uint64_t h, const char *title, int32_t multiple) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (![NSThread isMainThread]) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    @autoreleasepool {
        [NSApplication sharedApplication];
        NSOpenPanel *panel = [NSOpenPanel openPanel];
        panel.canChooseFiles = YES;
        panel.canChooseDirectories = NO;
        panel.allowsMultipleSelection = (multiple != 0);
        if (title && title[0]) panel.title = [NSString stringWithUTF8String:title];
        if ([panel runModal] != NSModalResponseOK) {
            fail_err(VELA_OK, "");
            return set_service_str(host, "");
        }
        NSMutableArray<NSString *> *paths = [NSMutableArray array];
        for (NSURL *u in panel.URLs) {
            if (u.path) [paths addObject:u.path];
        }
        fail_err(VELA_OK, "");
        return set_service_str(host, [[paths componentsJoinedByString:@"\n"] UTF8String]);
    }
}

const char *vela_dialog_open_folder(uint64_t h, const char *title) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (![NSThread isMainThread]) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    @autoreleasepool {
        [NSApplication sharedApplication];
        NSOpenPanel *panel = [NSOpenPanel openPanel];
        panel.canChooseFiles = NO;
        panel.canChooseDirectories = YES;
        panel.allowsMultipleSelection = NO;
        if (title && title[0]) panel.title = [NSString stringWithUTF8String:title];
        if ([panel runModal] != NSModalResponseOK || !panel.URL || !panel.URL.path) {
            fail_err(VELA_OK, "");
            return set_service_str(host, "");
        }
        fail_err(VELA_OK, "");
        return set_service_str(host, [panel.URL.path UTF8String]);
    }
}

const char *vela_dialog_save_file(uint64_t h, const char *title, const char *default_name) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return ""; }
    if (![NSThread isMainThread]) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return ""; }
    @autoreleasepool {
        [NSApplication sharedApplication];
        NSSavePanel *panel = [NSSavePanel savePanel];
        if (title && title[0]) panel.title = [NSString stringWithUTF8String:title];
        if (default_name && default_name[0]) panel.nameFieldStringValue = [NSString stringWithUTF8String:default_name];
        if ([panel runModal] != NSModalResponseOK || !panel.URL || !panel.URL.path) {
            fail_err(VELA_OK, "");
            return set_service_str(host, "");
        }
        fail_err(VELA_OK, "");
        return set_service_str(host, panel.URL.path.UTF8String);
    }
}

int32_t vela_dialog_message_box(uint64_t h, const char *title, const char *body, const char *kind) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    @autoreleasepool {
        [NSApplication sharedApplication];
        NSAlert *alert = [[NSAlert alloc] init];
        if (kind && strcmp(kind, "warning") == 0) alert.alertStyle = NSAlertStyleWarning;
        else if (kind && (strcmp(kind, "error") == 0 || strcmp(kind, "critical") == 0)) alert.alertStyle = NSAlertStyleCritical;
        else alert.alertStyle = NSAlertStyleInformational;
        alert.messageText = [NSString stringWithUTF8String:(title ? title : "Vela")];
        alert.informativeText = [NSString stringWithUTF8String:(body ? body : "")];
        [alert addButtonWithTitle:@"OK"];
        [alert runModal];
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_window_set_state(uint64_t h, uint64_t wid, int32_t state_op) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (state_op < VELA_WIN_OP_MINIMIZE || state_op > VELA_WIN_OP_ALWAYS_ON_TOP_OFF) {
        return fail_err(VELA_ERR_INVALID_ARG, "invalid window state_op");
    }
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        NSWindow *w = (s && s->ns_window) ? (__bridge NSWindow *)s->ns_window : nil;
        pthread_mutex_unlock(&host->lock);
        if (!w) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
        switch (state_op) {
            case VELA_WIN_OP_MINIMIZE: [w miniaturize:nil]; break;
            case VELA_WIN_OP_MAXIMIZE: if (![w isZoomed]) [w zoom:nil]; break;
            case VELA_WIN_OP_RESTORE:
                if ([w isMiniaturized]) [w deminiaturize:nil];
                else if ([w isZoomed]) [w zoom:nil];
                break;
            case VELA_WIN_OP_FULLSCREEN_ENTER:
                if (!([w styleMask] & NSWindowStyleMaskFullScreen)) [w toggleFullScreen:nil];
                break;
            case VELA_WIN_OP_FULLSCREEN_EXIT:
                if ([w styleMask] & NSWindowStyleMaskFullScreen) [w toggleFullScreen:nil];
                break;
            case VELA_WIN_OP_FOCUS:
                [w makeKeyAndOrderFront:nil];
                [NSApp activateIgnoringOtherApps:YES];
                break;
            case VELA_WIN_OP_ALWAYS_ON_TOP_ON: [w setLevel:NSFloatingWindowLevel]; break;
            case VELA_WIN_OP_ALWAYS_ON_TOP_OFF: [w setLevel:NSNormalWindowLevel]; break;
            default: return fail_err(VELA_ERR_INVALID_ARG, "invalid state_op");
        }
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_window_set_effect(uint64_t h, uint64_t wid, int32_t effect_kind) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (effect_kind == VELA_EFFECT_MICA || effect_kind == VELA_EFFECT_ACRYLIC) {
        return fail_err(VELA_ERR_UNSUPPORTED, "Mica/Acrylic effect unsupported on macOS");
    }
    if (effect_kind < VELA_EFFECT_NONE || effect_kind > VELA_EFFECT_ACRYLIC) {
        return fail_err(VELA_ERR_INVALID_ARG, "unknown effect_kind");
    }
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        NSWindow *w = (s && s->ns_window) ? (__bridge NSWindow *)s->ns_window : nil;
        WKWebView *wv = (s && s->wk_webview) ? (__bridge WKWebView *)s->wk_webview : nil;
        pthread_mutex_unlock(&host->lock);
        if (!w || !wv) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
        NSView *cv = w.contentView;
        NSVisualEffectView *existing = nil;
        for (NSView *sub in cv.subviews) {
            if ([sub isKindOfClass:[NSVisualEffectView class]]) { existing = (NSVisualEffectView *)sub; break; }
        }
        if (effect_kind == VELA_EFFECT_NONE) {
            if (existing) [existing removeFromSuperview];
            [w setOpaque:YES];
            [w setBackgroundColor:[NSColor windowBackgroundColor]];
            return fail_err(VELA_OK, "");
        }
        NSVisualEffectMaterial mat = (effect_kind == VELA_EFFECT_VIBRANCY_HUD) ? NSVisualEffectMaterialHUDWindow : NSVisualEffectMaterialSidebar;
        if (!existing) {
            existing = [[NSVisualEffectView alloc] initWithFrame:cv.bounds];
            existing.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
            [cv addSubview:existing positioned:NSWindowBelow relativeTo:wv];
        }
        existing.blendingMode = NSVisualEffectBlendingModeBehindWindow;
        existing.state = NSVisualEffectStateFollowsWindowActiveState;
        existing.material = mat;
        [w setOpaque:NO];
        [w setBackgroundColor:[NSColor clearColor]];
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_platform_system_theme(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return -VELA_ERR_INVALID_HANDLE; }
    if (![NSThread isMainThread]) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return -VELA_ERR_NOT_MAIN_THREAD; }
    @autoreleasepool {
        [NSApplication sharedApplication];
        NSAppearance *app = [NSApp effectiveAppearance];
        NSAppearanceName match = [app bestMatchFromAppearancesWithNames:@[NSAppearanceNameAqua, NSAppearanceNameDarkAqua]];
        fail_err(VELA_OK, "");
        return [match isEqualToString:NSAppearanceNameDarkAqua] ? 1 : 0;
    }
}

int32_t vela_webview_set_zoom(uint64_t h, uint64_t wid, int32_t zoom_pct) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (zoom_pct < 25 || zoom_pct > 500) {
        return fail_err(VELA_ERR_INVALID_ARG, "zoom_pct must be between 25 and 500");
    }
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        WKWebView *wv = (s && s->wk_webview) ? (__bridge WKWebView *)s->wk_webview : nil;
        pthread_mutex_unlock(&host->lock);
        if (!wv) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
        wv.pageZoom = (CGFloat)zoom_pct / 100.0;
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_webview_nav_action(uint64_t h, uint64_t wid, int32_t action) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (action < VELA_WEBVIEW_NAV_RELOAD || action > VELA_WEBVIEW_NAV_STOP) {
        return fail_err(VELA_ERR_INVALID_ARG, "invalid webview nav action");
    }
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        WKWebView *wv = (s && s->wk_webview) ? (__bridge WKWebView *)s->wk_webview : nil;
        pthread_mutex_unlock(&host->lock);
        if (!wv) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
        switch (action) {
            case VELA_WEBVIEW_NAV_RELOAD: [wv reload]; break;
            case VELA_WEBVIEW_NAV_BACK: if ([wv canGoBack]) [wv goBack]; break;
            case VELA_WEBVIEW_NAV_FORWARD: if ([wv canGoForward]) [wv goForward]; break;
            case VELA_WEBVIEW_NAV_STOP: [wv stopLoading]; break;
            default: return fail_err(VELA_ERR_INVALID_ARG, "invalid webview nav action");
        }
    }
    return fail_err(VELA_OK, "");
}

static void append_json_escaped(NSMutableString *dst, NSString *src) {
    if (!src) return;
    NSUInteger n = src.length;
    for (NSUInteger i = 0; i < n; i++) {
        unichar c = [src characterAtIndex:i];
        if (c == '"') [dst appendString:@"\\\""];
        else if (c == '\\') [dst appendString:@"\\\\"];
        else if (c >= 0x20) [dst appendFormat:@"%C", c];
    }
}

int32_t vela_webview_clear_data(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        WKWebView *wv = (s && s->wk_webview) ? (__bridge WKWebView *)s->wk_webview : nil;
        pthread_mutex_unlock(&host->lock);
        if (!wv) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
        __block BOOL done = NO;
        [wv.configuration.websiteDataStore removeDataOfTypes:[WKWebsiteDataStore allWebsiteDataTypes]
                                              modifiedSince:[NSDate distantPast]
                                          completionHandler:^{ done = YES; }];
        for (int i = 0; i < 200 && !done; i++) {
            [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
        }
        if (!done) return fail_err(VELA_ERR_PLATFORM, "clear_data timed out");
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_webview_print_pdf(uint64_t h, uint64_t wid, const char *pdf_path) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!pdf_path || !pdf_path[0]) return fail_err(VELA_ERR_INVALID_ARG, "pdf_path required");
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        WKWebView *wv = (s && s->wk_webview) ? (__bridge WKWebView *)s->wk_webview : nil;
        pthread_mutex_unlock(&host->lock);
        if (!wv) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
        NSString *outPath = [NSString stringWithUTF8String:pdf_path];
        if (!outPath) return fail_err(VELA_ERR_INVALID_ARG, "invalid UTF-8 pdf_path");
        __block BOOL done = NO;
        __block NSData *pdfData = nil;
        __block NSError *pdfErr = nil;
        WKPDFConfiguration *cfg = [[WKPDFConfiguration alloc] init];
        [wv createPDFWithConfiguration:cfg completionHandler:^(NSData *data, NSError *err) {
            pdfData = data;
            pdfErr = err;
            done = YES;
        }];
        for (int i = 0; i < 600 && !done; i++) {
            [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
        }
        if (!done) return fail_err(VELA_ERR_PLATFORM, "print_pdf timed out");
        if (pdfErr || !pdfData) {
            const char *msg = (pdfErr && pdfErr.localizedDescription) ? pdfErr.localizedDescription.UTF8String : "createPDF failed";
            return fail_err(VELA_ERR_PLATFORM, msg);
        }
        if (![pdfData writeToFile:outPath atomically:YES]) {
            return fail_err(VELA_ERR_PLATFORM, "failed writing PDF file");
        }
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_window_set_drag_drop(uint64_t h, uint64_t wid, int32_t enabled) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        NSWindow *w = (s && s->ns_window) ? (__bridge NSWindow *)s->ns_window : nil;
        pthread_mutex_unlock(&host->lock);
        if (!w || !w.contentView) return fail_err(VELA_ERR_INVALID_HANDLE, "unknown window");
        if (enabled != 0) [w.contentView registerForDraggedTypes:@[NSPasteboardTypeFileURL]];
        else [w.contentView unregisterDraggedTypes];
    }
    return fail_err(VELA_OK, "");
}

const char *vela_screen_get_monitors_json(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return "[]"; }
    if (![NSThread isMainThread]) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return "[]"; }
    @autoreleasepool {
        NSArray<NSScreen *> *screens = [NSScreen screens];
        NSScreen *mainScr = [NSScreen mainScreen];
        NSMutableString *json = [NSMutableString stringWithString:@"["];
        for (NSUInteger i = 0; i < screens.count; i++) {
            NSScreen *scr = screens[i];
            NSRect f = scr.frame;
            int scalePct = (int)(scr.backingScaleFactor * 100.0 + 0.5);
            if (scalePct <= 0) scalePct = 100;
            BOOL prim = (scr == mainScr) || (!mainScr && i == 0);
            if (i > 0) [json appendString:@","];
            [json appendFormat:@"{\"id\":%lu,\"name\":\"", (unsigned long)i];
            append_json_escaped(json, scr.localizedName ? scr.localizedName : @"Display");
            [json appendFormat:@"\",\"x\":%d,\"y\":%d,\"width\":%d,\"height\":%d,\"scale_pct\":%d,\"primary\":%s}",
             (int)f.origin.x, (int)f.origin.y, (int)f.size.width, (int)f.size.height, scalePct, prim ? "true" : "false"];
        }
        [json appendString:@"]"];
        fail_err(VELA_OK, "");
        return set_service_str(host, json.UTF8String);
    }
}

const char *vela_screen_cursor_pos_json(uint64_t h) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return "{\"x\":0,\"y\":0}"; }
    if (![NSThread isMainThread]) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return "{\"x\":0,\"y\":0}"; }
    @autoreleasepool {
        NSPoint pt = [NSEvent mouseLocation];
        char buf[64];
        snprintf(buf, sizeof(buf), "{\"x\":%d,\"y\":%d}", (int)pt.x, (int)pt.y);
        fail_err(VELA_OK, "");
        return set_service_str(host, buf);
    }
}

int32_t vela_menu_set_app_menu(uint64_t h, const char *items_spec) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!items_spec) return fail_err(VELA_ERR_INVALID_ARG, "items_spec NULL");
    @autoreleasepool {
        [NSApplication sharedApplication];
        NSString *spec = [NSString stringWithUTF8String:items_spec];
        if (!spec) return fail_err(VELA_ERR_INVALID_ARG, "invalid UTF-8 items_spec");
        NSMenu *bar = [[NSMenu alloc] initWithTitle:@"MainMenu"];
        NSMenuItem *appRoot = [[NSMenuItem alloc] initWithTitle:@"Vela" action:nil keyEquivalent:@""];
        NSMenu *sub = [[NSMenu alloc] initWithTitle:@"Vela"];
        sub.autoenablesItems = NO;
        NSArray<NSString *> *lines = [spec componentsSeparatedByString:@"\n"];
        for (NSString *raw in lines) {
            if (raw.length == 0) continue;
            NSArray<NSString *> *cols = [raw componentsSeparatedByString:@"\t"];
            NSString *itemId = cols.count > 0 ? cols[0] : @"";
            NSString *label = cols.count > 1 ? cols[1] : @"";
            NSString *accel = cols.count > 2 ? cols[2] : @"";
            BOOL enabled = (cols.count > 3) ? ([cols[3] isEqualToString:@"1"]) : YES;
            if ([itemId isEqualToString:@"---"] || label.length == 0) {
                [sub addItem:[NSMenuItem separatorItem]];
                continue;
            }
            NSString *keyEq = @"";
            if (accel.length > 0 && accel.length <= 2) keyEq = [accel lowercaseString];
            NSMenuItem *mi = [[NSMenuItem alloc] initWithTitle:label action:nil keyEquivalent:keyEq];
            [mi setEnabled:enabled];
            [sub addItem:mi];
        }
        [appRoot setSubmenu:sub];
        [bar addItem:appRoot];
        [NSApp setMainMenu:bar];
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_tray_set(uint64_t h, int32_t visible, const char *tooltip) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    @autoreleasepool {
        [NSApplication sharedApplication];
        pthread_mutex_lock(&host->lock);
        void *si = host->status_item;
        if (visible == 0) host->status_item = NULL;
        pthread_mutex_unlock(&host->lock);
        if (visible == 0) {
            if (si) {
                [[NSStatusBar systemStatusBar] removeStatusItem:(__bridge NSStatusItem *)si];
                CFBridgingRelease(si);
            }
            return fail_err(VELA_OK, "");
        }
        NSStatusItem *item = si ? (__bridge NSStatusItem *)si : nil;
        if (!item) {
            item = [[NSStatusBar systemStatusBar] statusItemWithLength:NSVariableStatusItemLength];
            if (!item) return fail_err(VELA_ERR_PLATFORM, "NSStatusBar statusItem creation failed");
            pthread_mutex_lock(&host->lock);
            host->status_item = (void *)CFBridgingRetain(item);
            pthread_mutex_unlock(&host->lock);
        }
        if (item.button) {
            item.button.title = @"Vela";
            item.button.toolTip = [NSString stringWithUTF8String:(tooltip ? tooltip : "")];
            if (!host->action_target) {
                VelaHostActionTarget *tgt = [[VelaHostActionTarget alloc] init];
                tgt.host = host;
                host->action_target = (void *)CFBridgingRetain(tgt);
            }
            item.button.target = (__bridge id)host->action_target;
            item.button.action = @selector(onTrayClick:);
        }
    }
    return fail_err(VELA_OK, "");
}

const char *vela_window_get_bounds_json(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return "{}"; }
    if (![NSThread isMainThread]) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return "{}"; }
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        NSWindow *win = (s && s->ns_window) ? (__bridge NSWindow *)s->ns_window : nil;
        pthread_mutex_unlock(&host->lock);
        if (!win) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid window"); return "{}"; }
        NSRect f = [win frame];
        char buf[128];
        snprintf(buf, sizeof(buf), "{\"x\":%d,\"y\":%d,\"width\":%d,\"height\":%d}",
                 (int)f.origin.x, (int)f.origin.y, (int)f.size.width, (int)f.size.height);
        fail_err(VELA_OK, "");
        return set_service_str(host, buf);
    }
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
            return set_service_str(host, "");
        }
        fail_err(VELA_ERR_PLATFORM, "pty read failed");
        return "";
    }
    buf[n] = '\0';
    for (ssize_t i = 0; i < n; i++) {
        if (buf[i] == '\0') buf[i] = ' ';
    }
    fail_err(VELA_OK, "");
    const char *res = set_service_str(host, buf);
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

int32_t vela_window_start_drag(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        NSWindow *win = (s && s->ns_window) ? (__bridge NSWindow *)s->ns_window : nil;
        pthread_mutex_unlock(&host->lock);
        if (!win) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid window");
        NSEvent *ev = [NSApp currentEvent];
        if (ev) [win performWindowDragWithEvent:ev];
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_webview_open_devtools(uint64_t h, uint64_t wid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        WKWebView *wv = (s && s->wk_webview) ? (__bridge WKWebView *)s->wk_webview : nil;
        pthread_mutex_unlock(&host->lock);
        if (!wv) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid window");
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wunguarded-availability-new"
        if ([wv respondsToSelector:@selector(setInspectable:)]) {
            [wv setInspectable:YES];
        }
#pragma clang diagnostic pop
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_menu_popup(uint64_t h, uint64_t wid, const char *items_spec) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (!items_spec) return fail_err(VELA_ERR_INVALID_ARG, "items_spec NULL");
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *s = find_win_locked(host, wid);
        WKWebView *wv = (s && s->wk_webview) ? (__bridge WKWebView *)s->wk_webview : nil;
        pthread_mutex_unlock(&host->lock);
        if (!wv) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid window");
        if (!host->action_target) {
            VelaHostActionTarget *tgt = [[VelaHostActionTarget alloc] init];
            tgt.host = host;
            host->action_target = (void *)CFBridgingRetain(tgt);
        }
        NSMenu *menu = [[NSMenu alloc] initWithTitle:@"ContextMenu"];
        menu.autoenablesItems = NO;
        NSString *spec = [NSString stringWithUTF8String:items_spec];
        for (NSString *raw in [spec componentsSeparatedByString:@"\n"]) {
            if (raw.length == 0) continue;
            NSArray<NSString *> *cols = [raw componentsSeparatedByString:@"\t"];
            NSString *itemId = cols.count > 0 ? cols[0] : @"";
            NSString *label = cols.count > 1 ? cols[1] : @"";
            BOOL enabled = (cols.count > 3) ? ([cols[3] isEqualToString:@"1"]) : YES;
            if ([itemId isEqualToString:@"---"] || label.length == 0) {
                [menu addItem:[NSMenuItem separatorItem]];
                continue;
            }
            NSMenuItem *mi = [[NSMenuItem alloc] initWithTitle:label action:@selector(onMenuItemClick:) keyEquivalent:@""];
            mi.target = (__bridge id)host->action_target;
            mi.representedObject = itemId;
            [mi setEnabled:enabled];
            [menu addItem:mi];
        }
        NSPoint loc = [wv.window mouseLocationOutsideOfEventStream];
        [menu popUpMenuPositioningItem:nil atLocation:loc inView:wv];
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_single_instance_try_lock(uint64_t h, const char *lock_id) {
    VelaHostState *host = lookup_host(h);
    if (!host) return -fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!lock_id || !lock_id[0]) return -fail_err(VELA_ERR_INVALID_ARG, "lock_id required");
    char safe[96];
    size_t si = 0;
    for (size_t i = 0; lock_id[i] && si + 1 < sizeof(safe); i++) {
        char c = lock_id[i];
        int ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-' || c == '.';
        safe[si++] = ok ? c : '_';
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
    @autoreleasepool {
        if (![[NSBundle mainBundle] bundleIdentifier]) {
            const char *allow_osa = getenv("VELA_ALLOW_OSASCRIPT_NOTIFY");
            if (allow_osa && strcmp(allow_osa, "1") == 0) {
                NSTask *task = [[NSTask alloc] init];
                task.executableURL = [NSURL fileURLWithPath:@"/usr/bin/osascript"];
                task.arguments = @[
                    @"-e",
                    @"on run argv\n  display notification (item 2 of argv) with title (item 1 of argv)\nend run",
                    @"--",
                    [NSString stringWithUTF8String:title],
                    [NSString stringWithUTF8String:(body ? body : "")]
                ];
                NSError *err = nil;
                if (![task launchAndReturnError:&err]) {
                    return fail_err(VELA_ERR_PLATFORM, "osascript notification launch failed");
                }
                return fail_err(VELA_OK, "");
            }
            return fail_err(VELA_ERR_UNSUPPORTED, "macOS native notifications require a bundled .app bundleIdentifier");
        }
        (void)body;
    }
    return fail_err(VELA_ERR_UNSUPPORTED, "UNUserNotificationCenter delegate not attached to bare leaf process");
}

int32_t vela_keychain_set(uint64_t h, const char *service, const char *account, const char *secret) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!service || !service[0] || !account || !account[0] || !secret) return fail_err(VELA_ERR_INVALID_ARG, "service/account/secret required");
    @autoreleasepool {
        NSString *svc = [NSString stringWithUTF8String:service];
        NSString *acc = [NSString stringWithUTF8String:account];
        NSData *val = [[NSString stringWithUTF8String:secret] dataUsingEncoding:NSUTF8StringEncoding];
        NSDictionary *q = @{ (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
                            (__bridge id)kSecAttrService: svc,
                            (__bridge id)kSecAttrAccount: acc };
        SecItemDelete((__bridge CFDictionaryRef)q);
        NSDictionary *add = @{ (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
                              (__bridge id)kSecAttrService: svc,
                              (__bridge id)kSecAttrAccount: acc,
                              (__bridge id)kSecValueData: val };
        OSStatus st = SecItemAdd((__bridge CFDictionaryRef)add, NULL);
        if (st != errSecSuccess) return fail_err(VELA_ERR_PLATFORM, "SecItemAdd failed");
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_keychain_has(uint64_t h, const char *service, const char *account) {
    VelaHostState *host = lookup_host(h);
    if (!host) return -fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!service || !service[0] || !account || !account[0]) return -fail_err(VELA_ERR_INVALID_ARG, "service/account required");
    @autoreleasepool {
        NSDictionary *q = @{ (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
                            (__bridge id)kSecAttrService: [NSString stringWithUTF8String:service],
                            (__bridge id)kSecAttrAccount: [NSString stringWithUTF8String:account],
                            (__bridge id)kSecReturnAttributes: @YES };
        OSStatus st = SecItemCopyMatching((__bridge CFDictionaryRef)q, NULL);
        if (st == errSecSuccess) { fail_err(VELA_OK, ""); return 1; }
        if (st == errSecItemNotFound) { fail_err(VELA_OK, ""); return 0; }
        return -fail_err(VELA_ERR_PLATFORM, "SecItemCopyMatching failed");
    }
}

int32_t vela_keychain_delete(uint64_t h, const char *service, const char *account) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (!service || !service[0] || !account || !account[0]) return fail_err(VELA_ERR_INVALID_ARG, "service/account required");
    @autoreleasepool {
        NSDictionary *q = @{ (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
                            (__bridge id)kSecAttrService: [NSString stringWithUTF8String:service],
                            (__bridge id)kSecAttrAccount: [NSString stringWithUTF8String:account] };
        OSStatus st = SecItemDelete((__bridge CFDictionaryRef)q);
        if (st != errSecSuccess && st != errSecItemNotFound) return fail_err(VELA_ERR_PLATFORM, "SecItemDelete failed");
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_shortcut_register(uint64_t h, uint32_t shortcut_id, uint32_t modifiers, uint32_t key_code) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    pthread_mutex_lock(&host->lock);
    int slot_idx = -1;
    for (int i = 0; i < 32; i++) {
        if (!host->shortcuts[i].active) { slot_idx = i; break; }
    }
    if (slot_idx >= 0) {
        host->shortcuts[slot_idx].shortcut_id = shortcut_id;
        host->shortcuts[slot_idx].modifiers = modifiers;
        host->shortcuts[slot_idx].key_code = key_code;
        host->shortcuts[slot_idx].active = 1;
    }
    int need_mon = (slot_idx >= 0 && host->shortcut_monitor == NULL);
    pthread_mutex_unlock(&host->lock);
    if (slot_idx < 0) return fail_err(VELA_ERR_QUEUE_FULL, "shortcut slots full");
    if (need_mon) {
        @autoreleasepool {
            id mon = [NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskKeyDown handler:^NSEvent *(NSEvent *ev) {
                uint32_t ev_mods = (uint32_t)(ev.modifierFlags & (NSEventModifierFlagCommand | NSEventModifierFlagControl | NSEventModifierFlagOption | NSEventModifierFlagShift));
                uint32_t matched_id = 0;
                pthread_mutex_lock(&host->lock);
                for (int i = 0; i < 32; i++) {
                    if (host->shortcuts[i].active && host->shortcuts[i].key_code == (uint32_t)ev.keyCode &&
                        (host->shortcuts[i].modifiers == 0 || (ev_mods & host->shortcuts[i].modifiers) == host->shortcuts[i].modifiers)) {
                        matched_id = host->shortcuts[i].shortcut_id;
                        break;
                    }
                }
                pthread_mutex_unlock(&host->lock);
                if (matched_id != 0 && !host->closed) {
                    char buf[48];
                    snprintf(buf, sizeof(buf), "{\"shortcut_id\":%u}", matched_id);
                    push_ev(host, VELA_EVENT_SHORTCUT, 0, 0, 0, 1, "", buf);
                    return nil;
                }
                return ev;
            }];
            pthread_mutex_lock(&host->lock);
            host->shortcut_monitor = (void *)CFBridgingRetain(mon);
            pthread_mutex_unlock(&host->lock);
        }
    }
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

uint64_t vela_child_webview_attach(uint64_t h, uint64_t parent_wid, int32_t x, int32_t y, int32_t w, int32_t ht, const char *url) {
    VelaHostState *host = lookup_host(h);
    if (!host) { fail_err(VELA_ERR_INVALID_HANDLE, "invalid host"); return 0; }
    if (![NSThread isMainThread]) { fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required"); return 0; }
    if (w <= 0 || ht <= 0) { fail_err(VELA_ERR_INVALID_ARG, "child dimensions <= 0"); return 0; }
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        VelaWinSlot *parent = find_win_locked(host, parent_wid);
        NSWindow *pwin = (parent && parent->ns_window) ? (__bridge NSWindow *)parent->ns_window : nil;
        VelaChildWebViewSlot *slot = NULL;
        if (pwin) {
            for (uint32_t i = 0; i < 32; i++) {
                if (!host->children[i].active) { slot = &host->children[i]; break; }
            }
        }
        if (!pwin) { pthread_mutex_unlock(&host->lock); fail_err(VELA_ERR_INVALID_HANDLE, "invalid parent window"); return 0; }
        if (!slot) { pthread_mutex_unlock(&host->lock); fail_err(VELA_ERR_QUEUE_FULL, "max child webviews reached"); return 0; }
        uint64_t cid = host->next_child_id++;
        slot->child_id = cid;
        slot->parent_window_id = parent_wid;
        slot->active = 1;
        slot->wk_webview = NULL;
        pthread_mutex_unlock(&host->lock);

        WKWebViewConfiguration *cfg = [[WKWebViewConfiguration alloc] init];
        cfg.websiteDataStore = [WKWebsiteDataStore nonPersistentDataStore];
        WKWebView *cwv = [[WKWebView alloc] initWithFrame:NSMakeRect((CGFloat)x, (CGFloat)y, (CGFloat)w, (CGFloat)ht) configuration:cfg];
        if (url && (strncmp(url, "about:blank", 11) == 0 || strncmp(url, "vela://", 7) == 0)) {
            NSURL *u = [NSURL URLWithString:[NSString stringWithUTF8String:url]];
            if (u) [cwv loadRequest:[NSURLRequest requestWithURL:u]];
        }
        if (pwin.contentView) {
            [pwin.contentView addSubview:cwv];
        }
        pthread_mutex_lock(&host->lock);
        slot->wk_webview = (void *)CFBridgingRetain(cwv);
        pthread_mutex_unlock(&host->lock);
        fail_err(VELA_OK, "");
        return cid;
    }
}

int32_t vela_child_webview_set_bounds(uint64_t h, uint64_t cid, int32_t x, int32_t y, int32_t w, int32_t ht) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    if (w <= 0 || ht <= 0) return fail_err(VELA_ERR_INVALID_ARG, "child dimensions <= 0");
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        WKWebView *cwv = nil;
        for (uint32_t i = 0; i < 32; i++) {
            if (host->children[i].active && host->children[i].child_id == cid) {
                cwv = host->children[i].wk_webview ? (__bridge WKWebView *)host->children[i].wk_webview : nil;
                break;
            }
        }
        pthread_mutex_unlock(&host->lock);
        if (!cwv) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid child webview");
        [cwv setFrame:NSMakeRect((CGFloat)x, (CGFloat)y, (CGFloat)w, (CGFloat)ht)];
    }
    return fail_err(VELA_OK, "");
}

int32_t vela_child_webview_detach(uint64_t h, uint64_t cid) {
    VelaHostState *host = lookup_host(h);
    if (!host) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid host");
    if (![NSThread isMainThread]) return fail_err(VELA_ERR_NOT_MAIN_THREAD, "main thread required");
    @autoreleasepool {
        pthread_mutex_lock(&host->lock);
        void *cw = NULL;
        for (uint32_t i = 0; i < 32; i++) {
            if (host->children[i].active && host->children[i].child_id == cid) {
                host->children[i].active = 0;
                cw = host->children[i].wk_webview;
                host->children[i].wk_webview = NULL;
                break;
            }
        }
        pthread_mutex_unlock(&host->lock);
        if (!cw) return fail_err(VELA_ERR_INVALID_HANDLE, "invalid child webview");
        WKWebView *cwv = (__bridge_transfer WKWebView *)cw;
        [cwv removeFromSuperview];
    }
    return fail_err(VELA_OK, "");
}
