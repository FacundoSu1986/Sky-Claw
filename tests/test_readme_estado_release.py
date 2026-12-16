"""El README declara como último `.exe` publicado la última versión cortada del CHANGELOG.

Ancla del drift corregido tras publicar v0.3.0: el README seguía diciendo que el
último publicado era v0.2.4 y que v0.3.0 «se publica al empujar el tag».
"""

from __future__ import annotations

import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def _fila_exe() -> str:
    for linea in (RAIZ / "README.md").read_text(encoding="utf-8").splitlines():
        if linea.startswith("| Ejecutable `.exe`"):
            return linea
    raise AssertionError("el README no tiene la fila «Ejecutable `.exe`»")


def test_readme_declara_publicada_la_ultima_version_del_changelog() -> None:
    # Arrange — la versión sale de git (hatch vcs); la fuente versionada es el CHANGELOG
    changelog = (RAIZ / "CHANGELOG.md").read_text(encoding="utf-8")
    cortada = re.search(r"^## \[([0-9]+\.[0-9]+\.[0-9]+)\]", changelog, re.MULTILINE)
    assert cortada is not None
    version = cortada.group(1)
    fila = _fila_exe()

    # Act
    publicado = re.search(r"Último publicado: \[`v([0-9.]+)`\]", fila)

    # Assert
    assert publicado is not None, fila
    assert publicado.group(1) == version
    assert f"releases/tag/v{version}" in fila
    assert "se publica al empujar el tag" not in fila
