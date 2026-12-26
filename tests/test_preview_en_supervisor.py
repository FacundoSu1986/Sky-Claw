"""El preview de la cadena, armado por el ``SupervisorAgent`` real, lee el perfil de MO2.

Los tests de ``ChainPreviewService`` lo construyen a mano con un validador que
ya contiene el perfil, así que pasaban aunque en producción el supervisor le
entregara el validador del rollback (raíces: sólo backups y snapshots) y todo
``plugins.txt`` real terminara en ``PathViolationError``. Es la misma familia que
el «Blocker 3» de ``test_supervisor_path_resolution_wiring.py``: el arreglo entró
en el resolver y este consumidor quedó afuera.
"""

from __future__ import annotations

import ast
import inspect
import pathlib
import textwrap
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.orchestrator.supervisor import SupervisorAgent
from sky_claw.app.security.path_validator import PathValidator, PathViolationError
from sky_claw.local.xedit.conflict_analyzer import ConflictReport

if TYPE_CHECKING:
    from sky_claw.app.orchestrator.preview.chain_preview_service import ChainPreviewService


@pytest.fixture
def perfil(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """Instancia MO2 mínima, juego y xEdit, con el cwd fuera de las tres."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    mo2, juego, xedit = tmp_path / "MO2", tmp_path / "Skyrim", tmp_path / "SSEEdit"
    perfil = mo2 / "profiles" / "Default"
    for carpeta in (perfil, mo2 / "mods", mo2 / "overwrite", juego / "Data", xedit):
        carpeta.mkdir(parents=True)
    for binario in (mo2 / "ModOrganizer.exe", juego / "SkyrimSE.exe", xedit / "SSEEdit.exe"):
        binario.write_bytes(b"")
    (perfil / "plugins.txt").write_text("*A.esp\n*B.esp\n", encoding="utf-8")
    (perfil / "modlist.txt").write_text("", encoding="utf-8")
    monkeypatch.setenv("MO2_PATH", str(mo2))
    monkeypatch.setenv("SKYRIM_PATH", str(juego))
    monkeypatch.setenv("XEDIT_PATH", str(xedit / "SSEEdit.exe"))
    return perfil


def _supervisor(tmp_path: pathlib.Path) -> SupervisorAgent:
    """Como lo arma el bootloader: con el sandbox de modding que eligió ``AppContext``."""
    sandbox = PathValidator(roots=[tmp_path / "MO2", tmp_path / "Skyrim", tmp_path / "SSEEdit"])
    return SupervisorAgent(
        path_validator=sandbox,
        mo2_install_dir=tmp_path / "MO2",
        skyrim_install_dir=tmp_path / "Skyrim",
    )


def _preview(sup: SupervisorAgent, monkeypatch: pytest.MonkeyPatch) -> ChainPreviewService:
    """El servicio que arma el supervisor, sin abrir xEdit de verdad."""
    servicio = sup._dispatcher_dependencies.preview_service_provider()
    analizador = MagicMock()
    analizador.analyze = AsyncMock(return_value=ConflictReport(total_conflicts=0, critical_conflicts=0))
    monkeypatch.setattr(servicio, "_conflict_analyzer", analizador)
    return servicio


async def test_el_preview_lee_el_plugins_txt_del_perfil(
    perfil: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lista = perfil / "plugins.txt"
    antes = lista.read_bytes()
    sup = _supervisor(tmp_path)
    await sup.snapshot_manager.initialize()
    await sup.event_bus.start()
    try:
        manifiesto = await _preview(sup, monkeypatch).preview_chain(workflow_id="wf", load_order_file=lista)
    finally:
        await sup.event_bus.stop()

    assert manifiesto.stage_names() == ["loot", "xedit", "dyndolod"]
    assert manifiesto.load_order_diff is not None
    assert manifiesto.load_order_diff.before == ["A.esp", "B.esp"]
    assert lista.read_bytes() == antes


async def test_el_preview_sigue_rechazando_lo_que_esta_fuera_del_sandbox(
    perfil: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ajeno = tmp_path / "otra_carpeta" / "plugins.txt"
    ajeno.parent.mkdir()
    ajeno.write_text("*A.esp\n", encoding="utf-8")

    with pytest.raises(PathViolationError):
        await _preview(_supervisor(tmp_path), monkeypatch).preview_chain(workflow_id="wf", load_order_file=ajeno)


def test_ancla_el_supervisor_no_reparte_el_validador_del_rollback() -> None:
    """Todo lo que el supervisor construye recibe el sandbox de modding.

    El del rollback sólo admite backups y snapshots: sirve de respaldo cuando no
    se inyectó ninguno, y eso se decide en un único lugar. Un consumidor nuevo
    que lo reciba rompe este test en vez de fallar recién con un perfil real.
    """
    arbol = ast.parse(textwrap.dedent(inspect.getsource(SupervisorAgent)))
    lecturas = {
        metodo.name
        for metodo in ast.walk(arbol)
        if isinstance(metodo, ast.FunctionDef | ast.AsyncFunctionDef)
        for nodo in ast.walk(metodo)
        if isinstance(nodo, ast.Attribute) and nodo.attr == "_path_validator" and isinstance(nodo.ctx, ast.Load)
    }
    assert lecturas == {"_make_path_resolver"}

    entregados = {
        (nodo.func.id if isinstance(nodo.func, ast.Name) else ast.unparse(nodo.func)): ast.unparse(kw.value)
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        for kw in nodo.keywords
        if kw.arg == "path_validator"
    }
    assert entregados == {
        "GrassRuntimeDepsProvider": "self._modding_validator",
        "AssetConflictScanner": "self._modding_validator",
        "build_orchestration_composition": "self._modding_validator",
        "PathResolutionService": "resolution_validator",
    }
