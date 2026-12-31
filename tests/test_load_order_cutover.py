"""Habilitar el orden de carga (cutover) sin el runbook manual (rig MVP del 2026-12-07, P11).

En el rig, «Ordenar Mods» fallaba siempre con «Lock contention»: un usuario nuevo no tiene la autoridad durable de
load-order (``locks.db`` + ``cutover-v1``) y nada en el producto la creaba. Sólo el runbook de laboratorio sabía
provisionarla. Ahora hay UNA primitiva con dos superficies (botón con confirmación en la GUI y
``--mode load-order-cutover``):

- ``estado_cutover`` distingue un usuario nuevo (``NO_PROVISIONADO``) de un estado parcial o raro (``INDETERMINADO``).
  Sólo el primero se puede habilitar: lo demás falla cerrado y remite al runbook.
- ``provisionar_cutover`` sigue los pasos 5 y 6 del runbook y exige evidencia.
- Un usuario nuevo recibe ``CutoverNoProvisionadoError``, con la salida escrita, en vez de un «Lock contention».
"""

from __future__ import annotations

import ast
import contextlib
import pathlib
import sqlite3

import pytest

from sky_claw.app.db.load_order_coordination import (
    CutoverIndeterminadoError,
    CutoverNoProvisionadoError,
    EstadoCutover,
    LoadOrderCoordination,
    estado_cutover,
    provisionar_cutover,
)
from sky_claw.app.db.locks import LockAcquisitionError
from sky_claw.app.gui.controllers.cutover_controller import (
    MENSAJE_FALTA_EVIDENCIA,
    MENSAJE_HABILITADO,
    habilitar_orden_de_carga,
)
from sky_claw.app.gui.controllers.loot_resultado import extraer_resumen_loot, resolve_loot_resultado
from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK, publicar_resultado_de_ritual
from sky_claw.app.gui.state.reactive_store import ReactiveStore

RAIZ_DEL_REPO = pathlib.Path(__file__).resolve().parent.parent
_MARCA = b"load-order-v1\n"


def _dominio(raiz: pathlib.Path) -> pathlib.Path:
    return raiz / "load_order"


# ── estado ───────────────────────────────────────────────────────────────────────


def test_un_usuario_nuevo_no_tiene_cutover(tmp_path: pathlib.Path) -> None:
    assert estado_cutover(tmp_path).estado is EstadoCutover.NO_PROVISIONADO


def test_un_directorio_vacio_sigue_siendo_usuario_nuevo(tmp_path: pathlib.Path) -> None:
    _dominio(tmp_path).mkdir()

    assert estado_cutover(tmp_path).estado is EstadoCutover.NO_PROVISIONADO


def _solo_la_db(raiz: pathlib.Path) -> None:
    _dominio(raiz).mkdir()
    with contextlib.closing(sqlite3.connect(_dominio(raiz) / "locks.db")):
        pass


def _solo_la_marca(raiz: pathlib.Path) -> None:
    _dominio(raiz).mkdir()
    (_dominio(raiz) / "cutover-v1").write_bytes(_MARCA)


def _marca_corrupta(raiz: pathlib.Path) -> None:
    _solo_la_db(raiz)
    (_dominio(raiz) / "cutover-v1").write_bytes(b"load-order-v0\n")


def _wal_huerfano(raiz: pathlib.Path) -> None:
    _dominio(raiz).mkdir()
    (_dominio(raiz) / "locks.db-wal").write_bytes(b"")


def _fence_de_grass(raiz: pathlib.Path) -> None:
    fence = raiz / "grass_cache" / "fence"
    fence.mkdir(parents=True)
    (fence / "pendiente.json").write_text("{}", encoding="utf-8")


def _archivo_ajeno(raiz: pathlib.Path) -> None:
    _dominio(raiz).mkdir()
    (_dominio(raiz) / "locks.db.bak").write_bytes(b"x")


#: Toda forma de estado parcial que el runbook manda inspeccionar a mano. Se enumera: un caso nuevo se agrega acá.
_ESTADOS_PARCIALES = {
    "solo_la_db": _solo_la_db,
    "solo_la_marca": _solo_la_marca,
    "marca_corrupta": _marca_corrupta,
    "wal_huerfano": _wal_huerfano,
    "fence_de_grass": _fence_de_grass,
    "archivo_ajeno": _archivo_ajeno,
}


@pytest.mark.parametrize("caso", sorted(_ESTADOS_PARCIALES))
async def test_un_estado_parcial_es_indeterminado_y_no_se_habilita(caso: str, tmp_path: pathlib.Path) -> None:
    _ESTADOS_PARCIALES[caso](tmp_path)
    antes = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))

    diagnostico = estado_cutover(tmp_path)

    assert diagnostico.estado is EstadoCutover.INDETERMINADO
    assert diagnostico.detalle
    with pytest.raises(CutoverIndeterminadoError, match="runbook"):
        await provisionar_cutover("cerré las otras versiones", state_root=tmp_path)
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == antes, "falló cerrado sin tocar nada"


# ── provisión ────────────────────────────────────────────────────────────────────


async def test_provisionar_deja_la_autoridad_del_runbook(tmp_path: pathlib.Path) -> None:
    diagnostico = await provisionar_cutover("cerré cualquier otra versión de Sky-Claw", state_root=tmp_path)

    assert diagnostico.estado is EstadoCutover.PROVISIONADO
    assert (_dominio(tmp_path) / "cutover-v1").read_bytes() == _MARCA
    with contextlib.closing(sqlite3.connect(_dominio(tmp_path) / "locks.db")) as conexion:
        assert conexion.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert conexion.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        tablas = {fila[0] for fila in conexion.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"resource_locks", "load_order_reservation"} <= tablas
        assert conexion.execute("SELECT COUNT(*) FROM resource_locks").fetchone()[0] == 0
        assert conexion.execute("SELECT COUNT(*) FROM load_order_reservation").fetchone()[0] == 0
    assert estado_cutover(tmp_path).estado is EstadoCutover.PROVISIONADO


@pytest.mark.parametrize("evidencia", ["", "   ", "\n"])
async def test_sin_evidencia_no_se_habilita(evidencia: str, tmp_path: pathlib.Path) -> None:
    with pytest.raises(ValueError, match="evidencia"):
        await provisionar_cutover(evidencia, state_root=tmp_path)

    assert not _dominio(tmp_path).exists()


async def test_provisionar_dos_veces_no_toca_lo_habilitado(tmp_path: pathlib.Path) -> None:
    await provisionar_cutover("primera", state_root=tmp_path)
    marca = _dominio(tmp_path) / "cutover-v1"
    huella = (marca.stat().st_mtime_ns, (_dominio(tmp_path) / "locks.db").read_bytes())

    assert (await provisionar_cutover("segunda", state_root=tmp_path)).estado is EstadoCutover.PROVISIONADO
    assert (marca.stat().st_mtime_ns, (_dominio(tmp_path) / "locks.db").read_bytes()) == huella


async def test_si_otra_habilitacion_gana_la_marca_se_adopta_sin_reemplazarla(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dos pestañas (o dos procesos) confirman a la vez: la marca es ``O_EXCL`` y la segunda adopta la de la primera."""
    from sky_claw.app.db import load_order_coordination as coordinacion_mod

    original = coordinacion_mod._comprobar_db_provisionada

    async def _comprobar_y_perder_la_carrera(conn: object, db_path: pathlib.Path) -> None:
        await original(conn, db_path)
        (db_path.parent / "cutover-v1").write_bytes(_MARCA)

    monkeypatch.setattr(coordinacion_mod, "_comprobar_db_provisionada", _comprobar_y_perder_la_carrera)

    diagnostico = await provisionar_cutover("cerré las otras versiones", state_root=tmp_path)

    assert diagnostico.estado is EstadoCutover.PROVISIONADO
    assert (_dominio(tmp_path) / "cutover-v1").read_bytes() == _MARCA


async def test_tras_habilitar_la_coordinacion_admite(tmp_path: pathlib.Path) -> None:
    await provisionar_cutover("cerré las otras versiones", state_root=tmp_path)

    async with LoadOrderCoordination(tmp_path) as coordinacion:
        await coordinacion._reservar("prueba", "token-1")


# ── el usuario nuevo recibe la salida, no «Lock contention» ────────────────────────


async def test_un_usuario_nuevo_recibe_cutover_no_provisionado_con_la_salida(tmp_path: pathlib.Path) -> None:
    async with LoadOrderCoordination(tmp_path) as coordinacion:
        with pytest.raises(CutoverNoProvisionadoError) as info:
            await coordinacion._reservar("prueba", "token-1")

    assert isinstance(info.value, LockAcquisitionError), "los manejadores existentes lo siguen atrapando"
    mensaje = str(info.value)
    assert "Habilitar orden de carga" in mensaje and "--mode load-order-cutover" in mensaje
    assert not (_dominio(tmp_path) / "locks.db").exists(), "fallar no puede crear la autoridad a medias"


async def test_un_estado_parcial_no_ofrece_habilitar(tmp_path: pathlib.Path) -> None:
    _solo_la_db(tmp_path)

    async with LoadOrderCoordination(tmp_path) as coordinacion:
        with pytest.raises(LockAcquisitionError) as info:
            await coordinacion._reservar("prueba", "token-1")

    assert not isinstance(info.value, CutoverNoProvisionadoError)


# ── LOOT lo informa como dato estructurado ────────────────────────────────────────


@pytest.mark.load_order_sin_cutover
async def test_el_sort_de_un_usuario_nuevo_pide_habilitar_el_orden(tmp_path: pathlib.Path) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.config import SystemPaths
    from sky_claw.local.mo2.load_order import LoadOrderFileResolver
    from sky_claw.local.tools.loot_service import LootSortingService

    assert estado_cutover(SystemPaths.runtime_state_dir()).estado is EstadoCutover.NO_PROVISIONADO
    directorio = tmp_path / "perfil"
    directorio.mkdir()
    (directorio / "plugins.txt").write_text("*Skyrim.esm\n", encoding="utf-8")
    runner = MagicMock(sort=AsyncMock(side_effect=AssertionError("LOOT no debe correr sin cutover")))
    servicio = LootSortingService(
        snapshot_manager=FileSnapshotManager(snapshot_dir=tmp_path / "snaps"),
        path_resolver=MagicMock(),
        loot_runner=runner,
        load_order_resolver=LoadOrderFileResolver(explicit_dir=directorio),
        preflight=MagicMock(run=AsyncMock(return_value=MagicMock(blocks_mutations=False)), loot_version=None),
    )

    respuesta = await servicio.sort_load_order()

    assert respuesta["success"] is False
    assert respuesta["failure_reason"] == "precondition_failed"
    assert respuesta["cutover_requerido"] is True
    assert "Habilitar orden de carga" in respuesta["message"]
    runner.sort.assert_not_called()
    resumen = extraer_resumen_loot(respuesta)
    assert resumen is not None and resumen.cutover_requerido is True, "la GUI tiene que ofrecer el botón"


def test_el_marker_de_usuario_nuevo_esta_registrado() -> None:
    import tomllib

    config = tomllib.loads((RAIZ_DEL_REPO / "pyproject.toml").read_text(encoding="utf-8"))
    marcadores = config["tool"]["pytest"]["ini_options"]["markers"]
    assert any(m.startswith("load_order_sin_cutover:") for m in marcadores)


# ── una primitiva, ninguna escritura por fuera ────────────────────────────────────


def _modulos_que_nombran_la_marca() -> set[str]:
    encontrados: set[str] = set()
    for archivo in (RAIZ_DEL_REPO / "sky_claw").rglob("*.py"):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str | bytes):
                valor = nodo.value if isinstance(nodo.value, str) else nodo.value.decode("latin-1")
                if "cutover-v1" in valor or "load-order-v1" in valor:
                    encontrados.add(archivo.relative_to(RAIZ_DEL_REPO).as_posix())
    return encontrados


def test_solo_la_coordinacion_conoce_la_marca_del_cutover() -> None:
    """Ninguna superficie escribe ``cutover-v1`` por su cuenta: todas pasan por ``provisionar_cutover``."""
    assert _modulos_que_nombran_la_marca() == {"sky_claw/app/db/load_order_coordination.py"}


def _llamadores_de(nombre: str) -> set[str]:
    llamadores: set[str] = set()
    for archivo in (RAIZ_DEL_REPO / "sky_claw").rglob("*.py"):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Call):
                funcion = nodo.func
                nombre_llamado = funcion.id if isinstance(funcion, ast.Name) else getattr(funcion, "attr", None)
                if nombre_llamado == nombre:
                    llamadores.add(archivo.relative_to(RAIZ_DEL_REPO).as_posix())
    return llamadores


def test_las_dos_superficies_provisionan_con_la_misma_primitiva() -> None:
    """La GUI y el CLI habilitan por ``provisionar_cutover``; un tercer llamador rompe el ancla hasta revisarlo."""
    assert _llamadores_de("provisionar_cutover") == {
        "sky_claw/__main__.py",
        "sky_claw/app/gui/controllers/cutover_controller.py",
    }


# ── CLI ──────────────────────────────────────────────────────────────────────────


async def test_el_cli_informa_y_habilita(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw import __main__ as principal
    from sky_claw.config import SystemPaths

    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: tmp_path))

    estado = await principal._run_load_order_cutover(principal._parse_args(["--mode", "load-order-cutover"]))
    assert estado.estado is EstadoCutover.NO_PROVISIONADO

    args = principal._parse_args(
        ["--mode", "load-order-cutover", "--cutover-action", "provision", "--cutover-evidence", "cerré todo"]
    )
    assert (await principal._run_load_order_cutover(args)).estado is EstadoCutover.PROVISIONADO
    assert estado_cutover(tmp_path).estado is EstadoCutover.PROVISIONADO


async def test_el_cli_sin_evidencia_no_habilita(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw import __main__ as principal
    from sky_claw.config import SystemPaths

    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: tmp_path))
    args = principal._parse_args(["--mode", "load-order-cutover", "--cutover-action", "provision"])

    with pytest.raises(SystemExit):
        await principal._main(args)
    assert estado_cutover(tmp_path).estado is EstadoCutover.NO_PROVISIONADO


# ── GUI: resumen, controlador y cableado ─────────────────────────────────────────

_RESULTADO_SIN_CUTOVER = {
    "success": False,
    "message": "Falta habilitar el orden de carga en este usuario.",
    "outcome": "fail",
    "failure_reason": "precondition_failed",
    "outcome_detail": "Falta habilitar el orden de carga en este usuario.",
    "cutover_requerido": True,
}


def test_el_resumen_de_loot_ofrece_habilitar_solo_con_true_explicito() -> None:
    resumen = extraer_resumen_loot(_RESULTADO_SIN_CUTOVER)
    assert resumen is not None
    assert resumen.cutover_requerido is True
    assert resumen.titulo == "LOOT: falta habilitar el orden de carga"
    assert resumen.tono == "negative"

    for valor in ("true", 1, None, False):
        otro = extraer_resumen_loot({**_RESULTADO_SIN_CUTOVER, "cutover_requerido": valor})
        assert otro is not None and otro.cutover_requerido is False, valor
    sin_clave = {k: v for k, v in _RESULTADO_SIN_CUTOVER.items() if k != "cutover_requerido"}
    resumen_sin_clave = extraer_resumen_loot(sin_clave)
    assert resumen_sin_clave is not None and resumen_sin_clave.cutover_requerido is False


def _store_con_resultado_de_loot(tab_id: str) -> ReactiveStore:
    store = ReactiveStore()
    publicar_resultado_de_ritual(store, tool_key="loot", resultado=dict(_RESULTADO_SIN_CUTOVER), tab_id=tab_id)
    return store


async def test_la_gui_habilita_y_limpia_el_resultado_de_esa_pestana(tmp_path: pathlib.Path) -> None:
    store = _store_con_resultado_de_loot("tab-A")
    publicar_resultado_de_ritual(store, tool_key="loot", resultado=dict(_RESULTADO_SIN_CUTOVER), tab_id="tab-B")

    diagnostico = await habilitar_orden_de_carga(
        "  cerré el Sky-Claw viejo  ", store=store, tab_id="tab-A", state_root=tmp_path
    )

    assert diagnostico is not None and diagnostico.estado is EstadoCutover.PROVISIONADO
    assert estado_cutover(tmp_path).estado is EstadoCutover.PROVISIONADO
    assert store.get(STORE_KEY_RITUAL_FEEDBACK) == {"text": MENSAJE_HABILITADO, "type": "positive"}
    assert resolve_loot_resultado(store, "tab-A") is None
    assert resolve_loot_resultado(store, "tab-B") is not None, "no borra el resultado de otra pestaña"


@pytest.mark.parametrize("evidencia", ["", "   ", "\n"])
async def test_la_gui_sin_evidencia_no_habilita(evidencia: str, tmp_path: pathlib.Path) -> None:
    store = _store_con_resultado_de_loot("tab-A")

    assert await habilitar_orden_de_carga(evidencia, store=store, tab_id="tab-A", state_root=tmp_path) is None

    assert store.get(STORE_KEY_RITUAL_FEEDBACK) == {"text": MENSAJE_FALTA_EVIDENCIA, "type": "warning"}
    assert not _dominio(tmp_path).exists()
    assert resolve_loot_resultado(store, "tab-A") is not None


async def test_la_gui_ante_un_estado_parcial_no_habilita_y_remite_al_runbook(tmp_path: pathlib.Path) -> None:
    _solo_la_db(tmp_path)
    antes = sorted(p.name for p in _dominio(tmp_path).iterdir())
    store = _store_con_resultado_de_loot("tab-A")

    assert await habilitar_orden_de_carga("cerré todo", store=store, tab_id="tab-A", state_root=tmp_path) is None

    feedback = store.get(STORE_KEY_RITUAL_FEEDBACK)
    assert feedback["type"] == "negative"
    assert "load-order-cutover-laboratorio.md" in feedback["text"]
    assert sorted(p.name for p in _dominio(tmp_path).iterdir()) == antes
    assert resolve_loot_resultado(store, "tab-A") is not None


async def test_la_gui_cuenta_un_error_inesperado(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw.app.gui.controllers import cutover_controller

    async def _falla(*_args: object, **_kwargs: object) -> None:
        raise OSError("disco lleno")

    monkeypatch.setattr(cutover_controller, "provisionar_cutover", _falla)
    store = _store_con_resultado_de_loot("tab-A")

    assert await habilitar_orden_de_carga("cerré todo", store=store, tab_id="tab-A", state_root=tmp_path) is None

    feedback = store.get(STORE_KEY_RITUAL_FEEDBACK)
    assert feedback["type"] == "negative" and "disco lleno" in feedback["text"]
    assert resolve_loot_resultado(store, "tab-A") is not None


async def test_dos_clics_seguidos_provisionan_una_sola_vez(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from sky_claw.app.gui.controllers import cutover_controller

    llamadas: list[str] = []
    original = cutover_controller.provisionar_cutover

    async def _contar(evidencia: str, *, state_root: pathlib.Path | None = None) -> object:
        llamadas.append(evidencia)
        await asyncio.sleep(0)
        return await original(evidencia, state_root=state_root)

    monkeypatch.setattr(cutover_controller, "provisionar_cutover", _contar)
    store = _store_con_resultado_de_loot("tab-A")

    primero, segundo = await asyncio.gather(
        habilitar_orden_de_carga("clic uno", store=store, tab_id="tab-A", state_root=tmp_path),
        habilitar_orden_de_carga("clic dos", store=store, tab_id="tab-A", state_root=tmp_path),
    )

    assert llamadas == ["clic uno"]
    assert primero is not None and segundo is None
    assert store.get(STORE_KEY_RITUAL_FEEDBACK) == {"text": MENSAJE_HABILITADO, "type": "positive"}
    assert not cutover_controller._EN_CURSO, "el candado se suelta al terminar"


async def test_con_un_ritual_en_curso_no_se_habilita(tmp_path: pathlib.Path) -> None:
    """Review #1133: habilitar y los rituales comparten el single-flight; el ritual que ya corre conserva lo suyo."""
    from sky_claw.app.gui.controllers import ritual_runner
    from sky_claw.app.gui.controllers.cutover_controller import MENSAJE_RITUAL_EN_CURSO

    store = _store_con_resultado_de_loot("tab-A")
    ritual_runner._marcar_en_curso(store, "loot", ritual_runner.FASE_EJECUTANDO)

    assert await habilitar_orden_de_carga("cerré todo", store=store, tab_id="tab-A", state_root=tmp_path) is None

    assert store.get(STORE_KEY_RITUAL_FEEDBACK) == {"text": MENSAJE_RITUAL_EN_CURSO, "type": "warning"}
    assert not _dominio(tmp_path).exists()
    assert ritual_runner.ritual_en_curso(store) == {"tool_key": "loot", "fase": ritual_runner.FASE_EJECUTANDO}
    assert resolve_loot_resultado(store, "tab-A") is not None


async def test_mientras_se_habilita_no_arranca_un_ritual_y_al_final_se_suelta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #1133: un LOOT lanzado durante el aprovisionamiento se rechaza; su resultado y feedback no se pisan."""
    import asyncio

    from sky_claw.app.gui.controllers import cutover_controller, ritual_runner

    soltar = asyncio.Event()
    original = cutover_controller.provisionar_cutover

    async def _lenta(evidencia: str, *, state_root: pathlib.Path | None = None) -> object:
        await soltar.wait()
        return await original(evidencia, state_root=state_root)

    monkeypatch.setattr(cutover_controller, "provisionar_cutover", _lenta)
    store = _store_con_resultado_de_loot("tab-A")
    despachos: list[str] = []

    class _Supervisor:
        async def dispatch_tool(self, name: str, _args: dict) -> dict:
            despachos.append(name)
            return {"success": True}

    habilitando = asyncio.create_task(
        habilitar_orden_de_carga("cerré todo", store=store, tab_id="tab-A", state_root=tmp_path)
    )
    await asyncio.sleep(0)
    assert ritual_runner.ritual_en_curso(store) is not None

    await ritual_runner.run_ritual("loot", supervisor=_Supervisor(), store=store, tab_id="tab-A")
    assert despachos == [], "un ritual no puede arrancar mientras se habilita el orden de carga"

    soltar.set()
    assert await habilitando is not None
    assert ritual_runner.ritual_en_curso(store) is None, "el single-flight se suelta al terminar"


@pytest.mark.parametrize(("valor", "esperado"), [("", None), ("  ", None), (None, None), (" verifiqué ", "verifiqué")])
def test_el_modal_no_confirma_sin_evidencia(valor: object, esperado: str | None) -> None:
    from sky_claw.app.gui.views import forge_dashboard

    assert forge_dashboard._evidencia_para_habilitar(valor) == esperado


def _dibujar_panel_de_loot(monkeypatch: pytest.MonkeyPatch, resultado: dict[str, object]) -> tuple[object, list[str]]:
    """Corre el panel real con un ``ui`` falso (varios módulos de la GUI callan códigos de mypy: el test cubre lo que mypy no ve)."""
    from unittest.mock import MagicMock

    from sky_claw.app.gui.views import forge_dashboard

    store = ReactiveStore()
    publicar_resultado_de_ritual(store, tool_key="loot", resultado=resultado, tab_id="tab-A")
    ui_falso = MagicMock()
    recibidas: list[str] = []
    monkeypatch.setattr(forge_dashboard, "ui", ui_falso)
    monkeypatch.setattr(forge_dashboard, "get_store", lambda: store)
    monkeypatch.setattr(forge_dashboard, "current_tab_id", lambda: "tab-A")
    monkeypatch.setitem(forge_dashboard._CUTOVER_CALLBACKS, "habilitar", recibidas.append)
    forge_dashboard._ritual_loot_result_panel.func()
    return ui_falso, recibidas


@pytest.mark.parametrize(
    ("escrito", "esperadas"), [("  cerré el Sky-Claw viejo ", ["cerré el Sky-Claw viejo"]), ("  ", [])]
)
def test_el_panel_ofrece_habilitar_y_el_modal_exige_evidencia(
    escrito: str, esperadas: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ui_falso, recibidas = _dibujar_panel_de_loot(monkeypatch, dict(_RESULTADO_SIN_CUTOVER))
    # Los botones dorados se arman con ``ui.element("button").classes(...).style(...)``: el del panel y los del modal.
    boton = ui_falso.element.return_value.classes.return_value.style.return_value
    assert "Habilitar orden de carga" in [c.args[0] for c in ui_falso.html.call_args_list if c.args]
    assert len(boton.on.call_args_list) == 1, "un solo botón en el panel"

    # El campo se devuelve a sí mismo, como en NiceGUI: el test no depende de qué se encadena ni en qué orden.
    evidencia = ui_falso.textarea.return_value
    for encadenable in (evidencia.props, evidencia.classes, evidencia.style):
        encadenable.return_value = evidencia
    boton.on.call_args_list[0].args[1]()  # clic en «Habilitar orden de carga»: abre el modal
    ui_falso.dialog.return_value.__enter__.return_value.open.assert_called_once()
    evidencia.value = escrito
    confirmar = boton.on.call_args_list[-1].args[1]
    confirmar()

    assert recibidas == esperadas


def test_sin_cutover_requerido_el_panel_no_ofrece_habilitar(monkeypatch: pytest.MonkeyPatch) -> None:
    resultado = {k: v for k, v in _RESULTADO_SIN_CUTOVER.items() if k != "cutover_requerido"}
    ui_falso, _ = _dibujar_panel_de_loot(monkeypatch, resultado)

    assert "Habilitar orden de carga" not in [c.args[0] for c in ui_falso.html.call_args_list if c.args]
    assert ui_falso.element.return_value.classes.return_value.style.return_value.on.call_args_list == []


def _asignaciones_a_clave(arbol: ast.AST, clave: str) -> list[ast.Assign]:
    return [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Assign)
        and any(
            isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) and t.slice.value == clave
            for t in nodo.targets
        )
    ]


def test_la_gui_cablea_el_boton_al_controlador_del_cutover() -> None:
    gui_dir = RAIZ_DEL_REPO / "sky_claw" / "app" / "gui"
    gui = ast.parse((gui_dir / "sky_claw_gui.py").read_text(encoding="utf-8"))
    callbacks = _asignaciones_a_clave(gui, "on_cutover_habilitar")
    assert len(callbacks) == 1
    assert "habilitar_orden_de_carga" in ast.dump(callbacks[0])

    forge = ast.parse((gui_dir / "views" / "forge_dashboard.py").read_text(encoding="utf-8"))
    stash = _asignaciones_a_clave(forge, "habilitar")
    assert len(stash) == 1 and "on_cutover_habilitar" in ast.dump(stash[0])
    panel = next(n for n in ast.walk(forge) if isinstance(n, ast.FunctionDef) and n.name == "_ritual_loot_result_panel")
    volcado = ast.dump(panel)
    assert "cutover_requerido" in volcado
    assert "_open_habilitar_orden_dialog" in volcado


async def test_el_cli_status_ante_un_estado_parcial_sale_con_codigo_1(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Codex #1133: un script que consulta ``status`` tiene que ver que la autoridad necesita revisión."""
    from sky_claw import __main__ as principal
    from sky_claw.config import SystemPaths

    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: tmp_path))
    _solo_la_db(tmp_path)
    antes = sorted(p.name for p in _dominio(tmp_path).iterdir())

    with pytest.raises(SystemExit) as salida:
        await principal._main(principal._parse_args(["--mode", "load-order-cutover"]))

    assert salida.value.code == 1
    assert sorted(p.name for p in _dominio(tmp_path).iterdir()) == antes


@pytest.mark.parametrize("error", [OSError("disco lleno"), sqlite3.OperationalError("database is locked")])
async def test_el_cli_ante_un_error_de_disco_sale_con_codigo_1_y_el_motivo(
    error: Exception, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review #1133: como ``vfs-quarantine``, un disco que falla es un rechazo con motivo, no un traceback."""
    from sky_claw import __main__ as principal
    from sky_claw.app.db import load_order_coordination as coordinacion_mod
    from sky_claw.config import SystemPaths

    async def _falla(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(coordinacion_mod, "provisionar_cutover", _falla)
    args = principal._parse_args(
        ["--mode", "load-order-cutover", "--cutover-action", "provision", "--cutover-evidence", "cerré todo"]
    )

    with pytest.raises(SystemExit) as salida:
        await principal._main(args)

    assert salida.value.code == 1
    assert str(error) in caplog.text and "--cutover-action status" in caplog.text
