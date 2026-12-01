"""F-04 (smoke r0_loot_1) — un LOOT bajo MO2 nunca toca el load order del HOST.

Propiedad del mecanismo: *en el camino brokered, los únicos archivos de load order que
Sky-Claw snapshotea, compara y restaura son los del perfil de MO2*. En el rig, el
manifiesto incluía ``%LOCALAPPDATA%\\Skyrim Special Edition\\plugins.txt`` del host: un
rollback lo habría reescrito. Bajo USVFS LOOT escribe en el perfil; el host no es
de esta corrida. El ancla enumera TODO constructor de runner con ``mutation_targets``.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from sky_claw.local.mo2.load_order import LoadOrderFileResolver

RAIZ = pathlib.Path(__file__).resolve().parents[1]


def _host_y_perfil(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    host = tmp_path / "LocalAppData"
    (host / "Skyrim Special Edition").mkdir(parents=True)
    (host / "Skyrim Special Edition" / "plugins.txt").write_text("*Host.esp\n")
    mo2 = tmp_path / "MO2"
    perfil = mo2 / "profiles" / "Default"
    perfil.mkdir(parents=True)
    (perfil / "plugins.txt").write_text("*Mod.esp\n")
    (perfil / "loadorder.txt").write_text("Mod.esp\n")
    return host, mo2


def test_solo_perfil_excluye_el_load_order_del_host(tmp_path: pathlib.Path) -> None:
    host, mo2 = _host_y_perfil(tmp_path)

    rutas = LoadOrderFileResolver(local_app_data=host, mo2_root=mo2, solo_perfil=True).resolve()

    assert rutas.sources == ("mo2_profile",)
    assert all(ruta.is_relative_to(mo2.resolve()) for ruta in rutas.files)
    assert len(rutas.files) == 2


def test_sin_solo_perfil_el_resolver_conserva_su_conducta(tmp_path: pathlib.Path) -> None:
    host, mo2 = _host_y_perfil(tmp_path)

    rutas = LoadOrderFileResolver(local_app_data=host, mo2_root=mo2).resolve()

    assert "localappdata" in rutas.sources


def _funciones_con_mutation_targets() -> list[tuple[str, ast.AST]]:
    sitios: list[tuple[str, ast.AST]] = []
    for ruta in sorted((RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for funcion in ast.walk(arbol):
            if not isinstance(funcion, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            llamadas = [n for n in ast.walk(funcion) if isinstance(n, ast.Call)]
            if any(k.arg == "mutation_targets" for c in llamadas for k in c.keywords) and any(
                isinstance(c.func, ast.Name) and c.func.id == "LoadOrderFileResolver" for c in llamadas
            ):
                sitios.append((f"{ruta.relative_to(RAIZ).as_posix()}::{funcion.name}", funcion))
    return sitios


def test_los_constructores_de_runner_vfs_estan_enumerados() -> None:
    assert sorted(nombre for nombre, _ in _funciones_con_mutation_targets()) == [
        "sky_claw/local/mo2/brokered_loot.py::build_vfs_loot_runner",
        "sky_claw/local/mo2/brokered_loot.py::for_profile",
        "sky_claw/local/tools/loot_service.py::_ensure_loot_runner",
    ]


def test_todo_resolver_que_alimenta_mutation_targets_es_solo_perfil() -> None:
    for nombre, funcion in _funciones_con_mutation_targets():
        for nodo in ast.walk(funcion):
            if (
                isinstance(nodo, ast.Call)
                and isinstance(nodo.func, ast.Name)
                and nodo.func.id == "LoadOrderFileResolver"
            ):
                kwargs = {k.arg: k.value for k in nodo.keywords}
                valor = kwargs.get("solo_perfil")
                assert isinstance(valor, ast.Constant) and valor.value is True, nombre


# =============================================================================
# Control de cierre: LOOT abrió el juego esperado (caso I)
# =============================================================================

from sky_claw.local.loot.debug_log import read_loot_log_findings  # noqa: E402
from sky_claw.local.loot.execution_witness import LOOT_DEBUG_LOG_FILENAME  # noqa: E402
from sky_claw.local.loot.outcome import (  # noqa: E402
    LootSortFailureReason,
    LootSortOutcome,
    classify_loot_sort,
)
from tests._loot_witness import TESTIGO_FRESCO  # noqa: E402

#: Línea real del LOOTDebugLog del rig (r0_loot_1, intento 7 de R1): libloot escapa
#: las barras de la ruta.
_LINEA_HOST = (
    '[20:25:31.402113] [info]: Attempting to create a game handle for game type "The Elder Scrolls V: '
    'Skyrim Special Edition" with game path "G:\\\\SteamLibrary\\\\steamapps\\\\common\\\\Skyrim Special Edition"\n'
)
_LINEA_RIG = _LINEA_HOST.replace(
    "G:\\\\SteamLibrary\\\\steamapps\\\\common\\\\Skyrim Special Edition", "G:\\\\SkyClaw_R0_Rig_G\\\\skyrim"
)


def _log_con(tmp_path: pathlib.Path, linea: str) -> pathlib.Path:
    (tmp_path / LOOT_DEBUG_LOG_FILENAME).write_text("[20:25:30.000001] [info]: Running 64-bit LOOT\n" + linea)
    return tmp_path


def test_el_lector_extrae_la_ruta_del_juego_que_abrio_loot(tmp_path: pathlib.Path) -> None:
    hallazgos = read_loot_log_findings(_log_con(tmp_path, _LINEA_HOST))
    assert hallazgos is not None
    assert hallazgos.game_path == "G:\\SteamLibrary\\steamapps\\common\\Skyrim Special Edition"


def test_sin_la_linea_del_game_handle_la_ruta_es_none(tmp_path: pathlib.Path) -> None:
    hallazgos = read_loot_log_findings(_log_con(tmp_path, ""))
    assert hallazgos is not None and hallazgos.game_path is None


_SEM = (("p", ((b"A.esp", True),)),)
_SEM_OTRO = (("p", ((b"B.esp", True),)),)


def _clasificar(esperado: str | None, logueado: str | None) -> object:
    return classify_loot_sort(
        process_success=True,
        process_detail="",
        witness=TESTIGO_FRESCO,
        before=_SEM,
        after=_SEM_OTRO,
        game_path_expected=esperado,
        game_path_logged=logueado,
    )


def test_otro_juego_es_fail_wrong_game() -> None:
    veredicto = _clasificar(r"G:\SkyClaw_R0_Rig_G\skyrim", r"G:\SteamLibrary\steamapps\common\Skyrim Special Edition")
    assert veredicto.outcome is LootSortOutcome.FAIL
    assert veredicto.failure_reason is LootSortFailureReason.WRONG_GAME
    assert "SteamLibrary" in veredicto.detail


@pytest.mark.parametrize(
    "logueado",
    [
        r"G:\SkyClaw_R0_Rig_G\skyrim",
        r"g:\skyclaw_r0_rig_g\SKYRIM",
        "G:/SkyClaw_R0_Rig_G/skyrim/",
        r"G:\SkyClaw_R0_Rig_G\skyrim\\",
    ],
)
def test_el_mismo_juego_con_otra_grafia_no_es_fail(logueado: str) -> None:
    assert _clasificar(r"G:\SkyClaw_R0_Rig_G\skyrim", logueado).outcome is LootSortOutcome.CHANGED


def test_sin_evidencia_de_que_juego_abrio_es_inobservable() -> None:
    veredicto = _clasificar(r"G:\SkyClaw_R0_Rig_G\skyrim", None)
    assert veredicto.failure_reason is LootSortFailureReason.STATE_UNOBSERVABLE


def test_sin_expectativa_no_se_evalua() -> None:
    assert _clasificar(None, None).outcome is LootSortOutcome.CHANGED


def test_la_ruta_del_juego_se_encuentra_aunque_el_log_supere_la_cola_leida(tmp_path: pathlib.Path) -> None:
    # Codex en #1054: la línea del game handle va al principio; con >8 MiB de log
    # después quedaba fuera de la cola leída y una corrida válida daba inobservable.
    relleno = "[20:25:32.000001] [debug]: " + "x" * 100 + "\n"
    (tmp_path / LOOT_DEBUG_LOG_FILENAME).write_text(
        "[20:25:30.000001] [info]: Running 64-bit LOOT\n" + _LINEA_RIG + relleno * 90_000
    )
    hallazgos = read_loot_log_findings(tmp_path)
    assert hallazgos is not None
    assert hallazgos.game_path == "G:\\SkyClaw_R0_Rig_G\\skyrim"
