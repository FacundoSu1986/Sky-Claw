"""Los enlaces relativos de la documentación normativa apuntan a algo que existe.

El ADR 0020 citaba cuatro veces como «evidencia versionada» un informe que nunca se subió: quien lo leía no
tenía forma de saber que la prueba faltaba. Se enumeran todos los ADR, runbooks, guías de agentes y ``AGENTS.md``;
``docs/design`` queda afuera a propósito (hay secciones en cuarentena de ``CLEAN_ROOM.md`` que no se leen).
"""

from __future__ import annotations

import pathlib
import re

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_ENLACE_RELATIVO = re.compile(r"\]\((?!https?:|mailto:|#)([^)\s#]+)(?:#[^)]*)?\)")


def _documentos() -> list[pathlib.Path]:
    carpetas = ("docs/adr", "docs/operations", "docs/agents")
    normativos = [archivo for carpeta in carpetas for archivo in (_RAIZ / carpeta).rglob("*.md")]
    return sorted([*normativos, _RAIZ / "AGENTS.md", *(_RAIZ / "sky_claw").rglob("AGENTS.md")])


def test_ningun_enlace_relativo_de_la_documentacion_normativa_esta_roto() -> None:
    documentos = _documentos()
    assert len(documentos) > 20, "el barrido no encontró la documentación: no estaría probando nada"

    rotos = [
        (documento.relative_to(_RAIZ).as_posix(), enlace)
        for documento in documentos
        for enlace in _ENLACE_RELATIVO.findall(documento.read_text(encoding="utf-8"))
        if not (documento.parent / enlace).exists()
    ]

    assert rotos == []
