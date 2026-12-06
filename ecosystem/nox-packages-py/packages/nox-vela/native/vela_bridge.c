#include "include/vela_platform.h"

#include <stddef.h>
#include <stdint.h>
#include <string.h>

static int64_t copy_cstr(const char *s, char *out, int64_t cap) {
    if (out == NULL || cap <= 0) {
        return -1;
    }
    if (s == NULL) {
        out[0] = '\0';
        return 0;
    }
    size_t len = strlen(s);
    size_t max_copy = (size_t)(cap - 1);
    size_t to_copy = len < max_copy ? len : max_copy;
    if (to_copy > 0) {
        memcpy(out, s, to_copy);
    }
    out[to_copy] = '\0';
    return (int64_t)to_copy;
}

int64_t vela_py_abi_version(void) {
    return (int64_t)vela_platform_abi_version();
}

int64_t vela_py_capabilities(void) {
    return (int64_t)vela_platform_probe_capabilities_u32();
}

int64_t vela_py_platform_backend(char *out, int64_t cap) {
#if defined(__APPLE__)
    return copy_cstr("macos-wkwebview", out, cap);
#elif defined(_WIN32)
    return copy_cstr("windows-webview2", out, cap);
#else
    return copy_cstr("linux-webkitgtk", out, cap);
#endif
}

int64_t vela_py_last_error_code(void) {
    return (int64_t)vela_last_error_code();
}

int64_t vela_py_last_error_message(char *out, int64_t cap) {
    return copy_cstr(vela_last_error_message(), out, cap);
}

int64_t vela_py_platform_create(void) {
    return (int64_t)vela_platform_create(VELA_PLATFORM_ABI_VERSION);
}

int64_t vela_py_platform_destroy(int64_t host_handle) {
    if (host_handle <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_platform_destroy((uint64_t)host_handle);
}

int64_t vela_py_window_create(int64_t host_handle, const char *title, int64_t width, int64_t height, int64_t flags) {
    if (host_handle <= 0) {
        return 0;
    }
    return (int64_t)vela_window_create(
        (uint64_t)host_handle,
        title != NULL ? title : "",
        (int32_t)width,
        (int32_t)height,
        (uint32_t)flags
    );
}

int64_t vela_py_window_destroy(int64_t host_handle, int64_t window_id) {
    if (host_handle <= 0 || window_id <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_window_destroy((uint64_t)host_handle, (uint64_t)window_id);
}

int64_t vela_py_window_set_title(int64_t host_handle, int64_t window_id, const char *title) {
    if (host_handle <= 0 || window_id <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_window_set_title((uint64_t)host_handle, (uint64_t)window_id, title != NULL ? title : "");
}

int64_t vela_py_window_set_bounds(int64_t host_handle, int64_t window_id, int64_t x, int64_t y, int64_t w, int64_t h) {
    if (host_handle <= 0 || window_id <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_window_set_bounds(
        (uint64_t)host_handle,
        (uint64_t)window_id,
        (int32_t)x,
        (int32_t)y,
        (int32_t)w,
        (int32_t)h
    );
}

int64_t vela_py_window_set_state(int64_t host_handle, int64_t window_id, int64_t state_op) {
    if (host_handle <= 0 || window_id <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_window_set_state((uint64_t)host_handle, (uint64_t)window_id, (int32_t)state_op);
}

int64_t vela_py_window_set_effect(int64_t host_handle, int64_t window_id, int64_t effect_kind) {
    if (host_handle <= 0 || window_id <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_window_set_effect((uint64_t)host_handle, (uint64_t)window_id, (int32_t)effect_kind);
}

int64_t vela_py_window_nav_generation(int64_t host_handle, int64_t window_id) {
    if (host_handle <= 0 || window_id <= 0) {
        return 0;
    }
    return (int64_t)vela_window_nav_generation((uint64_t)host_handle, (uint64_t)window_id);
}

int64_t vela_py_webview_load_url(int64_t host_handle, int64_t window_id, const char *url) {
    if (host_handle <= 0 || window_id <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_webview_load_url((uint64_t)host_handle, (uint64_t)window_id, url != NULL ? url : "");
}

int64_t vela_py_webview_set_zoom(int64_t host_handle, int64_t window_id, int64_t zoom_pct) {
    if (host_handle <= 0 || window_id <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_webview_set_zoom((uint64_t)host_handle, (uint64_t)window_id, (int32_t)zoom_pct);
}

int64_t vela_py_webview_nav_action(int64_t host_handle, int64_t window_id, int64_t action) {
    if (host_handle <= 0 || window_id <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_webview_nav_action((uint64_t)host_handle, (uint64_t)window_id, (int32_t)action);
}

int64_t vela_py_platform_wake(int64_t host_handle) {
    if (host_handle <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_platform_wake((uint64_t)host_handle);
}

int64_t vela_py_platform_pump_once(int64_t host_handle, int64_t timeout_ms) {
    if (host_handle <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_platform_pump_once((uint64_t)host_handle, (int32_t)timeout_ms);
}

int64_t vela_py_platform_poll_event(int64_t host_handle) {
    if (host_handle <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_platform_poll_event((uint64_t)host_handle);
}

int64_t vela_py_event_kind(int64_t host_handle) {
    if (host_handle <= 0) {
        return (int64_t)VELA_EVENT_NONE;
    }
    return (int64_t)vela_event_kind((uint64_t)host_handle);
}

int64_t vela_py_event_window_id(int64_t host_handle) {
    if (host_handle <= 0) {
        return 0;
    }
    return (int64_t)vela_event_window_id((uint64_t)host_handle);
}

int64_t vela_py_event_request_id(int64_t host_handle) {
    if (host_handle <= 0) {
        return 0;
    }
    return (int64_t)vela_event_request_id((uint64_t)host_handle);
}

int64_t vela_py_event_nav_gen(int64_t host_handle) {
    if (host_handle <= 0) {
        return 0;
    }
    return (int64_t)vela_event_nav_gen((uint64_t)host_handle);
}

int64_t vela_py_event_is_main_frame(int64_t host_handle) {
    if (host_handle <= 0) {
        return 0;
    }
    return (int64_t)vela_event_is_main_frame((uint64_t)host_handle);
}

int64_t vela_py_event_origin(int64_t host_handle, char *out, int64_t cap) {
    if (host_handle <= 0) {
        return copy_cstr("", out, cap);
    }
    return copy_cstr(vela_event_origin((uint64_t)host_handle), out, cap);
}

int64_t vela_py_event_payload(int64_t host_handle, char *out, int64_t cap) {
    if (host_handle <= 0) {
        return copy_cstr("", out, cap);
    }
    return copy_cstr(vela_event_payload((uint64_t)host_handle), out, cap);
}

int64_t vela_py_event_ack(int64_t host_handle) {
    if (host_handle <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_event_ack((uint64_t)host_handle);
}

int64_t vela_py_clipboard_get_text(int64_t host_handle, char *out, int64_t cap) {
    if (host_handle <= 0) {
        return copy_cstr("", out, cap);
    }
    return copy_cstr(vela_clipboard_get_text((uint64_t)host_handle), out, cap);
}

int64_t vela_py_clipboard_set_text(int64_t host_handle, const char *text) {
    if (host_handle <= 0) {
        return (int64_t)VELA_ERR_INVALID_HANDLE;
    }
    return (int64_t)vela_clipboard_set_text((uint64_t)host_handle, text != NULL ? text : "");
}

int64_t vela_py_screen_get_monitors_json(int64_t host_handle, char *out, int64_t cap) {
    if (host_handle <= 0) {
        return copy_cstr("[]", out, cap);
    }
    return copy_cstr(vela_screen_get_monitors_json((uint64_t)host_handle), out, cap);
}

int64_t vela_py_screen_cursor_pos_json(int64_t host_handle, char *out, int64_t cap) {
    if (host_handle <= 0) {
        return copy_cstr("{}", out, cap);
    }
    return copy_cstr(vela_screen_cursor_pos_json((uint64_t)host_handle), out, cap);
}

int64_t vela_py_system_theme(int64_t host_handle) {
    if (host_handle <= 0) {
        return 0;
    }
    return (int64_t)vela_platform_system_theme((uint64_t)host_handle);
}

int64_t vela_py_host_lifecycle_roundtrip(void) {
    uint64_t h = vela_platform_create(VELA_PLATFORM_ABI_VERSION);
    if (h == 0) {
        return -1;
    }
    int32_t ev = vela_platform_poll_event(h);
    int32_t rc = vela_platform_destroy(h);
    if (rc != VELA_OK || ev != 0) {
        return -2;
    }
    return 0;
}
