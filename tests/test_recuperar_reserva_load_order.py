"""Recuperación supervisada de una reserva de load-order pendiente (rig MVP 10/12, P24).

La reserva durable no expira por diseño: ni el tiempo, ni un reinicio, ni un cwd distinto autorizan borrarla
(``docs/design/specs/load-order-coordination.md``). Pero sin una salida supervisada, un LOOT fallido dejaba el orden de
carga trabado para siempre. ``recuperar_reserva`` es esa salida: reconoce al titular por token, exige evidencia y no
toca nada si queda un lease vivo o una operación en vuelo en este proceso.
"""

from __future__ import annotations

import ast
import asyncio
import logging
import pathlib
import time

import pytest

from sky_claw.app.db import load_order_coordination as modulo
from sky_claw.app.db.load_order_coordination import (
    LOAD_ORDER_RESOURCE_ID,
    LoadOrderCoordination,
    ReservaNoRecuperableError,
    estado_reserva,
    provisionar_cutover,
    recuperar_reserva,
)

_RAIZ_REPO = pathlib.Path(__file__).resolve().parents[1]


async def _autoridad_con_reserva(raiz: pathlib.Path, *, token: str = "tok-viejo") -> None:
    await provisionar_cutover("test: autoridad nueva", state_root=raiz)
    async with LoadOrderCoordination(raiz) as coordinacion:
        await coordinacion._reservar("loot-service", token)


async def _lease_vigente(raiz: pathlib.Path) -> None:
    async with (
        LoadOrderCoordination(raiz) as coordinacion,
        coordinacion._lifecycle.transaction(coordinacion.db_path) as conn,
    ):
        ahora = time.time()
        await conn.execute(
            "INSERT INTO resource_locks (resource_id, agent_id, acquired_at, expires_at) VALUES (?, ?, ?, ?)",
            (LOAD_ORDER_RESOURCE_ID, "loot-service", ahora, ahora + 600),
        )


async def test_estado_muestra_la_reserva_pendiente_y_su_titular(tmp_path: pathlib.Path) -> None:
    await _autoridad_con_reserva(tmp_path)

    estado = await estado_reserva(state_root=tmp_path)

    assert estado.token == "tok-viejo"
    assert estado.agente == "loot-service"
    assert estado.lease_vigente is False


async def test_con_token_y_evidencia_libera_la_reserva_y_lo_deja_en_el_log(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    await _autoridad_con_reserva(tmp_path)

    with caplog.at_level(logging.CRITICAL, logger=modulo.logger.name):
        await recuperar_reserva("tok-viejo", "LOOT no corre; plugins.txt igual al snapshot", state_root=tmp_path)

    assert (await estado_reserva(state_root=tmp_path)).token is None
    assert any("plugins.txt igual al snapshot" in r.getMessage() for r in caplog.records)
    # La autoridad vuelve a admitir: una corrida nueva puede reservar.
    async with LoadOrderCoordination(tmp_path) as coordinacion:
        await coordinacion._reservar("loot-service", "tok-nuevo")


@pytest.mark.parametrize("evidencia", ["", "   "])
async def test_sin_evidencia_no_toca_la_reserva(tmp_path: pathlib.Path, evidencia: str) -> None:
    await _autoridad_con_reserva(tmp_path)

    with pytest.raises(ValueError):
        await recuperar_reserva("tok-viejo", evidencia, state_root=tmp_path)

    assert (await estado_reserva(state_root=tmp_path)).token == "tok-viejo"


async def test_con_otro_token_no_toca_la_reserva(tmp_path: pathlib.Path) -> None:
    await _autoridad_con_reserva(tmp_path)

    with pytest.raises(ReservaNoRecuperableError, match="token"):
        await recuperar_reserva("tok-otro", "verifiqué todo", state_root=tmp_path)

    assert (await estado_reserva(state_root=tmp_path)).token == "tok-viejo"


async def test_con_un_lease_vigente_no_toca_la_reserva(tmp_path: pathlib.Path) -> None:
    await _autoridad_con_reserva(tmp_path)
    await _lease_vigente(tmp_path)

    with pytest.raises(ReservaNoRecuperableError, match="lease"):
        await recuperar_reserva("tok-viejo", "verifiqué todo", state_root=tmp_path)

    estado = await estado_reserva(state_root=tmp_path)
    assert estado.token == "tok-viejo" and estado.lease_vigente is True


async def test_sin_reserva_pendiente_lo_dice(tmp_path: pathlib.Path) -> None:
    await provisionar_cutover("test: autoridad nueva", state_root=tmp_path)

    with pytest.raises(ReservaNoRecuperableError, match="(?i)no hay"):
        await recuperar_reserva("tok-viejo", "verifiqué todo", state_root=tmp_path)


async def test_sin_autoridad_habilitada_no_crea_nada(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ReservaNoRecuperableError):
        await recuperar_reserva("tok-viejo", "verifiqué todo", state_root=tmp_path)
    assert not (tmp_path / "load_order").exists()


async def test_con_una_operacion_en_vuelo_en_este_proceso_no_toca_la_reserva(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _autoridad_con_reserva(tmp_path)
    colgada = asyncio.get_running_loop().create_future()
    tarea = asyncio.ensure_future(colgada)
    monkeypatch.setattr(modulo, "_EN_VUELO", {tarea})
    try:
        with pytest.raises(ReservaNoRecuperableError, match="en vuelo"):
            await recuperar_reserva("tok-viejo", "verifiqué todo", state_root=tmp_path)
    finally:
        tarea.cancel()

    assert (await estado_reserva(state_root=tmp_path)).token == "tok-viejo"


def _llamadores(nombre: str) -> set[str]:
    encontrados: set[str] = set()
    for archivo in sorted((_RAIZ_REPO / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Call):
                funcion = nodo.func
                llamado = funcion.attr if isinstance(funcion, ast.Attribute) else getattr(funcion, "id", None)
                if llamado == nombre:
                    encontrados.add(archivo.relative_to(_RAIZ_REPO).as_posix())
    return encontrados


def test_las_dos_superficies_recuperan_por_la_misma_primitiva() -> None:
    """CLI y GUI son hermanas: las dos llaman a ``recuperar_reserva`` y nadie más."""
    assert _llamadores("recuperar_reserva") == {
        "sky_claw/__main__.py",
        "sky_claw/app/gui/controllers/cutover_controller.py",
    }


def test_nadie_borra_la_reserva_fuera_de_la_coordinacion() -> None:
    """El único sitio que escribe ``DELETE FROM load_order_reservation`` es el módulo de coordinación."""
    sitios = {
        archivo.relative_to(_RAIZ_REPO).as_posix()
        for archivo in (_RAIZ_REPO / "sky_claw").rglob("*.py")
        if "DELETE FROM load_order_reservation" in archivo.read_text(encoding="utf-8")
    }
    assert sitios == {"sky_claw/app/db/load_order_coordination.py"}


# ── LOOT lo informa como dato estructurado y la GUI ofrece el botón ─────────────


async def test_el_sort_con_la_reserva_pendiente_ofrece_recuperarla(tmp_path: pathlib.Path) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.app.gui.controllers.loot_resultado import extraer_resumen_loot
    from sky_claw.config import SystemPaths
    from sky_claw.local.mo2.load_order import LoadOrderFileResolver
    from sky_claw.local.tools.loot_service import LootSortingService

    async with LoadOrderCoordination(SystemPaths.runtime_state_dir()) as coordinacion:
        await coordinacion._reservar("loot-service", "tok-viejo")
    directorio = tmp_path / "perfil"
    directorio.mkdir()
    (directorio / "plugins.txt").write_text("*Skyrim.esm\n", encoding="utf-8")
    runner = MagicMock(sort=AsyncMock(side_effect=AssertionError("LOOT no debe correr con la reserva tomada")))
    servicio = LootSortingService(
        snapshot_manager=FileSnapshotManager(snapshot_dir=tmp_path / "snaps"),
        path_resolver=MagicMock(),
        loot_runner=runner,
        load_order_resolver=LoadOrderFileResolver(explicit_dir=directorio),
        preflight=MagicMock(run=AsyncMock(return_value=MagicMock(blocks_mutations=False)), loot_version=None),
    )

    respuesta = await servicio.sort_load_order()

    assert respuesta["failure_reason"] == "precondition_failed"
    assert respuesta["reserva_pendiente"] is True
    assert "Recuperar orden de carga" in respuesta["message"]
    runner.sort.assert_not_called()
    resumen = extraer_resumen_loot(respuesta)
    assert resumen is not None and resumen.reserva_pendiente is True
    assert resumen.cutover_requerido is False
    for valor in ("true", 1, None, False):
        otro = extraer_resumen_loot({**respuesta, "reserva_pendiente": valor})
        assert otro is not None and otro.reserva_pendiente is False, valor


async def test_la_gui_recupera_y_limpia_el_resultado(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.gui.controllers.cutover_controller import MENSAJE_RECUPERADO, recuperar_orden_de_carga
    from sky_claw.app.gui.controllers.loot_resultado import resolve_loot_resultado
    from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK, publicar_resultado_de_ritual
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

    await _autoridad_con_reserva(tmp_path)
    store = ReactiveStore()
    resultado = {
        "success": False,
        "outcome": "fail",
        "failure_reason": "precondition_failed",
        "reserva_pendiente": True,
    }
    publicar_resultado_de_ritual(store, tool_key="loot", resultado=resultado, tab_id="tab-A")

    previo = await recuperar_orden_de_carga(
        "no hay LOOT vivo", "tok-viejo", store=store, tab_id="tab-A", state_root=tmp_path
    )

    assert previo is not None and previo.token == "tok-viejo"
    assert (await estado_reserva(state_root=tmp_path)).token is None
    assert store.get(STORE_KEY_RITUAL_FEEDBACK) == {"text": MENSAJE_RECUPERADO, "type": "positive"}
    assert resolve_loot_resultado(store, "tab-A") is None


@pytest.mark.parametrize("evidencia", ["", "  "])
async def test_la_gui_sin_evidencia_no_recupera(tmp_path: pathlib.Path, evidencia: str) -> None:
    from sky_claw.app.gui.controllers.cutover_controller import recuperar_orden_de_carga
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

    await _autoridad_con_reserva(tmp_path)

    assert (
        await recuperar_orden_de_carga(evidencia, "tok-viejo", store=ReactiveStore(), tab_id="t", state_root=tmp_path)
        is None
    )
    assert (await estado_reserva(state_root=tmp_path)).token == "tok-viejo"


async def test_la_gui_con_lease_vigente_no_recupera_y_lo_dice(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.gui.controllers.cutover_controller import recuperar_orden_de_carga
    from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

    await _autoridad_con_reserva(tmp_path)
    await _lease_vigente(tmp_path)
    store = ReactiveStore()

    assert (
        await recuperar_orden_de_carga("verifiqué", "tok-viejo", store=store, tab_id="t", state_root=tmp_path) is None
    )
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "negative"
    assert (await estado_reserva(state_root=tmp_path)).token == "tok-viejo"


async def test_el_cli_informa_y_recupera(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw import __main__ as principal
    from sky_claw.config import SystemPaths

    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: tmp_path))
    await _autoridad_con_reserva(tmp_path)

    await principal._run_load_order_cutover(
        principal._parse_args(["--mode", "load-order-cutover", "--cutover-action", "reservation-status"])
    )
    assert (await estado_reserva(state_root=tmp_path)).token == "tok-viejo"

    sin_evidencia = principal._parse_args(
        ["--mode", "load-order-cutover", "--cutover-action", "reservation-release", "--reservation-token", "tok-viejo"]
    )
    with pytest.raises(SystemExit):
        await principal._main(sin_evidencia)
    assert (await estado_reserva(state_root=tmp_path)).token == "tok-viejo"

    args = principal._parse_args(
        [
            "--mode",
            "load-order-cutover",
            "--cutover-action",
            "reservation-release",
            "--reservation-token",
            "tok-viejo",
            "--cutover-evidence",
            "no hay LOOT vivo",
        ]
    )
    await principal._run_load_order_cutover(args)
    assert (await estado_reserva(state_root=tmp_path)).token is None


async def test_una_mutacion_local_que_todavia_drena_bloquea_la_recuperacion(tmp_path: pathlib.Path) -> None:
    """Review #1152: el guard veía sólo tareas que ya habían vencido su plazo de drenaje.

    Una mutación que ``drenar_mutacion`` todavía espera (lease vencido o no) puede seguir escribiendo plugins.txt: la
    recuperación se niega desde que la tarea nace hasta que termina.
    """
    await _autoridad_con_reserva(tmp_path)
    liberar = asyncio.Event()

    async def escritura_lenta() -> None:
        await liberar.wait()

    async with LoadOrderCoordination(tmp_path) as coordinacion:
        transaccion = coordinacion.transaccion(agent_id="loot-service", snapshot_manager=None)  # type: ignore[arg-type]
        drenaje = asyncio.ensure_future(transaccion.drenar_mutacion(escritura_lenta(), plazo=30))
        await asyncio.sleep(0)
        try:
            with pytest.raises(ReservaNoRecuperableError, match="en vuelo"):
                await recuperar_reserva("tok-viejo", "verifiqué todo", state_root=tmp_path)
        finally:
            liberar.set()
            await drenaje

    assert (await estado_reserva(state_root=tmp_path)).token == "tok-viejo"
    await recuperar_reserva("tok-viejo", "la mutación terminó", state_root=tmp_path)


async def test_la_gui_recupera_solo_el_token_que_vio_al_abrir(tmp_path: pathlib.Path) -> None:
    """Review #1152: si la reserva que el operador revisó cambió por otra, no se recupera la nueva."""
    from sky_claw.app.gui.controllers.cutover_controller import recuperar_orden_de_carga
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

    await _autoridad_con_reserva(tmp_path, token="tok-B")

    assert (
        await recuperar_orden_de_carga("revisé A", "tok-A", store=ReactiveStore(), tab_id="t", state_root=tmp_path)
    ) is None
    assert (await estado_reserva(state_root=tmp_path)).token == "tok-B"


async def test_la_gui_sin_reserva_al_abrir_lo_dice_y_limpia_el_resultado(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.gui.controllers.cutover_controller import MENSAJE_SIN_RESERVA, leer_reserva_pendiente
    from sky_claw.app.gui.controllers.loot_resultado import resolve_loot_resultado
    from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK, publicar_resultado_de_ritual
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

    await provisionar_cutover("test: autoridad nueva", state_root=tmp_path)
    store = ReactiveStore()
    resultado = {
        "success": False,
        "outcome": "fail",
        "failure_reason": "precondition_failed",
        "reserva_pendiente": True,
    }
    publicar_resultado_de_ritual(store, tool_key="loot", resultado=resultado, tab_id="tab-A")

    assert await leer_reserva_pendiente(store=store, tab_id="tab-A", state_root=tmp_path) is None
    assert store.get(STORE_KEY_RITUAL_FEEDBACK) == {"text": MENSAJE_SIN_RESERVA, "type": "positive"}
    assert resolve_loot_resultado(store, "tab-A") is None


async def test_durante_la_recuperacion_no_arranca_ninguna_mutacion_local(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #1152: entre la última comprobación y el commit del DELETE hay ``await``s.

    Una mutación que intentara nacer en esa ventana se niega: la recuperación levanta una barrera que
    ``drenar_mutacion`` mira al crear la tarea, y la baja recién después del commit.
    """
    from sky_claw.app.db.load_order_coordination import DrenajeLoadOrderIndeterminadoError

    await _autoridad_con_reserva(tmp_path)
    intentos: list[BaseException | None] = []
    leer_original = modulo._leer_estado_reserva

    async def leer_e_intentar_mutar(conn):  # type: ignore[no-untyped-def]
        estado = await leer_original(conn)
        async with LoadOrderCoordination(tmp_path) as otra:
            transaccion = otra.transaccion(agent_id="loot-service", snapshot_manager=None)  # type: ignore[arg-type]

            async def escribir() -> None:
                intentos.append(None)

            try:
                await transaccion.drenar_mutacion(escribir(), plazo=1)
            except DrenajeLoadOrderIndeterminadoError as exc:
                intentos.append(exc)
        return estado

    monkeypatch.setattr(modulo, "_leer_estado_reserva", leer_e_intentar_mutar)
    await recuperar_reserva("tok-viejo", "verifiqué todo", state_root=tmp_path)

    assert len(intentos) == 1 and isinstance(intentos[0], DrenajeLoadOrderIndeterminadoError)
    assert not modulo._RECUPERACION_EN_CURSO
