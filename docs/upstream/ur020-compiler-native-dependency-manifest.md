# UR-020 — Compiler-Owned Native Dependency Manifest & Platform-Neutral `extern def ... from`

- **Durum:** Açık Tasarım / Downstream Optimizasyon (Self-hosting sonrasında `nox-lang` tarafında uygulanacak; `Phase 8A` manual `[tool.noxpy.native]` ile bloklanmaz)
- **İlgili Hedef:** `nox-lang` — `compiler/` (`expand --json`, FFI / linker çözümleyici, `nox.json` `source = "c" | "mixed"`). İncelenen sürüm: `noxc 2.2.137`.
- **İlgili ADR:** [`docs/adr/0011-universal-native-dependency-integration.md`](../adr/0011-universal-native-dependency-integration.md) (Phase 8B)

---

## 1. Sorunun Özeti

Mevcut Nox ekosistem paketlerinden [`cipher`](../../../cipher/openssl_provider.nox) ve [`prism`](../../../prism/nox.json), C / Zig / CMake katmanlarını şu mekanizmalarla bağlıyor:

```nox
# cipher/openssl_provider.nox
extern def cipher_ossl_is_available() -> i64 from "native/cipher_openssl_shim.o"
```

```json
// prism/nox.json
{
  "name": "prism",
  "version": "2.0.0",
  "source": "mixed",
  "entry": "prism.nox",
  "requires": []
}
```

**NoxPy (`--host-abi --emit-obj`) açısından iki somut sürtünme noktası var:**

1. **`noxc expand --public-api --host-abi --json` native bağımlılıkları raporlamıyor:**
   - Hangi `.nox` dosyalarının hangi `extern def ... from "..."` hedeflerine bağımlı olduğunu, hangi C kaynak dosyalarının/header'ların veya sistem kütüphanelerinin (`-lm`, `-lssl`, CMake/Zig çıktısı) gerektiğini `noxPY` derleyiciden makine-okunur bir JSON olarak alamıyor.
   - Bu yüzden Phase 8A'da geliştirici aynı bağımlılığı hem Nox paketinde hem de `pyproject.toml` altındaki `[[tool.noxpy.native.components]]` tablosunda ikinci kez yazmak zorunda kalıyor.
2. **OS'e bağımlı `.o` yolu sorunu (`from "native/cipher_openssl_shim.o"`):**
   - Bir paket `from "native/foo.o"` yazdığında, önceden derlenmiş `.o` dosyasının tek bir mimari/OS için depoda veya build dizininde bulunmasını varsayıyor. Cross-platform Python wheel (`Linux x86_64`, `macOS arm64`, `Windows x64`, `abi3` vs `abi3t`) üretirken bu `.o` dosyasının hedef platform ve `-fPIC -fvisibility=hidden` bayraklarıyla yeniden derlenmesi gerekiyor.

---

## 2. Önerilen Upstream Kontratı (`noxc`)

Self-hosting tamamlandıktan sonra dil syntax'ını veya Host ABI v3'ü bozmadan iki küçük derleyici desteği öneriyoruz:

### Özellik A — `noxc expand --json` İçinde `native_deps` Bloğu

`noxc expand --public-api --host-abi --json` (ve/veya `noxc expand --native-deps --json`) çıktısına opsiyonel, geriye uyumlu bir `native_deps` alanı eklenmesi:

```json
{
  "schema_version": 2,
  "module": "nox_cipher",
  "native_deps": [
    {
      "kind": "object_or_source",
      "from": "native/cipher_openssl_shim.o",
      "package_root": ".nox/deps/cipher",
      "candidate_sources": ["native/cipher_openssl_shim.c"],
      "include_dirs": ["native"],
      "symbols": ["cipher_ossl_is_available", "cipher_ossl_hmac_hex"],
      "platforms": ["linux", "macos", "windows"]
    }
  ]
}
```

> Not: `noxc fetch` bağımlılıkları wrapper proje dizini içine değil, küresel `~/.nox/pkg/` önbelleğine indirdiği için Phase 8A wrapper projelerinde C shim dosyalarının proje içine (`native/`) kopyalanması gerekir. Phase 8B'de `noxc expand --public-api --host-abi --json` çıktısındaki `native_deps[].package_root` doğrudan `~/.nox/pkg/...` yolunu döndürdüğünde kopyalamaya da gerek kalmayacaktır. Derleme, PIC/visibility bayrakları ve static/dynamic linking tamamen `noxPY` tarafından yürütülür.

### Özellik B — Platformdan Bağımsız `extern def ... from` / Linker Meta Verisi

- `--host-abi --emit-obj` modunda `extern def ... from "native/foo.o"` yalnızca LLVM IR / COFF/ELF/Mach-O **undefined external symbol (`U _cipher_ossl_*`)** üretmeye devam etmeli; hedef `.o` dosya adı bağlayıcı (`lld`/`clang`/`ld`) tarafından `noxPY`'nin yeni derlediği `.o`/`.obj` ile çözüleceği için `--emit-obj` sırasında diskteki `.o`'nun varlığını zorunlu kılmamalıdır.
- İleri aşamada (`nox.json` içinde `"native": { "c_sources": [...], "include_dirs": [...], "build_system": "cmake" | "zig" }`) opsiyonel standart alan tanımlanırsa hem `noxc build` hem `noxPY` tek doğruluk kaynağını (single source of truth) okuyabilir.

---

## 3. Doğrulama / Kabul Kriterleri

1. `noxc build --backend llvm --host-abi --emit-obj` içinde `extern def ... from "native/foo.o"` bulunan bir paketi, henüz `.o` derlenmemişken de temizce `.o` objesine derleyebilmeli (linker aşamasını `noxPY`'ye bırakabilmeli).
2. `noxc expand --public-api --host-abi --json` çıktısı transitive bağımlı paketlerdeki (ör. `.nox/deps/cipher/openssl_provider.nox`) tüm `from "..."` hedeflerini eksiksiz listelemeli.
3. Mevcut Host ABI v3 testleri (`tests/compat/host_abi/`) ve saf Nox testleri gerileme olmadan geçmeli.
