"""Phase 8A native dependency compilation, cache-input collection, and link planning."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import NativeConfig
from .errors import DiagnosticLocation, NoxPyError

HEADER_SUFFIXES = frozenset({".h", ".hh", ".hpp", ".hxx"})


@dataclass(frozen=True)
class NativeLinkInputs:
    object_files: tuple[Path, ...] = ()
    static_libs: tuple[Path, ...] = ()
    library_dirs: tuple[Path, ...] = ()
    libraries: tuple[str, ...] = ()
    frameworks: tuple[str, ...] = ()


def collect_native_cache_inputs(proj_root: Path, native_cfg: NativeConfig) -> tuple[tuple[str, bytes], ...]:
    """Collect sorted `(rel_path, bytes)` entries for all configured native C sources, libs, and headers."""
    if not native_cfg.enabled or not native_cfg.components:
        return ()

    root = proj_root.resolve()
    seen: dict[str, bytes] = {}
    for comp in native_cfg.components:
        for rel in (*comp.sources, *comp.static_libs):
            fp = (root / rel).resolve()
            if fp.is_file():
                seen.setdefault(rel, fp.read_bytes())
        for inc_rel in comp.include_dirs:
            inc_dir = (root / inc_rel).resolve()
            if not inc_dir.is_dir():
                continue
            for hdr in sorted(inc_dir.rglob("*")):
                if hdr.is_file() and hdr.suffix.lower() in HEADER_SUFFIXES:
                    rel_hdr = hdr.relative_to(root).as_posix()
                    seen.setdefault(rel_hdr, hdr.read_bytes())
    return tuple(sorted(seen.items()))


def compile_native_components(
    proj_root: Path,
    native_cfg: NativeConfig,
    *,
    cc: str,
    work_dir: Path,
    release: bool,
) -> NativeLinkInputs:
    """Compile `[tool.noxpy.native]` C sources with `-fPIC -fvisibility=hidden` and gather link inputs."""
    if not native_cfg.enabled or not native_cfg.components:
        return NativeLinkInputs()

    root = proj_root.resolve()
    obj_ext = ".obj" if sys.platform == "win32" else ".o"
    opt_flag = "-O2" if release else "-O1"

    object_files: list[Path] = []
    static_libs: list[Path] = []
    library_dirs: list[Path] = []
    libraries: list[str] = []
    frameworks: list[str] = []

    seen_lib_dirs: set[Path] = set()
    seen_libs: set[str] = set()
    seen_fws: set[str] = set()

    for comp in native_cfg.components:
        inc_flags: list[str] = []
        for inc_rel in comp.include_dirs:
            inc_dir = (root / inc_rel).resolve()
            if not inc_dir.is_dir():
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"Native include directory not found for {comp.name!r}: {inc_rel}",
                    location=DiagnosticLocation(file=str(root / "pyproject.toml")),
                )
            inc_flags.append(f"-I{inc_dir}")

        base_flags = [
            "-std=c11",
            opt_flag,
            *([] if release else ["-g"]),
            "-Wall",
            "-Wextra",
            *(["-fPIC", "-fvisibility=hidden"] if sys.platform != "win32" else []),
            *(["-mmacosx-version-min=14.0"] if sys.platform == "darwin" else []),
            *inc_flags,
            *[f"-D{d}" for d in comp.defines],
            *comp.cflags,
        ]

        for idx, src_rel in enumerate(comp.sources):
            src_path = (root / src_rel).resolve()
            if not src_path.is_file():
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"Native C source file not found for {comp.name!r}: {src_rel}",
                    location=DiagnosticLocation(file=str(src_path)),
                )
            out_o = work_dir / f"native_{comp.name}_{idx}{obj_ext}"
            res = subprocess.run(
                [cc, *base_flags, "-c", str(src_path), "-o", str(out_o)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                detail = "\n".join(p for p in (res.stderr.strip(), res.stdout.strip()) if p)
                raise NoxPyError(
                    "NPY-E-CODEGEN",
                    f"Native C compilation failed for {comp.name!r} ({src_rel}):\n{detail}",
                    location=DiagnosticLocation(file=str(src_path)),
                )
            object_files.append(out_o)

        for slib_rel in comp.static_libs:
            slib_path = (root / slib_rel).resolve()
            if not slib_path.is_file():
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"Native static library not found for {comp.name!r}: {slib_rel}",
                    location=DiagnosticLocation(file=str(slib_path)),
                )
            static_libs.append(slib_path)

        for ldir_rel in comp.library_dirs:
            ldir_path = (root / ldir_rel).resolve()
            if not ldir_path.is_dir():
                raise NoxPyError(
                    "NPY-E-CONFIG",
                    f"Native library directory not found for {comp.name!r}: {ldir_rel}",
                    location=DiagnosticLocation(file=str(ldir_path)),
                )
            if ldir_path not in seen_lib_dirs:
                seen_lib_dirs.add(ldir_path)
                library_dirs.append(ldir_path)

        for lib in comp.libraries:
            if lib not in seen_libs:
                seen_libs.add(lib)
                libraries.append(lib)

        for fw in comp.frameworks:
            if fw not in seen_fws:
                seen_fws.add(fw)
                frameworks.append(fw)

    return NativeLinkInputs(
        object_files=tuple(object_files),
        static_libs=tuple(static_libs),
        library_dirs=tuple(library_dirs),
        libraries=tuple(libraries),
        frameworks=tuple(frameworks),
    )
