"""«Liberar cuarentena» desde la GUI (rig MVP 2026-12-07, P12).

En el rig, un Sky-Claw que se cerró sin limpiar dejó su lock; el arranque siguiente lo reclamó y puso la instancia en
cuarentena sin ningún trabajo en curso. La GUI sólo mostraba un comando para correr con Sky-Claw cerrado, y el texto
hablaba de TexGen/DynDOLOD, que nunca se habían lanzado.

Ahora esa cuarentena (y SÓLO esa) se libera desde el panel con evidencia. Estos tests fabrican cada forma de
cuarentena con el broker REAL y enumeran cuál es liberable desde la GUI.
"""

from __future__ import annotations

import asyncio
import json
import logging
import pathlib
import subprocess
import sys
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.gui.controllers import cuarentena_controller
from sky_claw.app.gui.controllers.cuarentena_controller import (
    MENSAJE_FALTA_EVIDENCIA,
    MENSAJE_LIBERADA,
    liberar_cuarentena,
)
from sky_claw.app.gui.controllers.etapa9_estado import texto_de_cuarentena
from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK
from sky_claw.app_context import AppContext
from sky_claw.local.mo2 import vfs_quarantine
from sky_claw.local.mo2.vfs_broker import RAZON_LOCK_HUERFANO_RECLAMADO, VfsBrokerError, VfsExecutionBroker
from sky_claw.local.mo2.vfs_quarantine import leer_estado_de_cuarentena, rutas_de_estado

_INSTANCIA = "inst-gui"


def _pid_muerto() -> int:
    proceso = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603 -- intérprete del propio test
    proceso.wait()
    return proceso.pid


def _broker(state_dir: pathlib.Path) -> VfsExecutionBroker:
    return VfsExecutionBroker(instance_id=_INSTANCIA, state_dir=state_dir)


def _lock_huerfano(state_dir: pathlib.Path) -> None:
    """Crash del broker anterior: queda el lock de un dueño muerto y ningún marcador."""
    state_dir.mkdir(parents=True, exist_ok=True)
    rutas_de_estado(state_dir, _INSTANCIA).lock.write_text(
        json.dumps({"pid": _pid_muerto(), "session_id": "sesion-que-murio", "create_time": None}), encoding="utf-8"
    )


async def _arrancado_con_lock_huerfano(state_dir: pathlib.Path) -> VfsExecutionBroker:
    _lock_huerfano(state_dir)
    broker = _broker(state_dir)
    await broker.start()
    return broker


# ── Qué cuarentena es liberable desde la GUI: enumeración con el broker real ──────────────────────────────────────────


async def _escenario(nombre: str, state_dir: pathlib.Path) -> VfsExecutionBroker:
    if nombre == "lock_huerfano_recien_reclamado":
        return await _arrancado_con_lock_huerfano(state_dir)
    if nombre == "lock_huerfano_de_la_sesion_anterior":
        # El arranque que reclamó el lock persistió el marcador sin job; el siguiente arranque lo lee de disco.
        primero = await _arrancado_con_lock_huerfano(state_dir)
        await primero.close()
        broker = _broker(state_dir)
        await broker.start()
        return broker
    broker = _broker(state_dir)
    await broker.start()
    if nombre == "sin_cuarentena":
        return broker
    if nombre == "job_con_terminalidad_desconocida":
        broker._quarantine_instance("job-77", "terminalidad desconocida demostrada")
        return broker
    if nombre == "marcador_ilegible":
        await broker.close()
        rutas_de_estado(state_dir, _INSTANCIA).marcador.write_text("{no es json", encoding="utf-8")
        broker = _broker(state_dir)
        await broker.start()
        return broker
    raise AssertionError(nombre)


@pytest.mark.parametrize(
    ("escenario", "liberable"),
    [
        ("lock_huerfano_recien_reclamado", True),
        ("lock_huerfano_de_la_sesion_anterior", True),
        ("sin_cuarentena", False),
        ("job_con_terminalidad_desconocida", False),
        ("marcador_ilegible", False),
    ],
)
async def test_solo_la_cuarentena_del_lock_huerfano_es_liberable_desde_la_gui(
    tmp_path: pathlib.Path, escenario: str, liberable: bool
) -> None:
    broker = await _escenario(escenario, tmp_path / "estado")
    try:
        assert broker.cuarentena_liberable_por_el_operador is liberable
    finally:
        await broker.close()


async def test_con_un_trabajo_en_curso_no_es_liberable(tmp_path: pathlib.Path) -> None:
    broker = await _arrancado_con_lock_huerfano(tmp_path / "estado")
    try:
        assert broker.cuarentena_liberable_por_el_operador
        en_curso: asyncio.Future[int | None] = asyncio.get_running_loop().create_future()
        broker._worker_exit["job-vivo"] = en_curso
        assert not broker.cuarentena_liberable_por_el_operador
        en_curso.set_result(0)
        assert broker.cuarentena_liberable_por_el_operador
    finally:
        broker._worker_exit.clear()
        await broker.close()


# ── AppContext: la única puerta de la GUI, fail-closed ────────────────────────────────────────────────────────────────


def _contexto(broker: object | None) -> Any:
    return types.SimpleNamespace(vfs_broker=broker, mo2_install_dir=pathlib.Path("D:/MO2"))


async def test_el_contexto_libera_la_cuarentena_del_lock_huerfano_y_el_broker_vuelve_a_lanzar(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    state_dir = tmp_path / "estado"
    broker = await _arrancado_con_lock_huerfano(state_dir)
    try:
        with caplog.at_level(logging.CRITICAL):
            await AppContext.liberar_cuarentena_vfs(_contexto(broker), "  el Administrador de tareas no muestra otro  ")

        assert broker.quarantine_reason is None
        assert any("el Administrador de tareas no muestra otro" in r.getMessage() for r in caplog.records)
    finally:
        await broker.close()
    # Lo persistido también quedó limpio: el próximo arranque no vuelve a la cuarentena.
    assert not leer_estado_de_cuarentena(state_dir, _INSTANCIA).en_cuarentena
    siguiente = _broker(state_dir)
    await siguiente.start()
    try:
        assert siguiente.quarantine_reason is None
    finally:
        await siguiente.close()


@pytest.mark.parametrize("evidencia", ["", "   "])
async def test_el_contexto_sin_evidencia_no_libera(tmp_path: pathlib.Path, evidencia: str) -> None:
    broker = await _arrancado_con_lock_huerfano(tmp_path / "estado")
    try:
        with pytest.raises(VfsBrokerError, match="evidencia"):
            await AppContext.liberar_cuarentena_vfs(_contexto(broker), evidencia)
        assert broker.quarantine_reason == RAZON_LOCK_HUERFANO_RECLAMADO
    finally:
        await broker.close()


async def test_el_contexto_rechaza_una_cuarentena_con_job(tmp_path: pathlib.Path) -> None:
    broker = await _escenario("job_con_terminalidad_desconocida", tmp_path / "estado")
    try:
        with pytest.raises(VfsBrokerError, match="no se libera desde la GUI"):
            await AppContext.liberar_cuarentena_vfs(_contexto(broker), "verifiqué todo")
        assert broker.quarantine_reason is not None
    finally:
        await broker.close()


async def test_el_contexto_sin_cuarentena_o_sin_broker_no_hace_nada() -> None:
    with pytest.raises(VfsBrokerError, match="no está en cuarentena"):
        await AppContext.liberar_cuarentena_vfs(_contexto(None), "x")
    with pytest.raises(VfsBrokerError, match="no está en cuarentena"):
        await AppContext.liberar_cuarentena_vfs(_contexto(types.SimpleNamespace(quarantine_reason=None)), "x")


def test_el_estado_marca_liberable_y_pide_verificar_lo_que_pudo_quedar_vivo() -> None:
    liberable = types.SimpleNamespace(
        quarantine_reason=RAZON_LOCK_HUERFANO_RECLAMADO, cuarentena_liberable_por_el_operador=True
    )
    con_job = types.SimpleNamespace(quarantine_reason="terminalidad", cuarentena_liberable_por_el_operador=False)

    estado = AppContext.estado_de_cuarentena_vfs(_contexto(liberable))
    otro = AppContext.estado_de_cuarentena_vfs(_contexto(con_job))

    assert estado is not None and estado["liberable"] is True
    # Review #1137: «sin job registrado» no prueba «sin trabajo»; el texto no lo afirma y pide verificar el worker.
    assert "no dejó registrado ningún trabajo" in estado["como_liberar"]
    assert "--vfs-worker" in estado["como_liberar"]
    assert "no quedó ningún trabajo" not in texto_de_cuarentena(estado).lower()
    assert "TexGen" in texto_de_cuarentena(estado)
    assert "--mode vfs-quarantine" not in texto_de_cuarentena(estado)
    assert "«Liberar cuarentena»" in texto_de_cuarentena(estado)
    assert otro is not None and otro["liberable"] is False
    assert "TexGen" in otro["como_liberar"]
    assert "--mode vfs-quarantine" in texto_de_cuarentena(otro)


# ── Hermano CLI: el mismo texto sin herramientas cuando no hay job ───────────────────────────────────────────────────


async def test_la_cli_sin_job_registrado_lo_dice_y_pide_verificar(tmp_path: pathlib.Path) -> None:
    state_dir = tmp_path / "estado"
    primero = await _arrancado_con_lock_huerfano(state_dir)
    await primero.close()

    estado = leer_estado_de_cuarentena(state_dir, _INSTANCIA)

    assert estado.en_cuarentena and estado.sin_trabajo
    texto = vfs_quarantine.como_liberar(pathlib.Path("D:/MO2"), sin_trabajo=estado.sin_trabajo)
    assert "no dejó registrado ningún trabajo" in texto and "--vfs-worker" in texto


@pytest.mark.parametrize(
    ("origen", "razon", "job_id", "esperado"),
    [
        ("LOCK_HUERFANO", "cualquiera", None, True),
        ("MARCADOR", RAZON_LOCK_HUERFANO_RECLAMADO, None, True),
        # Review #1137: un marcador sin job pero con otra razón no es el lock huérfano: pasos generales.
        ("MARCADOR", "terminalidad indeterminada previa", None, False),
        ("MARCADOR", RAZON_LOCK_HUERFANO_RECLAMADO, "job-1", False),
        ("LOCK_ENVENENADO", RAZON_LOCK_HUERFANO_RECLAMADO, None, False),
    ],
)
def test_sin_trabajo_es_solo_el_lock_huerfano(origen: str, razon: str, job_id: str | None, esperado: bool) -> None:
    estado = vfs_quarantine.EstadoDeCuarentena(
        instance_id=_INSTANCIA,
        state_dir=pathlib.Path("D:/estado"),
        origen=vfs_quarantine.OrigenDeCuarentena[origen],
        razon=razon,
        job_id=job_id,
        error_type=None,
        detalle=None,
        desde=None,
        pid_dueno=None,
        dueno_vivo=False,
    )
    assert estado.sin_trabajo is esperado


async def test_con_job_la_cli_sigue_nombrando_las_herramientas(tmp_path: pathlib.Path) -> None:
    state_dir = tmp_path / "estado"
    broker = await _escenario("job_con_terminalidad_desconocida", state_dir)
    await broker.close()

    estado = leer_estado_de_cuarentena(state_dir, _INSTANCIA)

    assert estado.en_cuarentena and not estado.sin_trabajo


# ── Controlador de la GUI ─────────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _sin_vuelo_previo() -> None:
    cuarentena_controller._EN_CURSO.clear()


async def test_el_controlador_libera_con_la_evidencia_y_lo_cuenta() -> None:
    store = MagicMock()
    contexto = types.SimpleNamespace(liberar_cuarentena_vfs=AsyncMock())

    assert await liberar_cuarentena("  cerré el otro  ", store=store, app_context=contexto) is True

    contexto.liberar_cuarentena_vfs.assert_awaited_once_with("cerré el otro")
    store.set.assert_called_with(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_LIBERADA, "type": "positive"})


async def test_el_controlador_sin_evidencia_no_llama_a_nada() -> None:
    store = MagicMock()
    contexto = types.SimpleNamespace(liberar_cuarentena_vfs=AsyncMock())

    assert await liberar_cuarentena("   ", store=store, app_context=contexto) is False

    contexto.liberar_cuarentena_vfs.assert_not_awaited()
    store.set.assert_called_with(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_FALTA_EVIDENCIA, "type": "warning"})


async def test_un_rechazo_deja_la_cuarentena_y_lo_dice() -> None:
    store = MagicMock()
    contexto = types.SimpleNamespace(liberar_cuarentena_vfs=AsyncMock(side_effect=VfsBrokerError("tiene job")))

    assert await liberar_cuarentena("x", store=store, app_context=contexto) is False

    texto = store.set.call_args.args[1]
    assert texto["type"] == "negative" and "sigue activa" in texto["text"] and "tiene job" in texto["text"]


async def test_un_doble_clic_no_libera_dos_veces() -> None:
    store = MagicMock()
    soltar = asyncio.Event()

    async def _lenta(_: str) -> None:
        await soltar.wait()

    contexto = types.SimpleNamespace(liberar_cuarentena_vfs=AsyncMock(side_effect=_lenta))
    primera = asyncio.create_task(liberar_cuarentena("x", store=store, app_context=contexto))
    await asyncio.sleep(0)

    assert await liberar_cuarentena("x", store=store, app_context=contexto) is False
    soltar.set()
    assert await primera is True
    assert contexto.liberar_cuarentena_vfs.await_count == 1


# ── Cableado: la GUI llega a la puerta del contexto y a ninguna otra ─────────────────────────────────────────────────


def test_la_gui_libera_solo_por_el_contexto() -> None:
    """La GUI no importa ``liberar_cuarentena`` del módulo de la CLI (que exige el broker muerto) ni llama al broker
    directo: pasa por ``AppContext.liberar_cuarentena_vfs``, que vuelve a comprobar que la cuarentena es liberable."""
    import ast

    raiz = pathlib.Path(__file__).resolve().parents[1] / "sky_claw" / "app" / "gui"
    llamadas: list[str] = []
    for archivo in sorted(raiz.rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.ImportFrom) and nodo.module == "sky_claw.local.mo2.vfs_quarantine":
                assert "liberar_cuarentena" not in {a.name for a in nodo.names}, archivo
            if isinstance(nodo, ast.Attribute) and nodo.attr in {"release_quarantine", "liberar_cuarentena_vfs"}:
                llamadas.append(f"{archivo.relative_to(raiz).as_posix()}:{nodo.attr}")
            # Review #1137: también por nombre en texto (``getattr(x, "release_quarantine")``), que no es un Attribute.
            if (
                isinstance(nodo, ast.Call)
                and isinstance(nodo.func, ast.Name)
                and nodo.func.id == "getattr"
                and len(nodo.args) >= 2
                and isinstance(nodo.args[1], ast.Constant)
                and nodo.args[1].value in {"release_quarantine", "liberar_cuarentena_vfs"}
            ):
                objeto = ast.unparse(nodo.args[0])
                llamadas.append(f"{archivo.relative_to(raiz).as_posix()}:getattr({objeto}, {nodo.args[1].value!r})")

    # Igualdad literal: la ÚNICA vía es el getattr del controlador sobre el contexto; nunca el broker, por ningún camino.
    assert llamadas == ["controllers/cuarentena_controller.py:getattr(app_context, 'liberar_cuarentena_vfs')"]


def test_los_tres_textos_piden_verificar_la_misma_lista() -> None:
    """Review #1137: la CLI, el panel y el modal nombran lo que pudo quedar vivo desde UNA lista. El panel la había
    copiado a mano y sin el worker. Ningún módulo de la GUI vuelve a escribirla literal."""
    import ast

    from sky_claw.local.mo2.vfs_quarantine import QUE_PUDO_QUEDAR_VIVO, como_liberar

    liberable = types.SimpleNamespace(
        quarantine_reason=RAZON_LOCK_HUERFANO_RECLAMADO, cuarentena_liberable_por_el_operador=True
    )
    estado = AppContext.estado_de_cuarentena_vfs(_contexto(liberable))
    assert estado is not None
    assert "--vfs-worker" in QUE_PUDO_QUEDAR_VIVO
    assert "BodySlide" in QUE_PUDO_QUEDAR_VIVO, "«Forjar Cuerpos» muestra este mismo botón"
    assert QUE_PUDO_QUEDAR_VIVO in texto_de_cuarentena(estado)
    assert QUE_PUDO_QUEDAR_VIVO in como_liberar(sin_trabajo=True)

    raiz = pathlib.Path(__file__).resolve().parents[1] / "sky_claw" / "app" / "gui"
    copias: list[str] = []
    usos: set[str] = set()
    for archivo in sorted(raiz.rglob("*.py")):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str) and "LODGen" in nodo.value:
                copias.append(archivo.relative_to(raiz).as_posix())
            if isinstance(nodo, ast.Name) and nodo.id == "QUE_PUDO_QUEDAR_VIVO":
                usos.add(archivo.relative_to(raiz).as_posix())
    assert copias == []
    assert usos == {"controllers/etapa9_estado.py", "views/forge_dashboard.py"}
