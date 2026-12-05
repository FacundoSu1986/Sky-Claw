"""PR 3b-2a — BodySlide lee una COPIA FIJA del catálogo (D-D del brief de PR 3).

Brief ``docs/design/specs/2026-12-04-bodyslide-pr3-brief.md`` §3 D-D: comparar huellas al principio
y al final no alcanza (un A→B→A con ``rename`` conserva bytes, tamaño y ``mtime``). El servicio toma
una copia de las tres carpetas del catálogo antes del spawn y calcula catálogo y procedencia SOBRE la
copia: lo certificado es exactamente lo que BodySlide lee.

Hechos de upstream (ousnius/BodySlide-and-Outfit-Studio @ 99103c3b, v6.2.0):

- ``ProjectUtil::GetProjectPath`` usa ``Config["ProjectPath"]`` si la carpeta existe.
- Desde ahí lee ``SliderSets``, ``SliderGroups``, ``SliderPresets`` y ``ShapeData/<carpeta>``
  (``BodySlideAppOutfits.cpp:263``, ``BodySlideAppBuild.cpp:994``), así que la copia lleva también
  las carpetas de ``ShapeData`` que el grupo lee (decisión del propietario: copia completa).
"""

from __future__ import annotations

import os
import pathlib

import pytest

from sky_claw.local.mo2.ganadores import GanadoresDelPerfil, indexar_ganadores
from sky_claw.local.tools.bodyslide_catalogo import RAIZ_VIRTUAL_DE_BODYSLIDE, CatalogoError, construir_catalogo
from sky_claw.local.tools.bodyslide_copia import CopiaError, tomar_copia_fija

_BS = RAIZ_VIRTUAL_DE_BODYSLIDE


def _osp(nombre: str, carpeta: str) -> str:
    return (
        f'<SliderSetInfo version="1"><SliderSet name="{nombre}"><DataFolder>{carpeta}</DataFolder>'
        f"<SourceFile>{nombre}.nif</SourceFile><Shape>Body</Shape>"
        f"<OutputPath>meshes\\{nombre}</OutputPath>"
        f'<OutputFile GenWeights="false">{nombre}</OutputFile></SliderSet></SliderSetInfo>'
    )


class Instancia:
    """MO2 mínimo con el resolutor real de ganadores."""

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


@pytest.fixture
def instancia(tmp_path: pathlib.Path) -> Instancia:
    (tmp_path / "mo2").mkdir()
    inst = Instancia(tmp_path / "mo2")
    inst.archivo("Cuerpo", f"{_BS}/SliderSets/cbbe.osp", _osp("CBBE", "CBBE"))
    inst.archivo(
        "Cuerpo",
        f"{_BS}/SliderGroups/g.xml",
        '<SliderGroups><Group name="G"><Member name="CBBE"/></Group></SliderGroups>',
    )
    inst.archivo("Cuerpo", f"{_BS}/SliderPresets/p.xml", '<SliderPresets><Preset name="P" set="CBBE"/></SliderPresets>')
    inst.archivo("Cuerpo", f"{_BS}/ShapeData/CBBE/CBBE.nif", b"forma base")
    inst.archivo("Cuerpo", f"{_BS}/ShapeData/CBBE/CBBE.osd", b"sliders")
    inst.archivo("Cuerpo", f"{_BS}/ShapeData/Ajena/otra.nif", b"no la lee el grupo")
    inst.archivo("Cuerpo", f"{_BS}/SliderCategories/c.xml", "<SliderCategories/>")
    return inst


def _indice(inst: Instancia) -> GanadoresDelPerfil:
    return indexar_ganadores(mods_dir=inst.mods, data_root=inst.raiz, enabled=tuple(inst.habilitados), prefijo=_BS)


def _relativos(raiz: pathlib.Path) -> set[str]:
    return {p.relative_to(raiz).as_posix() for p in raiz.rglob("*") if p.is_file()}


def test_la_copia_lleva_el_catalogo_y_solo_el_shapedata_del_grupo(instancia: Instancia, tmp_path: pathlib.Path) -> None:
    # Act
    copia = tomar_copia_fija(_indice(instancia), tmp_path / "proyecto", "G")
    # Assert: es la carpeta que BodySlide usa como ProjectPath.
    assert copia.raiz == tmp_path / "proyecto"
    assert _relativos(copia.raiz) == {
        "SliderSets/cbbe.osp",
        "SliderGroups/g.xml",
        "SliderPresets/p.xml",
        "ShapeData/CBBE/CBBE.nif",
        "ShapeData/CBBE/CBBE.osd",
    }
    assert copia.carpetas_de_datos == ("CBBE",)


def test_la_copia_toma_el_archivo_del_mod_ganador(instancia: Instancia, tmp_path: pathlib.Path) -> None:
    instancia.archivo("Parche", f"{_BS}/ShapeData/CBBE/CBBE.nif", b"forma del parche")
    copia = tomar_copia_fija(_indice(instancia), tmp_path / "proyecto", "G")
    assert (copia.raiz / "ShapeData" / "CBBE" / "CBBE.nif").read_bytes() == b"forma del parche"


def test_el_catalogo_de_la_copia_tiene_la_procedencia_del_perfil(instancia: Instancia, tmp_path: pathlib.Path) -> None:
    """Misma ruta virtual, mismo mod ganador y mismos bytes: la procedencia no depende de dónde se lee."""
    copia = tomar_copia_fija(_indice(instancia), tmp_path / "proyecto", "G")
    assert copia.catalogo.procedencia == construir_catalogo(_indice(instancia)).procedencia
    assert copia.catalogo.salidas_de_grupo("G").nif == ("meshes/CBBE/CBBE.nif",)


def test_un_cambio_despues_de_la_copia_no_toca_lo_que_lee_bodyslide(
    instancia: Instancia, tmp_path: pathlib.Path
) -> None:
    """A→B con ``rename`` después de copiar: la copia y su procedencia siguen siendo A."""
    indice = _indice(instancia)
    copia = tomar_copia_fija(indice, tmp_path / "proyecto", "G")
    original = instancia.mods / "Cuerpo" / pathlib.Path(*f"{_BS}/SliderSets/cbbe.osp".split("/"))
    reemplazo = original.with_name("nuevo.tmp")
    reemplazo.write_text(_osp("CBBE", "Otra"), encoding="utf-8")
    os.replace(reemplazo, original)

    assert "<DataFolder>CBBE</DataFolder>" in (copia.raiz / "SliderSets" / "cbbe.osp").read_text(encoding="utf-8")
    assert copia.catalogo.procedencia != construir_catalogo(_indice(instancia)).procedencia


def test_una_carpeta_de_shapedata_ausente_falla_cerrado(instancia: Instancia, tmp_path: pathlib.Path) -> None:
    instancia.archivo("Cuerpo", f"{_BS}/SliderSets/cbbe.osp", _osp("CBBE", "Falta"))
    with pytest.raises(CopiaError, match="Falta"):
        tomar_copia_fija(_indice(instancia), tmp_path / "proyecto", "G")


def test_la_copia_nace_en_una_carpeta_nueva(instancia: Instancia, tmp_path: pathlib.Path) -> None:
    (tmp_path / "proyecto").mkdir()
    with pytest.raises(CopiaError, match="ya existe"):
        tomar_copia_fija(_indice(instancia), tmp_path / "proyecto", "G")


def test_un_catalogo_invalido_se_propaga_sin_copiar_shapedata(instancia: Instancia, tmp_path: pathlib.Path) -> None:
    with pytest.raises(CatalogoError) as exc:
        tomar_copia_fija(_indice(instancia), tmp_path / "proyecto", "Inexistente")
    assert exc.value.codigo == "GRUPO_INEXISTENTE"
    assert not (tmp_path / "proyecto" / "ShapeData").exists()


def test_carpetas_que_se_solapan_se_copian_una_sola_vez(instancia: Instancia, tmp_path: pathlib.Path) -> None:
    """Review Codex (#1092, P2): ``A`` ya incluye ``A/B``; la segunda pasada no puede chocar."""
    osp = _osp("CBBE", "CBBE").replace("<Shape>Body</Shape>", '<Shape DataFolder="CBBE;CBBE/Sub">Body</Shape>')
    instancia.archivo("Cuerpo", f"{_BS}/SliderSets/cbbe.osp", osp)
    instancia.archivo("Cuerpo", f"{_BS}/ShapeData/CBBE/Sub/extra.osd", b"extra")
    copia = tomar_copia_fija(_indice(instancia), tmp_path / "proyecto", "G")
    assert copia.carpetas_de_datos == ("CBBE", "CBBE/Sub")
    assert (copia.raiz / "ShapeData" / "CBBE" / "Sub" / "extra.osd").read_bytes() == b"extra"
