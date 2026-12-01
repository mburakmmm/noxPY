# UR-019 — `runtime/host.zig` `NoxHostValue` / `Context` Ayırıcı ve `reaches()` Performans Optimizasyonu

- **Durum:** Performans İyileştirmesi (ABI v3 ile %100 uyumlu; `noxpy` `v0.7.0a1` işlevselliğini bloklamaz)
- **İlgili Hedef:** `nox-lang` — `runtime/host.zig` (incelenen sürüm: `noxc 2.2.137`)
- **Ölçülen Kanıt:** [`docs/evidence/noxen-pilot-benchmarks-2026-12-01.md`](../evidence/noxen-pilot-benchmarks-2026-12-01.md)

---

## 1. Sorunun Özeti ve Ölçülen Etki

`noxen v0.12.1` pilot benchmark'ında (`Apple M4`, CPython `3.15.2` ve `3.15.0b3+freethreaded`, `10.000` adet kısa e-posta string'i) şu tablo gözlemlendi:

- **Saf Nox döngüsü:** `0.900 ms` (`90 ns/eleman`)
- **NoxPy tekil çağrı (10.000 ayrı FFI geçişi):** `2.012 ms` (`201.2 ns/eleman`)
- **NoxPy `list[str]` toplu çağrı (tek FFI geçişi):** **`208.025 ms` (`20.8 µs/eleman` — tekil çağrıdan >100× yavaş!)**
- **`3.15t` çoklu iş parçacığı (8 thread, `GIL=False`):** `1T = 334.2 ms` → `8T = 416.8 ms` (**`0.80×` yavaşlama**)

### Kök Neden (`runtime/host.zig`)

`runtime/host.zig` içindeki tüm `NoxHostValue` ağaç düğümleri, string kopyaları, döngü kontrol yapıları ve `Context` tabloları **doğrudan `std.heap.page_allocator`** kullanıyor:

1. **`nodeNew` (`runtime/host.zig#L734-L738`):** Her `Node` için `std.heap.page_allocator.create(Node)` → **her string elemanı için 1× `mmap(16 KB)`**.
2. **`coreScalar` (`runtime/host.zig#L846`):** Her `VK_STR` / `VK_BYTES` için `std.heap.page_allocator.dupe(u8, d)` → **her string elemanı için 1× `mmap(16 KB)`**.
3. **`coreAppend` (`runtime/host.zig#L861`) & `coreDictSet` (`runtime/host.zig#L872`):** `reaches(it, cn)` (`#L808-L821`) fonksiyonu, eklenen eleman skaler (`VK_STR`, `VK_INT`, vb.) veya boş kapsayıcı olsa bile koşulsuz olarak çağrılıyor ve her seferinde `std.heap.page_allocator` ile bir `AutoHashMapUnmanaged` + `ArrayListUnmanaged` açıp kapatıyor → **her eleman için +2× `mmap` / `munmap`**.
4. **`nodeRelease` (`runtime/host.zig#L745-L760`):** Tekil bir skaler yaprak düğümü (`rc == 1`, `items.len == 0`) bırakırken bile `stack` `ArrayListUnmanaged` için `page_allocator` kullanıyor.
5. **Diğer sıcak noktalar:** `NoxHostBuffer` (`#L487`, `#L495`), `HostError` (`#L515-L566`), `value_typed_array` (`#L1848`), `Context` (`#L311`, `#L404-L437`, `#L644`, `#L788`, `#L1332-L1497`, `#L1983-L2024`).

**Toplam maliyet:** 10.000 kısa string (`~200 KB` veri) için macOS Apple Silicon'da (16 KB sayfa boyutu) **~50.000–60.000 çekirdek `mmap`/`munmap` sistem çağrısı** yapılıyor. 8 thread'de tüm çekirdekler aynı anda `vm_map_lock` çekirdek kilidine takıldığı için ölçekleme `0.80×`'e düşüyor.

---

## 2. Önerilen Upstream Yama (`runtime/host.zig`, ABI Değişikliği Yok)

Bu iyileştirme **Host ABI v3 ile tamamen geriye uyumludur** (`nox_host.h` imzaları değişmez).

### Değişiklik A — `std.heap.page_allocator` yerine `std.heap.c_allocator`

`runtime/host.zig` başında ortak bir ayırıcı sabiti tanımlayın:

```zig
const host_alloc = std.heap.c_allocator;
```

> **Not:** `noxrt.o` / `noxrt.lib` tüm desteklenen masaüstü hedeflerinde (`macOS`, `Linux glibc/musl`, `Windows MSVC/CRT`) zaten libc'ye bağlıdır (`malloc`/`free`). Yine de `freestanding`/wasm hedefleri `host.zig`'i derliyorsa `const host_alloc = if (@import("builtin").os.tag == .freestanding or @import("builtin").cpu.arch.isWasm()) std.heap.page_allocator else std.heap.c_allocator;` şeklinde koruma eklenebilir.

Ardından `runtime/host.zig` içindeki tüm `std.heap.page_allocator` kullanımlarını `host_alloc` ile değiştirin (`Node`, `n.data`, `reaches`, `nodeRelease`, `NoxHostBuffer`, `HostError`, `Context` alanları).

### Değişiklik B — `coreAppend` ve `coreDictSet` içinde `reaches()` kısa devresi

Skaler bir düğüm (`VK_NONE .. VK_BYTES`, `VK_HANDLE`, `VK_TYPED_ARRAY`, `VK_EXTERNAL_REF`) veya henüz alt elemanı olmayan boş bir kapsayıcı (`items.items.len == 0`) başka hiçbir düğüme ulaşamaz; dolayısıyla döngü oluşturması imkânsızdır.

`coreAppend` (`#L861`):
```zig
if (it.items.items.len != 0 and reaches(it, cn)) return ERR_INVAL;
```

`coreDictSet` (`#L872`):
```zig
if (vn.items.items.len != 0 and reaches(vn, dn)) return ERR_INVAL;
```

*(Konteyner dışındaki düğümlerde `items` her zaman boştur; `items.items.len != 0` kontrolü hem skalerleri hem de boş listeleri/sözlükleri O(1)'de geçirir.)*

### Değişiklik C — `nodeRelease` içinde yaprak düğüm hızlı yolu

`nodeRelease` (`#L745-L760`) başında `stack` ayırmadan önce yaygın durumları hızlıca çözün:

```zig
fn nodeRelease(root: ?*Node) void {
    const first = root orelse return;
    if (first.rc > 1) {
        first.rc -= 1;
        return;
    }
    if (first.items.items.len == 0) {
        if (first.kind == VK_HANDLE) releaseObject(first.rt, first.obj);
        if (first.kind == VK_EXTERNAL_REF) if (first.ctx) |c| externalRelease(c, @bitCast(first.i));
        first.items.deinit(host_alloc);
        if (first.data.len != 0) host_alloc.free(first.data);
        host_alloc.destroy(first);
        return;
    }
    var stack: std.ArrayListUnmanaged(*Node) = .empty;
    defer stack.deinit(host_alloc);
    stack.append(host_alloc, first) catch return;
    while (stack.pop()) |n| {
        n.rc -= 1;
        if (n.rc != 0) continue;
        if (n.kind == VK_HANDLE) releaseObject(n.rt, n.obj);
        if (n.kind == VK_EXTERNAL_REF) if (n.ctx) |c| externalRelease(c, @bitCast(n.i));
        for (n.items.items) |c| stack.append(host_alloc, c) catch {};
        n.items.deinit(host_alloc);
        if (n.data.len != 0) host_alloc.free(n.data);
        host_alloc.destroy(n);
    }
}
```

*(Bonus: `coreScalar` sonrası `nox_host_value_str` çağrılarında `list[str]` için her string'e ayrı `Node` yerine zaten `NoxHostValue` kullanılıyor; sadece `host_alloc` + `reaches` kısa devresi + `nodeRelease` hızlı yolu bile 50.000+ `mmap`/`munmap` çağrısını sıfıra indirir.)*

---

## 3. Doğrulama ve Beklenen Kazanım

Yama `nox-lang` tarafında uygulandıktan sonra:
1. `nox-lang` tarafında `zig build test` (özellikle `tests/compat/host_abi/*` ve `UR-008`/`UR-015` testleri).
2. `noxPY` tarafında `python3.15 benchmarks/bench_noxen_pilot.py` çalıştırılarak `noxpy_batched_list` (`208 ms` → beklenen `~2–5 ms`, **~40×–100× hızlanma**) ve `3.15t` `8T` ölçeklemesinin pozitif (`>3×`) hale geldiği doğrulanır.
