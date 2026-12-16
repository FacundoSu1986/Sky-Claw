"""El README declara qué `.exe` está publicado, coherente con los cortes del CHANGELOG.

Contexto: tras publicar v0.3.0 el README seguía diciendo que el último publicado era
v0.2.4 y que v0.3.0 «se publica al empujar el tag». Ese texto es un estado VÁLIDO antes
del tag; sin red el test no puede saber si el tag ya se empujó, así que no ataja ese
caso: ataja la fila atrasada más de un corte, el corte sin anunciar, la contradicción
publicado/pendiente y el link que apunta a otra versión.

Estados válidos de la fila «Ejecutable `.exe`» (el corte del CHANGELOG y el push del tag
`v*` son pasos separados, ver docs/operations/release.md):
- publicado = último corte;
- publicado = corte anterior y la fila anuncia el último corte como pendiente del tag.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
_RELEASES = "https://github.com/FacundoSu1986/Sky-Claw/releases/tag/"


def _fila_exe(readme: str) -> str:
    for linea in readme.splitlines():
        if linea.startswith("| Ejecutable `.exe`"):
            return linea
    raise AssertionError("el README no tiene la fila «Ejecutable `.exe`»")


def _cortes_del_changelog(changelog: str) -> list[str]:
    return re.findall(r"^## \[([0-9]+\.[0-9]+\.[0-9]+)\]", changelog, re.MULTILINE)


def _errores_de_la_fila(fila: str, cortes: list[str]) -> list[str]:
    """Devuelve los incumplimientos de la fila frente a los cortes (vacío = coherente)."""
    etiqueta = re.search(r"Último publicado: \[`v([0-9.]+)`\]\(([^)]+)\)", fila)
    if etiqueta is None:
        return ["la fila no declara «Último publicado: [`vX.Y.Z`](link)»"]
    publicado, link = etiqueta.groups()
    errores = []
    if link != f"{_RELEASES}v{publicado}":
        errores.append(f"el link de v{publicado} apunta a {link}")
    ultimo = cortes[0]
    if publicado == ultimo:
        if "se publica al empujar el tag" in fila:
            errores.append(f"v{ultimo} figura publicada y pendiente a la vez")
    elif len(cortes) > 1 and publicado == cortes[1]:
        if f"se publica al empujar el tag `v{ultimo}`" not in fila:
            errores.append(f"v{ultimo} está cortada pero la fila no la anuncia como pendiente del tag")
    else:
        errores.append(f"v{publicado} no es el último corte ({ultimo}) ni el anterior")
    return errores


def _fila(publicado: str, link_version: str | None = None, extra: str = "") -> str:
    link = f"{_RELEASES}v{link_version or publicado}"
    return f"| Ejecutable `.exe` | 🟡 | Último publicado: [`v{publicado}`]({link}) (fecha).{extra} |"


CORTES = ["0.3.0", "0.2.4", "0.2.3"]


@pytest.mark.parametrize(
    ("fila", "coherente"),
    [
        pytest.param(_fila("0.3.0"), True, id="publicado_el_ultimo_corte"),
        pytest.param(
            _fila("0.2.4", extra=" La `v0.3.0` se publica al empujar el tag `v0.3.0`."),
            True,
            id="corte_hecho_tag_pendiente",
        ),
        pytest.param(_fila("0.2.4"), False, id="drift_corte_sin_anunciar"),
        pytest.param(
            _fila("0.3.0", extra=" La `v0.3.0` se publica al empujar el tag `v0.3.0`."),
            False,
            id="drift_original_publicado_y_pendiente",
        ),
        pytest.param(_fila("0.3.0", link_version="0.2.4"), False, id="link_de_otra_version"),
        pytest.param(_fila("0.2.3"), False, id="dos_cortes_atrasado"),
    ],
)
def test_la_regla_enumera_estados_validos_e_invalidos(fila: str, coherente: bool) -> None:
    # Act
    errores = _errores_de_la_fila(fila, CORTES)

    # Assert
    assert (errores == []) is coherente, errores


def test_el_readme_real_es_coherente_con_el_changelog() -> None:
    # Arrange — la versión sale de git (hatch vcs); la fuente versionada es el CHANGELOG
    readme = (RAIZ / "README.md").read_text(encoding="utf-8")
    cortes = _cortes_del_changelog((RAIZ / "CHANGELOG.md").read_text(encoding="utf-8"))

    # Act
    errores = _errores_de_la_fila(_fila_exe(readme), cortes)

    # Assert
    assert cortes, "el CHANGELOG no tiene versiones cortadas"
    assert errores == []


def _soportadas_en_security(security: str) -> list[str]:
    return re.findall(r"^\| `v([0-9]+\.[0-9]+\.[0-9]+)` \| ✅ \|", security, re.MULTILINE)


def test_security_soporta_la_misma_release_que_el_readme_declara_publicada() -> None:
    # Arrange — hermano del README: la política de soporte nombra la última release publicada
    readme = (RAIZ / "README.md").read_text(encoding="utf-8")
    security = (RAIZ / "SECURITY.md").read_text(encoding="utf-8")
    etiqueta = re.search(r"Último publicado: \[`v([0-9.]+)`\]", _fila_exe(readme))
    assert etiqueta is not None
    publicado = etiqueta.group(1)

    # Act
    soportadas = _soportadas_en_security(security)
    resumen = re.search(r"The latest public release observed is `v([0-9.]+)`", security)

    # Assert
    assert soportadas == [publicado]
    assert resumen is not None
    assert resumen.group(1) == publicado
