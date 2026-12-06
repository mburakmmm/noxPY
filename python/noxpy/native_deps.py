"""Phase 8A/8C native dependency compilation (C, C++, Zig, CMake, Cargo), cache-input collection, and link planning."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import NativeComponentConfig, NativeConfig
from .errors import DiagnosticLocation, NoxPyError

HEADER_SUFFIXES = frozenset({".h", ".hh", ".hpp", ".hxx"})
SOURCE_DIR_SUFFIXES = HEADER_SUFFIXES | frozenset(
    {".c", ".cc", ".cpp", ".cxx", ".zig", ".rs", ".toml", ".lock", ".txt", ".cmake"}
)
SKIP_SOURCE_DIR_PARTS = frozenset({".git", "build", "target", "zig-out", ".zig-cache", "__pycache__"})


@dataclass(frozen=True)
class NativeLinkInputs:
    object_files: tuple[Path, ...] = ()
    static_libs: tuple[Path, ...] = ()
    library_dirs: tuple[Path, ...] = ()
    libraries: tuple[str, ...] = ()
    frameworks: tuple[str, ...] = ()


def collect_native_cache_inputs(proj_root: Path, native_cfg: NativeConfig) -> tuple[tuple[str, bytes], ...]:
    """Collect sorted `(rel_path, bytes)` entries for all configured native sources, libs, headers, and source dirs."""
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
        if comp.source_dir is not None:
            src_dir = (root / comp.source_dir).resolve()
            if src_dir.is_dir():
                for fp in sorted(src_dir.rglob("*")):
                    if not fp.is_file():
                        continue
                    rel_parts = fp.relative_to(src_dir).parts
                    if any(part in SKIP_SOURCE_DIR_PARTS for part in rel_parts):
                        continue
                    if fp.suffix.lower() in SOURCE_DIR_SUFFIXES or fp.name in ("CMakeLists.txt", "build.zig", "Cargo.toml", "Cargo.lock"):
                        rel_p = fp.relative_to(root).as_posix()
                        seen.setdefault(rel_p, fp.read_bytes())
    return tuple(sorted(seen.items()))


def _find_tool(tool_name: str, comp_name: str, *, extra_paths: tuple[Path, ...] = ()) -> str:
    found = shutil.which(tool_name)
    if found:
        return found
    for cand in extra_paths:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    raise NoxPyError(
        "NPY-E-CONFIG",
        f"Required build tool {tool_name!r} not found on PATH for native component {comp_name!r}",
    )


def _find_cpp_compiler(cc: str, comp_name: str) -> str:
    cc_name = Path(cc).name.lower()
    if "clang" in cc_name:
        cand = Path(cc).with_name(Path(cc).name.replace("clang", "clang++"))
        if cand.is_file():
            return str(cand)
    elif "gcc" in cc_name:
        cand = Path(cc).with_name(Path(cc).name.replace("gcc", "g++"))
        if cand.is_file():
            return str(cand)
    for fallback in ("clang++", "g++", "c++"):
        found = shutil.which(fallback)
        if found:
            return found
    raise NoxPyError("NPY-E-CONFIG", f"No C++ compiler found for native component {comp_name!r}")


def _run_build_cmd(cmd: list[str], *, cwd: Path | None, env: dict[str, str] | None, label: str, loc_path: Path) -> None:
    res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if res.returncode != 0:
        detail = "\n".join(p for p in (res.stderr.strip(), res.stdout.strip()) if p)
        raise NoxPyError(
            "NPY-E-CODEGEN",
            f"{label} failed:\n{detail}",
            location=DiagnosticLocation(file=str(loc_path)),
        )


def _find_built_static_lib(search_dir: Path, artifact: str, comp_name: str) -> Path:
    exact_names = (f"lib{artifact}.a", f"{artifact}.lib", f"lib{artifact.replace('-', '_')}.a", f"{artifact.replace('-', '_')}.lib")
    candidates: list[Path] = []
    for f in sorted(search_dir.rglob("*")):
        if not f.is_file():
            continue
        if f.name in exact_names:
            return f
        if f.suffix in (".a", ".lib") and (artifact in f.stem or artifact.replace("-", "_") in f.stem):
            candidates.append(f)
    if candidates:
        return candidates[0]
    raise NoxPyError(
        "NPY-E-CODEGEN",
        f"Native build for {comp_name!r} did not produce expected static library for artifact {artifact!r} in {search_dir}",
    )


def _zig_darwin_target() -> list[str]:
    if sys.platform != "darwin":
        return []
    arch = "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"
    return ["-target", f"{arch}-macos.14.0"]


def _compile_direct_c_or_cpp(
    root: Path,
    comp: NativeComponentConfig,
    *,
    cc: str,
    work_dir: Path,
    release: bool,
) -> tuple[list[Path], list[str]]:
    compiler = _find_cpp_compiler(cc, comp.name) if comp.language == "cpp" else cc
    std_flag = "-std=c++17" if comp.language == "cpp" else "-std=c11"
    obj_ext = ".obj" if sys.platform == "win32" else ".o"
    opt_flag = "-O2" if release else "-O1"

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

    flags = [
        std_flag,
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

    objs: list[Path] = []
    for idx, src_rel in enumerate(comp.sources):
        src_path = (root / src_rel).resolve()
        if not src_path.is_file():
            raise NoxPyError(
                "NPY-E-CONFIG",
                f"Native source file not found for {comp.name!r}: {src_rel}",
                location=DiagnosticLocation(file=str(src_path)),
            )
        out_o = work_dir / f"native_{comp.name}_{idx}{obj_ext}"
        _run_build_cmd(
            [compiler, *flags, "-c", str(src_path), "-o", str(out_o)],
            cwd=None,
            env=None,
            label=f"Native {comp.language.upper()} compilation for {comp.name!r} ({src_rel})",
            loc_path=src_path,
        )
        objs.append(out_o)

    extra_libs: list[str] = []
    if comp.language == "cpp" and comp.sources:
        if sys.platform == "darwin":
            extra_libs.append("c++")
        elif sys.platform.startswith("linux"):
            extra_libs.append("stdc++")
    return objs, extra_libs


def _compile_zig(
    root: Path,
    comp: NativeComponentConfig,
    *,
    work_dir: Path,
    release: bool,
) -> Path:
    zig = _find_tool("zig", comp.name, extra_paths=(Path("/opt/homebrew/opt/zig@0.16/bin/zig"),))
    artifact = comp.artifact or comp.name
    opt_mode = "ReleaseFast" if release else "Debug"

    if comp.source_dir is not None and (root / comp.source_dir / "build.zig").is_file():
        src_dir = (root / comp.source_dir).resolve()
        prefix_dir = work_dir / f"zig_out_{comp.name}"
        cache_dir = work_dir / f"zig_cache_{comp.name}"
        cmd = [
            zig,
            "build",
            "--prefix",
            str(prefix_dir),
            "--cache-dir",
            str(cache_dir),
            "--global-cache-dir",
            str(cache_dir / "global"),
            f"-Doptimize={opt_mode}",
        ]
        if sys.platform == "darwin":
            arch = "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"
            cmd.append(f"-Dtarget={arch}-macos.14.0")
        _run_build_cmd(cmd, cwd=src_dir, env=None, label=f"Zig build for {comp.name!r}", loc_path=src_dir / "build.zig")
        return _find_built_static_lib(prefix_dir, artifact, comp.name)

    if len(comp.sources) != 1:
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Direct Zig compilation for {comp.name!r} without build.zig expects exactly 1 root .zig file in 'sources'",
        )
    src_path = (root / comp.sources[0]).resolve()
    if not src_path.is_file():
        raise NoxPyError("NPY-E-CONFIG", f"Zig source file not found for {comp.name!r}: {comp.sources[0]}")

    lib_name = f"{artifact}.lib" if sys.platform == "win32" else f"lib{artifact}.a"
    out_lib = work_dir / lib_name
    cache_dir = work_dir / f"zig_cache_{comp.name}"
    cmd = [
        zig,
        "build-lib",
        "-static",
        "-fPIC",
        "-O",
        opt_mode,
        *_zig_darwin_target(),
        "--cache-dir",
        str(cache_dir),
        "--global-cache-dir",
        str(cache_dir / "global"),
        *[f"-I{(root / inc).resolve()}" for inc in comp.include_dirs],
        f"-femit-bin={out_lib}",
        str(src_path),
        "-lc",
    ]
    _run_build_cmd(cmd, cwd=root, env=None, label=f"zig build-lib for {comp.name!r}", loc_path=src_path)
    if not out_lib.is_file():
        raise NoxPyError("NPY-E-CODEGEN", f"zig build-lib did not emit {out_lib}")
    return out_lib


def _compile_cmake(
    root: Path,
    comp: NativeComponentConfig,
    *,
    work_dir: Path,
    release: bool,
) -> Path:
    assert comp.source_dir is not None
    cmake = _find_tool("cmake", comp.name)
    src_dir = (root / comp.source_dir).resolve()
    if not (src_dir / "CMakeLists.txt").is_file():
        raise NoxPyError("NPY-E-CONFIG", f"CMakeLists.txt not found in {comp.source_dir!r} for {comp.name!r}")

    build_dir = work_dir / f"cmake_{comp.name}"
    cfg_type = "Release" if release else "Debug"
    configure_cmd = [
        cmake,
        "-S",
        str(src_dir),
        "-B",
        str(build_dir),
        f"-DCMAKE_BUILD_TYPE={cfg_type}",
        "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
        "-DCMAKE_C_VISIBILITY_PRESET=hidden",
        "-DCMAKE_CXX_VISIBILITY_PRESET=hidden",
        "-DBUILD_SHARED_LIBS=OFF",
        *(["-DCMAKE_OSX_DEPLOYMENT_TARGET=14.0"] if sys.platform == "darwin" else []),
        *comp.cmake_args,
    ]
    _run_build_cmd(
        configure_cmd,
        cwd=src_dir,
        env=None,
        label=f"CMake configure for {comp.name!r}",
        loc_path=src_dir / "CMakeLists.txt",
    )
    _run_build_cmd(
        [cmake, "--build", str(build_dir), "--config", cfg_type],
        cwd=src_dir,
        env=None,
        label=f"CMake build for {comp.name!r}",
        loc_path=src_dir / "CMakeLists.txt",
    )
    return _find_built_static_lib(build_dir, comp.artifact or comp.name, comp.name)


def _compile_cargo(
    root: Path,
    comp: NativeComponentConfig,
    *,
    work_dir: Path,
    release: bool,
) -> Path:
    assert comp.source_dir is not None
    cargo = _find_tool("cargo", comp.name, extra_paths=(Path.home() / ".cargo" / "bin" / "cargo",))
    src_dir = (root / comp.source_dir).resolve()
    manifest = src_dir / "Cargo.toml"
    if not manifest.is_file():
        raise NoxPyError("NPY-E-CONFIG", f"Cargo.toml not found in {comp.source_dir!r} for {comp.name!r}")

    target_dir = work_dir / f"cargo_{comp.name}"
    env = os.environ.copy()
    existing_rf = env.get("RUSTFLAGS", "").strip()
    pic_flag = "-C relocation-model=pic"
    env["RUSTFLAGS"] = f"{existing_rf} {pic_flag}".strip() if pic_flag not in existing_rf else existing_rf
    if sys.platform == "darwin":
        env.setdefault("MACOSX_DEPLOYMENT_TARGET", "14.0")

    cmd = [cargo, "build", "--manifest-path", str(manifest), "--target-dir", str(target_dir)]
    if release:
        cmd.append("--release")
    _run_build_cmd(cmd, cwd=src_dir, env=env, label=f"Cargo build for {comp.name!r}", loc_path=manifest)

    profile_dir = target_dir / ("release" if release else "debug")
    return _find_built_static_lib(profile_dir, comp.artifact or comp.name, comp.name)


def compile_native_components(
    proj_root: Path,
    native_cfg: NativeConfig,
    *,
    cc: str,
    work_dir: Path,
    release: bool,
) -> NativeLinkInputs:
    """Compile `[tool.noxpy.native]` components (C, C++, Zig, CMake, Cargo) and gather link inputs."""
    if not native_cfg.enabled or not native_cfg.components:
        return NativeLinkInputs()

    root = proj_root.resolve()
    object_files: list[Path] = []
    static_libs: list[Path] = []
    library_dirs: list[Path] = []
    libraries: list[str] = []
    frameworks: list[str] = []

    seen_lib_dirs: set[Path] = set()
    seen_libs: set[str] = set()
    seen_fws: set[str] = set()

    def _add_lib(lib_name: str) -> None:
        if lib_name not in seen_libs:
            seen_libs.add(lib_name)
            libraries.append(lib_name)

    for comp in native_cfg.components:
        if comp.build_system == "direct" and comp.language in ("c", "cpp"):
            objs, auto_libs = _compile_direct_c_or_cpp(root, comp, cc=cc, work_dir=work_dir, release=release)
            object_files.extend(objs)
            for alib in auto_libs:
                _add_lib(alib)
        elif comp.build_system == "zig" or (comp.build_system == "direct" and comp.language == "zig"):
            static_libs.append(_compile_zig(root, comp, work_dir=work_dir, release=release))
        elif comp.build_system == "cmake":
            static_libs.append(_compile_cmake(root, comp, work_dir=work_dir, release=release))
        elif comp.build_system == "cargo":
            static_libs.append(_compile_cargo(root, comp, work_dir=work_dir, release=release))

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
            _add_lib(lib)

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
