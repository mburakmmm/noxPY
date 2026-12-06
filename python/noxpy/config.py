"""Canonical `pyproject.toml` parser and validator (`AGENTS.md` §5, §15.1)."""

from __future__ import annotations

import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .errors import DiagnosticLocation, NoxPyError

DIST_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
REQ_PY_CLAUSE_RE = re.compile(r"^\s*(>=|==|~=|>|<|<=|!=)\s*(\d+)\.(\d+)(?:\.(\d+))?(?:\.\*)?\s*$")

ALLOWED_TOOL_KEYS = frozenset(
    {
        "module-name",
        "source",
        "backend",
        "abi",
        "free-threaded",
        "generate-stubs",
        "python-source",
        "export",
        "export-modules",
        "export-select",
        "specialize",
        "strict-export",
        "publish",
        "native",
    }
)

ALLOWED_NATIVE_KEYS = frozenset({"schema-version", "enabled", "components"})
ALLOWED_NATIVE_COMPONENT_KEYS = frozenset(
    {
        "name",
        "language",
        "build-system",
        "source-dir",
        "artifact",
        "cmake-args",
        "sources",
        "include-dirs",
        "static-libs",
        "shared-libs",
        "defines",
        "cflags",
        "libraries",
        "library-dirs",
        "frameworks",
        "platforms",
        "linkage",
        "thread-safety",
    }
)
ALLOWED_NATIVE_LANGUAGES = frozenset({"c", "cpp", "objc", "objcpp", "zig", "rust", "mixed"})
ALLOWED_NATIVE_BUILD_SYSTEMS = frozenset({"direct", "cmake", "zig", "cargo"})
ALLOWED_NATIVE_PLATFORMS = frozenset({"darwin", "linux", "win32"})
ALLOWED_NATIVE_LINKAGES = frozenset({"static", "system", "bundled"})
ALLOWED_NATIVE_THREAD_SAFETY = frozenset({"thread-safe", "serialized", "main-thread-only"})
NATIVE_DEFINE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:=[A-Za-z0-9_.:/+@-]*)?$")
NATIVE_LIB_RE = re.compile(r"^[A-Za-z0-9_.+-]+$")
NATIVE_FRAMEWORK_RE = re.compile(r"^[A-Za-z0-9_]+$")
NATIVE_ARTIFACT_RE = re.compile(r"^[A-Za-z0-9_-]+$")
NATIVE_CMAKE_ARG_RE = re.compile(r"^-D[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_.:/+@-]*$")
NATIVE_CFLAG_RE = re.compile(r"^-[A-Za-z0-9_=+.:/-]+$")
DISALLOWED_CFLAG_EXACT = frozenset({"-o", "-c", "-E", "-S"})
DISALLOWED_CFLAG_PREFIXES = ("-Wl,", "-Xlinker", "-I", "-L", "-l", "@", "-F")

ALLOWED_PUBLISH_KEYS = frozenset(
    {
        "schema-version",
        "enabled",
        "repository",
        "trigger",
        "version-source",
        "nox-manifest-path",
        "require-nox-registry-release",
        "required-platforms",
        "include-sdist",
        "require-attestation",
    }
)
ALLOWED_PUBLISH_REPOSITORIES = frozenset({"pypi", "testpypi"})
ALLOWED_PUBLISH_TRIGGERS = frozenset({"release-tag", "manual"})
ALLOWED_PUBLISH_VERSION_SOURCES = frozenset({"nox-manifest", "pyproject"})
ALLOWED_PUBLISH_PLATFORMS = frozenset(
    {"macos-arm64", "linux-x86_64", "windows-x86_64", "linux-aarch64", "macos-x86_64"}
)
DEFAULT_PUBLISH_PLATFORMS = ("macos-arm64", "linux-x86_64", "windows-x86_64")

# Full PEP 440 canonical grammar (without local version `+...` for public registry publishing).
PEP440_RE = re.compile(
    r"^\s*v?(?:(?P<epoch>\d+)!)?"
    r"(?P<release>\d+(?:\.\d+)*)"
    r"(?P<pre>[-_.]?(?P<pre_l>a|alpha|b|beta|rc|c|pre|preview)[-_.]?(?P<pre_n>\d+)?)?"
    r"(?P<post>(?:\.post|[-_.]?post|[-_.]?rev|[-_.]?r)[-_.]?(?P<post_n>\d+)?|-(?P<post_n2>\d+))?"
    r"(?P<dev>[-_.]?dev[-_.]?(?P<dev_n>\d+)?)?\s*$",
    re.IGNORECASE,
)


def normalize_pep440(raw: str, loc: DiagnosticLocation | None = None) -> str:
    """Parse and canonicalize a PEP 440 version string (rejects invalid or local versions)."""
    if not isinstance(raw, str) or not raw.strip():
        raise NoxPyError("NPY-E-CONFIG", f"Invalid PEP 440 version: {raw!r}", location=loc)
    m = PEP440_RE.match(raw)
    if not m:
        raise NoxPyError("NPY-E-CONFIG", f"Invalid PEP 440 version: {raw!r}", location=loc)

    parts: list[str] = []
    epoch = int(m.group("epoch") or 0)
    if epoch > 0:
        parts.append(f"{epoch}!")
    rel = ".".join(str(int(seg)) for seg in m.group("release").split("."))
    parts.append(rel)

    pre_l = m.group("pre_l")
    if pre_l is not None:
        pre_map = {
            "a": "a",
            "alpha": "a",
            "b": "b",
            "beta": "b",
            "c": "rc",
            "rc": "rc",
            "pre": "rc",
            "preview": "rc",
        }
        pre_n = int(m.group("pre_n") or 0)
        parts.append(f"{pre_map[pre_l.lower()]}{pre_n}")

    if m.group("post") is not None:
        post_n = int(m.group("post_n") or m.group("post_n2") or 0)
        parts.append(f".post{post_n}")

    if m.group("dev") is not None:
        dev_n = int(m.group("dev_n") or 0)
        parts.append(f".dev{dev_n}")

    return "".join(parts)


@dataclass(frozen=True)
class PublishConfig:
    schema_version: int = 1
    enabled: bool = False
    repository: str = "pypi"
    trigger: str = "release-tag"
    version_source: str = "nox-manifest"
    nox_manifest_path: str | None = None
    require_nox_registry_release: bool = True
    required_platforms: tuple[str, ...] = DEFAULT_PUBLISH_PLATFORMS
    include_sdist: bool = True
    require_attestation: bool = True


@dataclass(frozen=True)
class NativeComponentConfig:
    name: str
    language: str = "c"
    build_system: str = "direct"
    source_dir: str | None = None
    artifact: str | None = None
    cmake_args: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    include_dirs: tuple[str, ...] = ()
    static_libs: tuple[str, ...] = ()
    shared_libs: tuple[str, ...] = ()
    defines: tuple[str, ...] = ()
    cflags: tuple[str, ...] = ()
    libraries: tuple[str, ...] = ()
    library_dirs: tuple[str, ...] = ()
    frameworks: tuple[str, ...] = ()
    platforms: tuple[str, ...] = ()
    linkage: str = "static"
    thread_safety: str = "thread-safe"


def native_component_matches_platform(comp: NativeComponentConfig, plat: str | None = None) -> bool:
    """Return True if component targets the active host platform (empty `platforms` matches all)."""
    if not comp.platforms:
        return True
    raw_plat = sys.platform if plat is None else plat
    norm = "linux" if raw_plat.startswith("linux") else raw_plat
    return norm in comp.platforms


@dataclass(frozen=True)
class NativeConfig:
    schema_version: int = 1
    enabled: bool = False
    components: tuple[NativeComponentConfig, ...] = ()


def resolve_native_thread_policy(native: NativeConfig, *, platform: str | None = None) -> tuple[str, int]:
    """Return effective `(policy_name, c_enum_code)` across active platform native components."""
    active = [comp for comp in native.components if native_component_matches_platform(comp, platform)]
    if not native.enabled or not active:
        return ("thread-safe", 0)
    if any(comp.thread_safety == "main-thread-only" for comp in active):
        return ("main-thread-only", 2)
    if any(comp.thread_safety == "serialized" for comp in active):
        return ("serialized", 1)
    return ("thread-safe", 0)


@dataclass(frozen=True)
class NoxPyProjectConfig:
    project_root: Path
    distribution_name: str
    version: str
    requires_python: str
    module_name: str
    package_parts: tuple[str, ...]
    leaf_name: str
    source_path: Path
    source_rel: str
    backend: str
    abi: str
    free_threaded: bool
    generate_stubs: bool
    python_source_dir: Path | None = None
    export_mode: str = "explicit"
    export_modules: tuple[str, ...] = ()
    export_select: tuple[str, ...] = ()
    specialize: tuple[str, ...] = ()
    strict_export: bool = False
    publish: PublishConfig = PublishConfig()
    native: NativeConfig = NativeConfig()


def _parse_requires_python_floor(spec: str, loc: DiagnosticLocation) -> tuple[int, int]:
    """Validate `requires-python` enforces CPython >= 3.15 (`AGENTS.md` §5)."""
    clauses = [c for c in spec.split(",") if c.strip()]
    if not clauses:
        raise NoxPyError("NPY-E-ABI", "project.requires-python must not be empty", location=loc)

    floor: tuple[int, int] | None = None
    for clause in clauses:
        m = REQ_PY_CLAUSE_RE.match(clause)
        if not m:
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"Unsupported requires-python specifier clause: {clause!r}",
                location=loc,
            )
        op, maj_s, min_s, _ = m.groups()
        ver = (int(maj_s), int(min_s))
        if op in (">=", "==", "~="):
            if floor is None or ver > floor:
                floor = ver
        elif op == ">":
            bumped = (ver[0], ver[1] + 1)
            if floor is None or bumped > floor:
                floor = bumped

    if floor is None or floor < (3, 15):
        raise NoxPyError(
            "NPY-E-ABI",
            f"NoxPy requires requires-python >= 3.15; got {spec!r}",
            location=loc,
            hint="Set `requires-python = \">=3.15\"` in [project].",
        )
    return floor


def _resolve_safe_relpath(project_root: Path, rel: str, field: str, loc: DiagnosticLocation) -> Path:
    if not isinstance(rel, str) or not rel.strip():
        raise NoxPyError("NPY-E-CONFIG", f"[tool.noxpy].{field} must be a non-empty relative path", location=loc)
    if rel.startswith(("/", "\\")) or (len(rel) >= 2 and rel[1] == ":"):
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"[tool.noxpy].{field} must be relative to project root, got {rel!r}",
            location=loc,
        )
    candidate = Path(rel.replace("\\", "/"))
    if candidate.is_absolute():
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"[tool.noxpy].{field} must be relative to project root, got {rel!r}",
            location=loc,
        )
    if ".." in candidate.parts:
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"[tool.noxpy].{field} must not traverse parent directories ('..'): {rel!r}",
            location=loc,
        )
    root_resolved = project_root.resolve()
    resolved = (root_resolved / candidate).resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"[tool.noxpy].{field} escapes project root: {rel!r}",
            location=loc,
        ) from exc
    return resolved


def load_pyproject(pyproject_path: str | Path) -> NoxPyProjectConfig:
    path = Path(pyproject_path)
    loc = DiagnosticLocation(file=str(path))
    if not path.is_file():
        raise NoxPyError("NPY-E-CONFIG", f"pyproject.toml not found: {path}", location=loc)

    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise NoxPyError("NPY-E-CONFIG", f"Failed to parse pyproject.toml: {exc}", location=loc) from exc

    project = raw.get("project")
    if not isinstance(project, dict):
        raise NoxPyError("NPY-E-CONFIG", "Missing [project] table in pyproject.toml", location=loc)

    dist_name = project.get("name")
    if not isinstance(dist_name, str) or not DIST_NAME_RE.match(dist_name):
        raise NoxPyError("NPY-E-CONFIG", f"Invalid [project].name: {dist_name!r}", location=loc)

    version = project.get("version")
    if not isinstance(version, str) or not version.strip():
        raise NoxPyError("NPY-E-CONFIG", "Missing or invalid [project].version", location=loc)

    req_py = project.get("requires-python")
    if not isinstance(req_py, str):
        raise NoxPyError("NPY-E-ABI", "Missing [project].requires-python (must be >=3.15)", location=loc)
    _parse_requires_python_floor(req_py, loc)

    tool = raw.get("tool")
    noxpy_tbl = tool.get("noxpy") if isinstance(tool, dict) else None
    if not isinstance(noxpy_tbl, dict):
        raise NoxPyError("NPY-E-CONFIG", "Missing [tool.noxpy] table in pyproject.toml", location=loc)

    unknown = sorted(set(noxpy_tbl.keys()) - ALLOWED_TOOL_KEYS)
    if unknown:
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Unknown key(s) in [tool.noxpy]: {', '.join(unknown)}",
            location=loc,
        )

    module_name = noxpy_tbl.get("module-name")
    if not isinstance(module_name, str) or not module_name:
        raise NoxPyError("NPY-E-CONFIG", "Missing [tool.noxpy].module-name", location=loc)
    parts = tuple(module_name.split("."))
    if any(not IDENT_RE.match(p) for p in parts):
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Invalid Python module-name {module_name!r}; every dotted component must be an identifier",
            location=loc,
        )
    leaf_name = parts[-1]

    source_rel = noxpy_tbl.get("source")
    if not isinstance(source_rel, str):
        raise NoxPyError("NPY-E-CONFIG", "Missing [tool.noxpy].source", location=loc)
    project_root = path.parent.resolve()
    source_path = _resolve_safe_relpath(project_root, source_rel, "source", loc)

    backend = noxpy_tbl.get("backend", "llvm")
    if backend != "llvm":
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Unsupported backend {backend!r}; NoxPy requires 'llvm' (`AGENTS.md` §0)",
            location=loc,
        )

    abi = noxpy_tbl.get("abi", "abi3t")
    if abi != "abi3t":
        raise NoxPyError(
            "NPY-E-ABI",
            f"Unsupported abi {abi!r}; default stable target must be 'abi3t'",
            location=loc,
        )

    free_threaded = noxpy_tbl.get("free-threaded", True)
    if not isinstance(free_threaded, bool) or not free_threaded:
        raise NoxPyError(
            "NPY-E-ABI",
            "[tool.noxpy].free-threaded must be true (`AGENTS.md` §0)",
            location=loc,
        )

    generate_stubs = noxpy_tbl.get("generate-stubs", True)
    if not isinstance(generate_stubs, bool):
        raise NoxPyError("NPY-E-CONFIG", "[tool.noxpy].generate-stubs must be a boolean", location=loc)

    export_mode = noxpy_tbl.get("export", "explicit")
    if export_mode not in ("explicit", "public"):
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Unsupported [tool.noxpy].export {export_mode!r}; expected 'explicit' or 'public'",
            location=loc,
        )

    def _parse_str_list(key: str) -> tuple[str, ...]:
        raw_val = noxpy_tbl.get(key)
        if raw_val is None:
            return ()
        if not isinstance(raw_val, list) or not all(isinstance(x, str) and x.strip() for x in raw_val):
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"[tool.noxpy].{key} must be a list of non-empty strings",
                location=loc,
            )
        return tuple(x.strip() for x in raw_val)

    export_modules = _parse_str_list("export-modules")
    for em in export_modules:
        if any(not IDENT_RE.match(p) for p in em.split(".")):
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"Invalid module name in [tool.noxpy].export-modules: {em!r}",
                location=loc,
            )
    export_select = _parse_str_list("export-select")
    specialize = _parse_str_list("specialize")
    for sp in specialize:
        if "[" not in sp or "]" not in sp or "=" not in sp:
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"Invalid [tool.noxpy].specialize entry {sp!r}; expected 'Generic[T]=ConcreteName'",
                location=loc,
            )

    strict_export = noxpy_tbl.get("strict-export", False)
    if not isinstance(strict_export, bool):
        raise NoxPyError("NPY-E-CONFIG", "[tool.noxpy].strict-export must be a boolean", location=loc)

    py_src_raw = noxpy_tbl.get("python-source")
    py_src_dir = (
        _resolve_safe_relpath(project_root, py_src_raw, "python-source", loc)
        if py_src_raw is not None
        else None
    )

    pub_raw = noxpy_tbl.get("publish")
    publish_cfg = PublishConfig()
    if pub_raw is not None:
        if not isinstance(pub_raw, dict):
            raise NoxPyError("NPY-E-CONFIG", "[tool.noxpy.publish] must be a TOML table", location=loc)
        unknown_pub = sorted(set(pub_raw.keys()) - ALLOWED_PUBLISH_KEYS)
        if unknown_pub:
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"Unknown [tool.noxpy.publish] keys: {', '.join(unknown_pub)}",
                location=loc,
            )
        normalize_pep440(version.strip(), loc)

        def _reject_cred(val: str, fld: str) -> None:
            low_v = val.lower()
            if (
                "pypi-" in low_v
                or "token=" in low_v
                or "password=" in low_v
                or ("://" in low_v and "@" in low_v.split("://", 1)[1].split("/", 1)[0])
            ):
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"[tool.noxpy.publish].{fld} must never contain credentials or tokens",
                    location=loc,
                )

        sv = pub_raw.get("schema-version", 1)
        if isinstance(sv, bool) or not isinstance(sv, int) or sv != 1:
            raise NoxPyError("NPY-E-CONFIG", "[tool.noxpy.publish].schema-version must be 1", location=loc)

        enabled = pub_raw.get("enabled", False)
        if not isinstance(enabled, bool):
            raise NoxPyError("NPY-E-CONFIG", "[tool.noxpy.publish].enabled must be a boolean", location=loc)

        repo = pub_raw.get("repository", "pypi")
        if not isinstance(repo, str) or repo.strip() not in ALLOWED_PUBLISH_REPOSITORIES:
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"[tool.noxpy.publish].repository must be 'pypi' or 'testpypi', got {repo!r}",
                location=loc,
            )
        repo = repo.strip()
        _reject_cred(repo, "repository")

        trigger = pub_raw.get("trigger", "release-tag")
        if not isinstance(trigger, str) or trigger.strip() not in ALLOWED_PUBLISH_TRIGGERS:
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"[tool.noxpy.publish].trigger must be 'release-tag' or 'manual', got {trigger!r}",
                location=loc,
            )
        trigger = trigger.strip()

        ver_src = pub_raw.get("version-source", "nox-manifest")
        if not isinstance(ver_src, str) or ver_src.strip() not in ALLOWED_PUBLISH_VERSION_SOURCES:
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"[tool.noxpy.publish].version-source must be 'nox-manifest' or 'pyproject', got {ver_src!r}",
                location=loc,
            )
        ver_src = ver_src.strip()

        manifest_rel: str | None = None
        if "nox-manifest-path" in pub_raw:
            raw_mp = pub_raw["nox-manifest-path"]
            resolved_mp = _resolve_safe_relpath(project_root, raw_mp, "publish.nox-manifest-path", loc)
            manifest_rel = resolved_mp.relative_to(project_root.resolve()).as_posix()
            _reject_cred(manifest_rel, "nox-manifest-path")

        req_reg = pub_raw.get("require-nox-registry-release", True)
        if not isinstance(req_reg, bool):
            raise NoxPyError(
                "NPY-E-CONFIG",
                "[tool.noxpy.publish].require-nox-registry-release must be a boolean",
                location=loc,
            )

        req_plats_raw = pub_raw.get("required-platforms", list(DEFAULT_PUBLISH_PLATFORMS))
        if (
            not isinstance(req_plats_raw, list)
            or not req_plats_raw
            or not all(isinstance(p, str) and p.strip() for p in req_plats_raw)
        ):
            raise NoxPyError(
                "NPY-E-CONFIG",
                "[tool.noxpy.publish].required-platforms must be a non-empty list of platform strings",
                location=loc,
            )
        req_plats = tuple(p.strip() for p in req_plats_raw)
        if len(set(req_plats)) != len(req_plats):
            raise NoxPyError(
                "NPY-E-CONFIG",
                "[tool.noxpy.publish].required-platforms must not contain duplicates",
                location=loc,
            )
        bad_plats = [p for p in req_plats if p not in ALLOWED_PUBLISH_PLATFORMS]
        if bad_plats:
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"Unsupported [tool.noxpy.publish].required-platforms: {bad_plats}",
                location=loc,
            )

        inc_sdist = pub_raw.get("include-sdist", True)
        if not isinstance(inc_sdist, bool):
            raise NoxPyError("NPY-E-CONFIG", "[tool.noxpy.publish].include-sdist must be a boolean", location=loc)

        req_att = pub_raw.get("require-attestation", True)
        if not isinstance(req_att, bool):
            raise NoxPyError(
                "NPY-E-CONFIG",
                "[tool.noxpy.publish].require-attestation must be a boolean",
                location=loc,
            )

        publish_cfg = PublishConfig(
            schema_version=1,
            enabled=enabled,
            repository=repo,
            trigger=trigger,
            version_source=ver_src,
            nox_manifest_path=manifest_rel,
            require_nox_registry_release=req_reg,
            required_platforms=req_plats,
            include_sdist=inc_sdist,
            require_attestation=req_att,
        )

    native_raw = noxpy_tbl.get("native")
    native_cfg = NativeConfig()
    if native_raw is not None:
        if not isinstance(native_raw, dict):
            raise NoxPyError("NPY-E-CONFIG", "[tool.noxpy.native] must be a TOML table", location=loc)
        unknown_nat = sorted(set(native_raw.keys()) - ALLOWED_NATIVE_KEYS)
        if unknown_nat:
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"Unknown [tool.noxpy.native] keys: {', '.join(unknown_nat)}",
                location=loc,
            )

        nat_sv = native_raw.get("schema-version", 1)
        if isinstance(nat_sv, bool) or not isinstance(nat_sv, int) or nat_sv != 1:
            raise NoxPyError("NPY-E-CONFIG", "[tool.noxpy.native].schema-version must be 1", location=loc)

        nat_enabled = native_raw.get("enabled", False)
        if not isinstance(nat_enabled, bool):
            raise NoxPyError("NPY-E-CONFIG", "[tool.noxpy.native].enabled must be a boolean", location=loc)

        comps_raw = native_raw.get("components", [])
        if not isinstance(comps_raw, list) or not all(isinstance(c, dict) for c in comps_raw):
            raise NoxPyError(
                "NPY-E-CONFIG",
                "[tool.noxpy.native].components must be a list of tables",
                location=loc,
            )

        def _parse_comp_paths(comp_tbl: dict, comp_name: str, key: str) -> tuple[str, ...]:
            raw_list = comp_tbl.get(key)
            if raw_list is None:
                return ()
            if not isinstance(raw_list, list) or not all(isinstance(x, str) and x.strip() for x in raw_list):
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"native.components[{comp_name!r}].{key} must be a list of non-empty strings",
                    location=loc,
                )
            resolved_rels: list[str] = []
            for item in raw_list:
                rp = _resolve_safe_relpath(project_root, item.strip(), f"native.{comp_name}.{key}", loc)
                resolved_rels.append(rp.relative_to(project_root.resolve()).as_posix())
            return tuple(resolved_rels)

        def _parse_comp_tokens(
            comp_tbl: dict,
            comp_name: str,
            key: str,
            pattern: re.Pattern[str],
            *,
            cflag_mode: bool = False,
        ) -> tuple[str, ...]:
            raw_list = comp_tbl.get(key)
            if raw_list is None:
                return ()
            if not isinstance(raw_list, list) or not all(isinstance(x, str) and x.strip() for x in raw_list):
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"native.components[{comp_name!r}].{key} must be a list of non-empty strings",
                    location=loc,
                )
            out_tokens: list[str] = []
            for item in raw_list:
                tok = item.strip()
                if not pattern.match(tok):
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"Disallowed token in native.components[{comp_name!r}].{key}: {tok!r}",
                        location=loc,
                    )
                if cflag_mode and (tok in DISALLOWED_CFLAG_EXACT or tok.startswith(DISALLOWED_CFLAG_PREFIXES)):
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"Unsafe compiler flag in native.components[{comp_name!r}].cflags: {tok!r}",
                        location=loc,
                    )
                out_tokens.append(tok)
            return tuple(out_tokens)

        seen_comp_names: set[str] = set()
        parsed_comps: list[NativeComponentConfig] = []
        for idx, comp_tbl in enumerate(comps_raw):
            unknown_ck = sorted(set(comp_tbl.keys()) - ALLOWED_NATIVE_COMPONENT_KEYS)
            if unknown_ck:
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"Unknown [[tool.noxpy.native.components]] keys at index {idx}: {', '.join(unknown_ck)}",
                    location=loc,
                )
            comp_name = comp_tbl.get("name")
            if not isinstance(comp_name, str) or not IDENT_RE.match(comp_name.strip()):
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"Invalid native component name at index {idx}: {comp_name!r}",
                    location=loc,
                )
            comp_name = comp_name.strip()
            if comp_name in seen_comp_names:
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"Duplicate native component name: {comp_name!r}",
                    location=loc,
                )
            seen_comp_names.add(comp_name)

            lang = comp_tbl.get("language", "c")
            if not isinstance(lang, str) or lang.strip() not in ALLOWED_NATIVE_LANGUAGES:
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"Unsupported native component language for {comp_name!r}: {lang!r} (expected one of {sorted(ALLOWED_NATIVE_LANGUAGES)})",
                    location=loc,
                )
            lang = lang.strip()

            bsys = comp_tbl.get("build-system", "direct")
            if not isinstance(bsys, str) or bsys.strip() not in ALLOWED_NATIVE_BUILD_SYSTEMS:
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"Unsupported build-system for {comp_name!r}: {bsys!r} (expected one of {sorted(ALLOWED_NATIVE_BUILD_SYSTEMS)})",
                    location=loc,
                )
            bsys = bsys.strip()

            source_dir: str | None = None
            if "source-dir" in comp_tbl:
                raw_sd = comp_tbl["source-dir"]
                rp_sd = _resolve_safe_relpath(project_root, raw_sd, f"native.{comp_name}.source-dir", loc)
                source_dir = rp_sd.relative_to(project_root.resolve()).as_posix()

            artifact: str | None = None
            if "artifact" in comp_tbl:
                raw_art = comp_tbl["artifact"]
                if not isinstance(raw_art, str) or not NATIVE_ARTIFACT_RE.match(raw_art.strip()):
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"Invalid artifact stem for {comp_name!r}: {raw_art!r}",
                        location=loc,
                    )
                artifact = raw_art.strip()

            cmake_args = _parse_comp_tokens(comp_tbl, comp_name, "cmake-args", NATIVE_CMAKE_ARG_RE)
            if cmake_args and bsys != "cmake":
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"native.components[{comp_name!r}].cmake-args requires build-system = 'cmake'",
                    location=loc,
                )

            linkage = comp_tbl.get("linkage", "static")
            if not isinstance(linkage, str) or linkage.strip() not in ALLOWED_NATIVE_LINKAGES:
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"Invalid linkage for {comp_name!r}: {linkage!r} (expected 'static', 'system', or 'bundled')",
                    location=loc,
                )
            linkage = linkage.strip()

            tsafe = comp_tbl.get("thread-safety")
            if not isinstance(tsafe, str) or tsafe.strip() not in ALLOWED_NATIVE_THREAD_SAFETY:
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"native.components[{comp_name!r}].thread-safety is required and must be one of {sorted(ALLOWED_NATIVE_THREAD_SAFETY)}",
                    location=loc,
                )
            tsafe = tsafe.strip()

            sources = _parse_comp_paths(comp_tbl, comp_name, "sources")
            include_dirs = _parse_comp_paths(comp_tbl, comp_name, "include-dirs")
            static_libs = _parse_comp_paths(comp_tbl, comp_name, "static-libs")
            shared_libs = _parse_comp_paths(comp_tbl, comp_name, "shared-libs")
            library_dirs = _parse_comp_paths(comp_tbl, comp_name, "library-dirs")
            defines = _parse_comp_tokens(comp_tbl, comp_name, "defines", NATIVE_DEFINE_RE)
            cflags = _parse_comp_tokens(comp_tbl, comp_name, "cflags", NATIVE_CFLAG_RE, cflag_mode=True)
            libraries = _parse_comp_tokens(comp_tbl, comp_name, "libraries", NATIVE_LIB_RE)
            frameworks = _parse_comp_tokens(comp_tbl, comp_name, "frameworks", NATIVE_FRAMEWORK_RE)

            platforms_raw = comp_tbl.get("platforms")
            platforms: tuple[str, ...] = ()
            if platforms_raw is not None:
                if (
                    not isinstance(platforms_raw, list)
                    or not platforms_raw
                    or not all(isinstance(p, str) and p.strip() for p in platforms_raw)
                ):
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"native.components[{comp_name!r}].platforms must be a non-empty list of platform strings",
                        location=loc,
                    )
                platforms = tuple(p.strip() for p in platforms_raw)
                if len(set(platforms)) != len(platforms):
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"native.components[{comp_name!r}].platforms must not contain duplicates",
                        location=loc,
                    )
                bad_np = [p for p in platforms if p not in ALLOWED_NATIVE_PLATFORMS]
                if bad_np:
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"Unsupported platforms for {comp_name!r}: {bad_np} (expected subset of {sorted(ALLOWED_NATIVE_PLATFORMS)})",
                        location=loc,
                    )

            if bsys == "direct":
                if lang not in {"c", "cpp", "objc", "objcpp", "zig"}:
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"Native component {comp_name!r} with build-system='direct' does not support language={lang!r}",
                        location=loc,
                    )
                if not sources and not static_libs and not shared_libs:
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"Native component {comp_name!r} must declare at least one entry in 'sources', 'static-libs', or 'shared-libs'",
                        location=loc,
                    )
            elif bsys == "cmake":
                if source_dir is None:
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"Native component {comp_name!r} with build-system='cmake' requires 'source-dir'",
                        location=loc,
                    )
            elif bsys == "zig":
                if source_dir is None and not sources:
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"Native component {comp_name!r} with build-system='zig' requires 'source-dir' or 'sources'",
                        location=loc,
                    )
            elif bsys == "cargo":
                if source_dir is None:
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"Native component {comp_name!r} with build-system='cargo' requires 'source-dir'",
                        location=loc,
                    )
                if lang != "rust":
                    raise NoxPyError(
                        "NPY-E-CONFIG",
                        f"Native component {comp_name!r} with build-system='cargo' requires language='rust', got {lang!r}",
                        location=loc,
                    )

            parsed_comps.append(
                NativeComponentConfig(
                    name=comp_name,
                    language=lang,
                    build_system=bsys,
                    source_dir=source_dir,
                    artifact=artifact,
                    cmake_args=cmake_args,
                    sources=sources,
                    include_dirs=include_dirs,
                    static_libs=static_libs,
                    shared_libs=shared_libs,
                    defines=defines,
                    cflags=cflags,
                    libraries=libraries,
                    library_dirs=library_dirs,
                    frameworks=frameworks,
                    platforms=platforms,
                    linkage=linkage,
                    thread_safety=tsafe,
                )
            )

        if nat_enabled and not parsed_comps:
            raise NoxPyError(
                "NPY-E-CONFIG",
                "[tool.noxpy.native].enabled = true requires at least one [[tool.noxpy.native.components]] entry",
                location=loc,
            )

        native_cfg = NativeConfig(
            schema_version=1,
            enabled=nat_enabled,
            components=tuple(parsed_comps),
        )

    return NoxPyProjectConfig(
        project_root=project_root,
        distribution_name=dist_name,
        version=version.strip(),
        requires_python=req_py.strip(),
        module_name=module_name,
        package_parts=parts,
        leaf_name=leaf_name,
        source_path=source_path,
        source_rel=source_rel,
        backend=backend,
        abi=abi,
        free_threaded=free_threaded,
        generate_stubs=generate_stubs,
        python_source_dir=py_src_dir,
        export_mode=export_mode,
        export_modules=export_modules,
        export_select=export_select,
        specialize=specialize,
        strict_export=strict_export,
        publish=publish_cfg,
        native=native_cfg,
    )
