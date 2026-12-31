"""WB315 lee los ganadores de la instancia en uso y escribe sólo en una corrida privada.

El préstamo cubre consultas al puente. El auxiliar corre por separado en su propio
Job, sin ejecutar WB a través de USVFS ni copiar los plugins del juego.
"""

from __future__ import annotations

import errno
import json
import sys
import uuid
from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sky_claw.local.mo2 import wb315_contrato_lectura as contrato
from sky_claw.local.mo2 import wb315_copia as copia
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wb315_job as job
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2 import wb315_vista as vista
from sky_claw.local.mo2.wrye_bash_contract import _path
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME

Canal = Callable[[str], Awaitable[str | None]]
Control = Callable[[], Awaitable[None]]
_MOTOR = "candidate/gpl/SkyClawWB315LL"


@dataclass(frozen=True, slots=True)
class Trabajo:
    revision: contrato.Revision
    estado: Path
    seleccion: contrato.SeleccionLectura

    @property
    def sitio(self) -> Path:
        return self.revision.raiz / "runs" / self.revision.ident / "snapshot"

    @property
    def pruebas(self) -> Path:
        return self.revision.raiz / "reports" / self.revision.ident

    @property
    def salida(self) -> Path:
        return self.sitio / "out" / BASHED_PATCH_NAME

    def exigir_sesion(self) -> None:
        self.revision.broker.assert_instance_owned()
        self.revision.broker.exigir_vista_vigente_wb315(self.seleccion.turno)

    async def contrastar(self, *, existente: bool) -> externo._Muestra:
        self.exigir_sesion()
        _, muestra = await self.revision.revisar(self.seleccion)
        if await self.revision.contexto(existente=existente) != self.estado:
            raise ValueError("Cambió la autoridad del orden de carga.")
        self.exigir_sesion()
        return muestra


@dataclass(frozen=True, slots=True)
class Presentacion:
    perfil: str
    mods: int
    plugins: int
    referencia: str


# La vista sólo recibe estos datos mientras se muestra la confirmación de esta tarea.
presentacion: ContextVar[Presentacion | None] = ContextVar("presentacion_wb315", default=None)
# Limita la relectura al resultado elegido en la pestaña. Nunca habilita un cálculo.
verificacion_solicitada: ContextVar[str | None] = ContextVar("verificacion_solicitada_wb315", default=None)
# Identidad del objeto de cliente del Panel. Ningún payload de herramienta puede fijarla.
cliente_verificador: ContextVar[object | None] = ContextVar("cliente_verificador_wb315", default=None)


class Pregunta:
    """Un único intercambio en memoria. No se puede usar una ficha de diagnóstico como respuesta."""

    def __init__(self, trabajo: Trabajo) -> None:
        self.trabajo = trabajo
        self.fallo_preparacion: tuple[int, str] | None = None
        self._pendiente = True
        self._autorizada = False

    async def pedir(self, perfil: str, canal: Canal) -> str | None:
        if not self._pendiente or perfil != self.trabajo.revision.perfil:
            raise ValueError("La solicitud de aprobación de WB315 ya no corresponde a este perfil.")
        self._pendiente = False
        s = self.trabajo.seleccion
        d = s.lectura.diagnostico
        token = presentacion.set(Presentacion(perfil, d.mods, d.activos, s.solicitud_sha256[:12]))
        try:
            rechazo = await canal(perfil)
            self._autorizada = rechazo is None
            return rechazo
        finally:
            presentacion.reset(token)

    def consumir(self) -> Trabajo:
        if not self._autorizada:
            raise ValueError("WB315 requiere autorización para esta solicitud.")
        self._autorizada = False
        return self.trabajo


@dataclass(frozen=True, slots=True)
class Confirmado:
    trabajo: Trabajo
    transaccion: int
    recibo: str
    informe: str

    def resultado(self) -> dict[str, Any]:
        return {
            "success": True,
            "artifact_verified": True,
            "patch_inactive": True,
            "artefacto": str(self.trabajo.salida),
            "run_id": self.trabajo.revision.ident,
            "terminal_state": "confirmed",
            "confirmed_terminal": True,
            "terminality_unknown": False,
            "rollback_forbidden": False,
            "message": "Parche privado verificado e inactivo.",
        }


@dataclass(slots=True)
class SesionLectura:
    auxiliar: Path
    destino: Path
    ultimo: Confirmado | None = field(default=None, init=False)
    verificado_por: object | None = field(default=None, init=False, repr=False)

    async def proponer(
        self, mo: Path, juego: Path, perfil: str, broker: Any, grupo: contrato.AutoridadesLectura
    ) -> Pregunta:
        if not await tx.fenced_io(self._destino_valido):
            raise ValueError("Elegí una carpeta privada de salida ya existente.")
        ident = str(uuid.uuid4())
        revision = contrato.Revision(
            self.destino / ("wb315-" + ident), ident, mo, juego, perfil, self.auxiliar, broker, grupo
        )
        estado, propuesta = await revision.iniciar()
        return Pregunta(Trabajo(revision, estado, propuesta))

    def _destino_valido(self) -> bool:
        return _path(self.destino).is_dir() and self.destino.parent != self.destino


def _nuevo(ruta: Path, datos: bytes) -> None:
    with _path(ruta).open("xb") as f:
        f.write(datos)


def _proyectar(trabajo: Trabajo, muestra: externo._Muestra) -> contrato.Proyeccion:
    r = trabajo.revision
    plan = contrato.receta_de_lectura(muestra)
    proyeccion = contrato.proyectar(r.raiz, r.ident, plan, muestra.respuesta, mo=r.mo)
    if contrato.sello_proyeccion(proyeccion) != trabajo.seleccion.solicitud_sha256:
        raise ValueError("La proyección de WB315 dejó de coincidir con la aprobada.")
    return proyeccion


def _materializar(trabajo: Trabajo, muestra: externo._Muestra) -> None:
    r = trabajo.revision
    proyeccion = _proyectar(trabajo, muestra)
    externo.comprobar_auxiliar(r.auxiliar)
    _path(r.raiz).mkdir()
    motor = r.raiz / _MOTOR
    for nombre, huella in tx.inventory(r.auxiliar, include_directories=False).items():
        vista.copiar(r.auxiliar / nombre, motor / nombre, huella)
    externo.comprobar_auxiliar(motor)
    _nuevo(r.raiz / "portable.json", proyeccion.portable)
    _path(trabajo.pruebas).mkdir(parents=True)
    for nombre in proyeccion.inventario:
        if nombre.endswith("/"):
            _path(trabajo.sitio / nombre).mkdir(parents=True, exist_ok=True)
    for nombre, datos in proyeccion.archivos.items():
        _nuevo(trabajo.sitio / nombre, datos)


def _mantener_lectura(pila: ExitStack, entradas: dict[str, vista.Entrada]) -> None:
    """En Windows abrir sólo para lectura compartida hasta que termine el Job y su cotejo."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes as wt

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        abrir = api.CreateFileW
        abrir.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
        abrir.restype = wt.HANDLE
        cerrar = api.CloseHandle
        cerrar.argtypes = (wt.HANDLE,)
        cerrar.restype = wt.BOOL
        for recurso in entradas.values():
            # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING. Sin herencia de handles.
            archivo = abrir(str(_path(recurso.archivo)), 0x80000000, 1, None, 3, 0, None)
            if archivo == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            pila.callback(cerrar, archivo)


def _informe(trabajo: Trabajo, cotejo: contrato.Cotejo, transaccion: int, recibo: str) -> bytes:
    s = trabajo.seleccion
    return contrato._json(
        {
            "schema": 1,
            "run_id": s.ident,
            "profile": s.lectura.diagnostico.perfil,
            "version": s.version,
            "selection": asdict(s.lectura.diagnostico),
            "view_sha256": s.lectura.vista,
            "disk_sha256": s.lectura.disco,
            "request_set_sha256": s.solicitud_sha256,
            "job_sha256": recibo,
            "bridge_turn": s.turno,
            "tx_loot": s.tx_loot,
            "journal_transaction_id": transaccion,
            "patch_not_activated": True,
            "terminal_state": "confirmed",
            "success": True,
            "result": asdict(cotejo),
        }
    )


def _envoltura(t: Trabajo, *, terminado: bool) -> None:
    """El resto de la corrida tampoco admite archivos ajenos a la salida."""
    r = t.revision
    permitidos = {
        r.raiz: {"candidate", "reports", "runs", "portable.json"},
        r.raiz / "candidate": {"gpl"},
        r.raiz / "candidate/gpl": {"SkyClawWB315LL"},
        r.raiz / "runs": {r.ident},
        r.raiz / "runs" / r.ident: {"snapshot"},
        r.raiz / "reports": {r.ident},
        t.pruebas: {"motor.log", "motor.err", "job.json", "report.json"} if terminado else set(),
    }
    for carpeta, esperados in permitidos.items():
        if {_path(p).name for p in _path(carpeta).iterdir()} != esperados:
            raise ValueError("Archivos ajenos a la corrida privada de WB315.")
    for nombre in permitidos[t.pruebas]:
        p = _path(t.pruebas / nombre)
        if not p.is_file() or p.stat().st_nlink != 1:
            raise ValueError("El directorio de informes contiene archivos ambiguos.")


def _exigir_inicio(t: Trabajo, previo: tx.Inventory) -> None:
    _envoltura(t, terminado=False)
    externo.comprobar_auxiliar(t.revision.raiz / _MOTOR)
    if tx.inventory(t.sitio) != previo:
        raise ValueError("Cambiaron los documentos antes del lanzamiento de WB315.")


async def verificar_sin_despacho(trabajo: Trabajo) -> None:
    """Sólo se cierra con la selección vigente y la copia ausente o íntegra."""
    r = trabajo.revision
    try:
        await tx.fenced_io(r.raiz.lstat)
    except FileNotFoundError:
        await trabajo.contrastar(existente=False)
        return
    muestra = await trabajo.contrastar(existente=True)
    previo = await tx.fenced_io(
        contrato.comprobar_inicio, r.raiz, r.ident, contrato.receta_de_lectura(muestra), muestra.respuesta, mo=r.mo
    )
    await tx.fenced_io(_exigir_inicio, trabajo, previo)


@dataclass(frozen=True, slots=True)
class FalloPreparacion:
    """Fallo anterior al despacho. Nunca conservar el mensaje ni las rutas del sistema."""

    causa: str

    @classmethod
    def desde(cls, error: OSError) -> FalloPreparacion:
        codigo = error.errno
        if type(codigo) is int:
            return cls(f"OSError:{errno.errorcode.get(codigo, str(codigo))}")
        return cls("OSError")


def _calcular(
    trabajo: Trabajo, muestra: externo._Muestra, transaccion: int, previo: tx.Inventory
) -> Confirmado | FalloPreparacion:
    r = trabajo.revision
    try:
        plan = contrato.receta_de_lectura(muestra)
        exe = _path(r.raiz / _MOTOR / "SkyClawWB315LL.exe")
        entorno = copia.entorno(trabajo.sitio)
    except OSError as exc:
        return FalloPreparacion.desde(exc)
    # Desde la llamada al Job, incluso un OSError puede significar cierre incierto.
    recibo = job.ejecutar([str(exe), "--run-root", str(trabajo.sitio)], trabajo.pruebas, entorno, r.ident)
    datos = contrato._json(recibo)
    _nuevo(trabajo.pruebas / "job.json", datos)
    cotejo = contrato.cotejar(r.raiz, r.ident, plan, muestra.respuesta, recibo, previo, mo=r.mo)
    sello = contrato._sha(datos)
    informe = _informe(trabajo, cotejo, transaccion, sello)
    _nuevo(trabajo.pruebas / "report.json", informe)
    return Confirmado(trabajo, transaccion, sello, contrato._sha(informe))


def _cotejar(confirmado: Confirmado, muestra: externo._Muestra) -> None:
    t = confirmado.trabajo
    r = t.revision
    _envoltura(t, terminado=True)
    archivo, informe = t.pruebas / "job.json", t.pruebas / "report.json"
    if tx.inventory(archivo) != {"": confirmado.recibo} or tx.inventory(informe) != {"": confirmado.informe}:
        raise ValueError("Cambió la evidencia de la corrida privada.")
    recibo = json.loads(archivo.read_bytes())
    proyeccion = _proyectar(t, muestra)
    cotejo = contrato.cotejar(
        r.raiz, r.ident, contrato.receta_de_lectura(muestra), muestra.respuesta, recibo, proyeccion.inventario, mo=r.mo
    )
    if _informe(t, cotejo, confirmado.transaccion, confirmado.recibo) != informe.read_bytes():
        raise ValueError("El informe no corresponde a la selección y el ESP actual.")


async def verificar_muestra(confirmado: Confirmado, controlar: Control) -> externo._Muestra:
    t = confirmado.trabajo
    muestra = await t.contrastar(existente=True)
    await tx.fenced_io(_cotejar, confirmado, muestra)
    await controlar()
    t.exigir_sesion()
    return muestra


async def verificar(confirmado: Confirmado, controlar: Control) -> dict[str, Any]:
    await verificar_muestra(confirmado, controlar)
    return confirmado.resultado()


async def calcular(
    trabajo: Trabajo, muestra: externo._Muestra, transaccion: int, controlar: Control
) -> Confirmado | FalloPreparacion:
    r = trabajo.revision
    with ExitStack() as pila:
        # Sólo la preparación privada drenada puede certificar que no hubo despacho.
        # Una pérdida de autoridad, una cancelación o un fallo del Job quedan fuera.
        try:
            await tx.fenced_io(_materializar, trabajo, muestra)
            await tx.fenced_io(_mantener_lectura, pila, muestra.entradas)
            previo = await tx.fenced_io(
                contrato.comprobar_inicio,
                r.raiz,
                r.ident,
                contrato.receta_de_lectura(muestra),
                muestra.respuesta,
                mo=r.mo,
            )
            # La preparación y la apertura de recursos pueden tardar. Revalidar después,
            # con los ganadores ya abiertos y el mismo préstamo hasta la terminalidad.
            actual = await trabajo.contrastar(existente=True)
            await tx.fenced_io(_exigir_inicio, trabajo, previo)
            if await r.id_transaccion_loot_vigente() != trabajo.seleccion.tx_loot:
                raise ValueError("LOOT volvió a ordenar el perfil antes de iniciar WB315.")
        except OSError as exc:
            return FalloPreparacion.desde(exc)
        await controlar()
        trabajo.exigir_sesion()
        confirmado = await tx.fenced_io(_calcular, trabajo, actual, transaccion, previo)
        if isinstance(confirmado, FalloPreparacion):
            return confirmado
        await verificar(confirmado, controlar)
        return confirmado
