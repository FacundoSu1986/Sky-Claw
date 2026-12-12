"""BodySlide PR 3a: el catálogo de outfits, grupos y presets, leído como lo ve MO2.

El catálogo es la ÚNICA fuente que puede certificar un preset (``preset_verified``) y un
manifiesto de artefactos (``ManifiestoArtefactos(verificado=True)``) en PR 3b. Acá se fija,
con discos reales (``tmp_path``) y el índice real de ganadores (``indexar_ganadores``), qué
afirma y cuándo se niega a afirmar.

Hechos de upstream (ousnius/BodySlide-and-Outfit-Studio @ 99103c3b, v6.2.0) que cada test ancla:

- ``LoadSliderSets`` (``BodySlideAppOutfits.cpp``) recorre ``SliderSets`` en profundidad buscando
  ``*.osp`` y ``*.xml``; ante un nombre repetido gana el PRIMER archivo leído (orden del sistema de
  archivos, no estable) y un archivo que no parsea se saltea en silencio. Acá las dos cosas fallan
  cerrado: el catálogo no puede certificar lo que BodySlide resolvería por azar.
- ``SliderSet::LoadSliderSet``: ``<OutputPath>`` y ``<OutputFile GenWeights PreventMorphFile>``;
  ``GenWeights`` vale ``true`` si falta. Con pesos se escriben ``_0.nif`` y ``_1.nif``; sin pesos, ``.nif``.
- ``SliderSetGroupCollection::LoadGroups``: los grupos se buscan en profundidad y un mismo grupo en
  varios archivos SUMA sus miembros; el build por ``-g`` toma los outfits cargados que pertenecen al
  grupo (un miembro que no existe como outfit no se construye).
- ``PresetCollection::LoadPresetFile``: ``<Preset name set><Group name/>``; ante un nombre repetido
  gana el primero leído. Upstream aplica el preset aunque no declare el grupo; PR 3 exige que lo
  declare (D-C del brief), para no certificar un preset hecho para otro cuerpo.
- ``.tri``: depende de ``-tri``, de ``PreventMorphFile`` y de que el set tenga morfos. 3a no lo predice.
"""

from __future__ import annotations

import pathlib

import pytest

from sky_claw.local.mo2.ganadores import GanadoresDelPerfil, indexar_ganadores
from sky_claw.local.tools.bodyslide_catalogo import (
    CODIGOS_DE_CATALOGO,
    ELEMENTOS_DE_OUTFIT,
    PREFIJO_DE_PROCEDENCIA,
    RAIZ_VIRTUAL_DE_BODYSLIDE,
    CatalogoError,
    ConflictoDeClave,
    ConflictoInterno,
    construir_catalogo,
)

_SETS = f"{RAIZ_VIRTUAL_DE_BODYSLIDE}/SliderSets"
_GRUPOS = f"{RAIZ_VIRTUAL_DE_BODYSLIDE}/SliderGroups"
_PRESETS = f"{RAIZ_VIRTUAL_DE_BODYSLIDE}/SliderPresets"


class Instancia:
    """MO2 mínimo: ``<raiz>/mods/<mod>/...`` y ``<raiz>/overwrite``, indexado con el resolutor real."""

    def __init__(self, raiz: pathlib.Path) -> None:
        self.raiz = raiz
        self.mods = raiz / "mods"
        self.mods.mkdir()
        self.habilitados: list[str] = []

    def archivo(self, mod: str, ruta: str, contenido: str | bytes) -> pathlib.Path:
        if mod not in self.habilitados:
            self.habilitados.append(mod)
        destino = self.mods / mod / pathlib.Path(*ruta.split("/"))
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(contenido.encode("utf-8") if isinstance(contenido, str) else contenido)
        return destino

    def indice(self) -> GanadoresDelPerfil:
        return indexar_ganadores(
            mods_dir=self.mods,
            data_root=self.raiz,
            enabled=tuple(self.habilitados),
            prefijo=RAIZ_VIRTUAL_DE_BODYSLIDE,
        )


def _osp(*sets: str) -> str:
    return '<?xml version="1.0" encoding="UTF-8"?>\n<SliderSetInfo version="1">' + "".join(sets) + "</SliderSetInfo>"


def _set(
    nombre: str, path: str | None = "meshes\\armor\\x", archivo: str | None = "x", atributos: str = "", extra: str = ""
) -> str:
    partes = [f'<SliderSet name="{nombre}">']
    if path is not None:
        partes.append(f"<OutputPath>{path}</OutputPath>")
    if archivo is not None:
        partes.append(f"<OutputFile{atributos}>{archivo}</OutputFile>")
    partes.append(extra)
    partes.append("</SliderSet>")
    return "".join(partes)


def _grupos(*grupos: tuple[str, tuple[str, ...]]) -> str:
    cuerpo = "".join(
        f'<Group name="{nombre}">' + "".join(f'<Member name="{m}"/>' for m in miembros) + "</Group>"
        for nombre, miembros in grupos
    )
    return f"<SliderGroups>{cuerpo}</SliderGroups>"


def _presets(*presets: tuple[str, tuple[str, ...]]) -> str:
    cuerpo = "".join(
        f'<Preset name="{nombre}" set="CBBE Body">'
        + "".join(f'<Group name="{g}"/>' for g in grupos)
        + '<SetSlider name="Breasts" size="big" value="50"/></Preset>'
        for nombre, grupos in presets
    )
    return f"<SliderPresets>{cuerpo}</SliderPresets>"


@pytest.fixture
def instancia(tmp_path: pathlib.Path) -> Instancia:
    return Instancia(tmp_path)


def _codigo(exc: pytest.ExceptionInfo[CatalogoError]) -> str:
    return exc.value.codigo


# ── vocabulario ────────────────────────────────────────────────────────────────


def test_el_vocabulario_de_errores_esta_congelado() -> None:
    # Igualdad literal: un código nuevo obliga a decidir cómo lo traduce el servicio de PR 3b.
    assert (
        frozenset(
            {
                "ARCHIVO_ILEGIBLE",
                "ARCHIVO_DEMASIADO_GRANDE",
                "XML_INVALIDO",
                "ATRIBUTO_INVALIDO",
                "NOMBRE_INVALIDO",
                "SET_DUPLICADO",
                "SALIDA_NO_DECLARADA",
                "SALIDA_INVALIDA",
                "ADDON_NO_SOPORTADO",
                "GRUPO_INEXISTENTE",
                "GRUPO_SIN_OUTFITS",
                "DATAFOLDER_INVALIDO",
                "DATAFOLDER_NO_DECLARADO",
                "SOURCEFILE_INVALIDO",
            }
        )
        == CODIGOS_DE_CATALOGO
    )


def test_un_codigo_fuera_del_vocabulario_no_se_puede_construir() -> None:
    with pytest.raises(ValueError):
        CatalogoError("INVENTADO", "x")


# ── salidas esperadas ────────────────────────────────────────────────────────────


def test_con_pesos_por_defecto_se_esperan_las_dos_mallas(instancia: Instancia) -> None:
    instancia.archivo(
        "Cuerpo",
        f"{_SETS}/cbbe.osp",
        _osp(_set("CBBE Body", "meshes\\actors\\character\\character assets", "femalebody")),
    )
    instancia.archivo("Cuerpo", f"{_GRUPOS}/cbbe.xml", _grupos(("CBBE", ("CBBE Body",))))
    salidas = construir_catalogo(instancia.indice()).salidas_de_grupo("CBBE")
    assert salidas.outfits == ("CBBE Body",)
    assert salidas.nif == (
        "meshes/actors/character/character assets/femalebody_0.nif",
        "meshes/actors/character/character assets/femalebody_1.nif",
    )
    assert salidas.conflictos == ()


@pytest.mark.parametrize("valor", ["false", "False", "0"])
def test_sin_pesos_se_espera_una_sola_malla(instancia: Instancia, valor: str) -> None:
    instancia.archivo(
        "Ropa", f"{_SETS}/ropa.osp", _osp(_set("Botas", "meshes/armor/botas", "botas", f' GenWeights="{valor}"'))
    )
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("CBBE", ("Botas",))))
    assert construir_catalogo(instancia.indice()).salidas_de_grupo("CBBE").nif == ("meshes/armor/botas/botas.nif",)


def test_un_booleano_que_no_es_booleano_falla_cerrado(instancia: Instancia) -> None:
    # tinyxml2 caería al default en silencio; acá no se adivina qué quiso el autor del set.
    instancia.archivo("Ropa", f"{_SETS}/ropa.osp", _osp(_set("Botas", atributos=' GenWeights="quizas"')))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice())
    assert _codigo(exc) == "ATRIBUTO_INVALIDO"


def test_los_sets_se_buscan_en_subcarpetas_y_tambien_en_xml(instancia: Instancia) -> None:
    instancia.archivo("Ropa", f"{_SETS}/sub/dir/a.osp", _osp(_set("A", "meshes/a", "a")))
    instancia.archivo("Ropa", f"{_SETS}/b.xml", _osp(_set("B", "meshes/b", "b")))
    instancia.archivo("Ropa", f"{_GRUPOS}/sub/g.xml", _grupos(("G", ("A", "B"))))
    salidas = construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    # Orden estable por ruta virtual (``b.xml`` < ``sub/dir/a.osp``), no el del sistema de archivos.
    assert salidas.outfits == ("B", "A")
    assert len(salidas.nif) == 4


def test_un_grupo_en_varios_archivos_suma_sus_miembros(instancia: Instancia) -> None:
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", "meshes/a", "a"), _set("B", "meshes/b", "b")))
    instancia.archivo("Ropa", f"{_GRUPOS}/uno.xml", _grupos(("G", ("A",))))
    instancia.archivo("Otro", f"{_GRUPOS}/dos.xml", _grupos(("G", ("B",))))
    assert construir_catalogo(instancia.indice()).salidas_de_grupo("G").outfits == ("A", "B")


def test_un_miembro_que_no_es_outfit_no_se_construye(instancia: Instancia) -> None:
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", "meshes/a", "a")))
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A", "Fantasma"))))
    assert construir_catalogo(instancia.indice()).salidas_de_grupo("G").outfits == ("A",)


def test_un_grupo_sin_outfits_cargados_no_certifica_nada(instancia: Instancia) -> None:
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", "meshes/a", "a")))
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("Fantasma",))))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    assert _codigo(exc) == "GRUPO_SIN_OUTFITS"


def test_un_grupo_que_no_existe(instancia: Instancia) -> None:
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", "meshes/a", "a")))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    assert _codigo(exc) == "GRUPO_INEXISTENTE"


def test_el_nombre_del_grupo_distingue_mayusculas_como_upstream(instancia: Instancia) -> None:
    # ``GetCmdLineBuildOutfits`` compara el grupo con ``std::find`` sobre strings: exacto.
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", "meshes/a", "a")))
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("CBBE", ("A",))))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice()).salidas_de_grupo("cbbe")
    assert _codigo(exc) == "GRUPO_INEXISTENTE"


@pytest.mark.parametrize(
    ("path", "archivo"),
    [(None, "x"), ("meshes/x", None), ("", "x"), ("meshes/x", "")],
)
def test_un_outfit_del_grupo_sin_salida_declarada_falla_cerrado(
    instancia: Instancia, path: str | None, archivo: str | None
) -> None:
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", path, archivo)))
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A",))))
    catalogo = construir_catalogo(instancia.indice())
    with pytest.raises(CatalogoError) as exc:
        catalogo.salidas_de_grupo("G")
    assert _codigo(exc) == "SALIDA_NO_DECLARADA"


@pytest.mark.parametrize(
    ("path", "archivo"),
    [
        ("meshes/../../x", "a"),
        ("C:\\Skyrim\\meshes", "a"),
        ("\\\\servidor\\share", "a"),
        ("/meshes/a", "a"),
        ("meshes/a", "..\\b"),
        ("meshes/a", "sub/b"),
        # Windows descarta el punto o el espacio final de cada carpeta: «armor.» y «armor » son
        # «armor», y el choque con otro outfit quedaría invisible para el catálogo.
        ("meshes/armor.", "a"),
        ("meshes/armor./x", "a"),
        ("meshes/armor /x", "a"),
        ("meshes\\armor.\\x", "a"),
    ],
)
def test_una_salida_que_escapa_del_destino_falla_cerrado(instancia: Instancia, path: str, archivo: str) -> None:
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", path, archivo)))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice())
    assert _codigo(exc) == "SALIDA_INVALIDA"


def test_un_addon_apilado_no_se_soporta_todavia(instancia: Instancia) -> None:
    # Upstream construye el add-on junto con su base: sus salidas no se derivan solo del set.
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("Addon", extra="<BaseProject>CBBE Body</BaseProject>")))
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("Addon",))))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    assert _codigo(exc) == "ADDON_NO_SOPORTADO"


def test_los_elementos_que_declaran_outfits_son_los_de_upstream() -> None:
    # Upstream (``SliderSet.cpp``, ``IsSliderSetElement``) carga como outfit tanto <SliderSet> como
    # <SliderSetAddOn>. Un elemento que el catálogo no reconozca desaparece en silencio del grupo.
    assert frozenset({"SliderSet", "SliderSetAddOn"}) == ELEMENTOS_DE_OUTFIT


def _addon(nombre: str) -> str:
    return (
        f'<SliderSetAddOn name="{nombre}"><OutputPath>meshes\\addon</OutputPath>'
        "<OutputFile>addon</OutputFile></SliderSetAddOn>"
    )


def test_un_slidersetaddon_en_el_grupo_no_se_omite_en_silencio(instancia: Instancia) -> None:
    # Si se omitiera, el grupo devolvería solo las mallas de A y el manifiesto quedaría incompleto.
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", "meshes/a", "a"), _addon("D")))
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A", "D"))))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    assert _codigo(exc) == "ADDON_NO_SOPORTADO"


def test_un_slidersetaddon_cuenta_para_los_nombres_duplicados(instancia: Instancia) -> None:
    instancia.archivo("Ropa", f"{_SETS}/a.osp", _osp(_set("A", "meshes/a", "a")))
    instancia.archivo("Otro", f"{_SETS}/b.osp", _osp(_addon("a")))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice())
    assert _codigo(exc) == "SET_DUPLICADO"


# ── conflictos internos ──────────────────────────────────────────────────────────


def test_dos_outfits_del_grupo_que_escriben_la_misma_malla_se_reportan(instancia: Instancia) -> None:
    instancia.archivo(
        "Ropa",
        f"{_SETS}/s.osp",
        _osp(_set("A", "meshes\\armor\\x", "x"), _set("B", "Meshes/Armor/X", "X"), _set("C", "meshes/c", "c")),
    )
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A", "B", "C"))))
    salidas = construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    # La malla se espera una sola vez; el conflicto se informa por malla para que PR 3c exija ganador.
    assert salidas.nif == ("meshes/armor/x/x_0.nif", "meshes/armor/x/x_1.nif", "meshes/c/c_0.nif", "meshes/c/c_1.nif")
    assert salidas.conflictos == (
        ConflictoInterno(salida="meshes/armor/x/x_0.nif", outfits=("A", "B")),
        ConflictoInterno(salida="meshes/armor/x/x_1.nif", outfits=("A", "B")),
    )


def test_el_choque_se_detecta_despues_de_expandir_el_sufijo_de_peso(instancia: Instancia) -> None:
    # «body» con pesos escribe body_0.nif; «body_0» sin pesos escribe el mismo archivo.
    instancia.archivo(
        "Ropa",
        f"{_SETS}/s.osp",
        _osp(_set("A", "meshes/x", "body"), _set("B", "meshes/x", "Body_0", ' GenWeights="false"')),
    )
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A", "B"))))
    salidas = construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    assert salidas.nif == ("meshes/x/body_0.nif", "meshes/x/body_1.nif")
    assert salidas.conflictos == (ConflictoInterno(salida="meshes/x/body_0.nif", outfits=("A", "B")),)


def test_la_misma_salida_con_pesos_distintos_espera_las_mallas_de_ambos(instancia: Instancia) -> None:
    # Con pesos se escriben _0/_1 y sin pesos el .nif liso: ninguna de las dos mallas puede faltar en lo esperado.
    instancia.archivo(
        "Ropa",
        f"{_SETS}/s.osp",
        _osp(_set("A", "meshes/x", "body"), _set("B", "meshes/x", "body", ' GenWeights="false"')),
    )
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A", "B"))))
    salidas = construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    assert salidas.nif == ("meshes/x/body_0.nif", "meshes/x/body_1.nif", "meshes/x/body.nif")
    assert salidas.conflictos == ()


# ── prioridad de MO2 y ambigüedad ───────────────────────────────────────────────


def test_gana_el_archivo_del_mod_de_mayor_prioridad(instancia: Instancia) -> None:
    instancia.archivo("Base", f"{_SETS}/s.osp", _osp(_set("A", "meshes/viejo", "a")))
    instancia.archivo("Parche", f"{_SETS}/s.osp", _osp(_set("A", "meshes/nuevo", "a")))
    instancia.archivo("Base", f"{_GRUPOS}/g.xml", _grupos(("G", ("A",))))
    assert construir_catalogo(instancia.indice()).salidas_de_grupo("G").nif[0] == "meshes/nuevo/a_0.nif"


def test_un_outfit_definido_en_dos_archivos_falla_cerrado(instancia: Instancia) -> None:
    # Upstream se queda con el primero que lee el sistema de archivos: no hay orden que certificar.
    instancia.archivo("Ropa", f"{_SETS}/a.osp", _osp(_set("Botas", "meshes/a", "a")))
    instancia.archivo("Otro", f"{_SETS}/b.osp", _osp(_set("botas", "meshes/b", "b")))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice())
    assert _codigo(exc) == "SET_DUPLICADO"


def test_un_outfit_repetido_en_el_mismo_archivo_falla_cerrado(instancia: Instancia) -> None:
    instancia.archivo("Ropa", f"{_SETS}/a.osp", _osp(_set("A", "meshes/a", "a"), _set("A", "meshes/b", "b")))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice())
    assert _codigo(exc) == "SET_DUPLICADO"


def test_un_set_sin_nombre_falla_cerrado(instancia: Instancia) -> None:
    instancia.archivo(
        "Ropa", f"{_SETS}/a.osp", _osp("<SliderSet><OutputPath>m</OutputPath><OutputFile>a</OutputFile></SliderSet>")
    )
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice())
    assert _codigo(exc) == "NOMBRE_INVALIDO"


# ── entrada hostil ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "contenido",
    [
        "<SliderSetInfo><SliderSet",  # truncado
        '<!DOCTYPE x [<!ENTITY e "boom">]><SliderSetInfo>&e;</SliderSetInfo>',  # entidades
        "<OtraRaiz/>",  # raíz equivocada
        '<?xml version="1.0" encoding="no-existe"?><SliderSetInfo/>',  # codificación desconocida
    ],
)
def test_un_xml_invalido_o_hostil_falla_cerrado_en_vez_de_saltearse(instancia: Instancia, contenido: str) -> None:
    instancia.archivo("Ropa", f"{_SETS}/roto.osp", contenido)
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice())
    assert _codigo(exc) == "XML_INVALIDO"


def test_un_archivo_que_pasa_el_tope_de_bytes_falla_cerrado(instancia: Instancia) -> None:
    instancia.archivo("Ropa", f"{_SETS}/grande.osp", _osp(_set("A", "meshes/a", "a")) + " " * 200)
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice(), tope_de_bytes=64)
    assert _codigo(exc) == "ARCHIVO_DEMASIADO_GRANDE"


@pytest.mark.parametrize("carpeta", [_GRUPOS, _PRESETS])
def test_grupos_y_presets_invalidos_tambien_fallan_cerrado(instancia: Instancia, carpeta: str) -> None:
    instancia.archivo("Ropa", f"{carpeta}/roto.xml", "<SliderGroups><Group")
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice())
    assert _codigo(exc) == "XML_INVALIDO"


def test_archivos_fuera_de_las_tres_carpetas_no_entran(instancia: Instancia) -> None:
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", "meshes/a", "a")))
    instancia.archivo("Ropa", f"{RAIZ_VIRTUAL_DE_BODYSLIDE}/Config.xml", "<Config/>")
    instancia.archivo("Ropa", f"{RAIZ_VIRTUAL_DE_BODYSLIDE}/ShapeData/x/basura.xml", "no es xml")
    instancia.archivo("Ropa", f"{_SETS}/notas.txt", "texto")
    catalogo = construir_catalogo(instancia.indice())
    assert [r for r, _c, _h in catalogo.fuentes] == [f"{_SETS}/s.osp"]


# ── presets ───────────────────────────────────────────────────────────────────


def test_un_preset_unico_que_declara_el_grupo_esta_verificado(instancia: Instancia) -> None:
    instancia.archivo("Preset", f"{_PRESETS}/mio.xml", _presets(("Curvy", ("CBBE", "CBBE Bodies"))))
    assert construir_catalogo(instancia.indice()).preset_verificado("Curvy", "CBBE") is True


def test_un_preset_que_no_declara_el_grupo_no_esta_verificado(instancia: Instancia) -> None:
    instancia.archivo("Preset", f"{_PRESETS}/mio.xml", _presets(("Curvy", ("UUNP",))))
    assert construir_catalogo(instancia.indice()).preset_verificado("Curvy", "CBBE") is False


def test_un_preset_inexistente_no_esta_verificado(instancia: Instancia) -> None:
    instancia.archivo("Preset", f"{_PRESETS}/mio.xml", _presets(("Curvy", ("CBBE",))))
    assert construir_catalogo(instancia.indice()).preset_verificado("Slim", "CBBE") is False


def test_un_preset_repetido_en_dos_archivos_no_esta_verificado(instancia: Instancia) -> None:
    # Upstream aplica el primero que lee el sistema de archivos: no se sabe cuál.
    instancia.archivo("Preset", f"{_PRESETS}/a.xml", _presets(("Curvy", ("CBBE",))))
    instancia.archivo("Otro", f"{_PRESETS}/b.xml", _presets(("Curvy", ("CBBE",))))
    assert construir_catalogo(instancia.indice()).preset_verificado("Curvy", "CBBE") is False


def test_el_nombre_del_preset_distingue_mayusculas_como_upstream(instancia: Instancia) -> None:
    instancia.archivo("Preset", f"{_PRESETS}/a.xml", _presets(("Curvy", ("CBBE",))))
    assert construir_catalogo(instancia.indice()).preset_verificado("curvy", "CBBE") is False


# ── procedencia ───────────────────────────────────────────────────────────────


def _catalogo_basico(instancia: Instancia, contenido: str = "meshes/a") -> str:
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", contenido, "a")))
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A",))))
    return construir_catalogo(instancia.indice()).procedencia


def test_la_procedencia_es_estable_y_declara_su_version(instancia: Instancia) -> None:
    primera = _catalogo_basico(instancia)
    assert primera.startswith(PREFIJO_DE_PROCEDENCIA)
    assert len(primera) == len(PREFIJO_DE_PROCEDENCIA) + 64
    assert construir_catalogo(instancia.indice()).procedencia == primera


def test_la_procedencia_cambia_si_cambia_un_byte(instancia: Instancia) -> None:
    primera = _catalogo_basico(instancia)
    assert _catalogo_basico(instancia, "meshes/b") != primera


def test_la_procedencia_cambia_si_cambia_el_mod_que_gana(instancia: Instancia) -> None:
    primera = _catalogo_basico(instancia)
    # Mismos bytes, otra capa: el perfil cambió y la certificación anterior no vale.
    (instancia.mods / "Parche" / pathlib.Path(*_SETS.split("/"))).mkdir(parents=True)
    contenido = (instancia.mods / "Ropa" / pathlib.Path(*_SETS.split("/")) / "s.osp").read_bytes()
    instancia.archivo("Parche", f"{_SETS}/s.osp", contenido)
    assert construir_catalogo(instancia.indice()).procedencia != primera


def test_la_procedencia_cubre_presets_y_grupos(instancia: Instancia) -> None:
    primera = _catalogo_basico(instancia)
    instancia.archivo("Preset", f"{_PRESETS}/p.xml", _presets(("Curvy", ("G",))))
    assert construir_catalogo(instancia.indice()).procedencia != primera


# ── carpetas de ShapeData (PR 3b-2a) ───────────────────────────────────────────
# ``SliderSet::LoadSliderSet``: con ``version >= 1`` la carpeta es ``<DataFolder>`` (si no,
# ``<SetFolder>``) y cada ``<Shape>`` (``<BaseShapeName>``) puede declarar ``DataFolder="a;b"``; sin
# el atributo usa la del set. BodySlide lee ``<ProjectPath>/ShapeData/<carpeta>/...``: la copia fija
# tiene que llevar exactamente esas carpetas.


def _con_datos(nombre: str, extra: str) -> str:
    return _set(nombre, archivo="cuerpo", extra=extra)


def test_las_carpetas_del_grupo_son_la_del_set_y_las_de_sus_formas(instancia: Instancia) -> None:
    extra = (
        "<DataFolder>CBBE</DataFolder>"
        '<Shape target="Body">Body</Shape>'
        '<Shape target="Hands" DataFolder="CBBE Manos;Comun\\Extra">Hands</Shape>'
    )
    instancia.archivo("A", f"{_SETS}/a.osp", _osp(_con_datos("Cuerpo", extra)))
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("CBBE", ("Cuerpo",))))
    carpetas = construir_catalogo(instancia.indice()).carpetas_de_datos("CBBE")
    assert carpetas == ("CBBE", "CBBE Manos", "Comun/Extra")


def test_el_formato_viejo_usa_set_folder(instancia: Instancia) -> None:
    osp = (
        '<SliderSetInfo version="0"><SliderSet name="Viejo"><SetFolder>Antiguo</SetFolder>'
        "<OutputPath>meshes\\v</OutputPath><OutputFile>v</OutputFile>"
        "<BaseShapeName>Body</BaseShapeName></SliderSet></SliderSetInfo>"
    )
    instancia.archivo("A", f"{_SETS}/v.osp", osp)
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("Viejo",))))
    assert construir_catalogo(instancia.indice()).carpetas_de_datos("G") == ("Antiguo",)


def test_las_carpetas_se_deduplican_sin_distinguir_mayusculas(instancia: Instancia) -> None:
    instancia.archivo(
        "A",
        f"{_SETS}/a.osp",
        _osp(
            _set("Uno", archivo="uno", extra="<DataFolder>CBBE</DataFolder><Shape>Body</Shape>"),
            _set("Dos", archivo="dos", extra="<DataFolder>cbbe</DataFolder><Shape>Body</Shape>"),
        ),
    )
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("Uno", "Dos"))))
    assert construir_catalogo(instancia.indice()).carpetas_de_datos("G") == ("CBBE",)


def test_un_outfit_sin_carpeta_de_datos_falla_cerrado(instancia: Instancia) -> None:
    """Sin ``DataFolder`` BodySlide leería la raíz de ``ShapeData``: no hay carpeta que copiar."""
    instancia.archivo("A", f"{_SETS}/a.osp", _osp(_set("Sin", extra="<Shape>Body</Shape>")))
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("Sin",))))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice()).carpetas_de_datos("G")
    assert _codigo(exc) == "DATAFOLDER_NO_DECLARADO"


def test_formas_que_declaran_su_carpeta_no_necesitan_la_del_set(instancia: Instancia) -> None:
    instancia.archivo("A", f"{_SETS}/a.osp", _osp(_set("S", extra='<Shape DataFolder="Propia">Body</Shape>')))
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("S",))))
    assert construir_catalogo(instancia.indice()).carpetas_de_datos("G") == ("Propia",)


@pytest.mark.parametrize("carpeta", ["..\\fuera", "C:\\abs", "\\abs", "a\\.\\b", "dato."])
def test_una_carpeta_de_datos_que_sale_de_shapedata_falla_cerrado(instancia: Instancia, carpeta: str) -> None:
    instancia.archivo(
        "A", f"{_SETS}/a.osp", _osp(_set("S", extra=f"<DataFolder>{carpeta}</DataFolder><Shape>Body</Shape>"))
    )
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("S",))))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice())
    assert _codigo(exc) == "DATAFOLDER_INVALIDO"


def test_las_carpetas_de_un_outfit_ajeno_al_grupo_no_entran(instancia: Instancia) -> None:
    instancia.archivo(
        "A",
        f"{_SETS}/a.osp",
        _osp(
            _set("Mio", archivo="mio", extra="<DataFolder>Mia</DataFolder><Shape>Body</Shape>"),
            _set("Otro", archivo="otro", extra="<DataFolder>Ajena</DataFolder><Shape>Body</Shape>"),
        ),
    )
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("Mio",)), ("H", ("Otro",))))
    assert construir_catalogo(instancia.indice()).carpetas_de_datos("G") == ("Mia",)


@pytest.mark.parametrize(("version", "esperada"), [('version="1.0"', "Nueva"), ("", "Vieja"), ('version="x"', "Vieja")])
def test_la_version_se_lee_como_tinyxml(instancia: Instancia, version: str, esperada: str) -> None:
    """``IntAttribute`` toma el entero inicial y vale 0 si no lo hay: 0 elige ``<SetFolder>``."""
    osp = (
        f'<SliderSetInfo {version}><SliderSet name="S"><DataFolder>Nueva</DataFolder><SetFolder>Vieja</SetFolder>'
        "<OutputPath>meshes\\s</OutputPath><OutputFile>s</OutputFile></SliderSet></SliderSetInfo>"
    )
    instancia.archivo("A", f"{_SETS}/s.osp", osp)
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("S",))))
    assert construir_catalogo(instancia.indice()).carpetas_de_datos("G") == (esperada,)


def test_la_carpeta_del_set_entra_aunque_todas_las_formas_declaren_la_suya(instancia: Instancia) -> None:
    """Review Codex (#1092, P1): ``ResolveSliderDataFile`` resuelve los datos LOCALES de los sliders
    contra la carpeta del set, aunque las formas declaren otras."""
    extra = '<DataFolder>Local</DataFolder><Shape DataFolder="Compartida">Body</Shape>'
    instancia.archivo("A", f"{_SETS}/a.osp", _osp(_set("S", extra=extra)))
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("S",))))
    assert construir_catalogo(instancia.indice()).carpetas_de_datos("G") == ("Compartida", "Local")


# ── SourceFile (PR 3b-2b) ──────────────────────────────────────────────────────
# ``SliderSet::LoadSliderSet`` lee ``<SourceFile>`` como texto libre y ``GetInputFileName`` lo concatena
# a ``ShapeData/<carpeta del set>`` sin validarlo (review CodeRabbit #1092). Antes de certificar, la
# malla de entrada no puede salir de la carpeta copiada: el catálogo lo exige para el grupo que se
# construye, no para outfits ajenos (como upstream, que solo lee la entrada del set que construye).


def _con_fuente(nombre: str, fuente: str, archivo: str = "cuerpo") -> str:
    return _set(nombre, archivo=archivo, extra=f"<SourceFile>{fuente}</SourceFile><DataFolder>CBBE</DataFolder>")


@pytest.mark.parametrize(
    "fuente", ["..\\Compartida\\Body.nif", "C:\\abs.nif", "\\abs.nif", "a\\.\\b.nif", "a\\\\b.nif"]
)
def test_un_sourcefile_que_sale_de_la_carpeta_del_set_falla_cerrado(instancia: Instancia, fuente: str) -> None:
    instancia.archivo("A", f"{_SETS}/a.osp", _osp(_con_fuente("S", fuente)))
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("S",))))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice()).carpetas_de_datos("G")
    assert _codigo(exc) == "SOURCEFILE_INVALIDO"


@pytest.mark.parametrize("fuente", ["Body.nif", "Sub\\Body.nif", "Sub/Body.nif"])
def test_un_sourcefile_dentro_de_la_carpeta_del_set_se_acepta(instancia: Instancia, fuente: str) -> None:
    instancia.archivo("A", f"{_SETS}/a.osp", _osp(_con_fuente("S", fuente)))
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("S",))))
    assert construir_catalogo(instancia.indice()).carpetas_de_datos("G") == ("CBBE",)


def test_un_sourcefile_invalido_de_un_outfit_ajeno_no_bloquea_al_grupo(instancia: Instancia) -> None:
    instancia.archivo(
        "A",
        f"{_SETS}/a.osp",
        _osp(_con_fuente("Mio", "Body.nif", "mio"), _con_fuente("Otro", "..\\fuera.nif", "otro")),
    )
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("Mio",)), ("H", ("Otro",))))
    assert construir_catalogo(instancia.indice()).carpetas_de_datos("G") == ("CBBE",)


def test_un_sourcefile_sin_carpeta_propia_del_set_falla_cerrado(instancia: Instancia) -> None:
    """Sin ``<DataFolder>`` del set, ``GetInputFileName`` lee ``ShapeData/<SourceFile>`` (la raíz), que la
    copia fija no lleva: las carpetas de las formas no la cubren (review CodeRabbit #1097)."""
    extra = '<SourceFile>Body.nif</SourceFile><Shape DataFolder="CBBE">Body</Shape>'
    instancia.archivo("A", f"{_SETS}/a.osp", _osp(_set("S", extra=extra)))
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("S",))))
    with pytest.raises(CatalogoError) as exc:
        construir_catalogo(instancia.indice()).carpetas_de_datos("G")
    assert _codigo(exc) == "SOURCEFILE_INVALIDO"


def test_un_sourcefile_vacio_sin_carpeta_propia_se_acepta(instancia: Instancia) -> None:
    # Vacío equivale a no declararlo: no hay malla de entrada que leer de la raíz.
    extra = '<SourceFile></SourceFile><Shape DataFolder="CBBE">Body</Shape>'
    instancia.archivo("A", f"{_SETS}/a.osp", _osp(_set("S", extra=extra)))
    instancia.archivo("A", f"{_GRUPOS}/g.xml", _grupos(("G", ("S",))))
    assert construir_catalogo(instancia.indice()).carpetas_de_datos("G") == ("CBBE",)


# ── 4c-1b: clave de salida de upstream (brief 4c, D-N2) ──────────────────────────
#
# Upstream agrupa los outfits por ``OutputPath`` (separadores del SO) + ``\`` + ``OutputFile`` SIN
# distinguir mayúsculas (``outFileCount``, ``case_insensitive_compare``) y busca la ``OutputChoice`` con
# la grafía exacta que retuvo. Un choque de mallas que no comparte esa clave no se resuelve eligiendo.


def test_la_clave_de_upstream_usa_barras_invertidas_y_conserva_la_grafia(instancia: Instancia) -> None:
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", "Meshes/Armor/X", "Body")))
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A",))))
    catalogo = construir_catalogo(instancia.indice())
    assert catalogo.sets[0].clave_de_salida == "Meshes\\Armor\\X\\Body"


def test_un_choque_por_clave_se_reporta_con_todas_sus_grafias(instancia: Instancia) -> None:
    instancia.archivo(
        "Ropa",
        f"{_SETS}/s.osp",
        _osp(_set("A", "meshes\\armor\\x", "x"), _set("B", "Meshes/Armor/X", "X"), _set("C", "meshes/c", "c")),
    )
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A", "B", "C"))))
    salidas = construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    assert salidas.conflictos_de_clave == (
        ConflictoDeClave(grafias=("meshes\\armor\\x\\x", "Meshes\\Armor\\X\\X"), outfits=("A", "B")),
    )
    assert salidas.choques_sin_clave_comun == ()


def test_la_misma_clave_con_pesos_distintos_es_un_choque_para_upstream(instancia: Instancia) -> None:
    """No comparten malla, pero BodySlide los agrupa por clave y construye uno solo: se elige ganador."""
    instancia.archivo(
        "Ropa",
        f"{_SETS}/s.osp",
        _osp(_set("A", "meshes/x", "body"), _set("B", "meshes/x", "body", ' GenWeights="false"')),
    )
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A", "B"))))
    salidas = construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    assert salidas.conflictos_de_clave == (ConflictoDeClave(grafias=("meshes\\x\\body",), outfits=("A", "B")),)
    assert salidas.mallas_por_outfit == {
        "A": ("meshes/x/body_0.nif", "meshes/x/body_1.nif"),
        "B": ("meshes/x/body.nif",),
    }


def test_un_choque_de_mallas_sin_clave_comun_no_tiene_eleccion(instancia: Instancia) -> None:
    # «body» con pesos escribe body_0.nif; «body_0» sin pesos también, pero sus claves difieren.
    instancia.archivo(
        "Ropa",
        f"{_SETS}/s.osp",
        _osp(_set("A", "meshes/x", "body"), _set("B", "meshes/x", "Body_0", ' GenWeights="false"')),
    )
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A", "B"))))
    salidas = construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    assert salidas.choques_sin_clave_comun == (ConflictoInterno(salida="meshes/x/body_0.nif", outfits=("A", "B")),)
    assert salidas.conflictos_de_clave == ()


def test_sin_choques_no_hay_conflictos_de_clave(instancia: Instancia) -> None:
    instancia.archivo("Ropa", f"{_SETS}/s.osp", _osp(_set("A", "meshes/a", "a"), _set("B", "meshes/b", "b")))
    instancia.archivo("Ropa", f"{_GRUPOS}/g.xml", _grupos(("G", ("A", "B"))))
    salidas = construir_catalogo(instancia.indice()).salidas_de_grupo("G")
    assert salidas.conflictos_de_clave == ()
    assert salidas.choques_sin_clave_comun == ()
