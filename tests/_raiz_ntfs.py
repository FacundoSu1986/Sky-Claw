"""Raíz temporal NTFS verificada para los tests que llegan a las sondas nativas de Runtime Vault.

Runtime Vault admite sólo volúmenes locales ``DRIVE_FIXED`` con ``NTFS`` y ``FILE_PERSISTENT_ACLS`` (ADR 0009; ReFS es
``UNSUPPORTED`` por la regla anti-optimismo). Un test que observa el filesystem real tiene que correr sobre un volumen
que cumpla ESA admisión, medida con la MISMA API que producción (``GetDriveTypeW`` sobre el ancla + handle con
``FILE_FLAG_BACKUP_SEMANTICS`` y ``GetVolumeInformationByHandleW``, como ``protection.inspect_golden_protection``).

Desde 2026-11-30 la unidad ``D:`` de los runners Windows de GitHub puede ser ReFS (actions/runner-images#15315), y ahí
viven el workspace, ``--basetemp`` y el cwd. Este módulo:

- **mide** el volumen de una ruta (``medir_volumen``) y **decide** con la regla de producción (``admitir``, pura);
- **falla cerrado** (``exigir_raiz_ntfs`` lanza ``RaizTemporalNoAdmitidaError``, un ``AssertionError``) con un
  diagnóstico explícito: nunca omite ni marca ``xfail``;
- **crea** una raíz propia bajo ``tempfile.gettempdir()`` (sin depender de una letra de unidad; ``TEMP``/``TMP`` la
  eligen) y la vuelve a medir después de crearla, por si un enlace la llevara a otro volumen;
- **limpia** sólo dentro de esa raíz propia, con la primitiva link-aware del repo.

No importa pytest: los workers S4C/S4D (subprocesos ``python -m tests.s4X_crash_worker``) también lo usan.
"""

from __future__ import annotations

import ctypes
import pathlib
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass

DRIVE_FIXED = 3
_FILE_PERSISTENT_ACLS = 0x00000008
_FILE_SHARE_TODO = 0x01 | 0x02 | 0x04
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

#: Prefijo de las raíces que crea este módulo; la limpieza se niega a borrar cualquier otra cosa.
PREFIJO_RAIZ_PROPIA = "skyclaw-ntfs-"


class RaizTemporalNoAdmitidaError(AssertionError):
    """La raíz no cumple la admisión de Runtime Vault: el test FALLA (no se omite) con el diagnóstico de lo medido."""


@dataclass(frozen=True, slots=True)
class VolumenMedido:
    """Lo que la admisión de producción mira de un volumen, medido sobre una ruta concreta."""

    ruta: str
    filesystem: str | None
    persistent_acls: bool | None
    drive_type: int | None
    error_de_observacion: str | None


Medidor = Callable[[pathlib.Path], VolumenMedido]


def admitir(volumen: VolumenMedido) -> str | None:
    """Regla de admisión de Runtime Vault (pura). Devuelve ``None`` si admite o el motivo del rechazo."""
    if volumen.error_de_observacion is not None:
        return f"no se pudo observar el volumen: {volumen.error_de_observacion}"
    if volumen.drive_type != DRIVE_FIXED:
        return f"tipo de unidad {volumen.drive_type} (se requiere DRIVE_FIXED={DRIVE_FIXED})"
    if volumen.filesystem != "NTFS":
        return f"filesystem {volumen.filesystem!r} (se requiere 'NTFS')"
    if volumen.persistent_acls is not True:
        return "el volumen no declara FILE_PERSISTENT_ACLS"
    return None


def medir_volumen(ruta: pathlib.Path) -> VolumenMedido:
    """Mide el volumen de ``ruta`` con las mismas llamadas que ``protection.inspect_golden_protection``."""
    texto = str(ruta)
    if sys.platform != "win32":
        return VolumenMedido(texto, None, None, None, f"plataforma {sys.platform}: la medición nativa requiere Windows")
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetDriveTypeW.restype = wintypes.UINT
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.GetVolumeInformationByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    kernel32.GetVolumeInformationByHandleW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    drive_type = int(kernel32.GetDriveTypeW(ruta.anchor))
    handle = kernel32.CreateFileW(texto, 0, _FILE_SHARE_TODO, None, _OPEN_EXISTING, _FILE_FLAG_BACKUP_SEMANTICS, None)
    if not handle or handle == _INVALID_HANDLE_VALUE:
        return VolumenMedido(texto, None, None, drive_type, f"CreateFileW falló con error {ctypes.get_last_error()}")
    try:
        nombre_fs = ctypes.create_unicode_buffer(260)
        flags = wintypes.DWORD()
        if not kernel32.GetVolumeInformationByHandleW(handle, None, 0, None, None, ctypes.byref(flags), nombre_fs, 260):
            return VolumenMedido(
                texto,
                None,
                None,
                drive_type,
                f"GetVolumeInformationByHandleW falló con error {ctypes.get_last_error()}",
            )
    finally:
        kernel32.CloseHandle(handle)
    return VolumenMedido(texto, nombre_fs.value, bool(flags.value & _FILE_PERSISTENT_ACLS), drive_type, None)


def exigir_raiz_ntfs(ruta: pathlib.Path, *, medir: Medidor = medir_volumen) -> VolumenMedido:
    """Mide ``ruta`` y lanza ``RaizTemporalNoAdmitidaError`` si Runtime Vault no la admitiría."""
    volumen = medir(ruta)
    motivo = admitir(volumen)
    if motivo is not None:
        raise RaizTemporalNoAdmitidaError(
            f"La raíz de test '{ruta}' no cumple la admisión de Runtime Vault (DRIVE_FIXED + NTFS + "
            f"FILE_PERSISTENT_ACLS, ADR 0009): {motivo}. Medido: filesystem={volumen.filesystem!r}, "
            f"persistent_acls={volumen.persistent_acls}, drive_type={volumen.drive_type}. Estos tests observan el "
            "filesystem real y no pueden correr fuera de NTFS; apuntar TEMP/TMP del proceso de pytest a un volumen "
            "NTFS local. No se omiten: la falta de entorno es un rojo explícito."
        )
    return volumen


def crear_raiz_ntfs_propia(*, base: pathlib.Path | None = None, medir: Medidor = medir_volumen) -> pathlib.Path:
    """Crea una raíz propia y aislada bajo ``base`` (por defecto ``tempfile.gettempdir()``), NTFS verificado.

    Mide la base ANTES de crear nada y la raíz creada DESPUÉS: si la segunda medición no admite (un enlace bajo la
    base podría desviarla), borra lo que creó y falla.
    """
    base = pathlib.Path(tempfile.gettempdir()).resolve() if base is None else base
    exigir_raiz_ntfs(base, medir=medir)
    raiz = pathlib.Path(tempfile.mkdtemp(prefix=PREFIJO_RAIZ_PROPIA, dir=base))
    try:
        exigir_raiz_ntfs(raiz, medir=medir)
    except RaizTemporalNoAdmitidaError:
        limpiar_raiz_propia(raiz, base=base)
        raise
    return raiz


def crear_directorio_de_test(raiz_de_sesion: pathlib.Path, *, medir: Medidor = medir_volumen) -> pathlib.Path:
    """Directorio propio de un test dentro de la raíz NTFS de la sesión, medido al crearlo (no se borra acá)."""
    directorio = pathlib.Path(tempfile.mkdtemp(prefix="t-", dir=raiz_de_sesion))
    exigir_raiz_ntfs(directorio, medir=medir)
    return directorio


def limpiar_raiz_propia(raiz: pathlib.Path, *, base: pathlib.Path) -> None:
    """Borra ``raiz`` sólo si es una raíz propia directamente bajo ``base``; nunca atraviesa enlaces."""
    from sky_claw.app.security.links import rmtree_link_aware

    if raiz.parent != base or not raiz.name.startswith(PREFIJO_RAIZ_PROPIA):
        raise ValueError(f"'{raiz}' no es una raíz propia de tmp_path_ntfs bajo '{base}': no se borra")
    rmtree_link_aware(raiz, limpiar_readonly=True)
