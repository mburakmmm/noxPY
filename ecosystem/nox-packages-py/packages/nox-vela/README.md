# nox-vela

Native Python 3.15+ (`abi3t`, free-threaded) bindings for the [Vela](https://github.com/mburakmmm/vela) desktop & OS WebView platform layer, built with [NoxPy](https://github.com/mburakmmm/noxPY).

## Supported OS Backends

| Platform | Native Shim | System Frameworks / Runtime |
|---|---|---|
| macOS (`arm64`) | Objective-C ARC (`WKWebView` + `AppKit`) | `Cocoa`, `WebKit`, `Security` |
| Linux (`x86_64`) | C11 (`GTK3` + `WebKitGTK 4.1`) | `libgtk-3`, `libwebkit2gtk-4.1` |
| Windows (`x64`) | C++17 (`Win32` + `WebView2` COM STA) | Standard Win32 system DLLs (dynamic `WebView2Loader.dll` optional) |

## Installation

```bash
pip install nox-vela
```

## Main-Thread-Only Safety Contract

All native GUI/WebView operations are enforced with `thread-safety = "main-thread-only"` by NoxPy's runtime lease guard:

- Calls from the OS main thread execute directly on the underlying platform shim (with GIL released cleanly under regular CPython and unforced free-threading on `3.15t`).
- Calls or off-main-thread imports from worker threads fail closed with `RuntimeError`.

## Quick Start

```python
import nox_vela as vela

print("ABI:", vela.abi_version())
print("Backend:", vela.platform_backend())
print("Capabilities:", hex(vela.capabilities()))
assert vela.host_lifecycle_roundtrip() == 0
```

## API Overview

- **Platform & Diagnostics:** `abi_version()`, `capabilities()`, `has_capability(flag)`, `platform_backend()`, `last_error_code()`, `last_error_message()`, `host_lifecycle_roundtrip()`, `system_theme(host)`
- **Host & Window Lifecycle:** `platform_create()`, `platform_destroy(host)`, `window_create(host, title, width, height, flags=1)`, `window_destroy(host, window_id)`, `window_set_title(host, window_id, title)`, `window_set_bounds(host, window_id, x, y, width, height)`, `window_set_state(host, window_id, state_op)`, `window_set_effect(host, window_id, effect_kind)`, `window_nav_generation(host, window_id)`
- **WebView & Event Loop:** `webview_load_url(host, window_id, url)`, `webview_set_zoom(host, window_id, zoom_pct)`, `webview_nav_action(host, window_id, action)`, `platform_wake(host)`, `platform_pump_once(host, timeout_ms=16)`, `platform_poll_event(host)`, `event_kind(host)`, `event_window_id(host)`, `event_request_id(host)`, `event_nav_gen(host)`, `event_is_main_frame(host)`, `event_origin(host)`, `event_payload(host)`, `event_ack(host)`
- **Clipboard & Screen:** `clipboard_get_text(host)`, `clipboard_set_text(host, text)`, `screen_get_monitors_json(host)`, `screen_cursor_pos_json(host)`
