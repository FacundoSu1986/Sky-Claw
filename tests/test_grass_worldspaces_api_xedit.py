"""Regresión de los tres bugs de API xEdit 4.1.5f en ``list_grass_worldspaces.pas``.

En el rig (14/12/2026), sobre ``Skyrim.esm`` + DLCs, el script terminó con
``SUMMARY|grass_worldspaces=0|land_scanned=52183|ltex_grass=0|...``: cero
mundos con pasto en Skyrim vanilla, un resultado imposible que pasaba por bueno.

ALCANCE HONESTO: estos tests son ESTÁTICOS. Leen el texto del ``.pas`` (sin
comentarios) y verifican qué APIs de xEdit usa cada función; NO ejecutan el
script. CI no corre SSEEdit, así que un verde acá no prueba que el script
encuentre pasto. Esa prueba es empírica y se corre en el rig con SSEEdit 4.1.5f:
tiene que aparecer ``WSGRASS|0000003C|Tamriel|Skyrim.esm`` y ``ltex_grass`` > 0.

Lo que sí atajan: que vuelva la ruta inexistente ``'BTXT\\Land Texture'``, que
se pierda la consulta al contenedor ``'Grasses'`` y que ``WorldspaceOf`` vuelva
a devolver el contenedor del grupo (``GRUP Top "WRLD"``) en vez de su dueño.
"""

from __future__ import annotations

import pathlib
import re

import sky_claw.local.xedit
from sky_claw.local.xedit.grass_analyzer import SCRIPT_WORLDSPACES

_SCRIPT = pathlib.Path(sky_claw.local.xedit.__file__).parent / "scripts" / SCRIPT_WORLDSPACES

# Comentarios de Pascal: { ... }, (* ... *) y // hasta fin de línea. Ningún
# string del script contiene llaves ni '//', así que quitarlos así es seguro.
_COMENTARIOS = re.compile(r"\{.*?\}|\(\*.*?\*\)|//[^\n]*", re.DOTALL)


def _codigo() -> str:
    """Texto del script sin comentarios: un string citado en un comentario no cuenta."""
    assert _SCRIPT.exists(), f"Script bundleado faltante: {_SCRIPT}"
    return _COMENTARIOS.sub("", _SCRIPT.read_text(encoding="utf-8"))


def _cuerpo(nombre: str) -> str:
    """Cuerpo de ``function <nombre>`` hasta la siguiente función o el ``end.`` final."""
    codigo = _codigo()
    inicio = re.search(rf"^function\s+{nombre}\s*\(", codigo, re.MULTILINE | re.IGNORECASE)
    assert inicio is not None, f"{SCRIPT_WORLDSPACES} ya no define la función {nombre}"
    fin = re.search(r"^(?:function\s|end\.)", codigo[inicio.end() :], re.MULTILINE | re.IGNORECASE)
    assert fin is not None, f"No se encontró el final de la función {nombre}"
    return codigo[inicio.start() : inicio.end() + fin.start()]


#: Helpers en los que ``LandHasGrass`` puede delegar la resolución de la LTEX.
_HELPERS_DE_TEXTURA = ("LayerTexture", "AsLtex")


def _textura_de_capa() -> str:
    """Código que resuelve la LTEX de una capa: ``LandHasGrass`` y sus helpers, si existen."""
    cuerpo = _cuerpo("LandHasGrass")
    for helper in _HELPERS_DE_TEXTURA:
        if re.search(rf"^function\s+{helper}\s*\(", _codigo(), re.MULTILINE | re.IGNORECASE):
            cuerpo += _cuerpo(helper)
    return cuerpo


# --- Bug 1: LandHasGrass -----------------------------------------------------


def test_el_script_no_usa_la_ruta_inexistente_land_texture() -> None:
    """En 4.1.5f el campo del encabezado BTXT/ATXT se llama 'Texture': la ruta vieja da nil."""
    codigo = _codigo()

    assert "TXT\\Land Texture'" not in codigo, (
        "La ruta 'BTXT\\Land Texture' / 'ATXT\\Land Texture' no existe en SSEEdit 4.1.5f: "
        "ElementByPath devuelve nil y CachedLtexHasGrass nunca se llama (ltex_grass=0)."
    )


def test_la_textura_de_capa_se_resuelve_por_indice_y_por_ruta_de_respaldo() -> None:
    cuerpo = _textura_de_capa()

    por_indice = cuerpo.find("ElementByIndex(layer, 0)")
    assert por_indice >= 0, (
        "La textura de la capa tiene que resolverse por índice: encabezado = ElementByIndex(layer, 0)"
    )
    # El segundo índice se toma SOBRE el encabezado: anidado en una línea o en
    # dos pasos con una variable intermedia. Contar ElementByIndex no alcanza
    # (LandHasGrass ya tiene dos sobre `layers`).
    anidado = "ElementByIndex(ElementByIndex(layer, 0), 0)" in cuerpo
    encabezado = re.search(r"(\w+)\s*:=\s*ElementByIndex\(layer, 0\)", cuerpo)
    en_dos_pasos = encabezado is not None and f"ElementByIndex({encabezado.group(1)}, 0)" in cuerpo
    assert anidado or en_dos_pasos, "Falta el segundo índice: la LTEX es el primer campo del encabezado BTXT/ATXT"
    for ruta in ("'BTXT\\Texture'", "'ATXT\\Texture'"):
        posicion = cuerpo.find(ruta)
        assert posicion >= 0, f"Falta el respaldo por ruta {ruta}"
        assert posicion > por_indice, f"El respaldo {ruta} tiene que ir DESPUÉS del acceso por índice"


def test_la_textura_de_capa_solo_acepta_una_ltex_asignada() -> None:
    """Un índice que cae en otro elemento no puede pasar como textura: se valida la firma."""
    cuerpo = _textura_de_capa()

    assert "Assigned(" in cuerpo
    assert re.search(r"Signature\(\s*\w+\s*\)\s*=\s*'LTEX'", cuerpo), (
        "La LTEX resuelta tiene que validarse con Signature(...) = 'LTEX'"
    )


# --- Bug 2: LtexHasGrass -----------------------------------------------------


def test_ltex_has_grass_consulta_el_contenedor_grasses() -> None:
    """Los GNAM repetibles viven dentro del array 'Grasses', no como hijos directos de la LTEX."""
    cuerpo = _cuerpo("LtexHasGrass")

    grasses = cuerpo.find("ElementByName(win, 'Grasses')")
    assert grasses >= 0, "LtexHasGrass tiene que consultar ElementByName(win, 'Grasses')"
    assert re.search(r"ElementCount\(\s*grasses\s*\)\s*>\s*0", cuerpo), (
        "Una LTEX tiene pasto solo si 'Grasses' tiene al menos una entrada"
    )
    respaldo = cuerpo.find("ElementBySignature(win, 'GNAM')")
    assert respaldo > grasses, "El respaldo ElementBySignature(win, 'GNAM') va después de consultar 'Grasses'"


def test_ltex_has_grass_no_corta_antes_por_un_gnam_directo() -> None:
    """El bug original: ElementExists(win, 'GNAM') da False en 4.1.5f y salía sin mirar 'Grasses'."""
    cuerpo = _cuerpo("LtexHasGrass")

    assert "ElementExists(win, 'GNAM')" not in cuerpo


# --- Bug 3: WorldspaceOf -----------------------------------------------------


def test_worldspace_of_obtiene_el_dueno_del_grupo_con_children_of() -> None:
    """El contenedor del grupo World Children es GRUP Top "WRLD"; su dueño se pide con ChildrenOf."""
    cuerpo = _cuerpo("WorldspaceOf")

    assert "GroupType(node) = 1" in cuerpo, "WorldspaceOf tiene que seguir detectando el grupo World Children"
    assert "ChildrenOf(node)" in cuerpo, "El WRLD dueño del grupo World Children se obtiene con ChildrenOf(node)"
    assert not re.search(r"Result\s*:=\s*GetContainer\(", cuerpo), (
        'GetContainer(grupo World Children) devuelve GRUP Top "WRLD", no el registro WRLD'
    )


def test_worldspace_of_falla_seguro_si_el_dueno_no_es_un_wrld() -> None:
    """Fallar seguro: si el dueño resuelto no es un WRLD, se devuelve nil y el LAND se saltea."""
    cuerpo = _cuerpo("WorldspaceOf")

    assert re.search(r"Signature\(\s*\w+\s*\)\s*=\s*'WRLD'", cuerpo), (
        "WorldspaceOf tiene que validar Signature(...) = 'WRLD' antes de devolver el dueño"
    )
