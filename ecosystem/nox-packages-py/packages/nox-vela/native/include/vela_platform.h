/*
 * Vela Platform C ABI v1 (native/include/vela_platform.h)
 *
 * Binding rules (AGENTS.md §6.3):
 * - Fixed-width scalar types and opaque uint64_t handles only (0 is invalid).
 * - No Nox internal object/string/list layouts cross this boundary.
 * - Leaf platform shims implement ONLY OS window/WebView creation, loading,
 *   replies, and event queuing; zero permission, JSON, or routing logic.
 * - All window/WebView mutations run on the OS main thread.
 */
#ifndef VELA_PLATFORM_H
#define VELA_PLATFORM_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define VELA_PLATFORM_ABI_VERSION 1u

#ifdef _WIN32
#  ifdef VELA_BUILDING_DLL
#    define VELA_API __declspec(dllexport)
#  else
#    define VELA_API __declspec(dllimport)
#  endif
#else
#  define VELA_API
#endif

/* Result codes returned by all C ABI calls. */
enum VelaResult {
    VELA_OK = 0,
    VELA_ERR_INVALID_ARG = 1,
    VELA_ERR_ABI_MISMATCH = 2,
    VELA_ERR_UNSUPPORTED = 3,
    VELA_ERR_INVALID_HANDLE = 4,
    VELA_ERR_STALE_GENERATION = 5,
    VELA_ERR_NOT_MAIN_THREAD = 6,
    VELA_ERR_PLATFORM = 7,
    VELA_ERR_CLOSED = 8,
    VELA_ERR_BUFFER_TOO_SMALL = 9,
    VELA_ERR_QUEUE_FULL = 10
};

/* Capability bitmask returned by vela_platform_probe_capabilities(). */
enum VelaCapabilityFlags {
    VELA_CAP_CUSTOM_SCHEME = 1u << 0,
    VELA_CAP_SCRIPT_MESSAGE_REPLY = 1u << 1,
    VELA_CAP_CONTENT_WORLDS = 1u << 2,
    VELA_CAP_VIBRANCY = 1u << 3,
    VELA_CAP_CUSTOM_CHROME = 1u << 4,
    VELA_CAP_TRAY = 1u << 5,
    VELA_CAP_MULTI_WINDOW = 1u << 6,
    VELA_CAP_HI_DPI = 1u << 7
};

/* Window creation flags. */
enum VelaWindowFlags {
    VELA_WIN_RESIZABLE = 1u << 0,
    VELA_WIN_CUSTOM_CHROME = 1u << 1,
    VELA_WIN_HIDDEN = 1u << 2,
    VELA_WIN_EPHEMERAL_PROFILE = 1u << 3
};

/* Event kinds delivered via vela_platform_poll_event(). */
enum VelaEventKind {
    VELA_EVENT_NONE = 0,
    VELA_EVENT_IPC_MESSAGE = 1,
    VELA_EVENT_RESOURCE_REQUEST = 2,
    VELA_EVENT_NAV_COMMITTED = 3,
    VELA_EVENT_WINDOW_CLOSE_REQUESTED = 4,
    VELA_EVENT_RENDERER_CRASHED = 5,
    VELA_EVENT_FILE_DROP = 6,
    VELA_EVENT_MENU_CLICK = 7,
    VELA_EVENT_WINDOW_RESIZED = 8,
    VELA_EVENT_WINDOW_MOVED = 9,
    VELA_EVENT_WINDOW_FOCUSED = 10,
    VELA_EVENT_WINDOW_BLURRED = 11,
    VELA_EVENT_TRAY_CLICK = 12,
    VELA_EVENT_SHORTCUT = 13,
    VELA_EVENT_DEEP_LINK = 14,
    VELA_EVENT_SECOND_INSTANCE = 15
};

/* Window state operations for vela_window_set_state(). */
enum VelaWindowStateOp {
    VELA_WIN_OP_MINIMIZE = 1,
    VELA_WIN_OP_MAXIMIZE = 2,
    VELA_WIN_OP_RESTORE = 3,
    VELA_WIN_OP_FULLSCREEN_ENTER = 4,
    VELA_WIN_OP_FULLSCREEN_EXIT = 5,
    VELA_WIN_OP_FOCUS = 6,
    VELA_WIN_OP_ALWAYS_ON_TOP_ON = 7,
    VELA_WIN_OP_ALWAYS_ON_TOP_OFF = 8
};

/* Platform window visual effects for vela_window_set_effect(). */
enum VelaWindowEffect {
    VELA_EFFECT_NONE = 0,
    VELA_EFFECT_VIBRANCY_SIDEBAR = 1,
    VELA_EFFECT_VIBRANCY_HUD = 2,
    VELA_EFFECT_MICA = 3,
    VELA_EFFECT_ACRYLIC = 4
};

/* WebView navigation actions for vela_webview_nav_action(). */
enum VelaWebViewNavAction {
    VELA_WEBVIEW_NAV_RELOAD = 1,
    VELA_WEBVIEW_NAV_BACK = 2,
    VELA_WEBVIEW_NAV_FORWARD = 3,
    VELA_WEBVIEW_NAV_STOP = 4
};

/* ABI & diagnostics (caller thread: any). */
VELA_API uint32_t vela_platform_abi_version(void);
VELA_API int32_t vela_platform_probe_capabilities(uint32_t *out_flags);
VELA_API uint32_t vela_platform_probe_capabilities_u32(void);
VELA_API int32_t vela_last_error_code(void);
VELA_API const char *vela_last_error_message(void);

/* Platform lifecycle (caller thread: OS main thread for GUI operations). */
VELA_API uint64_t vela_platform_create(uint32_t expected_abi_version);
VELA_API int32_t vela_platform_destroy(uint64_t host_handle);

/* Window & WebView lifecycle (caller thread: OS main thread). */
VELA_API uint64_t vela_window_create(uint64_t host_handle, const char *title, int32_t width, int32_t height, uint32_t flags);
VELA_API int32_t vela_window_destroy(uint64_t host_handle, uint64_t window_id);
VELA_API int32_t vela_window_set_title(uint64_t host_handle, uint64_t window_id, const char *title);
VELA_API int32_t vela_window_set_bounds(uint64_t host_handle, uint64_t window_id, int32_t x, int32_t y, int32_t w, int32_t h);
VELA_API uint64_t vela_window_nav_generation(uint64_t host_handle, uint64_t window_id);

VELA_API int32_t vela_webview_load_url(uint64_t host_handle, uint64_t window_id, const char *url);
VELA_API int32_t vela_webview_eval_bridge_event(uint64_t host_handle, uint64_t window_id, uint64_t expected_nav_gen, const char *json_payload);
VELA_API int32_t vela_webview_message_reply(uint64_t host_handle, uint64_t request_id, uint64_t expected_nav_gen, const char *json_reply);
VELA_API int32_t vela_webview_resource_reply(uint64_t host_handle, uint64_t request_id, int32_t status_code, const char *mime_type, const char *csp_header, const uint8_t *body, uint64_t body_len);
VELA_API int32_t vela_webview_resource_reply_file(uint64_t host_handle, uint64_t request_id, int32_t status_code, const char *mime_type, const char *csp_header, const char *canonical_file_path);
VELA_API int32_t vela_webview_snapshot_png(uint64_t host_handle, uint64_t window_id, const char *png_path);

/* Event loop & main-thread event queue draining (caller thread: OS main thread; wake is thread-safe). */
VELA_API int32_t vela_platform_wake(uint64_t host_handle);
VELA_API int32_t vela_platform_pump_once(uint64_t host_handle, int32_t timeout_ms);
VELA_API int32_t vela_platform_poll_event(uint64_t host_handle);
VELA_API int32_t vela_event_kind(uint64_t host_handle);
VELA_API uint64_t vela_event_window_id(uint64_t host_handle);
VELA_API uint64_t vela_event_request_id(uint64_t host_handle);
VELA_API uint64_t vela_event_nav_gen(uint64_t host_handle);
VELA_API int32_t vela_event_is_main_frame(uint64_t host_handle);
VELA_API const char *vela_event_origin(uint64_t host_handle);
VELA_API const char *vela_event_payload(uint64_t host_handle);
VELA_API int32_t vela_event_ack(uint64_t host_handle);

/* Native Clipboard & Dialog leaf hooks (caller thread: OS main thread).
 * Returned strings remain valid until the next service call on host_handle or host destroy.
 * Dialog open returns "\n"-delimited UTF-8 file paths, or "" on cancel/unsupported. */
VELA_API const char *vela_clipboard_get_text(uint64_t host_handle);
VELA_API int32_t vela_clipboard_set_text(uint64_t host_handle, const char *utf8_text);
VELA_API const char *vela_dialog_open_file(uint64_t host_handle, const char *title, int32_t multiple);
VELA_API const char *vela_dialog_open_folder(uint64_t host_handle, const char *title);
VELA_API const char *vela_dialog_save_file(uint64_t host_handle, const char *title, const char *default_name);
VELA_API int32_t vela_dialog_message_box(uint64_t host_handle, const char *title, const char *body, const char *kind);

/* Faz 1 window state, visual effects, and system appearance (caller thread: OS main thread). */
VELA_API int32_t vela_window_set_state(uint64_t host_handle, uint64_t window_id, int32_t state_op);
VELA_API int32_t vela_window_set_effect(uint64_t host_handle, uint64_t window_id, int32_t effect_kind);
VELA_API int32_t vela_platform_system_theme(uint64_t host_handle);

/* Faz 1 webview zoom (25..500 percent) and navigation actions (caller thread: OS main thread). */
VELA_API int32_t vela_webview_set_zoom(uint64_t host_handle, uint64_t window_id, int32_t zoom_pct);
VELA_API int32_t vela_webview_nav_action(uint64_t host_handle, uint64_t window_id, int32_t action);

/* Faz 1 webview data/cookies, print-to-PDF, and drag-drop opt-in (caller thread: OS main thread). */
VELA_API int32_t vela_webview_clear_data(uint64_t host_handle, uint64_t window_id);
VELA_API int32_t vela_webview_print_pdf(uint64_t host_handle, uint64_t window_id, const char *pdf_path);
VELA_API int32_t vela_window_set_drag_drop(uint64_t host_handle, uint64_t window_id, int32_t enabled);

/* Faz 1 screen/monitor/cursor queries, native app menu, and system tray (caller thread: OS main thread).
 * Returned strings remain valid until the next service/screen call on host_handle or host destroy. */
VELA_API const char *vela_screen_get_monitors_json(uint64_t host_handle);
VELA_API const char *vela_screen_cursor_pos_json(uint64_t host_handle);
VELA_API int32_t vela_menu_set_app_menu(uint64_t host_handle, const char *items_spec);
VELA_API int32_t vela_tray_set(uint64_t host_handle, int32_t visible, const char *tooltip);

/* v0.18.0 window bounds query and embedded PTY terminal leaf hooks. */
VELA_API const char *vela_window_get_bounds_json(uint64_t host_handle, uint64_t window_id);
VELA_API uint64_t vela_pty_spawn(uint64_t host_handle, const char *shell_path, const char *cwd, int32_t cols, int32_t rows);
VELA_API int32_t vela_pty_write(uint64_t host_handle, uint64_t pty_id, const char *utf8_data, int32_t data_len);
VELA_API const char *vela_pty_read(uint64_t host_handle, uint64_t pty_id, int32_t max_bytes);
VELA_API int32_t vela_pty_resize(uint64_t host_handle, uint64_t pty_id, int32_t cols, int32_t rows);
VELA_API int32_t vela_pty_is_alive(uint64_t host_handle, uint64_t pty_id);
VELA_API int32_t vela_pty_close(uint64_t host_handle, uint64_t pty_id);

/* v0.19.0 Tauri-parity hooks: drag window, devtools, popup menu, single-instance, notifications, keychain, shortcuts. */
VELA_API int32_t vela_window_start_drag(uint64_t host_handle, uint64_t window_id);
VELA_API int32_t vela_webview_open_devtools(uint64_t host_handle, uint64_t window_id);
VELA_API int32_t vela_menu_popup(uint64_t host_handle, uint64_t window_id, const char *items_spec);
VELA_API int32_t vela_single_instance_try_lock(uint64_t host_handle, const char *lock_id);
VELA_API int32_t vela_single_instance_unlock(uint64_t host_handle);
VELA_API int32_t vela_notification_send(uint64_t host_handle, const char *title, const char *body, int32_t silent);
VELA_API int32_t vela_keychain_set(uint64_t host_handle, const char *service, const char *account, const char *secret);
VELA_API int32_t vela_keychain_has(uint64_t host_handle, const char *service, const char *account);
VELA_API int32_t vela_keychain_delete(uint64_t host_handle, const char *service, const char *account);
VELA_API int32_t vela_shortcut_register(uint64_t host_handle, uint32_t shortcut_id, uint32_t modifiers, uint32_t key_code);
VELA_API int32_t vela_shortcut_unregister(uint64_t host_handle, uint32_t shortcut_id);

/* v0.20 Phase 2 deep-link & second-instance event injection hooks (caller thread: any). */
VELA_API int32_t vela_platform_emit_deep_link(uint64_t host_handle, const char *utf8_url);
VELA_API int32_t vela_platform_emit_second_instance(uint64_t host_handle, const char *utf8_args);

/* v0.20 Multi-WebView child embedding hooks (caller thread: OS main thread). */
VELA_API uint64_t vela_child_webview_attach(uint64_t host_handle, uint64_t parent_window_id, int32_t x, int32_t y, int32_t w, int32_t h, const char *url);
VELA_API int32_t vela_child_webview_set_bounds(uint64_t host_handle, uint64_t child_id, int32_t x, int32_t y, int32_t w, int32_t h);
VELA_API int32_t vela_child_webview_detach(uint64_t host_handle, uint64_t child_id);

#ifdef __cplusplus
}
#endif

#endif /* VELA_PLATFORM_H */
