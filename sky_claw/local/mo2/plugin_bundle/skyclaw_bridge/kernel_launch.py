"""Consumidor del export JobList del proveedor USVFS; no contiene código del proveedor.

El proveedor conserva el lanzamiento MO2 completo y compara objetos de kernel.
Este consumidor valida su recibo y transfiere exclusivamente el handle original
que devolvió el callback MO2. El único backend real es opt-in del laboratorio.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import pathlib
import re
import stat
import sys
from collections.abc import Callable, Mapping
from typing import Protocol

from . import portable
from .protocol import JOB_LIST_V1

_LAB_PARENT = pathlib.Path("C:/SkyClaw_Spike_Sandbox")
_FIELDS = (
    "size",
    "version",
    "providerEntries",
    "error",
    "createError",
    "closeError",
    "terminalityUnknown",
    "containedBeforeInjection",
)


class NativeLaunchError(RuntimeError):
    """Fallo nativo; el handle original retenido sigue teniendo un único dueño."""

    def __init__(self, message: str, *, process_handle: int | None = None) -> None:
        super().__init__(message)
        self.process_handle = process_handle


class NativeProviderIntegrityError(NativeLaunchError):
    """Los archivos observados no coinciden con los pins de la instancia."""


class NativeJob(Protocol):
    @property
    def handle_for_native_launch(self) -> int: ...


NativeExecutor = Callable[[int, str, Callable[[], int | None]], tuple[int, int | None, Mapping[str, int]]]


class NativeJobListLauncher:
    """Adaptador pequeño: backend inyectable para pruebas sin APIs nativas."""

    #: Lo que el ``launch_ack`` declara: el proceso nace DENTRO del Job.
    containment = JOB_LIST_V1

    def __init__(self, executor: NativeExecutor) -> None:
        self._executor = executor

    def launch(self, start: Callable[[], int], *, job_object: NativeJob, executable: pathlib.Path) -> int:
        owned: int | None = None
        calls = 0
        callback_error: BaseException | None = None

        def callback() -> int | None:
            nonlocal owned, calls, callback_error
            calls += 1
            if calls != 1:
                callback_error = NativeLaunchError("el proveedor intentó repetir startApplication")
                return None
            try:
                handle = start()
                if type(handle) is not int or handle <= 0 or handle in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
                    raise NativeLaunchError("MO2 no entregó un handle original válido")
                owned = handle
                return handle
            except BaseException as exc:  # frontera FFI: una excepción no puede cruzar el callback C
                callback_error = exc
                return None

        try:
            job = job_object.handle_for_native_launch
            if type(job) is not int or job <= 0:
                raise NativeLaunchError("handle de Job propio inválido")
            code, returned, receipt = self._executor(job, str(executable), callback)
            if callback_error is not None:
                raise NativeLaunchError(f"callback MO2 falló: {callback_error}") from callback_error
            expected = dict(zip(_FIELDS, (32, 1, 1, 0, 0, 0, 0, 1), strict=True))
            if (
                type(code) is not int
                or code != 0
                or dict(receipt) != expected
                or any(type(value) is not int for value in receipt.values())
            ):
                raise NativeLaunchError(f"recibo JobList rechazado: code={code}, receipt={dict(receipt)}")
            if calls != 1 or owned is None or type(returned) is not int or returned != owned:
                raise NativeLaunchError("el proveedor no devolvió el handle original del callback")
            return owned
        except BaseException as exc:  # ownership: también interrupciones después del callback C
            raise NativeLaunchError(str(exc), process_handle=owned) from exc


def _regular_confined(path: pathlib.Path, root: pathlib.Path) -> pathlib.Path:
    # Conservar los componentes léxicos para lstat; resolve antes del recorrido
    # ocultaría enlaces. La cadena debe ser absoluta para alcanzar la raíz.
    path = pathlib.Path(os.path.abspath(path))
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise NativeLaunchError("ruta nativa fuera del laboratorio")
    for parent in (path, *path.parents):
        if getattr(parent.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise NativeLaunchError("la ruta nativa no admite reparse points")
        if parent == root:
            break
    if not resolved.is_file():
        raise NativeLaunchError("archivo nativo ausente")
    return resolved


def load_lab_launcher(
    config: Mapping[str, object],
    *,
    mo2_root: pathlib.Path,
    game_directory: Callable[[], pathlib.Path],
) -> NativeJobListLauncher:
    """Admite sólo el TCB cerrado de la VM; no habilita perfiles productivos."""
    keys = {"provider_path", "provider_sha256", "mo2_sha256", "sandbox_root", "game_path"}
    if set(config) != keys or any(not isinstance(config[k], str) or not config[k] for k in keys):
        raise NativeLaunchError("configuración nativa cerrada inválida")
    if sys.platform != "win32" or os.environ.get("COMPUTERNAME") != "MO2-AUDIT":
        raise NativeLaunchError("el proveedor experimental sólo se admite en la VM descartable")
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise NativeLaunchError("el consumidor nativo requiere MO2 x64")
    root = pathlib.Path(str(config["sandbox_root"])).resolve()
    if not root.is_relative_to(_LAB_PARENT):
        raise NativeLaunchError("raíz de laboratorio no admitida")
    return _cargar_verificado(config, mo2_root, game_directory, root)


def cargar_portatil(
    config: Mapping[str, object], *, mo2_root: pathlib.Path, game_directory: Callable[[], pathlib.Path]
) -> tuple[NativeJobListLauncher, portable.Salida]:
    """Entrada separada para la edición física. La admisión de VM no se usa aquí."""
    keys = {"portable_launch", "provider_path", "provider_sha256", "mo2_sha256", "sandbox_root", "game_path"}
    if set(config) != keys or any(not isinstance(config[k], str) or not config[k] for k in keys):
        raise NativeLaunchError("configuración portátil incompleta")
    if sys.platform != "win32" or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise NativeLaunchError("la instalación portátil exige Windows x64")
    root = pathlib.Path(str(config["sandbox_root"]))
    game = pathlib.Path(str(config["game_path"]))
    ident = portable.verificar_instancia(root, mo2_root, game)
    if (
        config["provider_sha256"] != portable.USVFS_AUDIT_SHA256["usvfs_x64.dll"]
        or config["mo2_sha256"] != portable.MO2_AUDIT_SHA256
    ):
        raise NativeProviderIntegrityError("proveedor distinto del admitido para la edición física")
    cierre = portable.Salida(root, ident, str(config["portable_launch"]))
    if os.path.lexists(cierre.ruta) or os.path.lexists(cierre.acuse):
        raise NativeLaunchError("lanzamiento anterior ya cerrado")
    return _cargar_verificado(config, mo2_root, game_directory, root, copia=True), cierre


def _cargar_verificado(
    config: Mapping[str, object],
    mo2_root: pathlib.Path,
    game_directory: Callable[[], pathlib.Path],
    root: pathlib.Path,
    *,
    copia: bool = False,
) -> NativeJobListLauncher:
    library = _regular_confined(pathlib.Path(str(config["provider_path"])), root)
    mo2 = _regular_confined(mo2_root / "ModOrganizer.exe", root)
    mo2_root = mo2.parent
    if library.parent != mo2.parent or library.name != "usvfs_x64.dll":
        raise NativeLaunchError("el proveedor debe ser el USVFS cargado por esta copia MO2")
    for field in ("provider_sha256", "mo2_sha256"):
        if re.fullmatch(r"[0-9a-f]{64}", str(config[field])) is None:
            raise NativeLaunchError("pin SHA256 nativo inválido")

    def verify_pins(*, effective_game: bool = False) -> None:
        for path, field in ((library, "provider_sha256"), (mo2, "mo2_sha256")):
            _regular_confined(path, root)
            if hashlib.sha256(path.read_bytes()).hexdigest() != config[field]:
                raise NativeProviderIntegrityError("drift del ejecutable o proveedor nativo")
        game = pathlib.Path(str(config["game_path"])).resolve()
        if not game.is_relative_to(root) or not game.is_dir():
            raise NativeLaunchError("juego de laboratorio inválido")
        if any((game / name).exists() for name in ("steam_api.dll", "steam_api64.dll")):
            raise NativeLaunchError("el TCB experimental no admite la rama de arranque Steam")
        if effective_game:
            # MO2 puede llamar IPlugin.init antes de seleccionar managedGame.
            # El binding efectivo es obligatorio en execute, antes del callback.
            try:
                selected = game_directory()
            except AttributeError as exc:
                raise NativeLaunchError("MO2 no tiene un juego efectivo disponible") from exc
            if not isinstance(selected, pathlib.Path) or selected.resolve() != game:
                raise NativeLaunchError("juego efectivo de MO2 distinto del laboratorio")

    verify_pins()
    from ctypes import wintypes as w  # import local: este backend sólo existe en Windows

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetModuleHandleW.argtypes = [w.LPCWSTR]
    kernel.GetModuleHandleW.restype = w.HMODULE
    kernel.GetModuleFileNameW.argtypes = [w.HMODULE, w.LPWSTR, w.DWORD]
    kernel.GetModuleFileNameW.restype = w.DWORD
    module = kernel.GetModuleHandleW("usvfs_x64.dll")
    buffer = ctypes.create_unicode_buffer(32768)
    length = kernel.GetModuleFileNameW(module, buffer, len(buffer)) if module else 0
    if not length or length >= len(buffer) or pathlib.Path(buffer.value).resolve() != library:
        raise NativeLaunchError("el módulo USVFS cargado no corresponde al pin")
    dll = ctypes.WinDLL(str(library), handle=module, use_last_error=True)

    class Receipt(ctypes.Structure):
        _fields_ = [(name, w.DWORD) for name in _FIELDS]

    callback_type = ctypes.WINFUNCTYPE(w.HANDLE, ctypes.c_void_p)
    try:
        entry = dll.usvfsRunWithJobV1
    except AttributeError as exc:
        raise NativeLaunchError("el proveedor cargado no exporta usvfsRunWithJobV1") from exc
    entry.argtypes = [
        w.HANDLE,
        w.LPCWSTR,
        callback_type,
        ctypes.c_void_p,
        ctypes.POINTER(w.HANDLE),
        ctypes.POINTER(Receipt),
    ]
    entry.restype = w.DWORD

    def execute(
        job: int, executable: str, start: Callable[[], int | None]
    ) -> tuple[int, int | None, Mapping[str, int]]:
        verify_pins(effective_game=True)
        worker = _regular_confined(pathlib.Path(executable), root)
        if copia:
            if worker != root / "candidate/mit/SkyClawApp.exe":
                raise NativeLaunchError("worker fuera de la instalación portátil")
            portable.verificar_instancia(root, mo2_root, pathlib.Path(str(config["game_path"])))
        mods = mo2_root / "mods"
        if worker.is_relative_to(mods) or worker.parent.is_relative_to(mods):
            raise NativeLaunchError("el TCB no admite adjustForVirtualized")
        callback = callback_type(lambda _context: start())
        receipt = Receipt()
        receipt.size = ctypes.sizeof(receipt)
        output = w.HANDLE()
        code = entry(job, str(worker), callback, None, ctypes.byref(output), ctypes.byref(receipt))
        return (
            int(code),
            int(output.value) if output.value else None,
            {name: int(getattr(receipt, name)) for name in _FIELDS},
        )

    return NativeJobListLauncher(execute)
