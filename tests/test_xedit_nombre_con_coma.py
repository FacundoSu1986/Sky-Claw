"""El nombre habitual del Bashed Patch debe sobrevivir al viaje de ida y vuelta por xEdit."""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from sky_claw.local.xedit import runner as modulo
from sky_claw.local.xedit.conflict_analyzer import parse_conflict_lines
from sky_claw.local.xedit.output_parser import XEditOutputParser
from sky_claw.local.xedit.runner import ScriptGenerator, XEditRunner, XEditScriptError, XEditValidationError

PARCHE = "Bashed Patch, 0.esp"
ENTRADAS = {
    "_validate_inputs": "run_script",
    "quick_auto_clean": "quick_auto_clean",
    "run_dynamic_script": "run_dynamic_script",
    "launch_interactive": "launch_interactive",
}


def test_todos_los_validadores_de_nombre_tienen_un_caso() -> None:
    arbol = ast.parse(Path(modulo.__file__).read_text(encoding="utf-8"))
    funciones = {
        f.name
        for f in ast.walk(arbol)
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
        if any(isinstance(n, ast.Name) and n.id == "_SAFE_PLUGIN_NAME" for n in ast.walk(f))
    }
    assert funciones == {*ENTRADAS, "generate_merge_script"}


@pytest.mark.parametrize("entrada", ENTRADAS.values())
async def test_cada_lanzador_envia_el_nombre_en_un_solo_argumento(tmp_path: Path, monkeypatch, entrada: str) -> None:
    exe = tmp_path / "SSEEdit.exe"
    exe.touch()
    runner = XEditRunner(xedit_path=exe, game_path=tmp_path, output_dir=tmp_path)
    # Ningún caso abre xEdit ni limpia un plugin. Se verifica el límite de la invocación.
    lanzar = AsyncMock(return_value=("", "", 0, False))
    monkeypatch.setattr(runner, "_execute_headless", lanzar)
    monkeypatch.setattr(modulo, "spawn_detached", lanzar)
    invocar = {
        "run_script": lambda n: runner.run_script("list_all_conflicts.pas", [n]),
        "quick_auto_clean": lambda n: runner.quick_auto_clean(n),
        "run_dynamic_script": lambda n: runner.run_dynamic_script("unit test; end.", [n]),
        "launch_interactive": lambda n: runner.launch_interactive([n]),
    }
    assert invocar.keys() == set(ENTRADAS.values())
    for invalido in ("../" + PARCHE, "A,\\B.esp", "A,|B.esp", "A, B.exe", PARCHE + "\n"):
        with pytest.raises(XEditValidationError):
            await invocar[entrada](invalido)
    lanzar.assert_not_awaited()
    await invocar[entrada](PARCHE)
    lanzar.assert_awaited_once()
    argumentos = lanzar.await_args.args[0]
    assert argumentos.count(PARCHE) == 1
    assert "Bashed Patch" not in argumentos and "0.esp" not in argumentos


def test_el_generador_conserva_el_nombre_de_salida() -> None:
    assert f"'{PARCHE}'" in ScriptGenerator.generate_merge_script(PARCHE, ["LVLI"])
    with pytest.raises(XEditScriptError):
        ScriptGenerator.generate_merge_script("A,|B.esp", ["LVLI"])


@pytest.mark.parametrize(
    ("ganador", "campo", "esperados"),
    [
        (PARCHE, "Mod.esp,Skyrim.esm", ["Mod.esp", "Skyrim.esm"]),
        ("Final.esp", "Bashed Patch, 0.esp,Skyrim.esm", [PARCHE, "Skyrim.esm"]),
        ("Final.esp", '"Bashed Patch, 0.esp"', [PARCHE]),
        ("Final.esp", '"Bashed Patch, 0.esp",Mod.esp,"Base, 1.esm"', [PARCHE, "Mod.esp", "Base, 1.esm"]),
        ("Final.esp", 'Mod.esp,"Otro.esp, 1.esl"', ["Mod.esp", "Otro.esp, 1.esl"]),
    ],
)
def test_el_analizador_y_el_informe_no_inventan_plugins(ganador, campo, esperados) -> None:
    linea = f"CONFLICT|00016577|LItemWeaponMace|LVLI|{ganador}|{campo}"
    (registro,) = parse_conflict_lines(linea)
    (informe,) = XEditOutputParser.parse_conflict_report(linea)
    assert registro.losers == informe["losers"] == esperados
    assert registro.winner == informe["winner"] == ganador


def test_el_script_protege_la_coma_tanto_del_master_como_de_cada_override() -> None:
    script = (Path(modulo.__file__).parent / "scripts" / "list_all_conflicts.pas").read_text(encoding="utf-8")
    campos = [
        linea.strip() for linea in script.splitlines() if "loserList := loserList +" in linea and "',';" not in linea
    ]
    assert campos == [
        "loserList := loserList + NombrePerdedor(overrideRec);",
        "loserList := loserList + NombrePerdedor(masterRec);",
    ]
    assert """Result := '"' + Result + '"';""" in script
