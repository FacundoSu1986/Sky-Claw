"""Ancla del hook PostToolUse que pasa ruff sobre cada archivo Python que edita Claude Code.

El gate "Lint" de CI exige ``ruff check`` **y** ``ruff format --check`` sobre ``sky_claw/``,
``scripts/`` y ``tests/``. Un error de formato que aparece recién en CI cuesta otra vuelta
de la suite de Windows; el hook ``scripts/claude_hooks/ruff_al_editar.py`` lo corrige en el
momento sobre el archivo editado.

Propiedades que se fijan acá:

* *el alcance es el del gate*: solo ``.py`` bajo las tres raíces que CI mira; el resto
  (docs, ``local_scripts/``, archivos fuera del proyecto) no se toca.
* *lo que ruff no puede arreglar vuelve a Claude*: exit 2 con la salida de ruff en stderr
  (en PostToolUse, exit 2 le muestra stderr al modelo).
* *sin ruff no hay silencio*: exit 1 (aviso no bloqueante) en vez de un éxito falso.

**Límite:** corre ruff sobre el archivo editado, no sobre el árbol; un import roto en otro
archivo lo sigue atajando CI.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_HOOK = Path(__file__).resolve().parent.parent / "scripts" / "claude_hooks" / "ruff_al_editar.py"

_MAL_FORMATEADO = "import os\nimport sys\nx=1\nprint( sys.argv ,x)\n"
_FORMATEADO = "import sys\n\nx = 1\nprint(sys.argv, x)\n"


def _correr_hook(
    proyecto: Path, archivo: Path | str, *, path_extra: str | None = None, tool: str = "Edit"
) -> subprocess.CompletedProcess[str]:
    entorno = dict(os.environ, CLAUDE_PROJECT_DIR=str(proyecto))
    interprete = sys.executable
    if path_extra is not None:
        # Sin ruff a la vista: PATH vacío y el intérprete base (el del venv tiene ruff al lado).
        entorno["PATH"] = path_extra
        interprete = getattr(sys, "_base_executable", sys.executable)
    entrada = {"tool_name": tool, "cwd": str(proyecto), "tool_input": {"file_path": str(archivo)}}
    return subprocess.run(
        [interprete, str(_HOOK)],
        input=json.dumps(entrada),
        capture_output=True,
        text=True,
        cwd=proyecto,
        env=entorno,
        timeout=60,
    )


@pytest.mark.parametrize("raiz", ["sky_claw", "scripts", "tests"])
@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit"])
def test_formatea_y_corrige_dentro_de_las_raices_del_gate(tmp_path: Path, raiz: str, tool: str) -> None:
    archivo = tmp_path / raiz / "sub" / "modulo.py"
    archivo.parent.mkdir(parents=True)
    archivo.write_text(_MAL_FORMATEADO, encoding="utf-8")

    resultado = _correr_hook(tmp_path, archivo, tool=tool)

    assert resultado.returncode == 0, resultado.stderr
    assert archivo.read_text(encoding="utf-8") == _FORMATEADO


@pytest.mark.parametrize(
    "relativo",
    ["local_scripts/modulo.py", "docs/modulo.py", "modulo.py", "sky_claw/notas.md", "tests/datos.toml"],
)
def test_no_toca_nada_fuera_del_alcance_del_gate(tmp_path: Path, relativo: str) -> None:
    archivo = tmp_path / relativo
    archivo.parent.mkdir(parents=True, exist_ok=True)
    archivo.write_text(_MAL_FORMATEADO, encoding="utf-8")

    resultado = _correr_hook(tmp_path, archivo)

    assert resultado.returncode == 0, resultado.stderr
    assert archivo.read_text(encoding="utf-8") == _MAL_FORMATEADO


def test_no_toca_archivos_fuera_del_proyecto(tmp_path: Path) -> None:
    proyecto = tmp_path / "proyecto"
    (proyecto / "sky_claw").mkdir(parents=True)
    ajeno = tmp_path / "otro" / "sky_claw" / "modulo.py"
    ajeno.parent.mkdir(parents=True)
    ajeno.write_text(_MAL_FORMATEADO, encoding="utf-8")

    resultado = _correr_hook(proyecto, ajeno)

    assert resultado.returncode == 0, resultado.stderr
    assert ajeno.read_text(encoding="utf-8") == _MAL_FORMATEADO


def test_acepta_ruta_relativa_al_proyecto(tmp_path: Path) -> None:
    archivo = tmp_path / "sky_claw" / "modulo.py"
    archivo.parent.mkdir()
    archivo.write_text(_MAL_FORMATEADO, encoding="utf-8")

    resultado = _correr_hook(tmp_path, "sky_claw/modulo.py")

    assert resultado.returncode == 0, resultado.stderr
    assert archivo.read_text(encoding="utf-8") == _FORMATEADO


def test_lo_que_ruff_no_arregla_vuelve_a_claude_con_exit_2(tmp_path: Path) -> None:
    archivo = tmp_path / "sky_claw" / "modulo.py"
    archivo.parent.mkdir()
    archivo.write_text("def f():\n    return nombre_inexistente\n", encoding="utf-8")

    resultado = _correr_hook(tmp_path, archivo)

    assert resultado.returncode == 2
    assert "F821" in resultado.stderr


def test_un_error_de_sintaxis_vuelve_a_claude_con_exit_2(tmp_path: Path) -> None:
    archivo = tmp_path / "tests" / "test_roto.py"
    archivo.parent.mkdir()
    archivo.write_text("def f(:\n    pass\n", encoding="utf-8")

    resultado = _correr_hook(tmp_path, archivo)

    assert resultado.returncode == 2
    assert resultado.stderr.strip()


def test_sin_ruff_avisa_en_vez_de_dar_exito_falso(tmp_path: Path) -> None:
    archivo = tmp_path / "sky_claw" / "modulo.py"
    archivo.parent.mkdir()
    archivo.write_text(_MAL_FORMATEADO, encoding="utf-8")

    resultado = _correr_hook(tmp_path, archivo, path_extra=str(tmp_path / "vacio"))

    assert resultado.returncode == 1
    assert "ruff" in resultado.stderr
    assert archivo.read_text(encoding="utf-8") == _MAL_FORMATEADO


def test_entrada_sin_ruta_no_hace_nada(tmp_path: Path) -> None:
    entrada = json.dumps({"tool_name": "Edit", "tool_input": {}})
    resultado = subprocess.run(
        [sys.executable, str(_HOOK)], input=entrada, capture_output=True, text=True, cwd=tmp_path, timeout=60
    )
    assert resultado.returncode == 0, resultado.stderr
