"""Tests del manifiesto v1 de Grass Cache y cobertura W (PR-H).

Ancla el esquema v1 cerrado, el determinismo y sensibilidad de la huella
(plugins/orden, [Grass] efectivo, SHA de DLLs, GrassControl incluyendo
Smooth-grass-placement por F0-E2, GCH, Seasons y alcance W), la verificación
fail-closed de artefactos ``.cgid`` y el consumo productivo de ``gch_ini`` y
``seasons_ini``.
"""

from __future__ import annotations

import ast
import json
import pathlib
import tomllib

import pytest

from sky_claw.local.tools.gch_ini import GchConfig, parsear_gch_ini
from sky_claw.local.tools.grass_ini import (
    DEFAULTS_GRASSCONTROL_2_3_1,
    GrassControlConfig,
    parsear_grasscontrol_ini,
    renderizar_grasscontrol_ini,
)
from sky_claw.local.tools.grass_manifiesto import (
    SCHEMA_VERSION_MANIFIESTO,
    EntradaArtefactoGrass,
    ManifiestoGrassError,
    calcular_cobertura_w,
    calcular_huella_desde_archivos,
    calcular_huella_grass,
    cargar_manifiesto_grass,
    construir_manifiesto_grass,
    deserializar_manifiesto_grass,
    extraer_worldspaces_de_artefactos,
    guardar_manifiesto_grass,
    inventariar_cgid,
    serializar_manifiesto_grass,
    verificar_directorio_contra_manifiesto,
)
from sky_claw.local.tools.seasons_ini import TipoEstacion, parsear_seasons_ini

RAIZ_REPO = pathlib.Path(__file__).resolve().parents[1]


def _grasscontrol_base(**overrides: str) -> GrassControlConfig:
    valores = dict(DEFAULTS_GRASSCONTROL_2_3_1)
    valores.update(overrides)
    return parsear_grasscontrol_ini(renderizar_grasscontrol_ini(valores).decode("utf-8"))


def _gch_base() -> GchConfig:
    return parsear_gch_ini("[Settings]\nSetGrassLoadCreate = 0\nAutoGrassDistanceSettings = 1\nUsingGrassLOD = 0\n")


def _seasons_base():
    return parsear_seasons_ini(
        "[Settings]\nSeason Type = 1\n"
        "[Winter]\nGrass = true\n"
        "[Spring]\nGrass = false\n"
        "[Summer]\nGrass = false\n"
        "[Autumn]\nGrass = false\n"
    )


def _huella_base():
    return calcular_huella_grass(
        plugins_y_orden=("Skyrim.esm", "Update.esm", "Dragonborn.esm"),
        ini_grass_efectivo={"bAllowCreateGrass": "1", "bAllowLoadGrass": "1", "iMinGrassSize": "60"},
        dll_hashes={"ngio": "a" * 64, "gch": "b" * 64, "seasons": "c" * 64},
        grasscontrol_efectivo=_grasscontrol_base(),
        gch_efectivo=_gch_base(),
        seasons_efectivo=_seasons_base(),
        alcance_w=("Tamriel", "DLC2SolstheimWorld"),
        excluidos_no_grass=("Blackreach",),
    )


# ---------------------------------------------------------------------------
# Huella: determinismo y sensibilidad
# ---------------------------------------------------------------------------


def test_huella_es_deterministica_y_sensible_al_orden_de_plugins() -> None:
    h1 = _huella_base()
    h2 = _huella_base()
    assert h1.sha256 == h2.sha256
    assert len(h1.sha256) == 64

    h_otro_orden = calcular_huella_grass(
        plugins_y_orden=("Skyrim.esm", "Dragonborn.esm", "Update.esm"),
        ini_grass_efectivo={"bAllowCreateGrass": "1", "bAllowLoadGrass": "1", "iMinGrassSize": "60"},
        dll_hashes={"ngio": "a" * 64, "gch": "b" * 64, "seasons": "c" * 64},
        grasscontrol_efectivo=_grasscontrol_base(),
        gch_efectivo=_gch_base(),
        seasons_efectivo=_seasons_base(),
        alcance_w=("Tamriel", "DLC2SolstheimWorld"),
        excluidos_no_grass=("Blackreach",),
    )
    assert h_otro_orden.sha256 != h1.sha256


def test_huella_sensible_a_smooth_grass_placement_f0_e2() -> None:
    """F0-E2: Smooth-grass-placement cambia ubicación del pasto y exige regenerar."""
    h_true = _huella_base()
    h_false = calcular_huella_grass(
        plugins_y_orden=("Skyrim.esm", "Update.esm", "Dragonborn.esm"),
        ini_grass_efectivo={"bAllowCreateGrass": "1", "bAllowLoadGrass": "1", "iMinGrassSize": "60"},
        dll_hashes={"ngio": "a" * 64, "gch": "b" * 64, "seasons": "c" * 64},
        grasscontrol_efectivo=_grasscontrol_base(**{"Smooth-grass-placement": "False"}),
        gch_efectivo=_gch_base(),
        seasons_efectivo=_seasons_base(),
        alcance_w=("Tamriel", "DLC2SolstheimWorld"),
        excluidos_no_grass=("Blackreach",),
    )
    assert h_false.sha256 != h_true.sha256


def test_huella_sensible_a_ini_grass_dlls_gch_seasons_y_alcance_w() -> None:
    base = _huella_base()

    variantes = [
        # [Grass] efectivo
        calcular_huella_grass(
            plugins_y_orden=base.plugins_y_orden,
            ini_grass_efectivo={"bAllowCreateGrass": "1", "bAllowLoadGrass": "1", "iMinGrassSize": "40"},
            dll_hashes=base.dll_hashes,
            grasscontrol_efectivo=_grasscontrol_base(),
            gch_efectivo=_gch_base(),
            seasons_efectivo=_seasons_base(),
            alcance_w=base.alcance_w,
            excluidos_no_grass=base.excluidos_no_grass,
        ),
        # SHA de DLL
        calcular_huella_grass(
            plugins_y_orden=base.plugins_y_orden,
            ini_grass_efectivo=base.ini_grass_efectivo,
            dll_hashes={"ngio": "9" * 64, "gch": "b" * 64, "seasons": "c" * 64},
            grasscontrol_efectivo=_grasscontrol_base(),
            gch_efectivo=_gch_base(),
            seasons_efectivo=_seasons_base(),
            alcance_w=base.alcance_w,
            excluidos_no_grass=base.excluidos_no_grass,
        ),
        # GCH efectivo
        calcular_huella_grass(
            plugins_y_orden=base.plugins_y_orden,
            ini_grass_efectivo=base.ini_grass_efectivo,
            dll_hashes=base.dll_hashes,
            grasscontrol_efectivo=_grasscontrol_base(),
            gch_efectivo=parsear_gch_ini("[Settings]\nUsingGrassLOD = 1\n"),
            seasons_efectivo=_seasons_base(),
            alcance_w=base.alcance_w,
            excluidos_no_grass=base.excluidos_no_grass,
        ),
        # Seasons efectivo
        calcular_huella_grass(
            plugins_y_orden=base.plugins_y_orden,
            ini_grass_efectivo=base.ini_grass_efectivo,
            dll_hashes=base.dll_hashes,
            grasscontrol_efectivo=_grasscontrol_base(),
            gch_efectivo=_gch_base(),
            seasons_efectivo=parsear_seasons_ini("[Settings]\nSeason Type = 2\n[Winter]\nGrass = true\n"),
            alcance_w=base.alcance_w,
            excluidos_no_grass=base.excluidos_no_grass,
        ),
        # Alcance W
        calcular_huella_grass(
            plugins_y_orden=base.plugins_y_orden,
            ini_grass_efectivo=base.ini_grass_efectivo,
            dll_hashes=base.dll_hashes,
            grasscontrol_efectivo=_grasscontrol_base(),
            gch_efectivo=_gch_base(),
            seasons_efectivo=_seasons_base(),
            alcance_w=("Tamriel",),
            excluidos_no_grass=base.excluidos_no_grass,
        ),
    ]

    for variante in variantes:
        assert variante.sha256 != base.sha256


def test_calcular_huella_desde_archivos_lee_contratos_pr_g_y_dlls(tmp_path: pathlib.Path) -> None:
    gc_path = tmp_path / "GrassControl.ini"
    gc_path.write_bytes(renderizar_grasscontrol_ini(DEFAULTS_GRASSCONTROL_2_3_1))

    gch_path = tmp_path / "GrassCacheHelperNG.ini"
    gch_path.write_text("[Settings]\nSetGrassLoadCreate = 0\nUsingGrassLOD = 1\n", encoding="utf-8")

    seasons_path = tmp_path / "po3_SeasonsOfSkyrim.ini"
    seasons_path.write_text("[Settings]\nSeason Type = 1\n[Winter]\nGrass = true\n", encoding="utf-8")

    ngio_dll = tmp_path / "GrassControl.dll"
    ngio_dll.write_bytes(b"MZ-ngio-dummy")

    huella = calcular_huella_desde_archivos(
        plugins_y_orden=("Skyrim.esm",),
        ini_grass_efectivo={"iMinGrassSize": "60"},
        dll_paths={"ngio": ngio_dll},
        grasscontrol_path=gc_path,
        gch_ini_path=gch_path,
        seasons_ini_path=seasons_path,
        alcance_w=("Tamriel",),
        excluidos_no_grass=("Blackreach",),
    )

    assert len(huella.dll_hashes["ngio"]) == 64
    assert huella.gch_resumen is not None
    assert huella.gch_resumen["using_grass_lod"] == 1
    assert huella.seasons_resumen is not None
    assert huella.seasons_resumen["season_type"] == int(TipoEstacion.INVIERNO)


# ---------------------------------------------------------------------------
# Inventario .cgid, serialización v1 cerrada y verificación fail-closed
# ---------------------------------------------------------------------------


def test_inventario_manifiesto_roundtrip_y_verificacion_integra(tmp_path: pathlib.Path) -> None:
    grass_dir = tmp_path / "Grass"
    grass_dir.mkdir()
    (grass_dir / "Tamrielx0000y0000.cgid").write_bytes(b"cgid-tamriel-0-0")
    (grass_dir / "DLC2SolstheimWorldx0001y-0002.CGID").write_bytes(b"cgid-solstheim")
    (grass_dir / "ignorar.txt").write_text("no es cgid", encoding="utf-8")

    artefactos = inventariar_cgid(grass_dir)
    assert [a.ruta_relativa for a in artefactos] == [
        "dlc2solstheimworldx0001y-0002.cgid",
        "tamrielx0000y0000.cgid",
    ]

    manifiesto = construir_manifiesto_grass(huella=_huella_base(), artefactos=artefactos)
    assert manifiesto.schema_version == SCHEMA_VERSION_MANIFIESTO == 1

    destino = tmp_path / "skyclaw_grass_manifest.json"
    guardar_manifiesto_grass(destino, manifiesto)
    cargado = cargar_manifiesto_grass(destino)
    assert cargado == manifiesto

    verif = verificar_directorio_contra_manifiesto(grass_dir, cargado)
    assert verif.integro is True
    assert verif.faltantes == ()
    assert verif.alterados == ()
    assert verif.sobrantes == ()
    assert verif.errores == ()


def test_verificacion_detecta_alterado_faltante_y_sobrante(tmp_path: pathlib.Path) -> None:
    grass_dir = tmp_path / "Grass"
    grass_dir.mkdir()
    f1 = grass_dir / "Tamrielx0000y0000.cgid"
    f2 = grass_dir / "Tamrielx0001y0000.cgid"
    f1.write_bytes(b"contenido-original-1")
    f2.write_bytes(b"contenido-original-2")

    manifiesto = construir_manifiesto_grass(huella=_huella_base(), artefactos=inventariar_cgid(grass_dir))

    # Alterar f1, borrar f2 y agregar f3 sobrante.
    f1.write_bytes(b"contenido-corrupto-1")
    f2.unlink()
    (grass_dir / "Tamrielx0002y0000.cgid").write_bytes(b"extra")

    verif = verificar_directorio_contra_manifiesto(grass_dir, manifiesto)
    assert verif.integro is False
    assert verif.alterados == ("tamrielx0000y0000.cgid",)
    assert verif.faltantes == ("tamrielx0001y0000.cgid",)
    assert verif.sobrantes == ("tamrielx0002y0000.cgid",)


def test_inventariar_cgid_rechaza_archivo_de_cero_bytes(tmp_path: pathlib.Path) -> None:
    grass_dir = tmp_path / "Grass"
    grass_dir.mkdir()
    (grass_dir / "Tamrielx0000y0000.cgid").write_bytes(b"")

    with pytest.raises(ManifiestoGrassError, match="0 bytes"):
        inventariar_cgid(grass_dir)


def test_esquema_v1_cerrado_rechaza_version_desconocida_claves_extra_y_traversal() -> None:
    manifiesto = construir_manifiesto_grass(
        huella=_huella_base(),
        artefactos=(EntradaArtefactoGrass(ruta_relativa="tamrielx0000y0000.cgid", sha256="d" * 64, bytes=12),),
    )
    payload = json.loads(serializar_manifiesto_grass(manifiesto))

    # Versión desconocida
    bad_ver = dict(payload)
    bad_ver["schema_version"] = 2
    with pytest.raises(ManifiestoGrassError, match="schema_version"):
        deserializar_manifiesto_grass(json.dumps(bad_ver))

    # Clave extra en raíz (esquema cerrado)
    bad_extra = dict(payload)
    bad_extra["campo_no_autorizado"] = True
    with pytest.raises(ManifiestoGrassError, match="no permitidas"):
        deserializar_manifiesto_grass(json.dumps(bad_extra))

    # Path traversal en ruta_relativa
    bad_trav = json.loads(serializar_manifiesto_grass(manifiesto))
    bad_trav["artefactos"][0]["ruta_relativa"] = "../escape.cgid"
    with pytest.raises(ManifiestoGrassError, match="ruta_relativa"):
        deserializar_manifiesto_grass(json.dumps(bad_trav))


def test_cobertura_w_y_extraccion_de_worldspaces_desde_artefactos() -> None:
    artefactos = (
        EntradaArtefactoGrass(ruta_relativa="tamrielx0000y0000.cgid", sha256="a" * 64, bytes=10),
        EntradaArtefactoGrass(ruta_relativa="tamrielx-001y-002.win.cgid", sha256="b" * 64, bytes=10),
        EntradaArtefactoGrass(ruta_relativa="blackreachx-005y0003.cgid", sha256="c" * 64, bytes=10),
    )
    extraidos = extraer_worldspaces_de_artefactos(artefactos)
    assert extraidos == ("tamriel", "blackreach")

    cobertura = calcular_cobertura_w(("Tamriel", "DLC2SolstheimWorld"), extraidos)
    assert cobertura.esperados == ("Tamriel", "DLC2SolstheimWorld")
    assert cobertura.cubiertos == ("Tamriel",)
    assert cobertura.faltantes == ("DLC2SolstheimWorld",)
    assert cobertura.porcentaje == 50.0
    assert cobertura.completa is False


def test_huella_es_invariante_al_casing_y_orden_de_alcance_w() -> None:
    h1 = _huella_base()
    h2 = calcular_huella_grass(
        plugins_y_orden=h1.plugins_y_orden,
        ini_grass_efectivo=h1.ini_grass_efectivo,
        dll_hashes=h1.dll_hashes,
        grasscontrol_efectivo=_grasscontrol_base(),
        gch_efectivo=_gch_base(),
        seasons_efectivo=_seasons_base(),
        alcance_w=("dlc2solstheimworld", "TAMRIEL"),
        excluidos_no_grass=("BLACKREACH",),
    )
    assert h1.sha256 == h2.sha256
    assert h1.alcance_w == ("dlc2solstheimworld", "tamriel")


def test_esquema_v1_rechaza_campos_extra_o_tipos_invalidos_en_resumenes() -> None:
    from sky_claw.local.tools.grass_manifiesto import _calcular_sha_huella

    manifiesto = construir_manifiesto_grass(
        huella=_huella_base(),
        artefactos=(EntradaArtefactoGrass(ruta_relativa="tamrielx0000y0000.cgid", sha256="d" * 64, bytes=12),),
    )
    payload = json.loads(serializar_manifiesto_grass(manifiesto))
    payload["huella"]["gch_resumen"]["campo_intruso"] = 1
    sin_sha = {k: v for k, v in payload["huella"].items() if k != "sha256"}
    payload["huella"]["sha256"] = _calcular_sha_huella(sin_sha)

    with pytest.raises(ManifiestoGrassError, match="no permitidas"):
        deserializar_manifiesto_grass(json.dumps(payload))


def test_rechaza_ancestro_enlazado_en_inventariar_cargar_y_huella(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.local.tools import grass_manifiesto as gm

    alias = tmp_path / "alias"
    grass_dir = alias / "Grass"
    grass_dir.mkdir(parents=True)
    cgid = grass_dir / "Tamrielx0000y0000.cgid"
    cgid.write_bytes(b"datos")

    manifiesto_path = alias / "skyclaw_grass_manifest.json"
    guardar_manifiesto_grass(
        manifiesto_path,
        construir_manifiesto_grass(huella=_huella_base(), artefactos=()),
    )

    real_inspect = gm.link_kind_and_identity_or_raise_with_retry

    def _falso_ancestro_junction(path: pathlib.Path):
        if pathlib.Path(path) == alias:
            return ("junction", alias.lstat())
        return real_inspect(path)

    monkeypatch.setattr(gm, "link_kind_and_identity_or_raise_with_retry", _falso_ancestro_junction)

    with pytest.raises(ManifiestoGrassError, match="junction"):
        inventariar_cgid(grass_dir)

    with pytest.raises(ManifiestoGrassError, match="junction"):
        cargar_manifiesto_grass(manifiesto_path)

    gc_path = tmp_path / "GrassControl.ini"
    gc_path.write_bytes(renderizar_grasscontrol_ini(DEFAULTS_GRASSCONTROL_2_3_1))
    with pytest.raises(ManifiestoGrassError, match="junction"):
        calcular_huella_desde_archivos(
            plugins_y_orden=("Skyrim.esm",),
            ini_grass_efectivo={},
            dll_paths={"ngio": cgid},
            grasscontrol_path=gc_path,
        )


def test_calcular_huella_desde_archivos_propaga_errores_como_manifiesto_error(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ManifiestoGrassError, match="Error leyendo configuración INI"):
        calcular_huella_desde_archivos(
            plugins_y_orden=("Skyrim.esm",),
            ini_grass_efectivo={},
            dll_paths={},
            grasscontrol_path=tmp_path / "inexistente.ini",
        )


# ---------------------------------------------------------------------------
# Anclas AST e I-6
# ---------------------------------------------------------------------------


def test_ancla_gch_ini_y_seasons_ini_tienen_consumidor_productivo() -> None:
    """Cierra el riesgo de islas sin cablear: gch_ini y seasons_ini deben importarse en sky_claw/."""
    importadores_gch: set[str] = set()
    importadores_seasons: set[str] = set()
    for ruta in (RAIZ_REPO / "sky_claw").rglob("*.py"):
        rel = ruta.relative_to(RAIZ_REPO).as_posix()
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.ImportFrom) and nodo.module:
                if nodo.module.endswith(".gch_ini") and rel != "sky_claw/local/tools/gch_ini.py":
                    importadores_gch.add(rel)
                if nodo.module.endswith(".seasons_ini") and rel != "sky_claw/local/tools/seasons_ini.py":
                    importadores_seasons.add(rel)

    assert "sky_claw/local/tools/grass_manifiesto.py" in importadores_gch
    assert "sky_claw/local/tools/grass_manifiesto.py" in importadores_seasons


def test_ancla_i6_grass_manifiesto_en_mypy_estricto() -> None:
    datos = tomllib.loads((RAIZ_REPO / "pyproject.toml").read_text(encoding="utf-8"))
    overrides = datos["tool"]["mypy"]["overrides"]
    modulos_estrictos: set[str] = set()
    for ov in overrides:
        if ov.get("ignore_errors") is False:
            mods = ov.get("module", [])
            if isinstance(mods, str):
                modulos_estrictos.add(mods)
            else:
                modulos_estrictos.update(mods)
    assert "sky_claw.local.tools.grass_manifiesto" in modulos_estrictos
