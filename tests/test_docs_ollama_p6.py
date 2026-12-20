"""Mientras P6 (Ollama local) siga abierto, ningún doc promete que Ollama funciona.

El gateway de red bloquea ``localhost`` (no está en ``ALLOWED_HOSTS`` y
``SafeResolver`` rechaza loopback), así que el chat con Ollama falla. Los docs
decían «LLM local, sin API key» y el usuario nuevo elegía justo ese.

La propiedad: *todo doc de usuario u operador que nombre Ollama avisa que está
bloqueado mientras P6 figure en el inventario de pendientes*, y el asistente
``first_run.py`` avisa en el momento de elegirlo. La familia se enumera por
glob, no por lista: un doc nuevo que mencione Ollama sin el aviso rompe el test.
Cuando P6 se cierre, este test deja de exigir el aviso por sí solo.
"""

from __future__ import annotations

import pathlib
import re

RAIZ = pathlib.Path(__file__).resolve().parent.parent
PENDIENTES = RAIZ / "docs" / "pending_ooda_status.md"

# Docs de usuario y operador. docs/validation, docs/audits y el propio
# inventario de pendientes son registros históricos, no promesas al usuario.
GLOBS_DE_DOCS = (
    "README.md",
    "QUICKSTART.md",
    "DEPLOYMENT.md",
    "docs/user/**/*.md",
    "docs/api/**/*.md",
    "docs/operations/**/*.md",
)


def _p6_abierto() -> bool:
    return "**P6 — Ollama local.**" in PENDIENTES.read_text(encoding="utf-8")


def _docs_que_nombran_ollama() -> list[pathlib.Path]:
    encontrados: set[pathlib.Path] = set()
    for patron in GLOBS_DE_DOCS:
        for ruta in RAIZ.glob(patron):
            if re.search(r"ollama", ruta.read_text(encoding="utf-8"), re.IGNORECASE):
                encontrados.add(ruta)
    return sorted(encontrados)


def test_la_familia_no_esta_vacia() -> None:
    # Si el glob deja de encontrar docs, el test de abajo pasaría en vacío.
    assert len(_docs_que_nombran_ollama()) >= 5


def test_todo_doc_que_nombra_ollama_avisa_p6_mientras_este_abierto() -> None:
    if not _p6_abierto():
        return
    sin_aviso = [
        str(ruta.relative_to(RAIZ))
        for ruta in _docs_que_nombran_ollama()
        if "P6" not in ruta.read_text(encoding="utf-8")
    ]
    assert sin_aviso == []


def test_el_asistente_avisa_al_elegir_ollama_mientras_p6_este_abierto() -> None:
    if not _p6_abierto():
        return
    fuente = (RAIZ / "local_scripts" / "scripts" / "first_run.py").read_text(encoding="utf-8")
    rama = fuente.split('elif provider == "ollama":', 1)[1].split("else:", 1)[0]
    assert "Ollama todavía no funciona" in rama
