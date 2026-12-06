"""Reusable CPython 3.15 dual `abi3t` binary symbol & dependency auditor (`AGENTS.md` §5, §15.3)."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import os
import re
import struct
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .config import _parse_requires_python_floor
from .errors import DiagnosticLocation, NoxPyError

ALLOWED_C_PY_IMPORTS = frozenset(
    {
        "PyABIInfo_Check",
        "PyArg_CheckPositional",
        "PyBool_FromLong",
        "PyBool_Type",
        "PyBuffer_IsContiguous",
        "PyBuffer_Release",
        "PyBytes_AsStringAndSize",
        "PyBytes_FromStringAndSize",
        "PyDict_GetItemStringRef",
        "PyDict_Items",
        "PyDict_New",
        "PyDict_SetItem",
        "PyDict_Size",
        "PyDict_Type",
        "PyErr_Clear",
        "PyErr_ExceptionMatches",
        "PyErr_Format",
        "PyErr_GetRaisedException",
        "PyErr_NewExceptionWithDoc",
        "PyErr_NoMemory",
        "PyErr_Occurred",
        "PyErr_SetRaisedException",
        "PyErr_SetString",
        "PyEval_AcquireThread",
        "PyEval_ReleaseThread",
        "PyEval_RestoreThread",
        "PyEval_SaveThread",
        "PyExc_AssertionError",
        "PyExc_AttributeError",
        "PyExc_BufferError",
        "PyExc_Exception",
        "PyExc_IndexError",
        "PyExc_KeyError",
        "PyExc_MemoryError",
        "PyExc_NotImplementedError",
        "PyExc_OverflowError",
        "PyExc_RecursionError",
        "PyExc_RuntimeError",
        "PyExc_StopIteration",
        "PyExc_SystemError",
        "PyExc_TypeError",
        "PyExc_ValueError",
        "PyExc_ZeroDivisionError",
        "PyFloat_AsDouble",
        "PyFloat_FromDouble",
        "PyFloat_Type",
        "PyGILState_Ensure",
        "PyGILState_Release",
        "PyImport_ImportModule",
        "PyInterpreterState_Get",
        "PyInterpreterState_GetID",
        "PyList_New",
        "PyList_SetItem",
        "PyList_Size",
        "PyList_Type",
        "PyLong_AsInt64",
        "PyLong_FromInt64",
        "PyLong_Type",
        "PyMemoryView_FromObject",
        "PyModule_AddObjectRef",
        "PyModule_GetState",
        "PyObject_Call",
        "PyObject_CallFunctionObjArgs",
        "PyObject_CallNoArgs",
        "PyObject_CheckBuffer",
        "PyObject_GC_UnTrack",
        "PyObject_GetAttrString",
        "PyObject_GetBuffer",
        "PyObject_GetTypeData",
        "PyObject_GetTypeData_DuringGC",
        "PyObject_HashNotImplemented",
        "PyObject_IsTrue",
        "PyObject_Str",
        "PyObject_TypeCheck",
        "PySequence_GetItem",
        "PySequence_Tuple",
        "PyThreadState_Clear",
        "PyThreadState_Delete",
        "PyThreadState_New",
        "PyTuple_GetItem",
        "PyTuple_New",
        "PyTuple_SetItem",
        "PyTuple_Size",
        "PyTuple_Type",
        "PyType_FastSubclass",
        "PyType_FromModuleAndSpec",
        "PyType_GetFlags",
        "PyType_GetModule",
        "PyType_GetSlot",
        "PyType_IsSubtype",
        "PyUnicode_AsUTF8AndSize",
        "PyUnicode_CompareWithASCIIString",
        "PyUnicode_DecodeUTF8",
        "PyUnicode_FromFormat",
        "PyUnicode_FromString",
        "PyUnicode_Type",
        "Py_DecRef",
        "Py_GetConstantBorrowed",
        "Py_IS_TYPE",
        "Py_IncRef",
        "Py_NoneStruct",
        "Py_TYPE",
    }
)


# CPython 3.15 limited API / abi3t inline `Py_DECREF` / `Py_INCREF` expand to these
# documented runtime thunks (`include/cpython/...` / `refcount.h:329-335`).
LIMITED_ABI_REFCOUNT_THUNKS = frozenset({"_Py_DecRef", "_Py_IncRef"})


@dataclass(frozen=True)
class AuditResult:
    path: Path
    sha256: str
    exports: tuple[str, ...]
    py_symbols: tuple[str, ...]
    dependencies: tuple[str, ...]


def _run_tool(cmd: list[str], loc: DiagnosticLocation) -> str:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise NoxPyError(
            "NPY-E-ABI",
            f"Binary inspection tool failed ({' '.join(cmd)}): {res.stderr.strip() or res.stdout.strip()}",
            location=loc,
        )
    return res.stdout


def _is_nox_runtime_dep(name: str) -> bool:
    low = Path(name).name.lower()
    return low.startswith("libnox") or "noxrt" in low or "nox_host" in low


def _audit_darwin(
    so_path: Path,
    expected_symbol: str,
    loc: DiagnosticLocation,
    *,
    allowed_bundled_libs: frozenset[str] = frozenset(),
) -> tuple[list[str], list[str], list[str]]:
    exports = [
        line.strip().split()[-1]
        for line in _run_tool(["nm", "-gU", str(so_path)], loc).splitlines()
        if line.strip()
    ]
    undefs = [
        line.strip().split()[-1]
        for line in _run_tool(["nm", "-u", str(so_path)], loc).splitlines()
        if line.strip()
    ]
    py_c_syms = []
    for sym in undefs:
        c_sym = sym[1:] if sym.startswith("_") else sym
        if c_sym.startswith("Py") or c_sym.startswith("_Py"):
            py_c_syms.append(c_sym)

    otool_lines = [line.strip() for line in _run_tool(["otool", "-L", str(so_path)], loc).splitlines()[1:] if line.strip()]
    deps = [line.split()[0] for line in otool_lines]
    bad_deps: list[str] = []
    for d in deps:
        if d.startswith("/usr/lib/") or d.startswith("/System/Library/Frameworks/"):
            continue
        if d.startswith("@loader_path/") and Path(d).name in allowed_bundled_libs and not _is_nox_runtime_dep(d):
            continue
        bad_deps.append(d)
    if bad_deps:
        raise NoxPyError(
            "NPY-E-ABI",
            f"Unexpected external dynamic library dependency: {bad_deps}",
            location=loc,
        )

    expected_macho = expected_symbol if expected_symbol.startswith("_") else f"_{expected_symbol}"
    if exports != [expected_macho]:
        raise NoxPyError(
            "NPY-E-ABI",
            f"Exported symbols mismatch: expected [{expected_macho}], got {exports}",
            location=loc,
        )
    return exports, py_c_syms, deps


def _resolve_linux_max_glibc(
    plat_tag: str,
    max_glibc_raw: str,
    loc: DiagnosticLocation,
) -> tuple[tuple[int, ...] | None, str]:
    implied_glibc: tuple[int, ...] | None = None
    m = re.match(r"^manylinux_(\d+)_(\d+)_", plat_tag.strip())
    if m:
        implied_glibc = (int(m.group(1)), int(m.group(2)))

    raw = max_glibc_raw.strip()
    if not raw:
        if implied_glibc is not None:
            return implied_glibc, f"{implied_glibc[0]}.{implied_glibc[1]}"
        return None, ""

    try:
        max_glibc = tuple(int(p) for p in raw.split("."))
    except ValueError as exc:
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"Invalid NOXPY_MAX_GLIBC version specifier: {raw!r}",
            location=loc,
        ) from exc

    if implied_glibc is not None and max_glibc > implied_glibc:
        raise NoxPyError(
            "NPY-E-CONFIG",
            f"NOXPY_MAX_GLIBC={raw} exceeds platform tag {plat_tag.strip()} "
            f"(max {implied_glibc[0]}.{implied_glibc[1]})",
            location=loc,
        )
    return max_glibc, raw


def _audit_linux(
    so_path: Path,
    expected_symbol: str,
    loc: DiagnosticLocation,
    *,
    allowed_bundled_libs: frozenset[str] = frozenset(),
) -> tuple[list[str], list[str], list[str]]:
    expected_c = expected_symbol[1:] if expected_symbol.startswith("_PyModExport_") else expected_symbol
    exports = [
        line.strip().split()[-1]
        for line in _run_tool(["nm", "-D", "--defined-only", str(so_path)], loc).splitlines()
        if line.strip()
    ]
    undefs = []
    max_glibc, max_glibc_raw = _resolve_linux_max_glibc(
        os.environ.get("NOXPY_PLATFORM_TAG", ""),
        os.environ.get("NOXPY_MAX_GLIBC", ""),
        loc,
    )

    bad_glibc: list[str] = []
    for line in _run_tool(["nm", "-D", "-u", str(so_path)], loc).splitlines():
        if not line.strip():
            continue
        raw_tok = line.strip().split()[-1]
        if "@GLIBC_" in raw_tok and max_glibc is not None:
            ver_str = raw_tok.split("@GLIBC_", 1)[1].lstrip("@")
            try:
                ver_tup = tuple(int(p) for p in ver_str.split("."))
            except ValueError:
                ver_tup = ()
            if ver_tup and ver_tup > max_glibc:
                bad_glibc.append(f"{raw_tok} (> GLIBC_{max_glibc_raw})")
        tok = raw_tok.split("@", 1)[0]
        undefs.append(tok)

    if bad_glibc:
        raise NoxPyError(
            "NPY-E-ABI",
            f"Binary requires newer glibc symbols than allowed ({max_glibc_raw}): {bad_glibc[:8]}",
            location=loc,
        )

    py_c_syms = [s for s in undefs if s.startswith("Py") or s.startswith("_Py")]

    ldd_out = _run_tool(["ldd", str(so_path)], loc)
    ldd_lines = [line.strip() for line in ldd_out.splitlines() if line.strip()]
    not_found = [line for line in ldd_lines if "=> not found" in line]
    if not_found:
        raise NoxPyError(
            "NPY-E-ABI",
            f"Unresolved shared library dependency: {not_found}",
            location=loc,
        )
    deps = [line.split()[0] for line in ldd_lines]
    bad_deps = [
        d
        for d in deps
        if (_is_nox_runtime_dep(d) or ("nox" in d.lower() and Path(d).name not in allowed_bundled_libs))
    ]
    if bad_deps:
        raise NoxPyError(
            "NPY-E-ABI",
            f"Unexpected external Nox shared library dependency: {bad_deps}",
            location=loc,
        )
    if allowed_bundled_libs:
        dyn_out = _run_tool(["readelf", "-d", str(so_path)], loc)
        rpath_lines = [ln for ln in dyn_out.splitlines() if "(RUNPATH)" in ln or "(RPATH)" in ln]
        if not any("$ORIGIN/" in ln for ln in rpath_lines):
            raise NoxPyError(
                "NPY-E-ABI",
                f"Bundled Linux extension missing $ORIGIN/ RPATH/RUNPATH entry: {rpath_lines}",
                location=loc,
            )

    if exports != [expected_c]:
        raise NoxPyError(
            "NPY-E-ABI",
            f"Exported symbols mismatch: expected [{expected_c}], got {exports}",
            location=loc,
        )
    return exports, py_c_syms, deps


def _pe_rva_to_offset(sections: list[tuple[int, int, int, int]], rva: int) -> int | None:
    for vaddr, vsize, raw_ptr, raw_size in sections:
        span = max(vsize, raw_size)
        if vaddr <= rva < vaddr + span:
            off = raw_ptr + (rva - vaddr)
            return off if off >= 0 else None
    return None


def _pe_read_cstr(data: bytes, offset: int | None) -> str:
    if offset is None or offset < 0 or offset >= len(data):
        return ""
    end = data.find(b"\x00", offset)
    if end < 0:
        end = len(data)
    return data[offset:end].decode("utf-8", errors="replace")


def _audit_windows(
    pyd_path: Path,
    expected_symbol: str,
    loc: DiagnosticLocation,
    *,
    allowed_bundled_libs: frozenset[str] = frozenset(),
) -> tuple[list[str], list[str], list[str]]:
    data = pyd_path.read_bytes()
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise NoxPyError("NPY-E-ABI", f"Invalid PE binary (missing MZ header): {pyd_path}", location=loc)
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off + 24 > len(data) or data[pe_off : pe_off + 4] != b"PE\x00\x00":
        raise NoxPyError("NPY-E-ABI", f"Invalid PE signature in {pyd_path}", location=loc)

    _machine, num_sections, _ts, _sym_ptr, _num_syms, opt_size, _chars = struct.unpack_from("<HHIIIHH", data, pe_off + 4)
    opt_off = pe_off + 24
    if opt_off + opt_size > len(data) or opt_size < 112:
        raise NoxPyError("NPY-E-ABI", f"Truncated PE optional header in {pyd_path}", location=loc)
    magic = struct.unpack_from("<H", data, opt_off)[0]
    if magic != 0x20B:
        raise NoxPyError("NPY-E-ABI", f"Expected PE32+ (64-bit, magic 0x20B), got 0x{magic:X}", location=loc)

    num_rvas = struct.unpack_from("<I", data, opt_off + 108)[0]
    dd_off = opt_off + 112
    exp_rva, exp_size = struct.unpack_from("<II", data, dd_off) if num_rvas >= 1 else (0, 0)
    imp_rva, imp_size = struct.unpack_from("<II", data, dd_off + 8) if num_rvas >= 2 else (0, 0)

    sec_off = opt_off + opt_size
    sections: list[tuple[int, int, int, int]] = []
    for i in range(num_sections):
        entry = sec_off + i * 40
        if entry + 40 > len(data):
            break
        vsize, vaddr, raw_size, raw_ptr = struct.unpack_from("<IIII", data, entry + 8)
        sections.append((vaddr, vsize, raw_ptr, raw_size))

    exports: list[str] = []
    if exp_rva and exp_size:
        eo = _pe_rva_to_offset(sections, exp_rva)
        if eo is not None and eo + 40 <= len(data):
            _num_funcs, num_names = struct.unpack_from("<II", data, eo + 20)
            names_rva = struct.unpack_from("<I", data, eo + 32)[0]
            names_off = _pe_rva_to_offset(sections, names_rva)
            if names_off is not None:
                for i in range(num_names):
                    if names_off + (i + 1) * 4 > len(data):
                        break
                    nrva = struct.unpack_from("<I", data, names_off + i * 4)[0]
                    name = _pe_read_cstr(data, _pe_rva_to_offset(sections, nrva))
                    if name:
                        exports.append(name)

    deps: list[str] = []
    py_c_syms: list[str] = []
    bad_py_dlls: list[str] = []
    if imp_rva and imp_size:
        ioff = _pe_rva_to_offset(sections, imp_rva)
        while ioff is not None and ioff + 20 <= len(data):
            orig_ft, _ts2, _fwd, name_rva, ft = struct.unpack_from("<IIIII", data, ioff)
            if orig_ft == 0 and name_rva == 0 and ft == 0:
                break
            dll_name = _pe_read_cstr(data, _pe_rva_to_offset(sections, name_rva))
            if dll_name:
                deps.append(dll_name)
                low_dll = dll_name.lower()
                allowed_low = {a.lower() for a in allowed_bundled_libs}
                if _is_nox_runtime_dep(dll_name) or ("nox" in low_dll and low_dll not in allowed_low):
                    raise NoxPyError(
                        "NPY-E-ABI",
                        f"Unexpected external Nox DLL dependency: {dll_name}",
                        location=loc,
                    )
                is_py_dll = low_dll.startswith("python") and low_dll.endswith(".dll")
                if is_py_dll and low_dll not in ("python3.dll", "python3t.dll"):
                    bad_py_dlls.append(dll_name)

                thunk_rva = orig_ft if orig_ft else ft
                toff = _pe_rva_to_offset(sections, thunk_rva)
                while toff is not None and toff + 8 <= len(data):
                    entry_val = struct.unpack_from("<Q", data, toff)[0]
                    if entry_val == 0:
                        break
                    if (entry_val & (1 << 63)) == 0:
                        hint_name_rva = entry_val & 0x7FFFFFFF
                        h_off = _pe_rva_to_offset(sections, hint_name_rva)
                        if h_off is not None and h_off + 2 < len(data):
                            sym_name = _pe_read_cstr(data, h_off + 2)
                            if sym_name.startswith("Py") or sym_name.startswith("_Py"):
                                py_c_syms.append(sym_name)
                    toff += 8
            ioff += 20

    if bad_py_dlls:
        raise NoxPyError(
            "NPY-E-ABI",
            f"Windows abi3/abi3t extension must link python3.dll or python3t.dll, not version-specific {bad_py_dlls}",
            location=loc,
        )

    expected_c = expected_symbol[1:] if expected_symbol.startswith("_PyModExport_") else expected_symbol
    if exports != [expected_c]:
        raise NoxPyError(
            "NPY-E-ABI",
            f"Exported symbols mismatch: expected [{expected_c}], got {exports}",
            location=loc,
        )
    return exports, py_c_syms, deps


def audit_extension_binary(
    so_path: str | Path,
    expected_export_symbol: str,
    *,
    allowed_bundled_libs: tuple[str, ...] = (),
) -> AuditResult:
    """Audit a compiled `.abi3t.so` / `.pyd` extension against NoxPy §5/§6 ABI & closure contracts."""
    path = Path(so_path)
    loc = DiagnosticLocation(file=str(path))
    if not path.is_file():
        raise NoxPyError("NPY-E-ABI", f"Compiled extension binary not found: {path}", location=loc)

    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    allowed_set = frozenset(allowed_bundled_libs)

    if sys.platform == "darwin":
        exports, py_c_syms, deps = _audit_darwin(
            path,
            expected_export_symbol,
            loc,
            allowed_bundled_libs=allowed_set,
        )
    elif sys.platform.startswith("linux"):
        exports, py_c_syms, deps = _audit_linux(
            path,
            expected_export_symbol,
            loc,
            allowed_bundled_libs=allowed_set,
        )
    elif sys.platform == "win32":
        exports, py_c_syms, deps = _audit_windows(
            path,
            expected_export_symbol,
            loc,
            allowed_bundled_libs=allowed_set,
        )
    else:
        raise NoxPyError("NPY-E-ABI", f"Unsupported platform for binary audit: {sys.platform}", location=loc)

    disallowed = []
    for c_sym in py_c_syms:
        if c_sym in LIMITED_ABI_REFCOUNT_THUNKS:
            continue
        if c_sym.startswith("_Py"):
            disallowed.append(f"{c_sym} (private CPython internal symbol)")
        elif c_sym not in ALLOWED_C_PY_IMPORTS:
            disallowed.append(f"{c_sym} (not in audited abi3t allowlist)")

    if disallowed:
        raise NoxPyError(
            "NPY-E-ABI",
            f"Disallowed CPython imports: {disallowed}",
            location=loc,
        )

    return AuditResult(
        path=path,
        sha256=sha256,
        exports=tuple(exports),
        py_symbols=tuple(sorted(set(py_c_syms))),
        dependencies=tuple(deps),
    )


@dataclass(frozen=True)
class WheelAuditResult:
    wheel_path: Path
    wheel_sha256: str
    tags: tuple[str, ...]
    requires_python: str
    extensions: tuple[str, ...]
    bundled_libs: tuple[str, ...]
    file_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "wheel_path": str(self.wheel_path),
            "wheel_sha256": self.wheel_sha256,
            "tags": list(self.tags),
            "requires_python": self.requires_python,
            "extensions": list(self.extensions),
            "bundled_libs": list(self.bundled_libs),
            "file_count": self.file_count,
        }


def audit_wheel_archive(wheel_path: str | Path) -> WheelAuditResult:
    """Verify wheel metadata, `cp315-abi3/abi3t` tags, `RECORD` digests, and bundled native libs."""
    path = Path(wheel_path)
    loc = DiagnosticLocation(file=str(path))
    if not path.is_file():
        raise NoxPyError("NPY-E-ABI", f"Wheel archive not found: {path}", location=loc)

    raw_bytes = path.read_bytes()
    wheel_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            dist_infos = sorted({n.split("/", 1)[0] for n in names if ".dist-info/" in n})
            if len(dist_infos) != 1:
                raise NoxPyError(
                    "NPY-E-ABI",
                    f"Expected exactly one .dist-info directory in wheel, found {dist_infos}",
                    location=loc,
                )
            di = dist_infos[0]
            wheel_file = f"{di}/WHEEL"
            meta_file = f"{di}/METADATA"
            record_file = f"{di}/RECORD"
            for req in (wheel_file, meta_file, record_file):
                if req not in names:
                    raise NoxPyError("NPY-E-ABI", f"Wheel missing required metadata file: {req}", location=loc)

            wheel_txt = zf.read(wheel_file).decode("utf-8", errors="replace")
            tags = tuple(
                line.split(":", 1)[1].strip()
                for line in wheel_txt.splitlines()
                if line.startswith("Tag:") and ":" in line
            )
            if not tags or not any(re.search(r"cp315-abi3t?\b", t) for t in tags):
                raise NoxPyError(
                    "NPY-E-ABI",
                    f"Wheel does not declare CPython 3.15 abi3/abi3t Tag entries: {list(tags)}",
                    location=loc,
                )

            meta_txt = zf.read(meta_file).decode("utf-8", errors="replace")
            req_py = ""
            for line in meta_txt.splitlines():
                if line.startswith("Requires-Python:"):
                    req_py = line.split(":", 1)[1].strip()
                    break
            _parse_requires_python_floor(req_py, loc)

            record_txt = zf.read(record_file).decode("utf-8", errors="strict")
            seen_in_record: set[str] = set()
            for row in csv.reader(io.StringIO(record_txt)):
                if not row:
                    continue
                if len(row) != 3:
                    raise NoxPyError("NPY-E-ABI", f"Malformed RECORD row: {row!r}", location=loc)
                arcname, digest_spec, size_spec = row
                if arcname in seen_in_record:
                    raise NoxPyError("NPY-E-ABI", f"Duplicate RECORD entry: {arcname}", location=loc)
                seen_in_record.add(arcname)
                if arcname == record_file:
                    continue
                if arcname not in names:
                    raise NoxPyError("NPY-E-ABI", f"RECORD entry missing from wheel archive: {arcname}", location=loc)
                member_bytes = zf.read(arcname)
                expected_b64 = base64.urlsafe_b64encode(hashlib.sha256(member_bytes).digest()).rstrip(b"=").decode("ascii")
                if digest_spec != f"sha256={expected_b64}":
                    raise NoxPyError("NPY-E-ABI", f"RECORD SHA-256 mismatch for {arcname}", location=loc)
                try:
                    expected_size = int(size_spec)
                except ValueError as exc:
                    raise NoxPyError("NPY-E-ABI", f"Invalid RECORD byte size for {arcname}: {size_spec!r}", location=loc) from exc
                if len(member_bytes) != expected_size:
                    raise NoxPyError("NPY-E-ABI", f"RECORD size mismatch for {arcname}", location=loc)

            missing_from_record = sorted(set(names) - seen_in_record)
            if missing_from_record:
                raise NoxPyError(
                    "NPY-E-ABI",
                    f"Wheel contains files unlisted in RECORD: {missing_from_record}",
                    location=loc,
                )

            extensions: list[str] = []
            bundled_libs: list[str] = []
            for arcname in sorted(names):
                if arcname.endswith((".abi3t.so", ".abi3.so", ".pyd")):
                    extensions.append(arcname)
                elif (
                    ".libs/" in arcname
                    or arcname.lower().endswith((".dll", ".dylib", ".so"))
                ):
                    if _is_nox_runtime_dep(arcname):
                        raise NoxPyError(
                            "NPY-E-ABI",
                            f"Forbidden Nox runtime binary bundled inside wheel: {arcname}",
                            location=loc,
                        )
                    if zf.getinfo(arcname).file_size == 0:
                        raise NoxPyError("NPY-E-ABI", f"Bundled native library is empty: {arcname}", location=loc)
                    bundled_libs.append(arcname)

            if not extensions:
                raise NoxPyError("NPY-E-ABI", "Wheel contains no compiled .abi3t.so/.abi3.so/.pyd extension", location=loc)

            if bundled_libs:
                bundled_basenames = {Path(b).name for b in bundled_libs}
                with tempfile.TemporaryDirectory(prefix="noxpy-wheel-audit-") as td:
                    td_path = Path(td)
                    for b_arc in bundled_libs:
                        b_bytes = zf.read(b_arc)
                        is_macho = len(b_bytes) >= 4 and b_bytes[:4] in (
                            b"\xcf\xfa\xed\xfe",
                            b"\xfe\xed\xfa\xcf",
                            b"\xca\xfe\xba\xbe",
                            b"\xbe\xba\xfe\xca",
                        )
                        is_elf = len(b_bytes) >= 64 and b_bytes[:4] == b"\x7fELF"
                        if sys.platform == "darwin" and b_arc.endswith(".dylib") and is_macho:
                            tmp_lib = td_path / Path(b_arc).name
                            tmp_lib.write_bytes(b_bytes)
                            ot_lines = [
                                ln.strip()
                                for ln in _run_tool(["otool", "-L", str(tmp_lib)], loc).splitlines()[1:]
                                if ln.strip()
                            ]
                            bad_b = []
                            for ln in ot_lines:
                                dep = ln.split()[0]
                                if dep.startswith(("/usr/lib/", "/System/Library/Frameworks/", "@loader_path/", "@rpath/")):
                                    continue
                                if Path(dep).name in bundled_basenames and dep.startswith("@loader_path/"):
                                    continue
                                bad_b.append(dep)
                            if bad_b:
                                raise NoxPyError(
                                    "NPY-E-ABI",
                                    f"Bundled library {b_arc} has non-portable dynamic dependencies: {bad_b}",
                                    location=loc,
                                )
                        elif sys.platform.startswith("linux") and (b_arc.endswith(".so") or ".so." in Path(b_arc).name) and is_elf:
                            tmp_lib = td_path / Path(b_arc).name
                            tmp_lib.write_bytes(b_bytes)
                            ldd_lines = [
                                ln.strip()
                                for ln in _run_tool(["ldd", str(tmp_lib)], loc).splitlines()
                                if ln.strip()
                            ]
                            bad_b = [
                                ln
                                for ln in ldd_lines
                                if "=> not found" in ln or _is_nox_runtime_dep(ln.split()[0])
                            ]
                            if bad_b:
                                raise NoxPyError(
                                    "NPY-E-ABI",
                                    f"Bundled library {b_arc} has unresolved or forbidden dependencies: {bad_b}",
                                    location=loc,
                                )

            return WheelAuditResult(
                wheel_path=path,
                wheel_sha256=wheel_sha256,
                tags=tags,
                requires_python=req_py,
                extensions=tuple(extensions),
                bundled_libs=tuple(bundled_libs),
                file_count=len(names),
            )
    except zipfile.BadZipFile as exc:
        raise NoxPyError("NPY-E-ABI", f"Corrupt wheel zip archive: {path}", location=loc) from exc
