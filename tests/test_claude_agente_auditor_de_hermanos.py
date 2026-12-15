"""Ancla del subagente de Claude Code ``.claude/agents/auditor-de-hermanos.md``.

El subagente audita un diff buscando el defecto dominante del repo (AGENTS.md, «arreglar un
hermano y no al otro»). Su valor depende de dos propiedades que se pudren en silencio:

* *es de solo lectura*: un auditor que puede editar arregla el hermano por su cuenta y el
  autor nunca ve la tabla. Las herramientas se congelan por igualdad literal.
* *el mapa de superficies que cita existe*: si se renombra ``LLMRouter`` o se mueve
  ``tool_dispatcher.py``, el agente seguiría mandando a buscar en un lugar que ya no está.
  Toda referencia ``ruta:Símbolo`` y toda ruta del repo citada en el prompt se verifica
  contra el árbol real.

También se fija que ``.gitignore`` deje versionar ``.claude/agents/``.

**Límite:** el test verifica que el mapa apunte a código vivo, no que esté completo: una
superficie nueva (otro canal de chat, otro dispatcher) hay que agregarla a mano.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

_RAIZ = Path(__file__).resolve().parent.parent
_AGENTE = _RAIZ / ".claude" / "agents" / "auditor-de-hermanos.md"


def _partes() -> tuple[dict[str, str], str]:
    texto = _AGENTE.read_text(encoding="utf-8")
    assert texto.startswith("---\n"), "falta el frontmatter"
    cabecera, cuerpo = texto[4:].split("\n---\n", 1)
    campos: dict[str, str] = {}
    for linea in cabecera.splitlines():
        if ":" in linea and not linea.startswith(" "):
            clave, valor = linea.split(":", 1)
            campos[clave.strip()] = valor.strip()
    return campos, cuerpo


def test_frontmatter_congelado_y_de_solo_lectura() -> None:
    campos, _ = _partes()
    assert campos["name"] == _AGENTE.stem
    assert campos["tools"] == "Read, Grep, Glob, Bash"
    assert campos["model"] == "sonnet"
    assert campos["description"]


def _referencias_a_simbolos(cuerpo: str) -> list[tuple[str, str]]:
    return re.findall(r"`([\w./-]+\.py):(\w+)`", cuerpo)


def test_cada_simbolo_citado_existe_en_su_archivo() -> None:
    _, cuerpo = _partes()
    referencias = _referencias_a_simbolos(cuerpo)
    assert len(referencias) >= 6, "el mapa de superficies quedó vacío"
    faltantes = []
    for ruta, simbolo in referencias:
        archivo = _RAIZ / ruta
        patron = re.compile(rf"^\s*(?:class|def|async def)\s+{simbolo}\b|^{simbolo}\s*[:=]", re.MULTILINE)
        if not archivo.is_file() or not patron.search(archivo.read_text(encoding="utf-8")):
            faltantes.append(f"{ruta}:{simbolo}")
    assert not faltantes, f"el agente cita símbolos que ya no existen: {faltantes}"


def test_cada_ruta_citada_existe() -> None:
    _, cuerpo = _partes()
    rutas = set(re.findall(r"`((?:sky_claw|tests|docs|scripts)/[\w./-]+?\.(?:py|md))(?::\w+)?`", cuerpo))
    assert rutas
    faltantes = sorted(r for r in rutas if not (_RAIZ / r).is_file())
    assert not faltantes, f"el agente cita rutas que ya no existen: {faltantes}"


@pytest.mark.skipif(shutil.which("git") is None or not (_RAIZ / ".git").exists(), reason="distribución sin git")
def test_gitignore_versiona_los_agentes() -> None:
    resultado = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", ".claude/agents/auditor-de-hermanos.md"],
        cwd=_RAIZ,
        capture_output=True,
        text=True,
    )
    assert resultado.returncode == 1, "`.claude/agents/` quedó ignorado: el agente no entraría al repo"
