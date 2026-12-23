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


def _p6_abierto(texto: str | None = None) -> bool:
    """¿El inventario lista P6 de Ollama? Tolera cambios de formato (negritas, guion, salto de línea):
    con la cadena literal, reformatear la línea apagaba este test en silencio."""
    if texto is None:
        texto = PENDIENTES.read_text(encoding="utf-8")
    return re.search(r"\bP6\b\W+Ollama\b", texto, re.IGNORECASE) is not None


def _avisa_de_ollama(texto: str) -> bool:
    """El aviso tiene que estar en un párrafo que hable de Ollama: un "P6" de otro tema no cuenta."""
    return any(re.search(r"\bP6\b", p) and re.search(r"ollama", p, re.IGNORECASE) for p in re.split(r"\n\s*\n", texto))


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


def test_p6_se_detecta_aunque_cambie_el_formato() -> None:
    for linea in (
        "1. **P6 — Ollama local.** Bloqueado",
        "- P6: Ollama local",
        "| P6 | Ollama |",
        "**P6** —\nOllama local",
    ):
        assert _p6_abierto(linea), linea
    assert not _p6_abierto("P6a y P6b no ejecutadas. Ollama sigue igual.")


def test_un_p6_de_otro_tema_no_cuenta_como_aviso() -> None:
    assert _avisa_de_ollama("`ollama` (hoy no funciona: pendiente P6)")
    assert not _avisa_de_ollama("Usá Ollama sin API key.\n\nP6: aviso de versión de Steam.")


def test_todo_doc_que_nombra_ollama_avisa_p6_mientras_este_abierto() -> None:
    if not _p6_abierto():
        return
    sin_aviso = [
        str(ruta.relative_to(RAIZ))
        for ruta in _docs_que_nombran_ollama()
        if not _avisa_de_ollama(ruta.read_text(encoding="utf-8"))
    ]
    assert sin_aviso == []


def test_el_asistente_avisa_al_elegir_ollama_mientras_p6_este_abierto() -> None:
    if not _p6_abierto():
        return
    fuente = (RAIZ / "local_scripts" / "scripts" / "first_run.py").read_text(encoding="utf-8")
    rama = fuente.split('elif provider == "ollama":', 1)[1].split("else:", 1)[0]
    assert "Ollama todavía no funciona" in rama
