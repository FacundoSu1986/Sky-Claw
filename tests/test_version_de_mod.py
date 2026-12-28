"""La versión que MO2 guardó de un mod, comparada con la que publica Nexus (#1277, paso 3).

MO2 no guarda lo que escribió el autor: lo pasa a cuatro números y a veces le agrega un prefijo. Los casos salen de
``VersionInfo::canonicalString`` y ``VersionInfo::parse`` de MO2 (``modorganizer-uibase``).
"""

from __future__ import annotations

import pytest

from sky_claw.local.mo2.version_de_mod import hay_version_mas_nueva, para_mostrar, se_puede_comparar

#: Lo que publica Nexus → cómo lo guarda MO2 en el ``meta.ini``.
_LA_MISMA_VERSION = [
    ("5.2", "5.2.0.0"),
    ("5.2", "5.2"),
    ("1", "1.0.0.0"),
    ("v1.4", "1.4.0.0"),
    ("V 1.4", "1.4"),
    ("1.05", "f1.05"),
    ("1.5", "f1.5"),
    ("1.0.1a", "1.0.1.0a"),
    ("1.0.1a", "n1.0.1.0a"),
    ("1.0 beta 2", "1.0.0.0b2"),
    ("1.0-beta", "1.0.0.0b-"),
    ("2.0 RC1", "2.0.0.0rc1"),
    ("1.0 alpha", "1.0.0.0a"),
    ("1.0 and fixes", "1.0.0.0and fixes"),
    ("5.2SE", "5.2.0.0SE"),
    ("1.0B1", "1.0.0.0B1"),
    ("5.2 SE", "5.2.0.0SE"),
    ("1.2.3.4.5", "1.2.3.4.5"),
    ("2024.03.15", "2024.3.15.0"),
    ("Final", "1.0.0.0"),
    # No entra en el entero de MO2, que guarda cero.
    ("202403151230", "0.0.0.0"),
]


@pytest.mark.parametrize(("en_nexus", "en_mo2"), _LA_MISMA_VERSION)
def test_la_misma_version_escrita_de_las_dos_formas_no_es_una_actualizacion(en_nexus: str, en_mo2: str) -> None:
    assert hay_version_mas_nueva(en_mo2, en_nexus) is False


@pytest.mark.parametrize(
    ("instalada", "en_nexus"),
    [
        ("5.1.0.0", "5.2"),
        ("1.9.0.0", "1.10"),
        ("1.0.0.0", "1.0.0.1"),
        ("f1.05", "1.1"),
        ("2.8.0.0", "2.81"),
        ("f1.05", "1.05.1"),
        ("1.0.0.0b2", "1.0"),
        ("1.0.0.0a", "1.0 beta"),
        ("1.0.0.0rc9", "1.0 rc10"),
        ("n1.0.1.0a", "1.0.1c"),
        ("5.2.0.0", "5.2SE"),
        # Para MO2 solo la minúscula es beta: la «B» suele ser una revisión posterior.
        ("1.2.0.0", "1.2B"),
        ("1.0.0.0", "2024.03.15"),
    ],
)
def test_una_version_mas_nueva_se_detecta_y_al_reves_no(instalada: str, en_nexus: str) -> None:
    assert hay_version_mas_nueva(instalada, en_nexus) is True
    assert hay_version_mas_nueva(en_nexus, instalada) is False


@pytest.mark.parametrize(
    "instalada",
    [
        pytest.param("", id="vacia"),
        pytest.param(None, id="sin-dato"),
        # MO2 pone la fecha del archivo cuando no sabe la versión: no dice qué hay instalado.
        pytest.param("d2024.3.15.0", id="fecha-del-archivo"),
        pytest.param("Release", id="sin-numeros"),
    ],
)
def test_sin_saber_que_hay_instalado_no_se_afirma_nada(instalada: str | None) -> None:
    assert se_puede_comparar(instalada) is False
    assert hay_version_mas_nueva(instalada, "9.9") is None


@pytest.mark.parametrize("en_nexus", ["", None, "Release"])
def test_si_nexus_no_da_una_version_tampoco(en_nexus: str | None) -> None:
    assert hay_version_mas_nueva("1.0.0.0", en_nexus) is None


def test_una_d_que_no_es_fecha_es_una_version() -> None:
    assert hay_version_mas_nueva("d1.5.0.0", "1.6") is True


def test_un_numero_larguisimo_no_corta() -> None:
    """``int()`` rechaza textos de más de 4300 dígitos, y esto llega de Nexus."""
    assert hay_version_mas_nueva("1.0.0.0", "9" * 5000) is False
    assert hay_version_mas_nueva("1.0.0.0", "1.0 beta " + "9" * 5000) is False


@pytest.mark.parametrize(
    ("en_mo2", "en_el_panel"),
    [
        ("5.2.0.0", "5.2"),
        ("1.0.0.0", "1.0"),
        ("1.0.0.10", "1.0.0.10"),
        ("1.10.0.0", "1.10"),
        ("1.0.1.0a", "1.0.1a"),
        ("n1.0.1.0a", "1.0.1a"),
        ("f1.05", "1.05"),
        ("d1.5.0.0", "1.5"),
        # Es una fecha y no la versión: sin la «d» parecería una.
        ("d2024.3.15.0", "d2024.3.15.0"),
        ("5", "5"),
        ("Release", "Release"),
        ("", ""),
    ],
)
def test_en_el_panel_se_ve_como_la_escribio_el_autor(en_mo2: str, en_el_panel: str) -> None:
    assert para_mostrar(en_mo2) == en_el_panel
