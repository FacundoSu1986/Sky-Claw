"""Ancla del cableado de los hooks de Claude Code en ``.claude/settings.json``.

Un hook que existe como script pero no está cableado no protege nada, y uno cableado con un
matcher que no cubre todas las herramientas que ejecutan comandos deja un camino abierto:
esta sesión tiene ``Bash`` **y** ``PowerShell``, y las dos llegan a git. El cableado se
congela por igualdad literal: cambiarlo es una decisión que tiene que pasar por este test.

También se fija que ``.gitignore`` deje versionar ``settings.json`` (``.claude/`` entero
estaba ignorado) sin arrastrar el estado local de cada sesión (``settings.local.json``,
``worktrees/``).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_RAIZ = Path(__file__).resolve().parent.parent
_SETTINGS = _RAIZ / ".claude" / "settings.json"
_HOOKS_DIR = _RAIZ / "scripts" / "claude_hooks"

_ESPERADO = {
    "PreToolUse": [
        {
            "matcher": "Bash|PowerShell",
            "hooks": [
                {
                    "type": "command",
                    "command": 'python "$CLAUDE_PROJECT_DIR/scripts/claude_hooks/guard_git.py"',
                    "timeout": 30,
                }
            ],
        }
    ],
    "PostToolUse": [
        {
            "matcher": "Edit|Write|MultiEdit",
            "hooks": [
                {
                    "type": "command",
                    "command": 'python "$CLAUDE_PROJECT_DIR/scripts/claude_hooks/ruff_al_editar.py"',
                    "timeout": 60,
                }
            ],
        }
    ],
}


def test_los_hooks_estan_cableados_tal_cual() -> None:
    datos = json.loads(_SETTINGS.read_text(encoding="utf-8"))
    assert datos["hooks"] == _ESPERADO


def test_todo_script_de_hook_esta_cableado_y_todo_cableado_existe() -> None:
    scripts = {p.name for p in _HOOKS_DIR.glob("*.py") if p.name != "__init__.py"}
    cableados = {
        Path(h["command"].split('"')[1]).name for eventos in _ESPERADO.values() for e in eventos for h in e["hooks"]
    }
    assert scripts == cableados


def _ignorado(ruta: str) -> bool:
    resultado = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", ruta], cwd=_RAIZ, capture_output=True, text=True
    )
    assert resultado.returncode in (0, 1), resultado.stderr
    return resultado.returncode == 0


@pytest.mark.skipif(shutil.which("git") is None or not (_RAIZ / ".git").exists(), reason="distribución sin git")
def test_gitignore_versiona_settings_y_no_el_estado_local() -> None:
    assert not _ignorado(".claude/settings.json")
    assert _ignorado(".claude/settings.local.json")
    assert _ignorado(".claude/worktrees/una-sesion/archivo.py")
    assert _ignorado(".claude/scheduled_tasks.lock")
