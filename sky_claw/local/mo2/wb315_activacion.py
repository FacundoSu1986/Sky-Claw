"""Activación independiente de una salida privada de WB315, sólo para el Panel.

El permiso queda en memoria y pertenece al cliente que pidió la relectura.
Nunca viaja por las herramientas del agente ni por el resultado del ritual.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sky_claw.app.db.journal import OperationStatus, TransactionStatus
from sky_claw.app.db.load_order_coordination import LoadOrderCoordination, LoadOrderTransaction
from sky_claw.app.db.locks import LockInfo, SnapshotTransactionLock
from sky_claw.app.orchestrator.preview.action_manifest import build_action_manifest
from sky_claw.app.orchestrator.preview.flight_report import build_flight_report
from sky_claw.local.mo2 import wb315_calculo_lectura as calculo
from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_inicio as inicio
from sky_claw.local.mo2 import wb315_primarios as primarios
from sky_claw.local.mo2 import wb315_respaldo as copias
from sky_claw.local.mo2 import wb315_salida as salida
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2.candado_de_mods import candado_de_mods, exigir_candado_propio
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import activar_wb315 as api
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa
from sky_claw.local.mo2.vfs_broker import VfsBrokerError
from sky_claw.local.mo2.wb315_externo import DiagnosticoIncompletoError
from sky_claw.local.mo2.wb315_posteriores import SalidaPosteriorError
from sky_claw.local.mo2.wrye_bash_contract import _path, same_json
from sky_claw.local.tools import etapa6_testigos as store
from sky_claw.local.tools import stage_readiness as dag
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME

if TYPE_CHECKING:
    from sky_claw.local.mo2.wb315_externo import _Muestra
    from sky_claw.local.mo2.wrye_bash_binding import PreparedWryeBackend

logger = logging.getLogger(__name__)
# El barrido genérico del journal no puede inventar el rollback de un envío a MO2.
AGENTE = "wb315-native-activation"
_PLAZO = 180.0
_SIN_RELEER = (
    "MO2 no confirmó el mismo orden y los mismos archivos que hay en el disco. "
    "Comprobá que siga abierto, pulsá F5 y esperá a que termine. "
    "Si un plugin nuevo aparece sin marcar, marcalo. Después volvé a comprobar."
)


def _causa(error: BaseException) -> str:
    """Tipo y código del sistema. El mensaje puede contener rutas privadas."""
    # El gestor de respaldos y el almacén de recibos envuelven el error de Windows.
    for origen in (error, error.__cause__):
        if isinstance(origen, OSError) and origen.errno is not None:
            return calculo.FalloPreparacion.desde(origen).causa
    return type(error).__name__


def _ahora() -> float:
    return time.monotonic()


def _ejecutable() -> Path:
    return Path(sys.executable)


@dataclass(frozen=True, slots=True, eq=False)
class VistaPrevia:
    copia: Path
    perfil: str
    corrida: str
    sha256: str
    destino: Path
    ultimo: str
    vence: float


@dataclass(frozen=True, slots=True)
class _Datos:
    perfil: Path
    foto: salida.Foto
    cambio: api.Cambio
    entradas: str
    contexto: str
    originales: str
    ultimo: str
    configuracion: str | None


@dataclass(frozen=True, slots=True)
class _Permiso:
    cliente: object
    vista: VistaPrevia
    datos: _Datos
    calculo: calculo.Confirmado

    def exigir(self) -> None:
        if _ahora() >= self.vista.vence:
            raise ValueError("Venció la vista previa. Volvé a verificar el parche.")
        if getattr(self.cliente, "has_socket_connection", False) is not True:
            raise ValueError("Se desconectó la ventana que revisó el parche.")


@dataclass(slots=True)
class _Custodia:
    lease: SnapshotTransactionLock
    orden: LoadOrderTransaction
    calculo: calculo.Confirmado
    backend: PreparedWryeBackend
    mods: LockInfo | None

    async def comprobar(self) -> None:
        await self.lease.assert_owned()
        await self.orden.assert_owned()
        await exigir_candado_propio(self.backend.lock_manager, self.backend.mods_dir, self.mods)
        if (
            self.backend.lectura is None
            or self.backend.lectura.ultimo is not self.calculo
            or self.backend.broker.quarantine_reason
        ):
            raise ValueError("La construcción o la instancia dejó de estar disponible.")
        self.calculo.trabajo.exigir_sesion()


@asynccontextmanager
async def _bajo_reserva(backend: PreparedWryeBackend, c: calculo.Confirmado) -> AsyncIterator[_Custodia]:
    from sky_claw.local.mo2.wrye_bash_binding import _lease_orden

    t = c.trabajo
    async with (
        candado_de_mods(backend.lock_manager, backend.mods_dir) as mods,
        _lease_orden(
            estado=t.estado, lock_manager=backend.lock_manager, snapshot_manager=backend.snapshot_manager, agente=AGENTE
        ) as lease,
        LoadOrderCoordination(state_root=t.estado) as coord,
        coord.transaccion(agent_id=AGENTE, snapshot_manager=backend.snapshot_manager) as orden,
    ):
        orden.acreditar_cierre()
        async with backend.broker.prestamo_etapa6(construir=False), backend.broker.hold_instance_ownership():
            custodia = _Custodia(lease, orden, c, backend, mods)
            await custodia.comprobar()
            yield custodia


def _datos(c: calculo.Confirmado, muestra: _Muestra, job_id: str) -> _Datos:
    t = c.trabajo
    r = t.revision
    copia = r.mo.parent
    if (
        t.estado != copia / "WB315/control/home/.sky_claw/state"
        or r.raiz != copia / "WB315/salida" / ("wb315-" + r.ident)
        or r.juego != copia / "Skyrim SE"
    ):
        raise ValueError("Se requiere la copia previamente preparada por el Panel de WB315.")
    # Reutiliza los pines de sesión, listas, puente y ejecutable del lanzador.
    # Sólo construye la especificación. Nunca abre un proceso.
    solicitud = inicio.Solicitud(str(copia), r.perfil, str(_ejecutable()), str(r.auxiliar))
    sesion = inicio.abrir(solicitud, "panel", manual=True).huella_sesion
    perfil = _path(r.mo / "profiles" / r.perfil)
    a = store.almacen_por_defecto()
    if a.ruta != salida.almacen_copia(r.mo).ruta or not a.disponible_wb315(salida.clave_de(perfil, r.juego)):
        raise ValueError("El almacén del perfil tiene una operación previa o ajena.")
    foto = dag.capturar_perfil(perfil)
    if salida.contiene_mod(foto):
        raise ValueError("El perfil ya nombra la salida.")
    destino = salida.exigir_destino(r.mo, r.juego)
    orden = primarios.capturar(perfil, r.juego).orden()
    configuracion, grupos = salida.configuracion_grupos(r.mo, r.perfil)
    salida.comprobar_plugins(orden, muestra.entradas, t.salida, grupos=grupos)
    informe = lab.read(t.pruebas / "report.json")
    esp = lab.digest(_path(t.salida))
    if esp != informe["result"]["sha256"] or lab.digest(t.pruebas / "report.json") != c.informe:
        raise ValueError("El ESP no coincide con el informe verificado.")
    posterior = {
        **muestra.respuesta,
        "archivos": {**muestra.respuesta["archivos"], BASHED_PATCH_NAME.lower(): str(destino)},
        "orden": {**muestra.respuesta["orden"], BASHED_PATCH_NAME.lower(): len(orden.activos)},
    }
    cambio = api.Cambio(
        job_id,
        muestra.lectura.vista,
        vista_activa.huella(r.mo, r.juego, posterior),
        esp,
        api.huella_listas(foto),
        sesion,
    )
    return _Datos(
        perfil,
        foto,
        cambio,
        salida.huella_entradas(muestra.entradas, perfil, r.juego),
        dag.huella_de_captura(foto, outputs_plugins=()),
        copias.autoridad(perfil),
        orden.orden[-1],
        configuracion,
    )


async def _comprobar_despacho(custodia: _Custodia, datos: _Datos, *, prever: bool) -> None:
    t = custodia.calculo.trabajo
    r = t.revision
    await custodia.comprobar()
    await r.broker.cambio_wb315(
        r.mo, r.perfil, list(t.seleccion.lectura.rutas), t.seleccion.turno, datos.cambio, prever=prever
    )
    await custodia.comprobar()


async def _comprobar_previa(custodia: _Custodia) -> _Datos:
    c, backend = custodia.calculo, custodia.backend
    t = c.trabajo
    r = t.revision
    await backend._destino(r.perfil)
    muestra = await calculo.verificar_muestra(c, custodia.comprobar)
    await backend._exigir_commit(c.transaccion, r.raiz / "runs" / r.ident, r.perfil)
    orden = r.broker.orden_lectura_wb315
    if orden is None or not orden.job_id:
        raise ValueError("LOOT no dejó un lanzamiento comprobable en la conexión original.")
    datos = await tx.fenced_io(_datos, c, muestra, orden.job_id)
    await _comprobar_despacho(custodia, datos, prever=True)
    if await r.id_transaccion_loot_vigente() != t.seleccion.tx_loot:
        raise ValueError("El orden de LOOT cambió durante la consulta.")
    await custodia.comprobar()
    return datos


def validacion(reserva: store.ReservaWB315, foto: salida.Foto) -> dict[str, Any]:
    return {
        **asdict(reserva),
        "success": True,
        "terminal_state": "confirmed",
        "perfil_posterior": api.huella_listas(foto),
    }


async def exigir_commit(journal: Any, reserva: store.ReservaWB315, foto: salida.Foto) -> None:
    ident = reserva.tx_activacion
    op = await journal.get_transaction(ident)
    filas = await journal.get_operations_by_transaction(ident)
    if (
        op is None
        or op.status is not TransactionStatus.COMMITTED
        or op.description != AGENTE
        or op.committed_at is None
        or op.rolled_back_at is not None
        or len(filas) != 2
        or any(
            f.status is not OperationStatus.COMPLETED
            or f.agent_id != AGENTE
            or not isinstance(f.metadata, dict)
            or f.metadata.get("ritual_id") != "wb315-activar-" + reserva.generacion
            for f in filas
        )
    ):
        raise ValueError("No hay un commit de activación verificable.")
    accion, informe = (f.metadata for f in filas)
    if (
        "kind" in accion
        or informe.get("kind") != "flight_report"
        or informe.get("degraded") is not False
        or informe.get("transaction_status") != "committed"
        or not accion.get("rollback_plan")
        or not same_json(accion.get("rollback_plan"), informe.get("rollback_plan"))
        or not same_json(accion.get("files_touched"), informe.get("files_touched"))
        or not same_json(informe.get("post_run_validation"), validacion(reserva, foto))
        or await journal.get_transaction(ident) != op
    ):
        raise ValueError("El informe de activación no acredita este perfil.")


async def acreditar_pase(
    journal: Any,
    mo: Path,
    juego: Path,
    perfil: Path,
    recibo: store.ReciboEtapa6,
    foto: salida.Foto,
    grupos: tuple[str, ...],
) -> str:
    """Extiende el guard de etapa 7 para el recibo del Panel. No acredita otras etapas."""
    from sky_claw.app.db.load_order_coordination import estado_reserva
    from sky_claw.local.mo2.wrye_bash_binding import exigir_commit_calculo

    r = recibo.wb315
    a = store.almacen_por_defecto()
    clave = salida.clave_de(perfil, juego)
    if r is None or recibo.captura is None or salida.almacen_copia(mo).ruta != a.ruta:
        raise ValueError("El recibo no corresponde a la copia.")

    async def sin_reserva() -> None:
        estado = await estado_reserva(state_root=a.ruta.parent)
        if estado.token is not None or estado.lease_vigente:
            raise ValueError("Hay una operación pendiente en el orden de carga.")

    await sin_reserva()
    cinco = await dag.evaluar_guard_etapa5(
        journal=journal, agent_id="loot-sorting-service", raiz=perfil, perfil=perfil, grupos_synthesis=grupos
    )
    if cinco.estado is not dag.StageReadinessState.COMMITTED_FRESH or cinco.tx_id != r.tx_loot:
        raise ValueError("Se requiere el mismo sort de LOOT.")
    run = mo.parent / "WB315/salida" / ("wb315-" + r.corrida) / "runs" / r.corrida
    await exigir_commit_calculo(journal, r.tx_calculo, run, perfil.name, data_root=None)
    await exigir_commit(journal, r, recibo.captura)
    await dag.exigir_mismo_sort_wb315(journal, perfil, r.tx_loot, r.contexto_loot)
    await sin_reserva()
    if await tx.fenced_io(a.leer_recibo, clave) != recibo or await tx.fenced_io(dag.capturar_perfil, perfil) != foto:
        raise ValueError("El perfil cambió durante la comprobación de la activación.")
    return cinco.estado.value


async def _comprobar_posterior(
    custodia: _Custodia, reserva: store.ReservaWB315, datos: _Datos
) -> tuple[salida.Foto, salida.VistaPublicada]:
    t = custodia.calculo.trabajo
    r = t.revision
    foto = await tx.fenced_io(dag.capturar_perfil, datos.perfil)
    vista = await tx.fenced_io(salida.inspeccionar, r.mo, r.juego, datos.perfil, reserva, foto)
    configuracion, _ = await tx.fenced_io(salida.configuracion_grupos, r.mo, r.perfil)
    if configuracion != datos.configuracion:
        raise ValueError("La configuración de grupos cambió durante la activación.")
    vivo = await r.broker.consultar_vista_wb315(r.mo, r.perfil, list(vista.rutas))
    if (
        vivo != (t.seleccion.turno, datos.cambio.despues)
        or vista_activa.huella(r.mo, r.juego, vista.respuesta) != datos.cambio.despues
        or await tx.fenced_io(dag.capturar_perfil, datos.perfil) != foto
    ):
        raise ValueError("MO2 no confirmó el orden, la publicación y el proveedor esperados.")
    await dag.exigir_mismo_sort_wb315(r.grupo.journal, datos.perfil, reserva.tx_loot, reserva.contexto_loot)
    await custodia.comprobar()
    return foto, vista


@dataclass(slots=True)
class _Operacion:
    custodia: _Custodia
    permiso: _Permiso
    tx_id: int | None = None
    enviada: bool = False
    restaurada: bool = False
    causa: str | None = None

    async def ejecutar(self) -> dict[str, Any]:
        c = self.custodia
        t = c.calculo.trabajo
        r = t.revision
        datos = self.permiso.datos
        journal = r.grupo.journal
        generacion = store.nueva_generacion()
        a = store.almacen_por_defecto()
        clave = salida.clave_de(datos.perfil, r.juego)
        alta = copias.Alta(self.permiso.vista.destino, datos.cambio.esp)
        self.permiso.exigir()
        await c.comprobar()
        ident = await journal.begin_transaction(description=AGENTE, agent_id=AGENTE)
        self.tx_id = ident
        if type(ident) is not int or ident <= c.calculo.transaccion:
            raise ValueError("No se pudo abrir una activación posterior al cálculo.")
        respaldo = None
        reserva = None
        try:
            respaldo = await copias.guardar(datos.perfil, r.grupo.snapshot_manager, generacion, ident)
            reserva = store.ReservaWB315(
                generacion,
                r.ident,
                t.seleccion.tx_loot,
                c.calculo.transaccion,
                ident,
                datos.cambio.esp,
                c.calculo.informe,
                datos.contexto,
                datos.entradas,
                respaldo.huella,
            )
            manifiesto = build_action_manifest(
                ritual_id="wb315-activar-" + generacion,
                tool="Wrye Bash",
                tool_version="315",
                target_files=respaldo.destinos,
                snapshots=respaldo.archivos,
                summary=f"Activar el parche privado {r.ident}. LOOT {reserva.tx_loot}, cálculo {reserva.tx_calculo}. Respaldo {respaldo.huella}.",
            )
            await c.comprobar()
            await journal.persist_action_manifest(manifiesto, agent_id=AGENTE, transaction_id=ident)
            # La pregunta y los snapshots ya cedieron el loop. No confiar en
            # ninguno de esos dos momentos como última observación.
            if await _comprobar_previa(c) != datos:
                raise ValueError("La instancia cambió durante el respaldo.")
            self.permiso.exigir()
            c.orden.iniciar_mutacion()
            if not await tx.fenced_io(a.reservar_wb315, clave, reserva):
                raise ValueError("Otro escritor ocupó el slot del recibo.")
            await c.comprobar()
            await tx.fenced_io(respaldo.comprobar)
            await tx.fenced_io(salida.exigir_destino, r.mo, r.juego)
            await c.comprobar()
            await tx.fenced_io(alta.crear)
            await c.comprobar()
            await tx.fenced_io(alta.copiar, t.salida)
            await c.comprobar()
            await tx.fenced_io(salida.exigir_destino, r.mo, r.juego, publicado=reserva.sha256_salida)
            await tx.fenced_io(respaldo.comprobar)
            if await tx.fenced_io(a.pendiente_wb315, clave) != reserva:
                raise ValueError("Cambió la generación de activación.")
            await dag.exigir_mismo_sort_wb315(journal, datos.perfil, reserva.tx_loot, datos.contexto)
            await tx.fenced_io(salida.revalidar_origen, r.mo, r.juego, datos.perfil, reserva)
            configuracion, _ = await tx.fenced_io(salida.configuracion_grupos, r.mo, r.perfil)
            if configuracion != datos.configuracion:
                raise ValueError("Cambió la configuración de grupos tras la aprobación.")
            await c.comprobar()
            self.permiso.exigir()
            self.enviada = True
            await _comprobar_despacho(c, datos, prever=False)
            foto, vista = await _comprobar_posterior(c, reserva, datos)
            await tx.fenced_io(respaldo.comprobar, publicada=vista)
            vuelo = build_flight_report(
                manifest=manifiesto, transaction_status="committed", post_run_validation=validacion(reserva, foto)
            )
            await c.comprobar()
            await journal.persist_flight_report(vuelo, agent_id=AGENTE, transaction_id=ident)
            # El journal cedió el loop. El control que sólo cubre las tres listas no ve
            # un cambio en los demás archivos respaldados, ni antes ni después del commit.
            await tx.fenced_io(respaldo.comprobar, publicada=vista)
            await c.comprobar()
            await journal.commit_transaction(ident)
            await exigir_commit(journal, reserva, foto)
            final, vista = await _comprobar_posterior(c, reserva, datos)
            if final != foto:
                raise ValueError("Cambiaron las listas durante el commit.")
            await tx.fenced_io(respaldo.comprobar, publicada=vista)
            await c.comprobar()
            # Desde aquí el cambio de MO2 está concluido y respaldado por el
            # journal. Una interrupción del CAS sólo admite reconciliar ese commit.
            c.orden.acreditar_cierre()
            if not await tx.fenced_io(a.confirmar_wb315, clave, reserva, foto):
                raise ValueError("La generación del recibo no corresponde a esta activación.")
            await c.comprobar()
            recibo = await tx.fenced_io(a.leer_recibo, clave)
            if recibo is None or recibo.wb315 != reserva or recibo.captura != foto:
                raise ValueError("No se pudo releer el recibo de la operación.")
            return {
                "success": True,
                "message": "Bashed Patch activado y verificado en la copia.",
                "tx_id": ident,
                "run_id": r.ident,
                "sha256": recibo.sha256_salida,
                "perfil": r.perfil,
                "patch_active": True,
            }
        except (Exception, asyncio.CancelledError) as original:
            # Un fallo al restaurar reemplaza a esta excepción antes de llegar al registro.
            self.causa = _causa(original)
            if not self.enviada:
                await c.comprobar()
                if respaldo is not None:
                    await tx.fenced_io(respaldo.comprobar)
                if reserva is not None:
                    pendiente = await tx.fenced_io(a.pendiente_wb315, clave)
                    if pendiente != reserva and not await tx.fenced_io(a.disponible_wb315, clave):
                        raise ValueError("Otro escritor cambió la reserva de activación.") from None
                    if alta.directorio is not None and pendiente != reserva:
                        raise ValueError("Falta la reserva para deshacer el alta.") from None
                    await c.comprobar()
                    await tx.fenced_io(alta.deshacer)
                    await tx.fenced_io(salida.exigir_destino, r.mo, r.juego)
                    if await tx.fenced_io(copias.autoridad, datos.perfil) != datos.originales:
                        raise ValueError("No se comprobó la restauración del perfil.") from None
                await c.comprobar()
                await journal.mark_transaction_rolled_back(ident)
                op = await journal.get_transaction(ident)
                if op is None or op.status is not TransactionStatus.ROLLED_BACK:
                    raise ValueError("Falta el rollback durable.") from None
                if reserva is not None and pendiente is not None:
                    await c.comprobar()
                    if not await tx.fenced_io(a.cancelar_wb315, clave, reserva):
                        raise ValueError("Conflicto al restaurar el slot del recibo.") from None
                if not await tx.fenced_io(a.disponible_wb315, clave):
                    raise ValueError("El recibo no volvió al estado previo.") from None
                await c.comprobar()
                c.orden.acreditar_cierre()
                self.restaurada = True
            raise


async def _confirmar_en_mo2(broker: Any, mo: Path, juego: Path, vista: salida.VistaPublicada) -> int:
    """El puente contesta igual si MO2 no releyó el disco que si no puede responder. El remedio es el mismo."""
    try:
        turno, huella = await broker.consultar_vista_wb315(mo, vista.respuesta["perfil"], list(vista.rutas))
    except VfsBrokerError as exc:
        raise SalidaPosteriorError(_SIN_RELEER) from exc
    if huella != vista_activa.huella(mo, juego, vista.respuesta):
        raise SalidaPosteriorError(_SIN_RELEER)
    return int(turno)


def _rechazo(mensaje: str, *, pendiente: bool = False) -> dict[str, Any]:
    return {
        "success": False,
        "reason": "Stage6RecuperacionPendiente" if pendiente else "Stage6ActivacionRechazada",
        "message": mensaje,
        "recuperacion_pendiente": pendiente,
    }


class ActivacionWB315:
    """Coordinador por sesión. El servicio de herramientas nunca recibe esta capacidad."""

    def __init__(self, backend: PreparedWryeBackend) -> None:
        self._backend = backend
        self._pendiente: _Permiso | None = None
        self._en_curso = False

    async def consultar(self) -> dict[str, Any]:
        """Reintento idempotente, también tras reiniciar. No depende de la memoria del proceso anterior."""
        from sky_claw.local.mo2.wb315_contrato_lectura import _exigir_contexto
        from sky_claw.local.mo2.wrye_bash_binding import _lease_orden

        b = self._backend
        if self._en_curso or b.lectura is None or b.broker.quarantine_reason:
            return _rechazo("La sesión no está disponible para verificar el parche.")
        self._en_curso = True
        try:
            mo, juego, nombre = b.data_root, b.game_path, b.selected_profile
            lectura = b.lectura
            if (
                mo != b.install_root
                or b.mods_dir != salida.destino(mo).parent.parent
                or b.audit_case != "build"
                or lectura.destino != mo.parent / "WB315/salida"
                or b.broker.perfil_lectura_wb315 != nombre
            ):
                raise ValueError("La instancia no corresponde a esta sesión.")
            estado = await tx.fenced_io(
                _exigir_contexto,
                lectura.destino,
                mo,
                juego,
                lectura.auxiliar,
                b.broker,
                b._autoridades(),
                existente=True,
            )
            almacen = store.almacen_por_defecto()
            perfil = _path(mo / "profiles" / nombre)
            clave = salida.clave_de(perfil, juego)
            if salida.almacen_copia(mo).ruta != almacen.ruta:
                raise ValueError("El almacén no pertenece a la copia.")
            async with (
                candado_de_mods(b.lock_manager, b.mods_dir),
                _lease_orden(
                    estado=estado, lock_manager=b.lock_manager, snapshot_manager=b.snapshot_manager, agente=AGENTE
                ) as lease,
                b.broker.prestamo_etapa6(construir=False),
                b.broker.hold_instance_ownership(),
            ):
                recibo = await tx.fenced_io(almacen.leer_recibo, clave)
                if recibo is None or recibo.wb315 is None or recibo.captura is None:
                    return _rechazo("No hay una activación confirmada en esta copia.")
                r = recibo.wb315
                await lease.assert_owned()
                solicitud = inicio.Solicitud(str(mo.parent), nombre, str(_ejecutable()), str(lectura.auxiliar))
                await tx.fenced_io(inicio.abrir, solicitud, "panel", manual=True)
                actual = await tx.fenced_io(dag.capturar_perfil, perfil)
                vista = await tx.fenced_io(salida.inspeccionar, mo, juego, perfil, r, recibo.captura, actual=actual)
                turno = await _confirmar_en_mo2(b.broker, mo, juego, vista)
                _, grupos = await tx.fenced_io(salida.configuracion_grupos, mo, nombre)
                cinco = await acreditar_pase(b.journal, mo, juego, perfil, recibo, actual, grupos)
                await lease.assert_owned()
                b.broker.assert_instance_owned()
                b.broker.exigir_vista_vigente_wb315(turno)
                return {
                    "success": True,
                    "message": "MO2 confirma el parche activo en la copia.",
                    "patch_active": True,
                    "run_id": r.corrida,
                    "perfil": nombre,
                    "sha256": r.sha256_salida,
                    "etapa5": cinco,
                    "tx_loot": r.tx_loot,
                    "tx_calculo": r.tx_calculo,
                    "tx_activacion": r.tx_activacion,
                    "generacion": r.generacion,
                    "ganador": str(salida.destino(mo)),
                    "salidas": list(vista.salidas.activas),
                    "pendientes": list(vista.salidas.pendientes),
                }
        except Exception as exc:
            logger.warning(
                "No se pudo acreditar la publicación de WB315 (%s)",
                type(exc).__name__,
                extra={"pipeline_stage": 6, "tx_id": None},
            )
            return _rechazo(
                str(exc)
                if isinstance(exc, DiagnosticoIncompletoError)
                else "No se pudo comprobar el parche en MO2. Revisá la sesión, el orden y el recibo."
            )
        finally:
            self._en_curso = False

    async def prever(self, corrida: str, cliente: object) -> VistaPrevia:
        b = self._backend
        lectura = b.lectura
        if (
            self._en_curso
            or cliente is None
            or lectura is None
            or lectura.ultimo is None
            or lectura.ultimo.trabajo.revision.ident != corrida
            or lectura.verificado_por is not cliente
        ):
            raise ValueError("Verificá primero el cálculo desde esta misma ventana.")
        self._en_curso = True
        self._pendiente = None
        lectura.verificado_por = None
        c = lectura.ultimo
        try:
            async with _bajo_reserva(b, c) as custodia:
                datos = await _comprobar_previa(custodia)
            r = c.trabajo.revision
            vista = VistaPrevia(
                r.mo.parent, r.perfil, corrida, datos.cambio.esp, salida.destino(r.mo), datos.ultimo, _ahora() + _PLAZO
            )
            self._pendiente = _Permiso(cliente, vista, datos, c)
            return vista
        finally:
            self._en_curso = False

    async def responder(self, vista: VistaPrevia, cliente: object, decision: object) -> dict[str, Any]:
        # Sin await entre comprobar y consumir. No hay token reutilizable en el navegador.
        permiso = self._pendiente
        if permiso is None or self._en_curso or permiso.vista is not vista or permiso.cliente is not cliente:
            return _rechazo("Esta confirmación no pertenece a la ventana o ya se consumió.")
        self._pendiente = None
        if decision is not True:
            return _rechazo("Activación cancelada. El parche privado sigue inactivo.")
        self._en_curso = True
        operacion = None
        try:
            permiso.exigir()
            async with _bajo_reserva(self._backend, permiso.calculo) as custodia:
                if await _comprobar_previa(custodia) != permiso.datos:
                    raise ValueError("Cambiaron las entradas de la pregunta.")
                operacion = _Operacion(custodia, permiso)
                resultado = await operacion.ejecutar()
            return resultado
        except (Exception, asyncio.CancelledError) as exc:
            # Una única emisión correlacionada. Nunca registrar la excepción con rutas privadas.
            ident = operacion.tx_id if operacion else None
            pendiente = bool(ident and operacion and not operacion.restaurada)
            final = _causa(exc)
            causa = operacion.causa if operacion and operacion.causa else final
            sin_restaurar = bool(operacion and operacion.causa and not operacion.enviada and not operacion.restaurada)
            logger.error(
                "Activación WB315 interrumpida (%s). Fallo posterior al restaurar o cerrar: %s. "
                "Reconciliación pendiente=%s.",
                causa,
                final if sin_restaurar or final != causa else "ninguno",
                pendiente,
                extra={"pipeline_stage": 6, "tx_id": ident},
            )
            if isinstance(exc, asyncio.CancelledError):
                raise
            if pendiente:
                mensaje = "Conservá la copia y el respaldo. Hace falta reconciliar la activación."
            elif causa == "OSError:ENOSPC":
                mensaje = "No hay espacio suficiente en la unidad. Liberá espacio y volvé a verificar el parche."
            else:
                mensaje = "Activación detenida. Volvé a verificar el parche y el orden de LOOT."
            respuesta = _rechazo(mensaje, pendiente=pendiente)
            respuesta.update(tx_id=ident, rollback_verified=bool(operacion and operacion.restaurada))
            return respuesta
        finally:
            self._en_curso = False
