"""PEP 517/660 build backend, deterministic cache, sdist, wheel packager, `develop`, `new`, `init`, `clean` (`AGENTS.md` §15)."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .audit import AuditResult, audit_extension_binary
from .codegen import generate_c_adapter, generate_pyi
from .config import DIST_NAME_RE, NoxPyProjectConfig, load_pyproject, resolve_native_thread_policy
from .errors import DiagnosticLocation, NoxPyError
from .ir import IDENT_RE, ModuleIR, parse_upstream_metadata_json
from .lockfile import compute_lock_digest
from .native_deps import collect_native_cache_inputs, compile_native_components, finalize_extension_loader_paths


@dataclass(frozen=True)
class BuildResult:
    wheel_path: Path
    wheel_sha256: str
    tags: tuple[str, ...]
    module_name: str
    audit: AuditResult
    noxc_version: str
    noxc_sha256: str
    noxrt_sha256: str
    exported_functions: tuple[str, ...]
    cache_hit: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "wheel_path": str(self.wheel_path),
            "wheel_name": self.wheel_path.name,
            "wheel_sha256": self.wheel_sha256,
            "tags": list(self.tags),
            "module_name": self.module_name,
            "exported_functions": list(self.exported_functions),
            "extension_sha256": self.audit.sha256,
            "extension_exports": list(self.audit.exports),
            "noxc_version": self.noxc_version,
            "noxc_sha256": self.noxc_sha256,
            "noxrt_sha256": self.noxrt_sha256,
            "cache_hit": self.cache_hit,
        }


def normalize_dist_name(name: str) -> str:
    """Normalize PEP 503/427 distribution name."""
    return re.sub(r"[-_.]+", "_", name).lower()


def _ext_filename(leaf_name: str) -> str:
    if sys.platform == "win32":
        return f"{leaf_name}.pyd"
    return f"{leaf_name}.abi3t.so"


def compute_platform_tag() -> str:
    """Compute supported PEP 425 platform tag aligned with compiler deployment target."""
    override = os.environ.get("NOXPY_PLATFORM_TAG", "").strip()
    if override:
        if not re.fullmatch(r"[A-Za-z0-9_]+", override):
            raise NoxPyError("NPY-E-CONFIG", f"Invalid NOXPY_PLATFORM_TAG value: {override!r}")
        return override
    if sys.platform == "darwin":
        mach = platform.machine().lower()
        arch = "arm64" if mach in ("arm64", "aarch64") else "x86_64"
        return f"macosx_14_0_{arch}"
    if sys.platform == "win32":
        return "win_amd64"
    return sysconfig.get_platform().replace("-", "_").replace(".", "_")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _record_hash_b64(data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _source_date_epoch() -> int:
    raw = os.environ.get("SOURCE_DATE_EPOCH")
    if raw:
        return max(int(raw), 315532800)  # ZIP minimum year 1980
    return 1767225600  # 2026-01-01T00:00:00Z


def _source_date_tuple() -> tuple[int, int, int, int, int, int]:
    gm = time.gmtime(_source_date_epoch())
    return (gm.tm_year, gm.tm_mon, gm.tm_mday, gm.tm_hour, gm.tm_min, gm.tm_sec)


def _find_native_root() -> Path:
    pkg_dir = Path(__file__).resolve().parent
    bundled = pkg_dir / "_native"
    if (bundled / "include" / "noxpy_abi.h").is_file():
        return bundled
    repo_native = pkg_dir.parents[1] / "native"
    if (repo_native / "include" / "noxpy_abi.h").is_file():
        return repo_native
    raise NoxPyError("NPY-E-CONFIG", "Unable to locate NoxPy native/ shim headers and C sources")


def _find_nox_toolchain() -> tuple[Path, Path, Path, str, str, str]:
    exe_suffix = ".exe" if sys.platform == "win32" else ""
    noxc = os.environ.get("NOXC") or shutil.which("noxc")
    if not noxc:
        home_cand = Path.home() / ".nox-lang" / "bin" / f"noxc{exe_suffix}"
        if home_cand.is_file() and (sys.platform == "win32" or os.access(home_cand, os.X_OK)):
            noxc = str(home_cand)
    if not noxc:
        raise NoxPyError(
            "NPY-E-UPSTREAM",
            "noxc compiler not found on PATH or NOXC environment variable",
            hint="Install nox-lang (>= 2.2.86 for full Phase 2 containers) or set NOXC=/path/to/noxc.",
        )
    noxc_p = Path(noxc).resolve()
    prefix = noxc_p.parent.parent
    noxrt_env = os.environ.get("NOXRT")
    if noxrt_env:
        noxrt_p = Path(noxrt_env).resolve()
    elif sys.platform == "win32":
        noxrt_p = next(
            (c.resolve() for c in (prefix / "lib" / "noxrt.lib", prefix / "lib" / "noxrt.obj", prefix / "lib" / "noxrt.o") if c.is_file()),
            (prefix / "lib" / "noxrt.lib").resolve(),
        )
    else:
        noxrt_p = (prefix / "lib" / "noxrt.o").resolve()
    nox_inc = Path(os.environ.get("NOX_INCLUDE") or (prefix / "include")).resolve()

    if not noxrt_p.is_file():
        raise NoxPyError("NPY-E-UPSTREAM", f"Missing Nox runtime archive/object: {noxrt_p}")
    if not (nox_inc / "nox_host.h").is_file():
        raise NoxPyError(
            "NPY-E-UPSTREAM",
            f"Upstream include/nox_host.h not found under {nox_inc} (requires nox-lang >= 2.2.78)",
        )

    ver_res = subprocess.run([str(noxc_p), "--version"], capture_output=True, text=True)
    ver_line = (ver_res.stdout + ver_res.stderr).strip().splitlines()[0] if (ver_res.stdout or ver_res.stderr) else "unknown"
    return noxc_p, noxrt_p, nox_inc, ver_line, _sha256_file(noxc_p), _sha256_file(noxrt_p)


def _find_c_compiler() -> str:
    cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc")
    if not cc and sys.platform == "win32":
        for cand in (
            r"C:\Program Files\LLVM\bin\clang.exe",
            r"C:\Program Files (x86)\LLVM\bin\clang.exe",
        ):
            if Path(cand).is_file():
                cc = cand
                break
    if not cc:
        raise NoxPyError("NPY-E-CONFIG", "C11 compiler (clang or cc) not found on PATH")
    return cc


def _c_compiler_version(cc: str) -> str:
    """Return a normalized C compiler version string for deterministic cache keys."""
    try:
        res = subprocess.run([cc, "--version"], capture_output=True, text=True)
    except OSError:
        return "unknown"
    text = (res.stdout + "\n" + res.stderr).strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(lines[:2]) if lines else "unknown"


_CACHE_SKIP_DIRS = frozenset(
    {
        ".git",
        ".noxpy-cache",
        "build",
        "dist",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        ".mypy_cache",
    }
)


def _collect_project_nox_sources(proj_root: Path, entry_source: Path) -> tuple[tuple[str, bytes], ...]:
    """Collect all project `.nox` files (and `entry_source`) sorted by normalized path for transitive cache invalidation."""
    root_resolved = proj_root.resolve()
    entry_resolved = entry_source.resolve()
    collected: dict[str, bytes] = {}

    if root_resolved.is_dir():
        for dirpath, dirnames, filenames in os.walk(root_resolved):
            dirnames[:] = sorted(d for d in dirnames if d not in _CACHE_SKIP_DIRS)
            for fname in sorted(filenames):
                if not fname.endswith(".nox"):
                    continue
                fpath = (Path(dirpath) / fname).resolve()
                rel = fpath.relative_to(root_resolved).as_posix()
                collected[rel] = fpath.read_bytes()

    if entry_resolved.is_file():
        try:
            entry_key = entry_resolved.relative_to(root_resolved).as_posix()
        except ValueError:
            entry_key = f"__external__/{entry_resolved.as_posix()}"
        collected[entry_key] = entry_resolved.read_bytes()

    return tuple((k, collected[k]) for k in sorted(collected))


def _find_python_abi3t_include() -> Path:
    py_inc = sysconfig.get_path("include")
    if not py_inc:
        raise NoxPyError("NPY-E-ABI", "Unable to locate CPython include directory via sysconfig")
    inc_p = Path(py_inc)
    pyabi_h = inc_p / "pyabi.h"
    if not pyabi_h.is_file() or "Py_TARGET_ABI3T" not in pyabi_h.read_text(encoding="utf-8", errors="ignore"):
        raise NoxPyError(
            "NPY-E-ABI",
            f"CPython headers at {inc_p} do not expose Py_TARGET_ABI3T (requires CPython 3.15+)",
        )
    return inc_p


def _readme_content_type(path: str, explicit: str | None = None) -> str:
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    suffix = Path(path).suffix.lower()
    if suffix in {".md", ".markdown"}:
        return "text/markdown"
    if suffix == ".rst":
        return "text/x-rst"
    return "text/plain"


def _emit_people_headers(lines: list[str], raw_people: object, role: str) -> None:
    if not isinstance(raw_people, list):
        return
    names_only: list[str] = []
    with_emails: list[str] = []
    for entry in raw_people:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        email = str(entry.get("email") or "").strip()
        if email and name:
            with_emails.append(f"{name} <{email}>")
        elif email:
            with_emails.append(email)
        elif name:
            names_only.append(name)
    if names_only:
        lines.append(f"{role}: {', '.join(names_only)}")
    if with_emails:
        lines.append(f"{role}-email: {', '.join(with_emails)}")


def format_metadata_text(
    cfg: NoxPyProjectConfig,
    *,
    summary: str | None = None,
    project_meta: dict[str, object] | None = None,
    project_dir: Path | None = None,
) -> str:
    meta = project_meta if isinstance(project_meta, dict) else {}
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {cfg.distribution_name}",
        f"Version: {cfg.version}",
    ]
    raw_summary = summary if summary is not None else meta.get("description")
    if isinstance(raw_summary, str) and raw_summary.strip():
        clean_summary = " ".join(raw_summary.strip().splitlines())
        lines.append(f"Summary: {clean_summary}")

    urls = meta.get("urls")
    if isinstance(urls, dict):
        for label, url in urls.items():
            if isinstance(label, str) and isinstance(url, str) and label.strip() and url.strip():
                lines.append(f"Project-URL: {label.strip()}, {url.strip()}")

    _emit_people_headers(lines, meta.get("authors"), "Author")
    _emit_people_headers(lines, meta.get("maintainers"), "Maintainer")

    lic = meta.get("license")
    if isinstance(lic, str) and lic.strip():
        lines.append(f"License: {lic.strip()}")
    elif isinstance(lic, dict) and isinstance(lic.get("text"), str) and lic["text"].strip():
        lines.append(f"License: {lic['text'].strip()}")

    keywords = meta.get("keywords")
    if isinstance(keywords, list):
        kw_items = [str(k).strip() for k in keywords if str(k).strip()]
        if kw_items:
            lines.append(f"Keywords: {','.join(kw_items)}")
    elif isinstance(keywords, str) and keywords.strip():
        lines.append(f"Keywords: {keywords.strip()}")

    classifiers = meta.get("classifiers")
    if isinstance(classifiers, list):
        for cls in classifiers:
            if isinstance(cls, str) and cls.strip():
                lines.append(f"Classifier: {cls.strip()}")

    lines.append(f"Requires-Python: {cfg.requires_python}")

    readme_body: str | None = None
    readme_ctype: str | None = None
    readme = meta.get("readme")
    if isinstance(readme, str) and readme.strip() and project_dir is not None:
        readme_path = (project_dir / readme.strip()).resolve()
        if readme_path.is_file():
            readme_body = readme_path.read_text(encoding="utf-8")
            readme_ctype = _readme_content_type(readme.strip())
    elif isinstance(readme, dict):
        explicit_ctype = readme.get("content-type")
        explicit_str = str(explicit_ctype).strip() if isinstance(explicit_ctype, str) else None
        if isinstance(readme.get("text"), str):
            readme_body = readme["text"]
            readme_ctype = explicit_str or "text/plain"
        elif isinstance(readme.get("file"), str) and project_dir is not None:
            rel_file = readme["file"].strip()
            readme_path = (project_dir / rel_file).resolve()
            if readme_path.is_file():
                readme_body = readme_path.read_text(encoding="utf-8")
                readme_ctype = _readme_content_type(rel_file, explicit_str)

    if readme_body is not None:
        lines.append(f"Description-Content-Type: {readme_ctype or 'text/markdown'}")
        lines.append("")
        lines.append(readme_body.rstrip("\r\n"))

    return "\n".join(lines) + "\n"


def _is_free_threaded_build() -> bool:
    """Detect whether the active CPython interpreter was built with Py_GIL_DISABLED."""
    val = sysconfig.get_config_var("Py_GIL_DISABLED")
    if val is not None:
        return bool(int(val)) if isinstance(val, (int, str)) and str(val).isdigit() else bool(val)
    return "t" in getattr(sys, "abiflags", "")


def _wheel_abi_tags(plat_tag: str) -> tuple[str, tuple[str, ...]]:
    """Return `(wheel_abi_part, tuple_of_pep425_tags)` for the active target platform."""
    if sys.platform == "win32":
        abi_tag = "abi3t" if _is_free_threaded_build() else "abi3"
        return abi_tag, (f"cp315-{abi_tag}-{plat_tag}",)
    return "abi3.abi3t", (f"cp315-abi3-{plat_tag}", f"cp315-abi3t-{plat_tag}")


def format_wheel_info_text(plat_tag: str) -> str:
    _, tags = _wheel_abi_tags(plat_tag)
    return "\n".join(
        [
            "Wheel-Version: 1.0",
            f"Generator: noxpy {__version__}",
            "Root-Is-Purelib: false",
            *[f"Tag: {t}" for t in tags],
            "",
        ]
    )


def write_deterministic_wheel(
    out_dir: Path,
    cfg: NoxPyProjectConfig,
    files: dict[str, tuple[bytes, int]],
    *,
    plat_tag: str,
    summary: str | None = None,
    project_meta: dict[str, object] | None = None,
    project_dir: Path | None = None,
) -> Path:
    """Write a PEP 427 (`cp315-abi3.abi3t` on Unix; `cp315-abi3`/`abi3t` on Windows) wheel with deterministic hashes & timestamps."""
    norm_dist = normalize_dist_name(cfg.distribution_name)
    dist_info = f"{norm_dist}-{cfg.version}.dist-info"
    abi_part, _ = _wheel_abi_tags(plat_tag)
    wheel_name = f"{norm_dist}-{cfg.version}-cp315-{abi_part}-{plat_tag}.whl"
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel_path = out_dir / wheel_name

    all_files = dict(files)
    meta_text = format_metadata_text(
        cfg,
        summary=summary,
        project_meta=project_meta,
        project_dir=project_dir,
    )
    all_files[f"{dist_info}/METADATA"] = (meta_text.encode("utf-8"), 0o644)
    all_files[f"{dist_info}/WHEEL"] = (format_wheel_info_text(plat_tag).encode("utf-8"), 0o644)

    record_lines: list[str] = []
    for rel_path in sorted(all_files):
        payload, _ = all_files[rel_path]
        record_lines.append(f"{rel_path},{_record_hash_b64(payload)},{len(payload)}")
    record_rel = f"{dist_info}/RECORD"
    record_lines.append(f"{record_rel},,")
    all_files[record_rel] = (("\n".join(record_lines) + "\n").encode("utf-8"), 0o644)

    date_time = _source_date_tuple()
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".noxpy-whl-", suffix=".tmp", dir=str(out_dir))
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel_path in sorted(all_files):
                payload, mode = all_files[rel_path]
                zi = zipfile.ZipInfo(filename=rel_path, date_time=date_time)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.create_system = 3
                zi.external_attr = (mode & 0xFFFF) << 16
                zf.writestr(zi, payload)
        tmp_path.replace(wheel_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return wheel_path


def _export_cli_flags(cfg: NoxPyProjectConfig) -> list[str]:
    flags: list[str] = []
    if cfg.export_select:
        flags.extend(["--export-select", ",".join(cfg.export_select)])
    else:
        if cfg.export_mode == "public":
            flags.append("--export-public")
        if cfg.export_modules:
            flags.extend(["--export-modules", ",".join(cfg.export_modules)])
    for spec in cfg.specialize:
        flags.extend(["--specialize", spec])
    if cfg.strict_export:
        flags.append("--strict-export")
    return flags


def inspect_module_ir(
    project_dir: Path,
    cfg: NoxPyProjectConfig,
    *,
    noxc_path: Path | None = None,
) -> ModuleIR:
    """Invoke `noxc expand --json` (or `--public-api --host-abi`) on project source and parse validated Binding IR."""
    if noxc_path is None:
        noxc_path, _, _, _, _, _ = _find_nox_toolchain()
    exp_flags = _export_cli_flags(cfg)
    if cfg.export_mode == "public" or cfg.export_modules or cfg.export_select or cfg.specialize:
        cmd = [
            str(noxc_path),
            "expand",
            "--public-api",
            "--host-abi",
            "--json",
            "--module-name",
            cfg.leaf_name,
            *exp_flags,
            str(cfg.source_path),
        ]
    else:
        cmd = [str(noxc_path), "expand", "--json", "--module", cfg.leaf_name, str(cfg.source_path)]
    res = subprocess.run(cmd, cwd=project_dir, capture_output=True, text=True)
    if res.returncode != 0:
        raise NoxPyError(
            "NPY-E-CODEGEN",
            f"noxc expand --json failed:\n{res.stderr.strip() or res.stdout.strip()}",
            location=DiagnosticLocation(file=str(cfg.source_path)),
        )
    try:
        raw_json = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise NoxPyError(
            "NPY-E-CODEGEN",
            f"noxc expand --json returned invalid JSON: {exc}",
            location=DiagnosticLocation(file=str(cfg.source_path)),
        ) from exc

    ir = parse_upstream_metadata_json(
        raw_json,
        expected_module_name=cfg.leaf_name,
        abi=cfg.abi,
        free_threaded=cfg.free_threaded,
    )
    if ir.leaf_name != cfg.leaf_name:
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"IR leaf_name {ir.leaf_name!r} does not match configured leaf_name {cfg.leaf_name!r}",
        )
    return ir


def _compute_cache_key(
    *,
    noxc_sha: str,
    noxrt_sha: str,
    cc_version: str,
    upstream_host_h_bytes: bytes,
    pyproject_bytes: bytes,
    nox_sources: tuple[tuple[str, bytes], ...],
    lock_digest: str,
    native_root: Path,
    release: bool,
    plat_tag: str,
    abi_tag: str = "abi3.abi3t",
    native_inputs: tuple[tuple[str, bytes], ...] = (),
    native_policy: str = "thread-safe",
) -> str:
    h = hashlib.sha256()
    parts: list[bytes] = [
        __version__.encode("utf-8"),
        noxc_sha.encode("utf-8"),
        noxrt_sha.encode("utf-8"),
        cc_version.encode("utf-8"),
        upstream_host_h_bytes,
        lock_digest.encode("utf-8"),
        b"release=1" if release else b"release=0",
        plat_tag.encode("utf-8"),
        f"abi={abi_tag}".encode("utf-8"),
        f"native_policy={native_policy}".encode("utf-8"),
        (Path(__file__).resolve().parent / "codegen.py").read_bytes(),
        (Path(__file__).resolve().parent / "ir.py").read_bytes(),
        pyproject_bytes,
        (native_root / "include" / "noxpy_abi.h").read_bytes(),
        (native_root / "include" / "nox_host.h").read_bytes(),
        (native_root / "cpython" / "noxpy_shim.c").read_bytes(),
    ]
    for rel_path, src_bytes in sorted(nox_sources):
        parts.append(rel_path.encode("utf-8"))
        parts.append(src_bytes)
    for rel_path, nat_bytes in sorted(native_inputs):
        parts.append(f"native:{rel_path}".encode("utf-8"))
        parts.append(nat_bytes)
    for part in parts:
        h.update(len(part).to_bytes(8, "little"))
        h.update(part)
    return h.hexdigest()


def _validate_native_policy_ir(ir: ModuleIR, policy_name: str, policy_code: int) -> None:
    """Reject async native exports when runtime policy cannot safely outlive module lease."""
    if policy_code == 0:
        return
    has_async = any(fn.is_async for fn in ir.functions) or any(
        m.is_async for cls in ir.classes for m in cls.methods
    )
    if has_async:
        raise NoxPyError(
            "NPY-E-THREAD",
            f"Async exports are forbidden when native thread-safety={policy_name!r}; "
            "only 'thread-safe' native components may export async functions or methods",
        )


def _compile_and_audit_extension(
    proj_root: Path,
    cfg: NoxPyProjectConfig,
    *,
    release: bool,
    use_cache: bool,
) -> tuple[bytes, str | None, tuple[str, ...], AuditResult, str, str, str, bool, tuple[tuple[str, bytes], ...]]:
    native_root = _find_native_root()
    noxc_p, noxrt_p, nox_inc, noxc_ver, noxc_sha, noxrt_sha = _find_nox_toolchain()
    if sys.platform not in ("darwin", "win32") and not sys.platform.startswith("linux"):
        raise NoxPyError("NPY-E-CONFIG", f"Extension linking not yet implemented on {sys.platform}")
    ext_fname = _ext_filename(cfg.leaf_name)
    cc = _find_c_compiler()
    cc_version = _c_compiler_version(cc)
    lock_digest = compute_lock_digest(proj_root)
    plat_tag = compute_platform_tag()
    abi_tag, _ = _wheel_abi_tags(plat_tag)

    libs_dir_name = f"{normalize_dist_name(cfg.distribution_name)}.libs"
    native_inputs = collect_native_cache_inputs(proj_root, cfg.native)
    policy_name, policy_code = resolve_native_thread_policy(cfg.native)

    cache_key = _compute_cache_key(
        noxc_sha=noxc_sha,
        noxrt_sha=noxrt_sha,
        cc_version=cc_version,
        upstream_host_h_bytes=(nox_inc / "nox_host.h").read_bytes(),
        pyproject_bytes=(proj_root / "pyproject.toml").read_bytes(),
        nox_sources=_collect_project_nox_sources(proj_root, cfg.source_path),
        lock_digest=lock_digest,
        native_root=native_root,
        release=release,
        plat_tag=plat_tag,
        abi_tag=abi_tag,
        native_inputs=native_inputs,
        native_policy=policy_name,
    )
    cache_root = proj_root / ".noxpy-cache"
    cache_entry = cache_root / cache_key
    cached_so = cache_entry / ext_fname
    cached_meta = cache_entry / "meta.json"
    cached_pyi = cache_entry / f"{cfg.leaf_name}.pyi"
    cached_bundled_dir = cache_entry / libs_dir_name

    if use_cache and cached_so.is_file() and cached_meta.is_file():
        try:
            meta = json.loads(cached_meta.read_text(encoding="utf-8"))
            cached_bundle_names = tuple(str(x) for x in meta.get("bundled_libs", []))
            audit = audit_extension_binary(
                cached_so,
                f"PyModExport_{cfg.leaf_name}",
                allowed_bundled_libs=cached_bundle_names,
            )
            if audit.sha256 == meta.get("extension_sha256"):
                bundled_payloads = tuple(
                    (bname, (cached_bundled_dir / bname).read_bytes()) for bname in cached_bundle_names
                )
                pyi_src = cached_pyi.read_text(encoding="utf-8") if (cfg.generate_stubs and cached_pyi.is_file()) else None
                exports = tuple(str(x) for x in meta.get("exported_functions", []))
                return cached_so.read_bytes(), pyi_src, exports, audit, noxc_ver, noxc_sha, noxrt_sha, True, bundled_payloads
        except (OSError, json.JSONDecodeError, NoxPyError):
            pass  # Fall through to clean recompile if cache entry is corrupt

    py_inc = _find_python_abi3t_include()
    ir = inspect_module_ir(proj_root, cfg, noxc_path=noxc_p)
    _validate_native_policy_ir(ir, policy_name, policy_code)
    c_src = generate_c_adapter(ir)
    pyi_src = generate_pyi(ir) if cfg.generate_stubs else None

    with tempfile.TemporaryDirectory(prefix="noxpy-build-") as td:
        work = Path(td)
        nox_obj = work / (f"{cfg.leaf_name}_nox.obj" if sys.platform == "win32" else f"{cfg.leaf_name}_nox.o")
        adapter_c = work / f"{cfg.leaf_name}_adapter.c"
        adapter_o = work / (f"{cfg.leaf_name}_adapter.obj" if sys.platform == "win32" else f"{cfg.leaf_name}_adapter.o")
        shim_o = work / ("noxpy_shim.obj" if sys.platform == "win32" else "noxpy_shim.o")
        so_path = work / ext_fname

        adapter_c.write_text(c_src, encoding="utf-8")

        noxc_cmd = [str(noxc_p), "build", "--backend", "llvm"]
        if release:
            noxc_cmd.append("--release")
        noxc_cmd.extend(
            [
                "--host-abi",
                "--module-name",
                cfg.leaf_name,
                *_export_cli_flags(cfg),
                "--emit-obj",
                "-o",
                str(nox_obj),
                str(cfg.source_path),
            ]
        )
        res_nox = subprocess.run(noxc_cmd, cwd=proj_root, capture_output=True, text=True)
        if res_nox.returncode != 0:
            raise NoxPyError(
                "NPY-E-CODEGEN",
                f"noxc native object compilation failed:\n{res_nox.stderr.strip() or res_nox.stdout.strip()}",
                location=DiagnosticLocation(file=str(cfg.source_path)),
            )

        cflags = [
            "-std=c11",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-DNOXPY_NATIVE_THREAD_POLICY={policy_code}u",
            f"-I{native_root / 'include'}",
            f"-I{nox_inc}",
            f"-I{py_inc}",
        ]
        if sys.platform != "win32":
            cflags.extend(["-fPIC", "-fvisibility=hidden"])
        if sys.platform == "darwin":
            cflags.append("-mmacosx-version-min=14.0")

        for src_c, out_o in (
            (adapter_c, adapter_o),
            (native_root / "cpython" / "noxpy_shim.c", shim_o),
        ):
            res_cc = subprocess.run([cc, *cflags, "-c", str(src_c), "-o", str(out_o)], capture_output=True, text=True)
            if res_cc.returncode != 0:
                raise NoxPyError(
                    "NPY-E-CODEGEN",
                    f"C compilation failed for {src_c.name}:\n{res_cc.stderr.strip() or res_cc.stdout.strip()}",
                )

        native_links = compile_native_components(
            proj_root,
            cfg.native,
            cc=cc,
            work_dir=work,
            release=release,
            libs_dir_name=libs_dir_name,
        )
        extra_objs = [str(p) for p in (*native_links.object_files, *native_links.static_libs, *native_links.link_shared_libs)]
        extra_lib_dirs = [f"-L{d}" for d in native_links.library_dirs]
        extra_libs = [f"-l{lib}" for lib in native_links.libraries]

        if sys.platform == "darwin":
            exp_file = work / "exports.txt"
            exp_file.write_text(f"_PyModExport_{cfg.leaf_name}\n", encoding="utf-8")
            fw_flags: list[str] = []
            for fw in native_links.frameworks:
                fw_flags.extend(["-framework", fw])
            link_cmd = [
                cc,
                "-mmacosx-version-min=14.0",
                "-bundle",
                "-undefined",
                "dynamic_lookup",
                "-Wl,-dead_strip",
                f"-Wl,-exported_symbols_list,{exp_file}",
                "-o",
                str(so_path),
                str(adapter_o),
                str(shim_o),
                str(nox_obj),
                *extra_objs,
                str(noxrt_p),
                *extra_lib_dirs,
                *extra_libs,
                *fw_flags,
                "-lm",
            ]
        elif sys.platform == "win32":
            gil_disabled = _is_free_threaded_build()
            lib_name = "python3t.lib" if gil_disabled else "python3.lib"
            py3_lib = Path(sys.base_prefix) / "libs" / lib_name
            if not py3_lib.is_file():
                raise NoxPyError(
                    "NPY-E-ABI",
                    f"Missing Windows stable ABI import library: {py3_lib}",
                    hint=f"Ensure CPython 3.15+ Windows install includes libs/{lib_name}.",
                )
            has_lld = bool(shutil.which("lld-link") or Path(cc).with_name("lld-link.exe").is_file())
            drop_lib = "python3.lib" if gil_disabled else "python3t.lib"
            ntdll_def = work / "ntdll_extra.def"
            ntdll_def.write_text(
                "LIBRARY ntdll.dll\nEXPORTS\nLdrRegisterDllNotification\nLdrUnregisterDllNotification\n",
                encoding="utf-8",
            )
            ntdll_lib = work / "ntdll_extra.lib"
            is_arm64 = platform.machine().lower() in ("arm64", "aarch64")
            dlltool = shutil.which("llvm-dlltool") or (
                str(Path(cc).with_name("llvm-dlltool.exe"))
                if Path(cc).with_name("llvm-dlltool.exe").is_file()
                else None
            )
            lld_exe = shutil.which("lld-link") or (
                str(Path(cc).with_name("lld-link.exe"))
                if Path(cc).with_name("lld-link.exe").is_file()
                else None
            )
            lib_cmds: list[list[str]] = []
            if dlltool:
                lib_cmds.append(
                    [dlltool, "-m", "arm64" if is_arm64 else "i386:x86-64", "-d", str(ntdll_def), "-l", str(ntdll_lib)]
                )
            if lld_exe:
                lib_cmds.append(
                    [
                        lld_exe,
                        "/lib",
                        f"/def:{ntdll_def}",
                        f"/machine:{'arm64' if is_arm64 else 'x64'}",
                        f"/out:{ntdll_lib}",
                    ]
                )
            if shutil.which("lib"):
                lib_cmds.append(
                    [
                        "lib",
                        "/nologo",
                        f"/def:{ntdll_def}",
                        f"/machine:{'ARM64' if is_arm64 else 'X64'}",
                        f"/out:{ntdll_lib}",
                    ]
                )
            for lcmd in lib_cmds:
                res = subprocess.run(lcmd, capture_output=True, text=True)
                if res.returncode == 0 and ntdll_lib.is_file():
                    break
            link_cmd = [
                cc,
                *(["-fuse-ld=lld"] if has_lld else []),
                "-shared",
                "-o",
                str(so_path),
                str(adapter_o),
                str(shim_o),
                str(nox_obj),
                *extra_objs,
                str(noxrt_p),
                str(py3_lib),
                f"-Wl,/EXPORT:PyModExport_{cfg.leaf_name}",
                f"-Wl,/NODEFAULTLIB:{drop_lib}",
                "-Wl,/NODEFAULTLIB:python315.lib",
                "-Wl,/NODEFAULTLIB:python315t.lib",
                *extra_lib_dirs,
                *extra_libs,
                "-lws2_32",
                "-lcrypt32",
                "-lbcrypt",
                "-ladvapi32",
                "-luser32",
                "-lntdll",
                *([str(ntdll_lib)] if ntdll_lib.is_file() else []),
                "-lkernel32",
            ]
        else:
            ver_file = work / "exports.ver"
            ver_file.write_text(
                f"{{\n  global: PyModExport_{cfg.leaf_name};\n  local: *;\n}};\n",
                encoding="utf-8",
            )
            link_cmd = [
                cc,
                "-shared",
                "-Wl,--gc-sections",
                f"-Wl,--version-script,{ver_file}",
                *(
                    [f"-Wl,-rpath,$ORIGIN/{libs_dir_name}", "-Wl,--disable-new-dtags"]
                    if native_links.bundled_libs
                    else []
                ),
                "-o",
                str(so_path),
                str(adapter_o),
                str(shim_o),
                str(nox_obj),
                *extra_objs,
                str(noxrt_p),
                *extra_lib_dirs,
                *extra_libs,
                "-lm",
                "-lpthread",
            ]

        res_ld = subprocess.run(link_cmd, capture_output=True, text=True)
        if res_ld.returncode != 0:
            detail = "\n".join(p for p in (res_ld.stderr.strip(), res_ld.stdout.strip()) if p)
            raise NoxPyError(
                "NPY-E-ABI",
                f"Extension linking failed:\n{detail}",
            )

        finalize_extension_loader_paths(so_path, native_links.bundled_libs, libs_dir_name)
        bundled_names = tuple(p.name for p in native_links.bundled_libs)
        bundled_payloads = tuple((p.name, p.read_bytes()) for p in native_links.bundled_libs)
        audit = audit_extension_binary(
            so_path,
            f"PyModExport_{cfg.leaf_name}",
            allowed_bundled_libs=bundled_names,
        )
        so_bytes = so_path.read_bytes()
        exported_fns = tuple(
            [fn.name for fn in ir.functions]
            + [cls.name for cls in ir.classes]
            + [exc.name for exc in ir.exceptions]
        )

    if use_cache:
        cache_root.mkdir(parents=True, exist_ok=True)
        tmp_cache = Path(tempfile.mkdtemp(prefix=f".{cache_key[:12]}-tmp-", dir=str(cache_root)))
        try:
            (tmp_cache / ext_fname).write_bytes(so_bytes)
            if bundled_payloads:
                (tmp_cache / libs_dir_name).mkdir(parents=True, exist_ok=True)
                for bname, bbytes in bundled_payloads:
                    (tmp_cache / libs_dir_name / bname).write_bytes(bbytes)
            if pyi_src is not None:
                (tmp_cache / f"{cfg.leaf_name}.pyi").write_text(pyi_src, encoding="utf-8")
            (tmp_cache / "meta.json").write_text(
                json.dumps(
                    {
                        "extension_sha256": audit.sha256,
                        "exported_functions": list(exported_fns),
                        "bundled_libs": list(bundled_names),
                    }
                ),
                encoding="utf-8",
            )
            if cache_entry.exists():
                shutil.rmtree(cache_entry, ignore_errors=True)
            tmp_cache.replace(cache_entry)
        finally:
            if tmp_cache.exists():
                shutil.rmtree(tmp_cache, ignore_errors=True)

    return so_bytes, pyi_src, exported_fns, audit, noxc_ver, noxc_sha, noxrt_sha, False, bundled_payloads


def build_project_wheel(
    project_dir: str | Path,
    out_dir: str | Path,
    *,
    release: bool = True,
    use_cache: bool = True,
) -> BuildResult:
    """Compile a NoxPy project end-to-end and package an audited dual-tag `cp315-abi3.abi3t` wheel."""
    proj_root = Path(project_dir).resolve()
    pyproject_path = proj_root / "pyproject.toml"
    cfg = load_pyproject(pyproject_path)

    py_meta = tomllib.loads(pyproject_path.read_text(encoding="utf-8")).get("project") or {}
    summary = py_meta.get("description") if isinstance(py_meta.get("description"), str) else None

    if not cfg.source_path.is_file():
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Nox source file not found: {cfg.source_path}",
            location=DiagnosticLocation(file=str(pyproject_path)),
        )

    so_bytes, pyi_src, exported_fns, audit, noxc_ver, noxc_sha, noxrt_sha, cache_hit, bundled_payloads = _compile_and_audit_extension(
        proj_root,
        cfg,
        release=release,
        use_cache=use_cache,
    )

    wheel_files: dict[str, tuple[bytes, int]] = {}
    pkg_prefix = "/".join(cfg.package_parts[:-1])
    ext_fname = _ext_filename(cfg.leaf_name)
    ext_rel = f"{pkg_prefix}/{ext_fname}" if pkg_prefix else ext_fname
    wheel_files[ext_rel] = (so_bytes, 0o755)

    if bundled_payloads:
        libs_dir_name = f"{normalize_dist_name(cfg.distribution_name)}.libs"
        for bname, bbytes in bundled_payloads:
            if sys.platform == "win32":
                brel = f"{pkg_prefix}/{bname}" if pkg_prefix else bname
            else:
                brel = f"{pkg_prefix}/{libs_dir_name}/{bname}" if pkg_prefix else f"{libs_dir_name}/{bname}"
            wheel_files[brel] = (bbytes, 0o755)

    if pyi_src is not None:
        pyi_rel = f"{pkg_prefix}/{cfg.leaf_name}.pyi" if pkg_prefix else f"{cfg.leaf_name}.pyi"
        wheel_files[pyi_rel] = (pyi_src.encode("utf-8"), 0o644)
        if pkg_prefix:
            wheel_files[f"{pkg_prefix}/py.typed"] = (b"", 0o644)

    if cfg.python_source_dir and cfg.python_source_dir.is_dir():
        for py_file in sorted(cfg.python_source_dir.rglob("*.py")):
            rel_py = py_file.relative_to(cfg.python_source_dir).as_posix()
            wheel_files[rel_py] = (py_file.read_bytes(), 0o644)

    lic = proj_root / "LICENSE"
    if lic.is_file():
        norm_dist = normalize_dist_name(cfg.distribution_name)
        wheel_files[f"{norm_dist}-{cfg.version}.dist-info/licenses/LICENSE"] = (lic.read_bytes(), 0o644)

    plat_tag = compute_platform_tag()
    _, wheel_tags = _wheel_abi_tags(plat_tag)
    wheel_path = write_deterministic_wheel(
        Path(out_dir).resolve(),
        cfg,
        wheel_files,
        plat_tag=plat_tag,
        summary=summary,
        project_meta=py_meta,
        project_dir=proj_root,
    )

    return BuildResult(
        wheel_path=wheel_path,
        wheel_sha256=_sha256_file(wheel_path),
        tags=wheel_tags,
        module_name=cfg.module_name,
        audit=audit,
        noxc_version=noxc_ver,
        noxc_sha256=noxc_sha,
        noxrt_sha256=noxrt_sha,
        exported_functions=exported_fns,
        cache_hit=cache_hit,
    )


def build_project_editable_wheel(
    project_dir: str | Path,
    out_dir: str | Path,
    *,
    release: bool = False,
    use_cache: bool = True,
) -> BuildResult:
    """Build a PEP 660 editable wheel exposing pure-Python sources live and audited `.abi3t.so`."""
    proj_root = Path(project_dir).resolve()
    pyproject_path = proj_root / "pyproject.toml"
    cfg = load_pyproject(pyproject_path)

    py_meta = tomllib.loads(pyproject_path.read_text(encoding="utf-8")).get("project") or {}
    summary = py_meta.get("description") if isinstance(py_meta.get("description"), str) else None

    if not cfg.source_path.is_file():
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Nox source file not found: {cfg.source_path}",
            location=DiagnosticLocation(file=str(pyproject_path)),
        )

    so_bytes, pyi_src, exported_fns, audit, noxc_ver, noxc_sha, noxrt_sha, cache_hit, bundled_payloads = _compile_and_audit_extension(
        proj_root,
        cfg,
        release=release,
        use_cache=use_cache,
    )

    pkg_prefix = "/".join(cfg.package_parts[:-1])
    if cfg.python_source_dir is not None:
        base_dir = cfg.python_source_dir.resolve()
        ext_dir = (base_dir / pkg_prefix) if pkg_prefix else base_dir
    else:
        base_dir = (proj_root / ".noxpy-cache" / "editable" / cfg.leaf_name).resolve()
        ext_dir = base_dir

    ext_dir.mkdir(parents=True, exist_ok=True)
    ext_file = ext_dir / _ext_filename(cfg.leaf_name)
    ext_file.write_bytes(so_bytes)
    os.chmod(ext_file, 0o755)

    if bundled_payloads:
        libs_dir = ext_dir if sys.platform == "win32" else (ext_dir / f"{normalize_dist_name(cfg.distribution_name)}.libs")
        libs_dir.mkdir(parents=True, exist_ok=True)
        for bname, bbytes in bundled_payloads:
            bf = libs_dir / bname
            bf.write_bytes(bbytes)
            os.chmod(bf, 0o755)

    if pyi_src is not None:
        (ext_dir / f"{cfg.leaf_name}.pyi").write_text(pyi_src, encoding="utf-8")
        if pkg_prefix:
            (ext_dir / "py.typed").write_bytes(b"")

    norm_dist = normalize_dist_name(cfg.distribution_name)
    pth_name = f"{norm_dist}_editable.pth"
    wheel_files: dict[str, tuple[bytes, int]] = {
        pth_name: ((str(base_dir) + "\n").encode("utf-8"), 0o644),
    }
    plat_tag = compute_platform_tag()
    _, wheel_tags = _wheel_abi_tags(plat_tag)
    wheel_path = write_deterministic_wheel(
        Path(out_dir).resolve(),
        cfg,
        wheel_files,
        plat_tag=plat_tag,
        summary=summary,
        project_meta=py_meta,
        project_dir=proj_root,
    )

    return BuildResult(
        wheel_path=wheel_path,
        wheel_sha256=_sha256_file(wheel_path),
        tags=wheel_tags,
        module_name=cfg.module_name,
        audit=audit,
        noxc_version=noxc_ver,
        noxc_sha256=noxc_sha,
        noxrt_sha256=noxrt_sha,
        exported_functions=exported_fns,
        cache_hit=cache_hit,
    )


def build_project_sdist(project_dir: str | Path, out_dir: str | Path) -> Path:
    """Create a deterministic PEP 517 source distribution (`.tar.gz`)."""
    proj_root = Path(project_dir).resolve()
    pyproject_path = proj_root / "pyproject.toml"
    cfg = load_pyproject(pyproject_path)
    compute_lock_digest(proj_root)

    py_meta = tomllib.loads(pyproject_path.read_text(encoding="utf-8")).get("project") or {}
    summary = py_meta.get("description") if isinstance(py_meta.get("description"), str) else None

    norm_dist = normalize_dist_name(cfg.distribution_name)
    top_dir = f"{norm_dist}-{cfg.version}"
    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    sdist_path = out_p / f"{top_dir}.tar.gz"

    skip_dirs = {".git", ".noxpy-cache", "build", "dist", "__pycache__", ".venv", "venv"}
    skip_suffixes = (".pyc", ".pyo", ".o", ".so", ".dylib", ".dll", ".pyd", ".whl", ".tar.gz")

    entries: dict[str, tuple[bytes, int]] = {
        f"{top_dir}/PKG-INFO": (
            format_metadata_text(cfg, summary=summary, project_meta=py_meta, project_dir=proj_root).encode("utf-8"),
            0o644,
        ),
    }

    for path in sorted(proj_root.rglob("*")):
        rel = path.relative_to(proj_root)
        if any(part in skip_dirs for part in rel.parts):
            continue
        if not path.is_file():
            continue
        if path.name.endswith(skip_suffixes) or path.name == ".DS_Store":
            continue
        mode = 0o755 if path.suffix == ".sh" else 0o644
        entries[f"{top_dir}/{rel.as_posix()}"] = (path.read_bytes(), mode)

    mtime = _source_date_epoch()
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".noxpy-sdist-", suffix=".tmp", dir=str(out_p))
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    try:
        with open(tmp_path, "wb") as raw_fh:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw_fh, mtime=mtime) as gz:
                with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf:
                    for arcname in sorted(entries):
                        data, mode = entries[arcname]
                        ti = tarfile.TarInfo(name=arcname)
                        ti.size = len(data)
                        ti.mtime = mtime
                        ti.mode = mode
                        ti.uid = 0
                        ti.gid = 0
                        ti.uname = ""
                        ti.gname = ""
                        tf.addfile(ti, io.BytesIO(data))
        tmp_path.replace(sdist_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return sdist_path


def develop_install(
    project_dir: str | Path,
    *,
    python_exe: str | None = None,
    release: bool = False,
) -> BuildResult:
    """Build extension wheel and install into an active virtualenv or explicit venv `--python`."""
    target_py = python_exe or sys.executable
    probe = subprocess.run(
        [target_py, "-c", "import sys; print(int(sys.prefix != sys.base_prefix), int(sys.version_info >= (3, 15)))"],
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        raise NoxPyError("NPY-E-CONFIG", f"Target Python executable failed probe: {target_py}")
    parts = probe.stdout.strip().split()
    in_venv = parts[0] == "1" if len(parts) >= 1 else False
    meets_315 = parts[1] == "1" if len(parts) >= 2 else False
    if not meets_315:
        raise NoxPyError("NPY-E-ABI", f"Target Python {target_py} does not satisfy >= 3.15")
    if not in_venv:
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Refusing to install into non-virtualenv system Python: {target_py}",
            hint="Activate a virtual environment or pass `--python /path/to/venv/bin/python`.",
        )

    with tempfile.TemporaryDirectory(prefix="noxpy-dev-") as td:
        res = build_project_wheel(project_dir, td, release=release)
        uv = shutil.which("uv")
        if uv:
            inst_cmd = [uv, "pip", "install", "--python", target_py, "--force-reinstall", "--no-deps", str(res.wheel_path)]
        else:
            inst_cmd = [target_py, "-m", "pip", "install", "--force-reinstall", "--no-deps", str(res.wheel_path)]
        inst = subprocess.run(inst_cmd, capture_output=True, text=True)
        if inst.returncode != 0:
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"Failed to install wheel into {target_py}:\n{inst.stderr.strip() or inst.stdout.strip()}",
            )
    return res


def scaffold_project(name: str, target_dir: str | Path | None = None) -> Path:
    """Scaffold a minimal NoxPy extension project without overwriting existing files."""
    if not IDENT_RE.match(name) or not DIST_NAME_RE.match(name):
        raise NoxPyError("NPY-E-CONFIG", f"Invalid NoxPy project/module name: {name!r}")

    dest = (Path(target_dir) if target_dir else Path.cwd() / name).resolve()
    if dest.exists() and any(dest.iterdir()):
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Refusing to overwrite non-empty target directory: {dest}",
        )

    (dest / "src").mkdir(parents=True, exist_ok=True)
    (dest / "tests").mkdir(parents=True, exist_ok=True)

    (dest / "pyproject.toml").write_text(
        "\n".join(
            [
                "[build-system]",
                'requires = ["noxpy>=0.1.0a1"]',
                'build-backend = "noxpy.build"',
                "",
                "[project]",
                f'name = "{name}"',
                'version = "0.1.0a1"',
                'requires-python = ">=3.15"',
                'description = "NoxPy native extension module"',
                "",
                "[tool.noxpy]",
                f'module-name = "{name}"',
                'source = "src/lib.nox"',
                'backend = "llvm"',
                'abi = "abi3t"',
                "free-threaded = true",
                "generate-stubs = true",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (dest / "src" / "lib.nox").write_text(
        "\n".join(
            [
                "@export",
                "def add(a: int, b: int) -> int:",
                '    """Add two signed 64-bit integers."""',
                "    return a + b",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (dest / "tests" / "test_basic.py").write_text(
        "\n".join(
            [
                f"import {name}",
                "",
                f"assert {name}.add(20, 22) == 42",
                f"assert {name}.add(b=22, a=20) == 42",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return dest


def init_project(project_dir: str | Path) -> list[str]:
    """Initialize NoxPy configuration in an existing directory without clobbering user files."""
    dest = Path(project_dir).resolve()
    if not dest.is_dir():
        raise NoxPyError("NPY-E-CONFIG", f"Target project directory does not exist: {dest}")

    raw_name = dest.name.replace("-", "_")
    mod_name = raw_name if IDENT_RE.match(raw_name) else "noxpy_ext"
    dist_name = dest.name if DIST_NAME_RE.match(dest.name) else "noxpy-ext"

    created: list[str] = []
    pyproject_p = dest / "pyproject.toml"
    if not pyproject_p.is_file():
        pyproject_p.write_text(
            "\n".join(
                [
                    "[build-system]",
                    'requires = ["noxpy>=0.1.0a1"]',
                    'build-backend = "noxpy.build"',
                    "",
                    "[project]",
                    f'name = "{dist_name}"',
                    'version = "0.1.0a1"',
                    'requires-python = ">=3.15"',
                    "",
                    "[tool.noxpy]",
                    f'module-name = "{mod_name}"',
                    'source = "src/lib.nox"',
                    'backend = "llvm"',
                    'abi = "abi3t"',
                    "free-threaded = true",
                    "generate-stubs = true",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        created.append("pyproject.toml")
    else:
        existing_data = tomllib.loads(pyproject_p.read_text(encoding="utf-8"))
        if isinstance(existing_data.get("tool"), dict) and "noxpy" in existing_data["tool"]:
            raise NoxPyError("NPY-E-CONFIG", f"{pyproject_p} already contains [tool.noxpy]")
        append_text = "\n[tool.noxpy]\n" + "\n".join(
            [
                f'module-name = "{mod_name}"',
                'source = "src/lib.nox"',
                'backend = "llvm"',
                'abi = "abi3t"',
                "free-threaded = true",
                "generate-stubs = true",
                "",
            ]
        )
        pyproject_p.write_text(pyproject_p.read_text(encoding="utf-8").rstrip() + "\n" + append_text, encoding="utf-8")
        created.append("pyproject.toml (updated)")

    src_file = dest / "src" / "lib.nox"
    if not src_file.exists():
        src_file.parent.mkdir(parents=True, exist_ok=True)
        src_file.write_text(
            "@export\ndef add(a: int, b: int) -> int:\n    return a + b\n",
            encoding="utf-8",
        )
        created.append("src/lib.nox")
    return created


def clean_project(project_dir: str | Path) -> list[str]:
    """Remove only project-owned NoxPy build/cache directories."""
    proj_root = Path(project_dir).resolve()
    if not proj_root.is_dir():
        raise NoxPyError("NPY-E-CONFIG", f"Project directory not found: {proj_root}")
    removed: list[str] = []
    for name in (".noxpy-cache", "build", "dist"):
        target = proj_root / name
        if target.exists() and target.is_dir():
            shutil.rmtree(target)
            removed.append(name)
    return removed


# --- PEP 517 / PEP 660 Build Backend Hooks ---


def get_requires_for_build_wheel(config_settings: dict[str, object] | None = None) -> list[str]:
    _ = config_settings
    return []


def get_requires_for_build_sdist(config_settings: dict[str, object] | None = None) -> list[str]:
    _ = config_settings
    return []


def get_requires_for_build_editable(config_settings: dict[str, object] | None = None) -> list[str]:
    _ = config_settings
    return []


def prepare_metadata_for_build_wheel(
    metadata_directory: str,
    config_settings: dict[str, object] | None = None,
) -> str:
    _ = config_settings
    cfg = load_pyproject(Path.cwd() / "pyproject.toml")
    py_meta = tomllib.loads((Path.cwd() / "pyproject.toml").read_text(encoding="utf-8")).get("project") or {}
    summary = py_meta.get("description") if isinstance(py_meta.get("description"), str) else None

    norm_dist = normalize_dist_name(cfg.distribution_name)
    dist_info_name = f"{norm_dist}-{cfg.version}.dist-info"
    dist_dir = Path(metadata_directory) / dist_info_name
    dist_dir.mkdir(parents=True, exist_ok=True)
    plat_tag = compute_platform_tag()

    meta_bytes = format_metadata_text(cfg, summary=summary, project_meta=py_meta, project_dir=Path.cwd()).encode("utf-8")
    wheel_bytes = format_wheel_info_text(plat_tag).encode("utf-8")
    (dist_dir / "METADATA").write_bytes(meta_bytes)
    (dist_dir / "WHEEL").write_bytes(wheel_bytes)
    (dist_dir / "RECORD").write_text(
        "\n".join(
            [
                f"{dist_info_name}/METADATA,{_record_hash_b64(meta_bytes)},{len(meta_bytes)}",
                f"{dist_info_name}/WHEEL,{_record_hash_b64(wheel_bytes)},{len(wheel_bytes)}",
                f"{dist_info_name}/RECORD,,",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return dist_info_name


def prepare_metadata_for_build_editable(
    metadata_directory: str,
    config_settings: dict[str, object] | None = None,
) -> str:
    return prepare_metadata_for_build_wheel(metadata_directory, config_settings=config_settings)


def build_wheel(
    wheel_directory: str,
    config_settings: dict[str, object] | None = None,
    metadata_directory: str | None = None,
) -> str:
    _ = (config_settings, metadata_directory)
    res = build_project_wheel(Path.cwd(), Path(wheel_directory), release=True)
    return res.wheel_path.name


def build_sdist(
    sdist_directory: str,
    config_settings: dict[str, object] | None = None,
) -> str:
    _ = config_settings
    sdist_path = build_project_sdist(Path.cwd(), Path(sdist_directory))
    return sdist_path.name


def build_editable(
    wheel_directory: str,
    config_settings: dict[str, object] | None = None,
    metadata_directory: str | None = None,
) -> str:
    _ = (config_settings, metadata_directory)
    res = build_project_editable_wheel(Path.cwd(), Path(wheel_directory), release=False)
    return res.wheel_path.name
