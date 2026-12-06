# Desktop & UI Native Integration (`Aura` & `Vela` Architecture)

## Overview

Desktop and UI frameworks (`Vela`, `Aura`) differ from pure-compute C/Rust/Zig shims (`Cipher`, `Prism`) in three architectural ways:

1. **Per-OS platform backends** (`vela_macos.m` / AppKit+WKWebView on macOS, `vela_linux.c` / GTK+WebKitGTK on Linux, `vela_windows.cpp` / Win32+WebView2 on Windows).
2. **Strict OS main-thread affinity** for GUI toolkit mutations, window creation, and native event pumping.
3. **Cooperating event loops** between GUI pump ticks (`pump_once`) and Python background/`asyncio` worker threads.

## Configuration Contract (`[tool.noxpy.native]`)

Multi-OS desktop packages declare each platform backend under `platforms = ["darwin" | "linux" | "win32"]`:

```toml
[[tool.noxpy.native.components]]
name = "vela_macos"
language = "objc"                  # compiles with -x objective-c -fobjc-arc
platforms = ["darwin"]
linkage = "static"
thread-safety = "main-thread-only"
sources = ["native/macos/vela_macos.m"]
include-dirs = ["native/include"]
frameworks = ["Cocoa", "WebKit", "Security"]

[[tool.noxpy.native.components]]
name = "vela_linux"
language = "c"
platforms = ["linux"]
linkage = "system"
thread-safety = "main-thread-only"
sources = ["native/linux/vela_linux.c"]
include-dirs = ["native/include"]
libraries = ["gtk-3", "webkit2gtk-4.1"]
```

- `native_component_matches_platform()` skips non-matching OS entries during compilation and cache hashing.
- `language = "objc"` and `"objcpp"` compile with `-fobjc-arc` on macOS (`-x objective-c` / `-x objective-c++`) and link `-framework <Name>` cleanly inside the single-export `.abi3t.so` bundle.

## Main-Thread Enforcement & Python Integration

- Declaring `thread-safety = "main-thread-only"` compiles the NoxPy `abi3t` shim with `NOXPY_NATIVE_POLICY_MAIN_THREAD_ONLY` (`Phase 8E`).
- On module initialization (`Py_mod_exec`), NoxPy captures the importing thread's OS identity (`pthread_self()` / `GetCurrentThreadId()`).
- Any subsequent off-main-thread call from `threading.Thread` or `ThreadPoolExecutor` (under both GIL-enabled `3.15` and free-threaded `3.15t`) is rejected fail-closed with `RuntimeError` before entering Nox or Cocoa/Win32/GTK native code.

## Event-Loop Bridging Pattern

- Run native frame/event pumping (`vela_platform_pump_once(host, timeout_ms)`) on the Python main thread in bounded non-blocking or short-timeout ticks, draining `poll_event` into Python callbacks/`asyncio` queues.
- Offload CPU work or network I/O to `3.15t` worker threads using a thread-safe native wake primitive (`vela_platform_wake(host)`) + Python `loop.call_soon_threadsafe(...)`.
- Never execute Cocoa/AppKit UI mutations or direct NSWindow/WKWebView calls on worker threads.
