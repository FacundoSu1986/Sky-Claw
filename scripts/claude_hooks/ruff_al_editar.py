"""Hook PostToolUse (Edit|Write|MultiEdit): pasa ruff sobre el archivo Python editado.

Mismo alcance que el gate "Lint" de CI: solo ``.py`` bajo ``sky_claw/``, ``scripts/`` o
``tests/`` del proyecto (``CLAUDE_PROJECT_DIR``). Corre ``ruff check --fix`` y después
``ruff format`` con la config del repo (cwd = raíz del proyecto).

Salidas:

* 0: nada que hacer, o el archivo quedó limpio;
* 2: quedaron errores que ruff no arregla (stderr le llega al modelo);
* 1: no hay ruff a la vista (aviso no bloqueante: mejor que un éxito falso).

Busca ruff en el ``.venv`` del proyecto, al lado del intérprete y en ``PATH``, en ese orden.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

_RAICES_DEL_GATE = {"sky_claw", "scripts", "tests"}


def _buscar_ruff(proyecto: Path) -> str | None:
    candidatos = [
        proyecto / ".venv" / "Scripts" / "ruff.exe",
        proyecto / ".venv" / "bin" / "ruff",
        Path(sys.executable).parent / "ruff.exe",
        Path(sys.executable).parent / "ruff",
    ]
    for candidato in candidatos:
        if candidato.is_file():
            return str(candidato)
    return shutil.which("ruff")


def _relativo_al_gate(archivo: Path, proyecto: Path) -> Path | None:
    if archivo.suffix != ".py":
        return None
    try:
        relativo = archivo.resolve().relative_to(proyecto.resolve())
    except (ValueError, OSError):
        return None
    if len(relativo.parts) < 2 or relativo.parts[0] not in _RAICES_DEL_GATE:
        return None
    return relativo


def main() -> int:
    # Claude Code lee stderr como UTF-8; la consola de Windows usaría cp1252 y rompería las tildes.
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    try:
        entrada = json.loads(sys.stdin.read())
        ruta = entrada.get("tool_input", {}).get("file_path")
        cwd = entrada.get("cwd")
    except (ValueError, AttributeError) as error:
        print(f"ruff_al_editar: entrada ilegible ({error})", file=sys.stderr)
        return 1
    if not isinstance(ruta, str) or not ruta:
        return 0

    proyecto = Path(os.environ.get("CLAUDE_PROJECT_DIR") or (cwd if isinstance(cwd, str) else None) or os.getcwd())
    archivo = Path(ruta) if Path(ruta).is_absolute() else proyecto / ruta
    relativo = _relativo_al_gate(archivo, proyecto)
    if relativo is None or not archivo.is_file():
        return 0

    ruff = _buscar_ruff(proyecto)
    if ruff is None:
        print(
            "ruff_al_editar: no encontré ruff (ni en .venv ni en PATH); el gate Lint de CI lo va a correr. "
            "Creá el venv con `uv sync --extra dev`.",
            file=sys.stderr,
        )
        return 1

    def correr(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [ruff, *args, "--force-exclude", str(relativo)],
            cwd=proyecto,
            capture_output=True,
            text=True,
            timeout=50,
        )

    chequeo = correr("check", "--fix", "--output-format=concise")
    formato = correr("format")
    if chequeo.returncode != 0 or formato.returncode != 0:
        salida = "\n".join(s.strip() for s in (chequeo.stdout, chequeo.stderr, formato.stderr) if s.strip())
        print(f"ruff_al_editar: quedaron errores en {relativo.as_posix()}:\n{salida}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
