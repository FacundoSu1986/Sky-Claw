"""Diagnóstico read-only del filesystem de runners Windows (MAIN RECOVERY F0/F1).

No forma parte del producto ni de la suite. Para cada raíz relevante (workspace, basetemp de pytest, RUNNER_TEMP,
%TEMP%) mide:

- volumen, tipo de unidad, nombre de filesystem y ``FILE_PERSISTENT_ACLS`` (la admisión de Runtime Vault);
- identidad de un archivo sonda por tres vías: ``os.stat().st_ino``, ``nFileIndex`` (``GetFileInformationByHandle``) y
  ``FILE_ID_INFO`` (serial de 64 bits + FileId de 128 bits) — reproduce la familia B sin la suite;
- si el volumen admite hardlinks (``os.link``) — riesgo de ``p5c2`` del PR #1056;
- la cadena ``NextEntryOffset`` de ``FileIdExtdDirectoryInfo`` frente al tamaño alineado a 8 bytes — el chequeo
  fail-closed de ``_offset_de_la_siguiente`` del PR #1056.

Sólo crea y borra archivos sonda dentro de un subdirectorio propio de cada raíz (VM efímera). Imprime JSON y lo
guarda en la ruta del primer argumento.
"""

from __future__ import annotations

import ctypes
import json
import os
import pathlib
import platform
import sys
import tempfile
import uuid
from ctypes import wintypes
from typing import Any

_K32 = ctypes.WinDLL("kernel32", use_last_error=True)

_GENERIC_READ = 0x80000000
_SHARE_ALL = 0x1 | 0x2 | 0x4
_OPEN_EXISTING = 3
_BACKUP_SEMANTICS = 0x02000000
_INVALID = ctypes.c_void_p(-1).value
_FILE_PERSISTENT_ACLS = 0x8
_FILE_ID_INFO = 18
_FILE_ID_EXTD_DIR = 19
_FILE_ID_EXTD_DIR_RESTART = 20
_ERROR_NO_MORE_FILES = 18
_OFF_LARGO_NOMBRE = 60
_OFF_FILE_ID = 72
_OFF_NOMBRE = 88


class _ByHandle(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", wintypes.FILETIME),
        ("ftLastAccessTime", wintypes.FILETIME),
        ("ftLastWriteTime", wintypes.FILETIME),
        ("dwVolumeSerialNumber", wintypes.DWORD),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("nNumberOfLinks", wintypes.DWORD),
        ("nFileIndexHigh", wintypes.DWORD),
        ("nFileIndexLow", wintypes.DWORD),
    ]


class _FileIdInfo(ctypes.Structure):
    _fields_ = [("VolumeSerialNumber", ctypes.c_uint64), ("FileId", ctypes.c_ubyte * 16)]


_K32.CreateFileW.restype = ctypes.c_void_p
_K32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
]
_K32.CloseHandle.argtypes = [ctypes.c_void_p]
_K32.GetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ByHandle)]
_K32.GetFileInformationByHandleEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]


def _abrir(ruta: str) -> int:
    h = _K32.CreateFileW(ruta, _GENERIC_READ, _SHARE_ALL, None, _OPEN_EXISTING, _BACKUP_SEMANTICS, None)
    if not h or h == _INVALID:
        raise OSError(ctypes.get_last_error(), f"CreateFileW falló: {ruta}")
    return int(h)


def _volumen(ruta: str) -> dict[str, Any]:
    raiz = ctypes.create_unicode_buffer(261)
    if not _K32.GetVolumePathNameW(ruta, raiz, 261):
        return {"error": f"GetVolumePathNameW {ctypes.get_last_error()}"}
    fs = ctypes.create_unicode_buffer(261)
    nombre = ctypes.create_unicode_buffer(261)
    serial = wintypes.DWORD()
    maxlen = wintypes.DWORD()
    flags = wintypes.DWORD()
    ok = _K32.GetVolumeInformationW(
        raiz.value, nombre, 261, ctypes.byref(serial), ctypes.byref(maxlen), ctypes.byref(flags), fs, 261
    )
    if not ok:
        return {"raiz": raiz.value, "error": f"GetVolumeInformationW {ctypes.get_last_error()}"}
    return {
        "raiz": raiz.value,
        "etiqueta": nombre.value,
        "filesystem": fs.value,
        "flags": hex(flags.value),
        "persistent_acls": bool(flags.value & _FILE_PERSISTENT_ACLS),
        "serial32": hex(serial.value),
        "drive_type": _K32.GetDriveTypeW(raiz.value),
        "admitido_por_runtime_vault": fs.value == "NTFS" and bool(flags.value & _FILE_PERSISTENT_ACLS),
    }


def _identidad(archivo: pathlib.Path) -> dict[str, Any]:
    st = os.stat(archivo)
    h = _abrir(str(archivo))
    try:
        bh = _ByHandle()
        if not _K32.GetFileInformationByHandle(h, ctypes.byref(bh)):
            raise OSError(ctypes.get_last_error(), "GetFileInformationByHandle")
        fi = _FileIdInfo()
        if not _K32.GetFileInformationByHandleEx(h, _FILE_ID_INFO, ctypes.byref(fi), ctypes.sizeof(fi)):
            raise OSError(ctypes.get_last_error(), "GetFileInformationByHandleEx(FileIdInfo)")
    finally:
        _K32.CloseHandle(h)
    indice64 = (bh.nFileIndexHigh << 32) | bh.nFileIndexLow
    file_id128 = int.from_bytes(bytes(fi.FileId), "little")
    return {
        "st_ino": hex(st.st_ino),
        "st_ino_bits": st.st_ino.bit_length(),
        "st_dev": hex(st.st_dev),
        "nFileIndex64": hex(indice64),
        "FileId128": hex(file_id128),
        "VolumeSerial64": hex(fi.VolumeSerialNumber),
        "dwVolumeSerial32": hex(bh.dwVolumeSerialNumber),
        "st_ino_igual_nFileIndex": st.st_ino == indice64,
        "st_ino_igual_FileId128": st.st_ino == file_id128,
        "FileId128_es_extension_de_nFileIndex": file_id128 == indice64,
        "nNumberOfLinks": bh.nNumberOfLinks,
    }


def _cadena_extd(directorio: pathlib.Path) -> dict[str, Any]:
    h = _abrir(str(directorio))
    entradas: list[dict[str, Any]] = []
    try:
        clase = _FILE_ID_EXTD_DIR_RESTART
        while True:
            buf = ctypes.create_string_buffer(64 * 1024)
            if not _K32.GetFileInformationByHandleEx(h, clase, buf, len(buf)):
                err = ctypes.get_last_error()
                if err == _ERROR_NO_MORE_FILES:
                    break
                return {"error": f"FileIdExtdDirectoryInfo {err}", "entradas": entradas}
            clase = _FILE_ID_EXTD_DIR
            raw = buf.raw
            off = 0
            while True:
                nxt = int.from_bytes(raw[off : off + 4], "little")
                largo = int.from_bytes(raw[off + _OFF_LARGO_NOMBRE : off + _OFF_LARGO_NOMBRE + 4], "little")
                nombre = raw[off + _OFF_NOMBRE : off + _OFF_NOMBRE + largo].decode("utf-16-le", "replace")
                ocupado = _OFF_NOMBRE + largo
                alineado = ocupado if ocupado % 8 == 0 else ocupado + (8 - ocupado % 8)
                file_id = int.from_bytes(raw[off + _OFF_FILE_ID : off + _OFF_FILE_ID + 16], "little")
                entradas.append(
                    {
                        "nombre": nombre,
                        "next": nxt,
                        "alineado": alineado,
                        "cumple_pr1056": nxt in (0, alineado),
                        "FileId128": hex(file_id),
                    }
                )
                if nxt == 0:
                    break
                off += nxt
    finally:
        _K32.CloseHandle(h)
    return {
        "entradas": entradas,
        "todas_cumplen_chequeo_pr1056": all(e["cumple_pr1056"] for e in entradas),
    }


def _sondear(etiqueta: str, raiz: pathlib.Path) -> dict[str, Any]:
    res: dict[str, Any] = {"etiqueta": etiqueta, "ruta": str(raiz)}
    try:
        raiz.mkdir(parents=True, exist_ok=True)
        res["volumen"] = _volumen(str(raiz))
        base = raiz / f"skyclaw-fs-probe-{uuid.uuid4().hex}"
        base.mkdir()
        try:
            archivo = base / "sonda.bin"
            archivo.write_bytes(b"sky-claw-f1")
            for i in range(5):  # nombres de largos variados para ejercitar la alineación
                (base / ("n" * (i + 1) + ".dat")).write_bytes(b"x")
            res["identidad"] = _identidad(archivo)
            try:
                os.link(archivo, base / "hardlink.bin")
                res["hardlink"] = {"soportado": True, "nNumberOfLinks_tras_link": _identidad(archivo)["nNumberOfLinks"]}
            except OSError as exc:
                res["hardlink"] = {"soportado": False, "error": f"{type(exc).__name__}: {exc}"}
            res["enumeracion_extd"] = _cadena_extd(base)
        finally:
            for hijo in base.iterdir():
                hijo.unlink()
            base.rmdir()
    except OSError as exc:  # el diagnóstico registra el fallo y sigue con la raíz siguiente
        res["error"] = f"{type(exc).__name__}: {exc}"
    return res


def main() -> int:
    workspace = pathlib.Path(os.environ.get("GITHUB_WORKSPACE", os.getcwd()))
    raices = [
        ("GITHUB_WORKSPACE", workspace),
        ("pytest_basetemp(.pytest-tmp)", workspace / ".pytest-tmp"),
        ("cwd (TemporaryDirectory(dir='.'))", pathlib.Path(os.getcwd())),
        ("RUNNER_TEMP", pathlib.Path(os.environ.get("RUNNER_TEMP", ""))),
        ("tempfile.gettempdir()", pathlib.Path(tempfile.gettempdir())),
    ]
    informe = {
        "python": sys.version,
        "platform": platform.platform(),
        "env": {k: os.environ.get(k) for k in ("GITHUB_WORKSPACE", "RUNNER_TEMP", "TEMP", "TMP", "RUNNER_NAME")},
        "sondas": [_sondear(e, r) for e, r in raices if str(r)],
    }
    texto = json.dumps(informe, indent=2, ensure_ascii=False)
    print(texto)
    if len(sys.argv) > 1:
        pathlib.Path(sys.argv[1]).write_text(texto, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
