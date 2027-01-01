"""Las guías de Wrye Bash distinguen el lector del programa de la compatibilidad del juego."""

import re
from pathlib import Path

import pytest

_RAIZ = Path(__file__).resolve().parents[1]
_GUIAS = {"en": "sky_claw/local/AGENTS.md", "es": "docs/pipeline/skyrim_sop.md"}
_FORMATOS = ("párrafo", "tabla")
_ERRONEO = re.compile(
    r"\b(?:inject|install|instala(?:r)?|inyecta(?:r)?)\b[^.|\n]{0,40}\bBEES\b"
    r"|(?:native incompatibility|incompatibilidad nativa)"
    r"|Wrye Bash (?:cannot process|no puede procesar|does not support|no admite)",
    re.IGNORECASE,
)


def _diagnosticos():
    puntos = {}
    for idioma, ruta in _GUIAS.items():
        texto = (_RAIZ / ruta).read_text(encoding="utf-8")
        seccion = re.split(r"^### \d+\.\d+ Wrye Bash\s*$", texto, flags=re.MULTILINE)
        assert len(seccion) == 2, ruta
        cuerpo = re.split(r"^#+ ", seccion[1], maxsplit=1, flags=re.MULTILINE)[0]
        for formato, fuente, inicio in (("párrafo", cuerpo, "- "), ("tabla", texto, "|")):
            filas = [
                linea
                for linea in fuente.splitlines()
                if linea.startswith(inicio) and "1.71" in linea and "Wrye Bash" in linea
            ]
            assert len(filas) == 1, (ruta, formato, filas)
            puntos[idioma, formato] = filas[0]
    assert set(puntos) == {(idioma, formato) for idioma in _GUIAS for formato in _FORMATOS}
    return puntos


def _verificar(linea, formato):
    assert not _ERRONEO.search(linea), linea
    assert "plugin" in linea.lower() and re.search("log|registro", linea, re.IGNORECASE), linea
    if formato == "párrafo":
        assert "1.6.1130" in linea and "BEES" in linea and "Skyrim" in linea, linea
        assert re.search("anterior|older|earlier", linea, re.IGNORECASE), linea


@pytest.mark.parametrize("idioma", _GUIAS)
@pytest.mark.parametrize("formato", _FORMATOS)
def test_el_diagnostico_no_receta_bees_para_wrye_bash(idioma, formato):
    puntos = _diagnosticos()
    _verificar(puntos[idioma, formato], formato)


@pytest.mark.parametrize("idioma", _GUIAS)
@pytest.mark.parametrize("formato", _FORMATOS)
def test_reintroducir_cualquiera_de_los_dos_errores_rompe_cada_punto(idioma, formato):
    linea = _diagnosticos()[idioma, formato]
    _verificar(linea, formato)
    for error in (
        "Inject the **BEES** mod",
        "Instalar mod BEES",
        "Wrye Bash cannot process Header 1.71 plugins natively",
        "Wrye Bash no puede procesar nativamente plugins con Header 1.71",
        "Native incompatibility with 1.71",
        "Incompatibilidad nativa",
    ):
        with pytest.raises(AssertionError):
            _verificar(f"{linea} {error}", formato)
