"""El candado de un Sky-Claw que murió no frena la recuperación del arranque (rig 2026-12-27, caso C5).

El candado vence recién a los diez minutos. Reabrir Sky-Claw antes de eso hacía que el arranque se leyera a sí mismo
como «ritual en curso» y salteara la recuperación, que corre una sola vez: el mod de BodySlide quedaba sin reponer y
sin aviso. La propiedad:

    *un candado cuyo dueño está PROBADAMENTE muerto lo suelta solo la recuperación que trae sus propias pruebas*.

Los dos bordes que la sostienen: sin prueba (dueño vivo, versión anterior que no dejó identidad) el candado se respeta
hasta que vence; y un barrido que no prueba nada más que el candado (los ``.rollback-*`` de Pandora, DynDOLOD…) no lo
suelta nunca, porque la herramienta puede seguir escribiendo aunque Sky-Claw haya muerto.
"""

from __future__ import annotations

import ast
import os
import pathlib
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from typing import Any

import psutil
import pytest

from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager
from sky_claw.app.db.locks import DistributedLockManager, LockAcquisitionError, LockInfo
from sky_claw.local.tools import bodyslide_operador as bo
from sky_claw.local.tools import rollback_reconciler as rr
from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal, Veredicto
from sky_claw.local.tools.output_targets import BODYSLIDE_MESHES_RESOURCE_ID as RECURSO
from tests.test_bodyslide_publicacion import MAQUINA, RUN_ID, _duenio_muerto, _target, almacen, mods, pub  # noqa: F401

RAIZ = pathlib.Path(__file__).resolve().parents[1]

#: Un Sky-Claw que toma el candado con el TTL real (diez minutos) y muere sin soltarlo.
_MUERE_CON_EL_CANDADO = """
import asyncio, os, sys
from sky_claw.app.db.locks import DistributedLockManager

async def main():
    gestor = DistributedLockManager(sys.argv[1])
    await gestor.initialize()
    await gestor.acquire_lock(sys.argv[2], "bodyslide-tool")
    os._exit(0)

asyncio.run(main())
"""

#: El esquema y la toma tal como los escribe una versión anterior a este cambio.
_ESQUEMA_ANTERIOR = """
CREATE TABLE IF NOT EXISTS resource_locks (
    resource_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, acquired_at REAL NOT NULL, expires_at REAL NOT NULL
);
"""
_TOMA_ANTERIOR = """
INSERT INTO resource_locks (resource_id, agent_id, acquired_at, expires_at) VALUES (?, ?, ?, ?)
ON CONFLICT(resource_id) DO UPDATE SET
    agent_id = excluded.agent_id, acquired_at = excluded.acquired_at, expires_at = excluded.expires_at
"""


@pytest.fixture
def base(tmp_path: pathlib.Path) -> pathlib.Path:
    return tmp_path / "locks.db"


def _gestor(base: pathlib.Path, **extra: Any) -> DistributedLockManager:
    return DistributedLockManager(base, max_retries=1, backoff_base=0.01, backoff_max=0.02, **extra)


@pytest.fixture(params=[False, True], ids=["conexion_propia", "lifecycle"])
async def gestor(base: pathlib.Path, request: pytest.FixtureRequest) -> Any:
    lifecycle = DatabaseLifecycleManager() if request.param else None
    manager = _gestor(base, lifecycle=lifecycle)
    try:
        await manager.initialize()
        yield manager
    finally:
        await manager.close()
        if lifecycle is not None:
            await lifecycle.shutdown_all()


def _morir_con_el_candado(base: pathlib.Path, recurso: str = RECURSO) -> None:
    entorno = {**os.environ, "SKYCLAW_ISOLATED": "1", "PYTHONPATH": str(RAIZ)}
    hijo = subprocess.run(  # noqa: S603 - argv fijo, sin shell
        [sys.executable, "-c", _MUERE_CON_EL_CANDADO, str(base), recurso],
        capture_output=True,
        text=True,
        env=entorno,
        timeout=60,
        check=False,
    )
    assert hijo.returncode == 0, hijo.stderr[-2000:]


async def _barrer(gestor: DistributedLockManager, *, con_pruebas_propias: bool) -> tuple[bool, list[str]]:
    corrio = False
    acc = rr._Acumulador()

    async def _accion() -> None:
        nonlocal corrio
        corrio = True

    await rr._bajo_el_lock_del_ritual(
        nombre="prueba",
        resource_id=RECURSO,
        lock_manager=gestor,
        acc=acc,
        accion=_accion,
        con_pruebas_propias=con_pruebas_propias,
    )
    return corrio, acc.omitidos


# --------------------------------------------------------------------------- quién tomó el candado


async def test_la_lease_dice_que_proceso_la_tomo(gestor: DistributedLockManager) -> None:
    await gestor.acquire_lock(RECURSO, "bodyslide-tool")
    info = await gestor.get_lock_info(RECURSO)
    assert info is not None
    assert info.dueno == (os.getpid(), psutil.Process().create_time())
    assert info.de_un_proceso_muerto is False


async def test_la_lease_de_un_proceso_que_murio_se_reconoce_y_sigue_excluyendo(
    gestor: DistributedLockManager, base: pathlib.Path
) -> None:
    """Reconocerla no la vuelve tomable: una corrida nueva sigue esperando al vencimiento, como siempre."""
    _morir_con_el_candado(base)
    info = await gestor.get_lock_info(RECURSO)
    assert info is not None and not info.is_expired
    assert info.de_un_proceso_muerto is True
    # Una operación ordinaria de otro proceso carece de la autoridad del barrido.
    assert not await gestor.renew_lock(RECURSO, info.agent_id, acquired_at=info.acquired_at)
    assert not await gestor.release_lock(RECURSO, info.agent_id, acquired_at=info.acquired_at)
    with pytest.raises(LockAcquisitionError):
        await gestor.acquire_lock(RECURSO, "bodyslide-tool")


async def test_una_version_anterior_que_retoma_el_candado_no_hereda_al_muerto(
    gestor: DistributedLockManager, base: pathlib.Path
) -> None:
    """La versión anterior actualiza la fila sin tocar las columnas nuevas. Si la identidad vieja quedara pegada, un
    Sky-Claw VIVO de esa versión pasaría por muerto y se le sacaría el candado en plena construcción."""
    _morir_con_el_candado(base)
    ahora = time.time()
    with closing(sqlite3.connect(base)) as conexion:
        conexion.execute(_TOMA_ANTERIOR, (RECURSO, "bodyslide-tool", ahora, ahora + 600))
        conexion.commit()
    info = await gestor.get_lock_info(RECURSO)
    assert info is not None and info.acquired_at == ahora
    assert info.dueno is None
    assert info.de_un_proceso_muerto is False
    assert await _barrer(gestor, con_pruebas_propias=True) == (False, ["prueba"])


def _vencer(base: pathlib.Path, token: float) -> None:
    # El token puede ir por delante del vencimiento tras un retroceso del reloj.
    with closing(sqlite3.connect(base)) as conexion:
        cambio = conexion.execute(
            "UPDATE resource_locks SET expires_at=? WHERE resource_id=? AND acquired_at=?", (token - 1, RECURSO, token)
        )
        assert cambio.rowcount == 1
        conexion.commit()


def _retomar_con_la_version_anterior(base: pathlib.Path, token: float) -> None:
    with closing(sqlite3.connect(base)) as conexion:
        cambio = conexion.execute(
            _TOMA_ANTERIOR + " WHERE resource_locks.expires_at < ?",
            (RECURSO, "bodyslide-tool", token, token + 600, token),
        )
        assert cambio.rowcount == 1
        conexion.commit()


@pytest.mark.parametrize("sucesor", ["anterior", "anterior_durante_el_barrido", "actual_durante_el_barrido"])
async def test_una_retoma_con_el_mismo_token_queda_a_salvo_del_barrido(
    gestor: DistributedLockManager, base: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sucesor: str
) -> None:
    """El dueño puede cambiar antes de leer la fila o entre la lectura del muerto y su DELETE."""
    _morir_con_el_candado(base)
    leer = gestor.get_lock_info
    muerto = await leer(RECURSO)
    assert muerto is not None and muerto.de_un_proceso_muerto
    token = muerto.acquired_at
    monkeypatch.setattr("sky_claw.app.db.locks.time.time", lambda: token)
    actual = sucesor == "actual_durante_el_barrido"

    async def retomar() -> None:
        _vencer(base, token)
        if actual:
            nueva = await gestor.acquire_lock(RECURSO, "bodyslide-tool")
            assert nueva.acquired_at == token
        else:
            _retomar_con_la_version_anterior(base, token)

    if sucesor == "anterior":
        await retomar()
    else:

        async def leer_y_relevar(recurso: str) -> LockInfo | None:
            previa = await leer(recurso)
            await retomar()
            return previa

        monkeypatch.setattr(gestor, "get_lock_info", leer_y_relevar)

    assert await _barrer(gestor, con_pruebas_propias=True) == (False, ["prueba"])
    resultado = await leer(RECURSO)
    assert resultado is not None and resultado.acquired_at == token and not resultado.de_un_proceso_muerto
    assert resultado.dueno == ((os.getpid(), psutil.Process().create_time()) if actual else None)
    if actual:
        assert await gestor.renew_lock(RECURSO, "bodyslide-tool", acquired_at=token)
        assert await gestor.release_lock(RECURSO, "bodyslide-tool", acquired_at=token)


async def test_el_barrido_no_puede_soltar_un_proceso_vivo_ni_confundir_un_pid_reutilizado(
    gestor: DistributedLockManager,
) -> None:
    lease = await gestor.acquire_lock(RECURSO, "bodyslide-tool")
    pid, inicio = os.getpid(), psutil.Process().create_time()
    for observado in ((pid, inicio), (pid, inicio - 1)):
        assert not await gestor.release_lock(
            RECURSO, lease.agent_id, acquired_at=lease.acquired_at, dueno_muerto=observado
        )
    assert await gestor.renew_lock(RECURSO, lease.agent_id, acquired_at=lease.acquired_at)
    info = await gestor.get_lock_info(RECURSO)
    assert info is not None and info.dueno == (pid, inicio)


async def test_si_no_se_lee_el_nacimiento_solo_el_propio_titular_renueva_y_suelta(
    gestor: DistributedLockManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sky_claw.app.db.locks.identidad_del_proceso_actual", lambda: (os.getpid(), None))
    lease = await gestor.acquire_lock(RECURSO, "bodyslide-tool")
    assert await _barrer(gestor, con_pruebas_propias=True) == (False, ["prueba"])
    assert await gestor.renew_lock(RECURSO, lease.agent_id, acquired_at=lease.acquired_at)
    assert await gestor.release_lock(RECURSO, lease.agent_id, acquired_at=lease.acquired_at)


async def test_un_titular_atrasado_no_renueva_ni_suelta_la_retoma_anterior_con_token_identico(
    gestor: DistributedLockManager, base: pathlib.Path
) -> None:
    lease = await gestor.acquire_lock(RECURSO, "bodyslide-tool")
    token = lease.acquired_at
    _vencer(base, token)
    _retomar_con_la_version_anterior(base, token)
    assert not await gestor.renew_lock(RECURSO, "bodyslide-tool", ttl=20, acquired_at=token)
    assert not await gestor.release_lock(RECURSO, "bodyslide-tool", acquired_at=token)
    info = await gestor.get_lock_info(RECURSO)
    assert info is not None and info.dueno is None and info.expires_at == token + 600


@pytest.mark.parametrize("con_lifecycle", [False, True], ids=["conexion_propia", "lifecycle"])
async def test_una_base_anterior_se_actualiza_sin_perder_sus_candados(base: pathlib.Path, con_lifecycle: bool) -> None:
    vence = time.time() + 600
    with closing(sqlite3.connect(base)) as conexion:
        conexion.executescript(_ESQUEMA_ANTERIOR)
        conexion.execute(_TOMA_ANTERIOR, ("ajeno", "otro", 1.0, vence))
        conexion.commit()
    for _ in range(2):  # la segunda apertura prueba que actualizar es idempotente
        lifecycle = DatabaseLifecycleManager() if con_lifecycle else None
        manager = _gestor(base, lifecycle=lifecycle) if con_lifecycle else _gestor(base)
        await manager.initialize()
        try:
            previo = await manager.get_lock_info("ajeno")
            assert previo is not None and (previo.agent_id, previo.expires_at) == ("otro", vence)
            assert previo.dueno is None and previo.de_un_proceso_muerto is False
            lease = await manager.acquire_lock(RECURSO, "bodyslide-tool")
            propio = await manager.get_lock_info(RECURSO)
            assert propio is not None and propio.dueno is not None and propio.dueno[0] == os.getpid()
            assert await manager.release_lock(RECURSO, "bodyslide-tool", acquired_at=lease.acquired_at)
        finally:
            await manager.close()
            if lifecycle is not None:
                await lifecycle.shutdown_all()


# --------------------------------------------------------------------------- quién lo suelta


async def test_una_recuperacion_con_pruebas_propias_no_espera_al_vencimiento(
    gestor: DistributedLockManager, base: pathlib.Path
) -> None:
    _morir_con_el_candado(base)
    assert await _barrer(gestor, con_pruebas_propias=True) == (True, [])
    assert await gestor.get_lock_info(RECURSO) is None, "y queda libre para construir"


async def test_un_barrido_sin_pruebas_propias_respeta_el_candado_del_muerto(
    gestor: DistributedLockManager, base: pathlib.Path
) -> None:
    _morir_con_el_candado(base)
    antes = await gestor.get_lock_info(RECURSO)
    assert await _barrer(gestor, con_pruebas_propias=False) == (False, ["prueba"])
    assert await gestor.get_lock_info(RECURSO) == antes


async def test_el_candado_de_un_proceso_vivo_no_se_toca(gestor: DistributedLockManager) -> None:
    lease = await gestor.acquire_lock(RECURSO, "bodyslide-tool")
    assert await _barrer(gestor, con_pruebas_propias=True) == (False, ["prueba"])
    assert await gestor.get_lock_info(RECURSO) == lease


async def test_c5_reabrir_enseguida_repone_el_mod(
    gestor: DistributedLockManager,
    base: pathlib.Path,
    almacen: AlmacenDeJournal,  # noqa: F811
    mods: pathlib.Path,  # noqa: F811
) -> None:
    """El caso del rig: Sky-Claw muere con el mod apartado y se reabre con el candado todavía vigente."""
    tx = pub.abrir_publicacion(
        almacen, mods_dir=mods, run_id=RUN_ID, maquina=MAQUINA, duenio=_duenio_muerto(), endurecer=lambda _p: None
    )
    _target(mods).rename(tx.backup)
    _morir_con_el_candado(base)

    resultado = await rr.reconcile_bodyslide_publicaciones(
        almacen=almacen, mods_dir=mods, maquina=MAQUINA, lock_manager=gestor
    )

    assert resultado.omitido_por_lock is False
    assert [i.veredicto for i in resultado.informes] == [Veredicto.RESTAURADO]
    assert (_target(mods) / "meta.ini").read_text(encoding="utf-8") == "previo"


# --------------------------------------------------------------------------- ancla


def test_quien_suelta_el_candado_de_un_muerto_esta_enumerado() -> None:
    """Cada barrido que entra por el guard declara si trae sus propias pruebas. Uno nuevo rompe acá hasta decidirlo.

    ``True`` solo si, además del candado, exige por su cuenta el dueño muerto y que ningún programa externo siga
    escribiendo lo que va a mover (los journals de BodySlide y de pasto). El move-aside y los clones de sandbox no lo
    prueban: Pandora o DynDOLOD pueden seguir corriendo aunque Sky-Claw haya muerto.
    """
    arbol = ast.parse((RAIZ / "sky_claw/local/tools/rollback_reconciler.py").read_text(encoding="utf-8"))
    visto: dict[str, list[bool]] = {}
    for funcion in arbol.body:
        if not isinstance(funcion, ast.AsyncFunctionDef):
            continue
        for nodo in ast.walk(funcion):
            if isinstance(nodo, ast.Call) and ast.unparse(nodo.func) == "_bajo_el_lock_del_ritual":
                declarado = {k.arg: ast.literal_eval(k.value) for k in nodo.keywords if k.arg == "con_pruebas_propias"}
                visto.setdefault(funcion.name, []).append(declarado["con_pruebas_propias"])
    assert visto == {
        "reconcile_orphan_rollback_backups": [False, False],
        "reconcile_bodyslide_config_journals": [True],
        "restaurar_config_de_bodyslide_por_operador": [True],
        "reconcile_bodyslide_publicaciones": [True],
        "reconcile_grass_publicaciones": [True],
        "reconcile_grass_apartados": [True],
    }


# --------------------------------------------------------------------------- si igual no se pudo, se dice


def test_si_no_pudo_revisar_lo_pendiente_lo_dice(
    almacen: AlmacenDeJournal,  # noqa: F811
    mods: pathlib.Path,  # noqa: F811
) -> None:
    omitido = rr.ResultadoDeConfigBodySlide(omitido_por_lock=True)
    assert bo.avisos_de_recuperacion_salteada(almacen, omitido.omitido_por_lock) == (), "sin nada pendiente, no alarma"
    pub.abrir_publicacion(
        almacen, mods_dir=mods, run_id=RUN_ID, maquina=MAQUINA, duenio=_duenio_muerto(), endurecer=lambda _p: None
    )
    assert bo.avisos_de_recuperacion_salteada(almacen, False) == ()
    (aviso,) = bo.avisos_de_recuperacion_salteada(almacen, omitido.omitido_por_lock)
    assert "10 minutos" in aviso and "abrir Sky-Claw" in aviso


def test_el_arranque_avisa_si_se_salteo_cualquiera_de_las_dos_recuperaciones() -> None:
    """Toman el mismo candado en momentos distintos: puede soltarse entre una y otra (review CodeRabbit #1315)."""
    arbol = ast.parse((RAIZ / "sky_claw/app_context.py").read_text(encoding="utf-8"))
    (aviso,) = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call) and n.args and ast.unparse(n.args[0]) == "avisos_de_recuperacion_salteada"
    ]
    assert ast.unparse(aviso.args[2]) == "config_salteada or resultado_publicacion.omitido_por_lock"
    asignados = [
        ast.unparse(n.value)
        for n in ast.walk(arbol)
        if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "config_salteada"
    ]
    assert asignados == ["False", "resultado_bodyslide.omitido_por_lock"], "sin BodySlide configurado no se salteó nada"
