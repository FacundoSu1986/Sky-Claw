"""Reconciliar en frío exclusivamente el último CAS de una activación cerrada.

No arranca MO2 ni WB. No libera reservas anteriores, restaura listas ni
reclama un ESP por su nombre. Las tres operaciones deben estar confirmadas.
"""

from __future__ import annotations

from sky_claw.app.db.load_order_coordination import estado_reserva
from sky_claw.app.orchestrator.rollback_factory import create_rollback_components
from sky_claw.config import SystemPaths
from sky_claw.local.mo2 import wb315_activacion as act
from sky_claw.local.mo2 import wb315_inicio as inicio
from sky_claw.local.mo2 import wb315_respaldo as respaldo
from sky_claw.local.mo2 import wb315_salida as salida
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2.candado_de_mods import candado_de_mods, exigir_candado_propio
from sky_claw.local.mo2.wrye_bash_binding import _reservar_lectura, exigir_commit_calculo
from sky_claw.local.mo2.wrye_bash_contract import _path
from sky_claw.local.tools import stage_readiness as dag


async def reconciliar(s: inicio.Solicitud) -> str:
    d = (await tx.fenced_io(inicio.comprobar_sesion, s, reconciliar=True)).datos
    mo = d.mo2_root
    estado = _path(d.controller / "home/.sky_claw/state")
    almacen = salida.almacen_copia(mo)
    snapshots = _path(d.controller / ".skyclaw_backups/snapshots")
    coordinacion = SystemPaths.lock_state_dir()
    if (
        SystemPaths.runtime_state_dir() != estado
        or coordinacion != estado / "locks"
        or not snapshots.is_dir()
        or any(not _path(coordinacion / n).is_file() for n in ("journal.db", "locks.db"))
    ):
        raise ValueError("Falta el estado original de la sesión privada.")
    perfil = _path(mo / "profiles" / s.perfil)
    clave = salida.clave_de(perfil, d.skyrim_path)
    previo = await estado_reserva(state_root=estado)
    if previo.token is not None or previo.lease_vigente:
        raise ValueError(
            "Hay otra operación de esta copia en curso o quedó cortada. Esperá unos minutos y volvé a intentar. Si sigue "
            "igual, conservá esta copia para revisión y usá otra."
        )
    g = create_rollback_components(coordinacion, snapshot_dir=snapshots)
    async with g.journal as journal:
        try:
            await g.lock_manager.initialize()
            mods_dir = salida.destino(mo).parent.parent
            async with (
                candado_de_mods(g.lock_manager, mods_dir) as mods,
                _reservar_lectura(estado, g) as (lease, orden),
            ):
                pendiente = await tx.fenced_io(almacen.pendiente_wb315, clave)
                recibo = await tx.fenced_io(almacen.leer_recibo, clave)
                reserva = pendiente if pendiente else recibo.wb315 if recibo else None
                if reserva is None:
                    raise ValueError("No hay una activación propia que reconciliar.")
                actual = await tx.fenced_io(dag.capturar_perfil, perfil)
                # Lo pendiente sólo se publica sobre la foto de su commit. Un recibo ya confirmado
                # conserva la suya aunque el perfil haya sumado salidas de las etapas siguientes.
                foto = actual if pendiente else recibo.captura if recibo else None
                if foto is None:
                    raise ValueError("El recibo no conserva la foto de su activación.")
                run = mo.parent / "WB315/salida" / ("wb315-" + reserva.corrida) / "runs" / reserva.corrida
                await exigir_commit_calculo(journal, reserva.tx_calculo, run, s.perfil, data_root=None)
                await act.exigir_commit(journal, reserva, foto)
                if pendiente is not None:
                    await tx.fenced_io(respaldo.revalidar, perfil, reserva, snapshots)
                await tx.fenced_io(inicio.comprobar_sesion, s, reconciliar=True)
                await tx.fenced_io(salida.inspeccionar, mo, d.skyrim_path, perfil, reserva, foto, actual=actual)
                await dag.exigir_mismo_sort_wb315(journal, perfil, reserva.tx_loot, reserva.contexto_loot)
                await lease.assert_owned()
                await orden.assert_owned()
                await exigir_candado_propio(g.lock_manager, mods_dir, mods)
                if pendiente is not None and not await tx.fenced_io(almacen.confirmar_wb315, clave, reserva, foto):
                    raise ValueError("Otra operación cambió el recibo.")
                final = await tx.fenced_io(almacen.leer_recibo, clave)
                if (
                    final is None
                    or final.wb315 != reserva
                    or final.captura != foto
                    or await tx.fenced_io(dag.capturar_perfil, perfil) != actual
                ):
                    raise ValueError("No se pudo confirmar el recibo de activación.")
                return reserva.corrida
        finally:
            await g.lock_manager.close()
