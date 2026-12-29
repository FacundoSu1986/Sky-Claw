"""Entrada y cotejo de WB315 para ganadores externos, sin lanzamiento ni promoción.

El controlador debe custodiar la instancia, el orden de LOOT y la aprobación.
Una proyección y su cotejo sólo prueban el cálculo sobre las entradas indicadas.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sky_claw.local.mo2 import wb315_autoperfil as auto
from sky_claw.local.mo2 import wb315_copia as copia
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wb315_lista_ampliada as base
from sky_claw.local.mo2 import wb315_prevision as modelo
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2 import wb315_vista as vista
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.vista_stock import validar_nombre
from sky_claw.local.mo2.wrye_bash_contract import _path, same_json
from sky_claw.local.tools.plugin_semantic_compare import comparar_plugins

if TYPE_CHECKING:
    from sky_claw.app.db.journal import OperationJournal
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.app.orchestrator.rollback_factory import RollbackComponents
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker
    from sky_claw.local.mo2.wb315_stock import Receta

_EDICION = "wb315-lectura-v1"
_CARPETAS = ("game/Data", "temp", "home", "mods", "roaming", "cache", "bash-data", "installers", "out")


def _sha(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def _json(valor: object, limite: int = 65536) -> bytes:
    datos = (
        json.dumps(valor, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
    ).encode()
    if len(datos) >= limite:
        raise ValueError("Documento demasiado grande para el motor")
    return datos


@dataclass(frozen=True)
class Proyeccion:
    """Sólo contenido generado y nombres relativos al espacio privado del motor."""

    archivos: dict[str, bytes]
    portable: bytes

    @property
    def inventario(self) -> tx.Inventory:
        directorios = set(_CARPETAS)
        for k in (*_CARPETAS, *self.archivos):
            directorios.update(d.as_posix() for d in Path(k).parents if d != Path("."))
        return {**{d + "/": "directory" for d in directorios}, **{k: _sha(v) for k, v in self.archivos.items()}}


def _contrastar(raiz: Path, plan: Receta, respuesta: dict[str, Any]) -> auto.ListaCalculada:
    lista = plan.lista
    if (
        not isinstance(lista, auto.ListaCalculada)
        or plan.atestacion.get("profile") != validar_nombre(lista.perfil)
        or not re.fullmatch("[a-f0-9]{64}", plan.atestacion.get("profile_fingerprint", ""))
    ):
        raise ValueError("Falta una selección de perfil identificada")
    vista.contrastar(plan.fuentes, respuesta, list(lista.activos), lista.inactivos, perfil=lista.perfil)
    for clave, e in plan.fuentes.items():
        if (
            clave != e.ruta.lower()
            or e.archivo.name != e.ruta.rsplit("/", 1)[-1]
            or e.archivo.is_relative_to(raiz)
            or tx.inventory(e.archivo) != {"": e.sha256}
        ):
            raise ValueError("Entrada alterada, ambigua o superpuesta")
    if any(plan.fuentes[n.lower()].ruta != n for n in lista.orden):
        raise ValueError("La grafía del orden difiere de los ganadores")
    fuentes, prevista = auto.comprobar_entradas(lista, plan.fuentes, lista.esperada.path)
    if (
        not same_json(fuentes, lista.fuentes)
        or modelo.huella(prevista) != lista.referencia
        or not comparar_plugins(lista.esperada, prevista).equivalentes
    ):
        raise ValueError("La previsión o sus fuentes cambiaron")
    return lista


def proyectar(raiz: Path, ident: str, plan: Receta, respuesta: dict[str, Any], *, mo: Path) -> Proyeccion:
    """Generar exclusivamente la descripción de lectura, sin copiar ni abrir herramientas."""
    from sky_claw.local.mo2.wb315_externo import ini_del_perfil, tablas_verificables

    u = uuid.UUID(ident)
    if u.version != 4 or str(u) != ident or _path(raiz) != raiz or raiz.name != "wb315-" + ident:
        raise ValueError("Identidad de trabajo no canónica")
    sitio = _path(raiz / "runs" / ident / "snapshot")
    lista = _contrastar(raiz, plan, respuesta)
    tablas_verificables(lista.orden, plan.fuentes)
    perfil = {"profile": lista.perfil, "profile_fingerprint": plan.huella, "run_id": ident}
    seleccion = _json(
        {
            "schema": 1,
            "profile": lista.perfil,
            "active": lista.activos,
            "inactive": lista.inactivos,
            "order": lista.orden,
            "files": {e.ruta: {"path": str(e.archivo), "sha256": e.sha256} for e in plan.fuentes.values()},
        },
        4 * 1024**2,
    )
    manifiesto = _json(copia.manifiesto(sitio, lista))
    sellos = {"manifest_sha256": _sha(manifiesto), "view_sha256": _sha(seleccion)}
    solicitud = _json(
        {
            "schema": 1,
            **perfil,
            **sellos,
            "load_order": lista.activos,
            "inputs_sha256": {n: plan.fuentes[n.lower()].sha256 for n in lista.activos},
            "output_root": str(sitio / "out"),
        }
    )
    ini_juego = ini_del_perfil(mo, lista.perfil, plan.fuentes)
    return Proyeccion(
        {
            "manifest.json": manifiesto,
            "profile.json": _json(perfil),
            "vista.json": seleccion,
            "bridge-request.json": solicitud,
            "Mopy/bash.ini": copia.configuracion_motor(sitio).replace("\n", "\r\n").encode("utf8"),
            "game/Skyrim.ccc": base.lineas(base.CONTENIDO),
            "personal/My Games/Skyrim Special Edition/Skyrim.ini": ini_juego,
            "local/Skyrim Special Edition/loadorder.txt": copia._lineas(lista.orden),
            "local/Skyrim Special Edition/plugins.txt": copia._lineas(lista.plugins(True)),
        },
        _json({"edition": _EDICION, "run_id": ident, **sellos}),
    )


@dataclass(frozen=True, slots=True)
class SeleccionLectura:
    """Ficha para una única pregunta local. No es una autorización de lanzamiento."""

    raiz: Path
    ident: str
    mo: Path
    juego: Path
    auxiliar: Path
    version: str
    turno: int
    tx_loot: int
    lectura: externo.Lectura
    solicitud_sha256: str

    @property
    def puede_construir(self) -> Literal[False]:
        return False


def receta_de_lectura(muestra: externo._Muestra) -> Receta:
    """La receta se calcula con los ganadores de la consulta, nunca con una vista aportada por el llamador."""
    from sky_claw.local.mo2 import wb315_candidate_lab as lab
    from sky_claw.local.mo2.wb315_stock import Receta

    lista = muestra.lista
    return Receta(
        lista,
        muestra.entradas,
        lab._pin_canonico({"mods": list(lista.mods)}),
        {"profile": lista.perfil, "profile_fingerprint": muestra.lectura.disco},
    )


def _sellar_solicitud(raiz: Path, ident: str, mo: Path, muestra: externo._Muestra) -> str:
    proyeccion = proyectar(raiz, ident, receta_de_lectura(muestra), muestra.respuesta, mo=mo)
    return sello_proyeccion(proyeccion)


def sello_proyeccion(proyeccion: Proyeccion) -> str:
    return _sha(_json({"archivos": proyeccion.inventario, "portable": _sha(proyeccion.portable)}))


def _exigir_contexto(
    raiz: Path,
    mo: Path,
    juego: Path,
    auxiliar: Path,
    broker: VfsExecutionBroker,
    grupo: AutoridadesLectura,
    *,
    existente: bool = False,
) -> Path:
    from sky_claw.config import SystemPaths
    from sky_claw.local.mo2.wrye_bash_contract import stage6_sqlite_path

    estado = _path(SystemPaths.runtime_state_dir())
    bases = _path(SystemPaths.lock_state_dir())
    instancia, puente = externo._estado_puente(mo)
    if (
        bases != estado / "locks"
        or _path(grupo.lock_manager._db_path) != stage6_sqlite_path(bases / "locks.db")
        or _path(grupo.journal._db_path) != stage6_sqlite_path(bases / "journal.db")
        or _path(broker._state_dir) != puente
        or broker._instance_id != instancia
    ):
        raise ValueError("La coordinación y la sesión de MO2 deben pertenecer al mismo controlador.")
    directorios = (raiz, mo, juego, auxiliar, estado, puente)
    for i, ruta in enumerate(directorios):
        if _path(ruta) != ruta or any(
            ruta.is_relative_to(otra) or otra.is_relative_to(ruta) for otra in directorios[:i]
        ):
            raise ValueError("Las rutas de datos, estado y trabajo de WB315 deben estar separadas.")
    if existente:
        if not raiz.is_dir():
            raise ValueError("La carpeta verificada de WB315 ya no está disponible.")
    elif raiz.exists():
        raise ValueError("La carpeta de trabajo de WB315 debe ser nueva.")
    return estado


@dataclass(frozen=True, slots=True)
class AutoridadesLectura:
    """Únicamente las autoridades que ya pertenecen a la operación del controlador."""

    lock_manager: DistributedLockManager
    snapshot_manager: FileSnapshotManager
    journal: OperationJournal


@dataclass(frozen=True, slots=True)
class Revision:
    """La misma lectura para el diagnóstico y para el cálculo bajo la reserva de Stage 6."""

    raiz: Path
    ident: str
    mo: Path
    juego: Path
    perfil: str
    auxiliar: Path
    broker: VfsExecutionBroker
    grupo: AutoridadesLectura

    async def contexto(self, *, existente: bool = False) -> Path:
        return await tx.fenced_io(
            _exigir_contexto,
            self.raiz,
            self.mo,
            self.juego,
            self.auxiliar,
            self.broker,
            self.grupo,
            existente=existente,
        )

    async def id_transaccion_loot_vigente(self) -> int:
        from sky_claw.local.mo2.wb315_perfil import carpeta
        from sky_claw.local.mo2.wrye_bash_binding import _guard_orden_bajo_lease

        await tx.fenced_io(carpeta, self.mo, self.perfil)
        return await _guard_orden_bajo_lease(self.grupo.journal, self.mo, self.perfil, con_transaccion=True)

    async def iniciar(self) -> tuple[Path, SeleccionLectura]:
        estado = await self.contexto()
        async with self.broker.prestamo_etapa6(construir=False):
            propuesta, _ = await self.revisar(None)
        return estado, propuesta

    async def revisar(self, propuesta: SeleccionLectura | None) -> tuple[SeleccionLectura, externo._Muestra]:
        vigente = await self.id_transaccion_loot_vigente()
        if propuesta is not None:
            if vigente != propuesta.tx_loot:
                raise ValueError("LOOT volvió a ordenar el perfil después de la aprobación.")
            self.broker.exigir_vista_vigente_wb315(propuesta.turno)
        async with externo._vista_bajo_prestamo(self.broker, self.auxiliar, self.mo, self.juego, self.perfil) as (
            turno,
            muestra,
        ):
            orden = self.broker.orden_lectura_wb315
            if (
                self.broker.perfil_lectura_wb315 != self.perfil
                or orden is None
                or not orden.coincide(vigente, turno, self.mo, self.juego, muestra.lectura)
            ):
                raise ValueError(
                    "Volvé a ejecutar LOOT en este perfil y en esta misma sesión de MO2 antes de construir."
                )
            sello = await tx.fenced_io(_sellar_solicitud, self.raiz, self.ident, self.mo, muestra)
            # También la espera del journal debe quedar entre las dos consultas y relecturas.
            if vigente != await self.id_transaccion_loot_vigente() or self.broker.orden_lectura_wb315 is not orden:
                raise ValueError("Cambió la transacción de LOOT durante la lectura.")
        actual = SeleccionLectura(
            self.raiz,
            self.ident,
            self.mo,
            self.juego,
            self.auxiliar,
            externo.VERSION,
            turno,
            vigente,
            muestra.lectura,
            sello,
        )
        if propuesta is not None and actual != propuesta:
            raise ValueError("La selección aprobada ya no coincide con MO2, LOOT o WB315.")
        return actual, muestra


async def revisar_seleccion(
    raiz: Path,
    ident: str,
    *,
    mo: Path,
    juego: Path,
    perfil: str,
    auxiliar: Path,
    broker: VfsExecutionBroker,
    grupo: RollbackComponents,
    aprobar: Callable[[SeleccionLectura], Awaitable[SeleccionLectura | None]] | None,
) -> SeleccionLectura:
    """Revalida la propuesta en memoria. El resultado no despacha, no materializa y no se reutiliza."""
    from sky_claw.local.mo2.wrye_bash_binding import _reservar_lectura

    if aprobar is None:
        raise ValueError("Falta la aprobación de la selección de WB315.")

    revision = Revision(
        raiz,
        ident,
        mo,
        juego,
        perfil,
        auxiliar,
        broker,
        AutoridadesLectura(grupo.lock_manager, grupo.snapshot_manager, grupo.journal),
    )
    estado, propuesta = await revision.iniciar()

    # La pregunta no retiene las reservas. Una respuesta anterior, aunque sea idéntica, no es de esta solicitud.
    if await aprobar(propuesta) is not propuesta:
        raise ValueError("Falta la aprobación de esta selección de WB315.")
    if await revision.contexto() != estado:
        raise ValueError("Cambió la autoridad del orden de carga.")

    async with (
        _reservar_lectura(estado, grupo) as (lease, orden),
        broker.prestamo_etapa6(construir=False),
    ):
        # La guardia de instancia puede abrir el servidor. Una aprobación tardía no debe reabrirlo.
        broker.exigir_vista_vigente_wb315(propuesta.turno)
        async with broker.hold_instance_ownership():
            await lease.assert_owned()
            await orden.assert_owned()
            actual, _ = await revision.revisar(propuesta)
            if await revision.contexto() != estado:
                raise ValueError("La selección aprobada ya no coincide con MO2, LOOT o WB315.")
            await lease.assert_owned()
            await orden.assert_owned()
            broker.assert_instance_owned()
            broker.exigir_vista_vigente_wb315(actual.turno)
    return actual


@dataclass(frozen=True, slots=True)
class Cotejo:
    """Resultado de un cálculo privado. No acredita la sesión actual ni promueve el ESP."""

    sha256: str
    informe_sha256: str
    registros: int
    maestros: int
    tablas: int


def _documentos(
    raiz: Path, ident: str, plan: Receta, respuesta: dict[str, Any], *, mo: Path
) -> tuple[Path, Proyeccion]:
    from sky_claw.local.mo2.wb315_externo import comprobar_auxiliar

    proyeccion = proyectar(raiz, ident, plan, respuesta, mo=mo)
    comprobar_auxiliar(raiz / "candidate/gpl/SkyClawWB315LL")
    if tx.inventory(raiz / "portable.json") != {"": _sha(proyeccion.portable)}:
        raise ValueError("Identidad de sesión divergente")
    return _path(raiz / "runs" / ident / "snapshot"), proyeccion


def comprobar_inicio(raiz: Path, ident: str, plan: Receta, respuesta: dict[str, Any], *, mo: Path) -> tx.Inventory:
    sitio, proyeccion = _documentos(raiz, ident, plan, respuesta, mo=mo)
    previo = tx.inventory(sitio)
    if previo != proyeccion.inventario:
        raise ValueError("Espacio de trabajo ajeno o con archivos preexistentes")
    return previo


def _escrituras(lista: auto.ListaCalculada, antes: tx.Inventory, despues: tx.Inventory) -> str:
    from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME

    salida = "out/" + BASHED_PATCH_NAME
    juego = "game/Data/" + BASHED_PATCH_NAME
    resto = despues.copy()
    resultado = resto.pop(salida, None)
    if not resultado or resultado != resto.pop(juego, None):
        raise ValueError("Los dos ESP privados no coinciden")
    copia._comprobar_local(lista, antes, resto)
    if not tx.run_inputs_unchanged(antes, resto) or "temp/engine-phase.log" in resto:
        raise ValueError("Cambios fuera de la lista de escrituras de WB315")
    return resultado


def cotejar(
    raiz: Path,
    ident: str,
    plan: Receta,
    respuesta: dict[str, Any],
    recibo: dict[str, Any],
    previo: tx.Inventory,
    *,
    mo: Path,
) -> Cotejo:
    """Releer las entradas y ambos ESP tras el cierre natural del Job."""
    from sky_claw.local.mo2.wb315_externo import tablas_verificables
    from sky_claw.local.mo2.wb315_job import exigir_salida
    from sky_claw.local.mo2.wrye_bash_contract import MERGER_SHA256, read_wrye_readonly_result
    from sky_claw.local.tools.plugin_semantic_compare import leer_estructura

    exigir_salida(recibo, ident)
    sitio, proyeccion = _documentos(raiz, ident, plan, respuesta, mo=mo)
    lista = plan.lista
    if not isinstance(lista, auto.ListaCalculada) or previo != proyeccion.inventario:
        raise ValueError("La solicitud autorizada y la vista actual difieren")
    despues = tx.inventory(sitio)
    huella = _escrituras(lista, previo, despues)
    entradas = proyeccion.archivos
    requisitos = tablas_verificables(lista.orden, plan.fuentes)
    esperado = {
        "engine": "v315",
        "run_id": ident,
        "profile": lista.perfil,
        "profile_fingerprint": plan.huella,
        "request_sha256": _sha(entradas["bridge-request.json"]),
        "view_sha256": _sha(entradas["vista.json"]),
        "merger_sha256": MERGER_SHA256,
        "patchers": ["LeveledListsPatcher"],
        "config": {
            "ListsMerger": {
                "sources": {str(f["plugin"]): f["tags"] for f in lista.fuentes},
                "remove_empty_sublists": False,
            }
        },
        "load_order": list(lista.activos),
        "inputs_sha256": {n: plan.fuentes[n.lower()].sha256 for n in lista.activos},
        "resources": requisitos,
    }
    datos, archivo = read_wrye_readonly_result(sitio)
    if any(not same_json(datos[k], v) for k, v in esperado.items()):
        raise ValueError("El resultado no corresponde a los datos, el motor o el orden elegido")
    informe = copia.exigir_escaneo(sitio, lista)
    actual = leer_estructura(archivo)
    copia.validar_estructura(actual, lista)
    if not comparar_plugins(lista.esperada, actual).equivalentes:
        raise ValueError("El parche difiere de la predicción")
    if tx.inventory(sitio) != despues:
        raise ValueError("Cambio durante el cotejo de los resultados")
    return Cotejo(huella, informe, len(actual.registros), len(actual.masters), len(requisitos))
