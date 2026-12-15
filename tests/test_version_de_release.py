"""Ancla del número de versión de release: todos los puntos manuales dicen lo mismo.

La versión real del paquete sale del tag (``hatch-vcs``). Fuera de un checkout con tags
quedan literales a mano: el fallback del exe congelado en ``sky_claw/__init__.py`` y el
del empaquetador de fuentes copyleft. Si se sube uno y no el otro, el ``.exe`` y su zip
de fuentes declaran versiones distintas. Este test enumera esos puntos y los compara con
la última versión cortada en ``CHANGELOG.md``.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]

_SEMVER = re.compile(r"\d+\.\d+\.\d+")


def _fallback_de_init() -> str:
    """Literal asignado a ``__version__`` en la rama ``except PackageNotFoundError``."""
    arbol = ast.parse((RAIZ / "sky_claw" / "__init__.py").read_text(encoding="utf-8"))
    literales = [
        nodo.value.value
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "__version__" for t in nodo.targets)
        and isinstance(nodo.value, ast.Constant)
        and isinstance(nodo.value.value, str)
    ]
    assert len(literales) == 1, f"se esperaba un único literal de __version__, hay {literales!r}"
    return literales[0]


def _fallback_del_empaquetador() -> str:
    """Literales de versión que devuelve ``_resolver_version_app_desde_pyproject``."""
    arbol = ast.parse((RAIZ / "scripts" / "empaquetar_fuentes_copyleft.py").read_text(encoding="utf-8"))
    funciones = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.FunctionDef) and nodo.name == "_resolver_version_app_desde_pyproject"
    ]
    assert len(funciones) == 1
    literales = [
        nodo.value.value
        for nodo in ast.walk(funciones[0])
        if isinstance(nodo, ast.Return)
        and isinstance(nodo.value, ast.Constant)
        and isinstance(nodo.value.value, str)
        and _SEMVER.fullmatch(nodo.value.value)
    ]
    assert len(literales) == 1, f"se esperaba un único fallback de versión, hay {literales!r}"
    return literales[0]


def _ultima_version_del_changelog() -> str:
    texto = (RAIZ / "CHANGELOG.md").read_text(encoding="utf-8")
    versiones = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}$", texto, flags=re.MULTILINE)
    assert versiones, "CHANGELOG.md no tiene ninguna versión cortada"
    return versiones[0]


def test_los_puntos_manuales_de_version_coinciden_con_el_changelog() -> None:
    puntos = {
        "sky_claw/__init__.py": _fallback_de_init(),
        "scripts/empaquetar_fuentes_copyleft.py": _fallback_del_empaquetador(),
        "CHANGELOG.md": _ultima_version_del_changelog(),
    }
    assert len(set(puntos.values())) == 1, f"versiones distintas: {puntos}"


def test_el_changelog_enlaza_la_ultima_version_y_unreleased_parte_de_ella() -> None:
    version = _ultima_version_del_changelog()
    texto = (RAIZ / "CHANGELOG.md").read_text(encoding="utf-8")
    assert texto.index("## [Unreleased]") < texto.index(f"## [{version}]")
    assert f"[Unreleased]: https://github.com/FacundoSu1986/Sky-Claw/compare/v{version}...HEAD" in texto
    assert re.search(
        rf"^\[{re.escape(version)}\]: https://github\.com/FacundoSu1986/Sky-Claw/compare/v\d+\.\d+\.\d+\.\.\.v{re.escape(version)}$",
        texto,
        flags=re.MULTILINE,
    )
