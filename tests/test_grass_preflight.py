"""Tests de PR-C — Preflight de Grass Cache (NGIO + GCH + Seasons).

Cubre:
- Vocabulario cerrado de bloqueos (:class:`BloqueoPreflightGrass`) congelado por igualdad literal.
- Cada uno de los 9 bloqueos: caso positivo (bloquea), caso limpio (OK) y borde fail-closed
  (enlaces/junctions, archivos corruptos o errores de I/O).
- Clasificación de Seasons of Skyrim (``seasons_presente ⇒ plan_estacional``) por DLL e INI
  ganador del overlay (prioridad MO2).
- Detección informativa de caché en ``Data/Grass`` físico del juego (reutilizando ``grass_overlay``
  para respetar I-4) y archivos ``.bsa``.
- Integración en :class:`GrassCacheService`:
  - ``generate()`` corre el preflight ANTES del fence (``bloqueo_por_fence_scope``) y devuelve
    contrato de error con ``preflight`` y ``bloqueos``.
  - ``analyze_prerequisites()`` y :class:`AnalyzeGrassPrerequisitesStrategy` corren el mismo
    preflight, devuelven ``preflight`` y ponen ``ready=False`` cuando hay bloqueos.
- Anclas estructurales:
  - I-6: todo ``sky_claw/**/*grass*.py`` está en el override estricto de ``mypy`` en ``pyproject.toml``.
  - Paridad de los dos llamadores (``generate`` y ``analyze_prerequisites`` llaman al mismo helper).
  - En producción (``build_orchestration_composition``), ``GrassCacheService`` usa el preflight REAL.
"""

from __future__ import annotations

import ast
import dataclasses
import logging
import os
import pathlib
import tomllib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.gui.views.sections.preflight_panel import build_preflight_view_model
from sky_claw.app.orchestrator.tool_strategies.analyze_grass_prerequisites import (
    AnalyzeGrassPrerequisitesStrategy,
)
from sky_claw.local.mo2.grass_profile import EvidenciaI2
from sky_claw.local.mo2.plugin_sources import OFFICIAL_MASTERS
from sky_claw.local.tools import grass_cache_service as gcs
from sky_claw.local.tools.grass_cache_safety import PRECACHE_FLAG_ALTERNATIVO
from sky_claw.local.tools.grass_cache_service import GrassCacheService
from sky_claw.local.tools.grass_preflight import (
    ESTACIONES_POR_DEFECTO,
    BloqueoDetectado,
    BloqueoPreflightGrass,
    ContextoPreflightGrass,
    ResultadoPreflightGrass,
    ejecutar_preflight_grass,
)
from sky_claw.local.tools.tool_result import normalize_tool_result
from sky_claw.local.xedit.grass_analyzer import (
    GrassWorldspace,
    GrassWorldspaceReport,
    ZeroBoundReport,
)
from tests._loot_evidencia import simular_loot_vigente

RAIZ_REPO = pathlib.Path(__file__).resolve().parent.parent

VOCABULARIO_ESPERADO: frozenset[str] = frozenset(
    {
        "grass_cache_fixes_presente",
        "flag_alternativo_presente",
        "ngio_ausente",
        "skse_ausente",
        "address_library_ausente",
        "juego_en_ejecucion",
        "ini_globales",
        "runtime_no_soportado",
        "plugin_activo_sin_proveedor",
        "proveedor_grass_no_excluible",
        "cache_fisico_en_data",
        "requiere_pasadas_estacionales",
    }
)


def _crear_entorno_valido(
    tmp_path: pathlib.Path,
    *,
    profile_name: str = "Default",
    skse_dll: str = "skse64_1_6_1170.dll",
    ngio_dll: str = "NGIO-NG.dll",
    address_lib_bin: str = "versionlib-1-6-1170-0.bin",
    con_settings_ini: bool = True,
    local_settings_value: str = "true",
    con_skyrim_ini: bool = True,
) -> ContextoPreflightGrass:
    """Arma un árbol sintético completo y sano que pasa todos los chequeos de preflight."""
    game = tmp_path / "SkyrimSE"
    (game / "Data").mkdir(parents=True)
    # Masters oficiales en Data: el worker los exige siempre en el Data virtual (primary plugins).
    for master in OFFICIAL_MASTERS:
        (game / "Data" / master).write_bytes(b"TES4")
    (game / "SkyrimSE.exe").write_bytes(b"MZ_FAKE_PE")
    (game / "skse64_loader.exe").write_bytes(b"MZ_SKSE")
    (game / skse_dll).write_bytes(b"MZ_SKSE_DLL")

    mo2 = tmp_path / "MO2"
    profile_dir = mo2 / "profiles" / profile_name
    profile_dir.mkdir(parents=True)
    mods_dir = mo2 / "mods"
    overwrite = mo2 / "overwrite"
    mods_dir.mkdir(parents=True)
    overwrite.mkdir(parents=True)

    # Mods habilitados mínimos: NGIO + Address Library
    ngio_dir = mods_dir / "No Grass In Objects" / "SKSE" / "Plugins"
    ngio_dir.mkdir(parents=True)
    (ngio_dir / ngio_dll).write_bytes(b"NGIO_DLL")

    al_dir = mods_dir / "Address Library" / "SKSE" / "Plugins"
    al_dir.mkdir(parents=True)
    (al_dir / address_lib_bin).write_bytes(b"AL_BIN")

    (profile_dir / "modlist.txt").write_text(
        "+No Grass In Objects\n+Address Library\n",
        encoding="utf-8",
    )
    (profile_dir / "plugins.txt").write_text(
        "*Skyrim.esm\n*Update.esm\n",
        encoding="utf-8",
    )
    if con_settings_ini:
        (profile_dir / "settings.ini").write_text(
            f"[General]\nLocalSettings={local_settings_value}\n",
            encoding="utf-8",
        )
    if con_skyrim_ini:
        (profile_dir / "Skyrim.ini").write_text("[General]\nsLanguage=ENGLISH\n", encoding="utf-8")

    (mo2 / "ModOrganizer.ini").write_text(
        "[General]\ngameName=Skyrim Special Edition\n\n[Settings]\nprofile_local_inis=true\n",
        encoding="utf-8",
    )

    return ContextoPreflightGrass(
        game_path=game,
        install_root=mo2,
        data_root=mo2,
        mods_dir=mods_dir,
        profile_name=profile_name,
        overwrite_dir=overwrite,
    )


def _correr_ok(
    ctx: ContextoPreflightGrass,
    *,
    version: str = "1.6.1170.0",
    procesos: tuple[str, ...] = ("explorer.exe", "python.exe"),
) -> ResultadoPreflightGrass:
    return ejecutar_preflight_grass(
        ctx,
        process_lister=lambda: procesos,
        version_reader=lambda _exe: version,
    )


def _codigos(res: ResultadoPreflightGrass) -> set[str]:
    return set(res.codigos_de_bloqueo)


# ---------------------------------------------------------------------------
# 1. Vocabulario cerrado y entorno limpio
# ---------------------------------------------------------------------------


def test_el_vocabulario_de_bloqueos_es_cerrado() -> None:
    """Ancla: el enum de bloqueos coincide por igualdad literal con el plan PR-C."""
    assert {b.value for b in BloqueoPreflightGrass} == VOCABULARIO_ESPERADO


def test_entorno_valido_pasa_preflight_sin_bloqueos(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    res = _correr_ok(ctx)

    assert res.ok is True
    assert res.bloqueos == ()
    assert res.codigos_de_bloqueo == ()
    assert res.resumen_bloqueos() == ""
    assert res.runtime_version == "1.6.1170.0"
    assert res.skse_dll_esperado == "skse64_1_6_1170.dll"
    assert res.seasons_presente is False
    assert res.plan_estacional is False
    assert res.estaciones_plan == ()
    assert res.cache_fisico_data.presente is False

    serializado = res.to_dict()
    assert serializado["ok"] is True
    assert serializado["bloqueos"] == []
    assert serializado["codigos_bloqueo"] == []


# ---------------------------------------------------------------------------
# 2. grass_cache_fixes_presente
# ---------------------------------------------------------------------------


def test_bloquea_grass_cache_fixes_en_plugins_txt_sin_importar_mayusculas(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    ctx.plugins_txt.write_text("*Skyrim.esm\n*GRASS CACHE FIXES.ESP\n", encoding="utf-8")
    # El plugin activo existe en Data: el bloqueo es por Grass Cache Fixes, no por falta de proveedor.
    (ctx.game_path / "Data" / "Grass Cache Fixes.esp").write_bytes(b"TES4")

    res = _correr_ok(ctx)

    assert not res.ok
    assert _codigos(res) == {"grass_cache_fixes_presente"}
    # Lo detecta plugins.txt (paso 1), no el escaneo de archivos que también lo vería en Data.
    assert res.bloqueos[0].detalle == str(ctx.plugins_txt)


def test_no_bloquea_grass_cache_fixes_si_esta_deshabilitado_en_plugins_y_modlist(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    # Listado sin asterisco en plugins.txt y deshabilitado (-) en modlist.txt
    ctx.plugins_txt.write_text("*Skyrim.esm\nGrass Cache Fixes.esp\n", encoding="utf-8")
    gcf_mod = ctx.mods_dir / "Grass Cache Fixes"
    gcf_mod.mkdir()
    (gcf_mod / "Grass Cache Fixes.esp").write_bytes(b"TES4")
    (gcf_mod / "Grass Cache Fixes.bsa").write_bytes(b"BSA\x00")
    ctx.modlist_txt.write_text(
        "+No Grass In Objects\n+Address Library\n-Grass Cache Fixes\n",
        encoding="utf-8",
    )

    res = _correr_ok(ctx)

    assert res.ok is True


@pytest.mark.parametrize(
    ("ubicacion", "archivo"),
    [
        ("mod", "Grass Cache Fixes.esp"),
        ("mod", "grass cache fixes.bsa"),
        ("overwrite", "GRASS CACHE FIXES.BSA"),
        ("data", "Grass Cache Fixes.esp"),
    ],
)
def test_bloquea_grass_cache_fixes_en_overlay_o_data(tmp_path: pathlib.Path, ubicacion: str, archivo: str) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    if ubicacion == "mod":
        mod_dir = ctx.mods_dir / "GCF Mod"
        mod_dir.mkdir()
        (mod_dir / archivo).write_bytes(b"X")
        ctx.modlist_txt.write_text(
            "+GCF Mod\n+No Grass In Objects\n+Address Library\n",
            encoding="utf-8",
        )
    elif ubicacion == "overwrite":
        (ctx.overwrite_efectivo / archivo).write_bytes(b"X")
    else:
        (ctx.game_path / "Data" / archivo).write_bytes(b"X")

    res = _correr_ok(ctx)

    assert "grass_cache_fixes_presente" in _codigos(res)


def test_grass_cache_fixes_reporta_la_capa_de_mayor_prioridad(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    (ctx.game_path / "Data" / "Grass Cache Fixes.esp").write_bytes(b"X")
    (ctx.overwrite_efectivo / "Grass Cache Fixes.esp").write_bytes(b"X")

    res = _correr_ok(ctx)

    (bloqueo,) = res.bloqueos
    assert bloqueo.codigo is BloqueoPreflightGrass.GRASS_CACHE_FIXES_PRESENTE
    assert "overwrite:" in bloqueo.mensaje


def test_plugins_txt_corrupto_falla_cerrado_en_grass_cache_fixes(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    ctx.plugins_txt.write_bytes(b"*NoEsUnPlugin.txt\n")

    res = _correr_ok(ctx)

    assert "grass_cache_fixes_presente" in _codigos(res)


def test_modlist_malformado_falla_cerrado(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    ctx.modlist_txt.write_text("linea_invalida_sin_prefijo\n", encoding="utf-8")

    res = _correr_ok(ctx)

    assert not res.ok
    assert "grass_cache_fixes_presente" in _codigos(res)


def test_modlist_ausente_o_no_archivo_falla_cerrado(tmp_path: pathlib.Path) -> None:
    """Sin ``modlist.txt`` legible no se sabe qué monta MO2: nunca equivale a un perfil sin mods."""
    ctx_ausente = _crear_entorno_valido(tmp_path / "ausente")
    # NGIO y Address Library también en Data: sin el fail-closed, el preflight daría ok=True.
    for origen in ("No Grass In Objects", "Address Library"):
        for archivo in (ctx_ausente.mods_dir / origen / "SKSE" / "Plugins").iterdir():
            destino = ctx_ausente.game_path / "Data" / "SKSE" / "Plugins"
            destino.mkdir(parents=True, exist_ok=True)
            (destino / archivo.name).write_bytes(archivo.read_bytes())
    ctx_ausente.modlist_txt.unlink()

    res_ausente = _correr_ok(ctx_ausente)
    assert not res_ausente.ok
    assert "grass_cache_fixes_presente" in _codigos(res_ausente)

    ctx_dir = _crear_entorno_valido(tmp_path / "dir")
    ctx_dir.modlist_txt.unlink()
    ctx_dir.modlist_txt.mkdir()
    res_dir = _correr_ok(ctx_dir)
    assert not res_dir.ok
    assert "grass_cache_fixes_presente" in _codigos(res_dir)


def test_modlist_vacio_y_legible_sigue_siendo_valido(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    plugins_data = ctx.game_path / "Data" / "SKSE" / "Plugins"
    plugins_data.mkdir(parents=True)
    (plugins_data / "NGIO-NG.dll").write_bytes(b"NGIO_DLL")
    (plugins_data / "versionlib-1-6-1170-0.bin").write_bytes(b"AL_BIN")
    ctx.modlist_txt.write_text("", encoding="utf-8")

    assert _correr_ok(ctx).ok is True


def test_mods_excluidos_del_clon_no_cuentan_como_proveedores(tmp_path: pathlib.Path) -> None:
    """El preflight evalúa el overlay que se va a lanzar: un mod que el ritual deshabilita en el clon no provee NGIO."""
    ctx = _crear_entorno_valido(tmp_path)

    excluye_ngio = dataclasses.replace(ctx, mods_excluidos=("no grass in objects",))
    assert _codigos(_correr_ok(excluye_ngio)) == {"ngio_ausente"}

    excluye_otro = dataclasses.replace(ctx, mods_excluidos=("ENB Helper",))
    assert _correr_ok(excluye_otro).ok is True

    # Otro proveedor válido que sigue habilitado alcanza.
    respaldo = ctx.mods_dir / "NGIO Respaldo" / "SKSE" / "Plugins"
    respaldo.mkdir(parents=True)
    (respaldo / "NGIO-NG.dll").write_bytes(b"NGIO_DLL")
    ctx.modlist_txt.write_text("+NGIO Respaldo\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    assert _correr_ok(excluye_ngio).ok is True


# ---------------------------------------------------------------------------
# 3. flag_alternativo_presente
# ---------------------------------------------------------------------------


def test_bloquea_flag_alternativo_presente(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    (ctx.game_path / PRECACHE_FLAG_ALTERNATIVO).write_text("", encoding="utf-8")

    res = _correr_ok(ctx)

    assert _codigos(res) == {"flag_alternativo_presente"}


def test_flag_alternativo_falla_cerrado_ante_error_os(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    from sky_claw.local.tools import grass_preflight

    def _fallar(_ruta: pathlib.Path) -> bool:
        raise PermissionError(13, "acceso denegado")

    monkeypatch.setattr(grass_preflight, "path_present", _fallar)
    res = _correr_ok(ctx)

    assert "flag_alternativo_presente" in _codigos(res)


# ---------------------------------------------------------------------------
# 4. ngio_ausente / skse_ausente / address_library_ausente
# ---------------------------------------------------------------------------


def test_bloquea_ngio_ausente(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    (ctx.mods_dir / "No Grass In Objects" / "SKSE" / "Plugins" / "NGIO-NG.dll").unlink()

    res = _correr_ok(ctx)

    assert res.ok is False
    assert _codigos(res) == {"ngio_ausente"}


def test_acepta_grasscontrol_dll_y_mayusculas_distintas(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path, ngio_dll="grasscontrol.dll")
    res = _correr_ok(ctx)
    assert res.ok is True


def test_acepta_ngio_en_data_o_overwrite(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    (ctx.mods_dir / "No Grass In Objects" / "SKSE" / "Plugins" / "NGIO-NG.dll").unlink()
    destino = ctx.overwrite_efectivo / "skse" / "plugins"
    destino.mkdir(parents=True)
    (destino / "NGIO-NG.DLL").write_bytes(b"DLL")

    res = _correr_ok(ctx)
    assert res.ok is True


def test_bloquea_skse_sin_loader_o_sin_dll_o_dll_incompatible(tmp_path: pathlib.Path) -> None:
    # Sin loader
    ctx1 = _crear_entorno_valido(tmp_path / "c1")
    (ctx1.game_path / "skse64_loader.exe").unlink()
    assert _codigos(_correr_ok(ctx1)) == {"skse_ausente"}

    # Sin DLL de runtime (solo steam_loader no alcanza)
    ctx2 = _crear_entorno_valido(tmp_path / "c2")
    (ctx2.game_path / "skse64_1_6_1170.dll").unlink()
    (ctx2.game_path / "skse64_steam_loader.dll").write_bytes(b"STEAM")
    assert _codigos(_correr_ok(ctx2)) == {"skse_ausente"}

    # DLL de otro build (1.5.97 en juego 1.6.1170)
    ctx3 = _crear_entorno_valido(tmp_path / "c3", skse_dll="skse64_1_5_97.dll")
    assert _codigos(_correr_ok(ctx3, version="1.6.1170.0")) == {"skse_ausente"}


def test_skse_exige_el_nombre_exacto_de_la_dll_del_release(tmp_path: pathlib.Path) -> None:
    """Un backup con la misma versión al final del nombre no es la DLL que carga el loader."""
    ctx_backup = _crear_entorno_valido(tmp_path / "backup", skse_dll="skse64_old_1_6_1170.dll")
    assert _codigos(_correr_ok(ctx_backup, version="1.6.1170.0")) == {"skse_ausente"}

    ctx_mayus = _crear_entorno_valido(tmp_path / "mayus", skse_dll="SKSE64_1_6_1170.DLL")
    assert _correr_ok(ctx_mayus, version="1.6.1170.0").ok is True


def test_bloquea_address_library_ausente_y_acepta_se_y_ae(tmp_path: pathlib.Path) -> None:
    ctx_sin = _crear_entorno_valido(tmp_path / "sin")
    (ctx_sin.mods_dir / "Address Library" / "SKSE" / "Plugins" / "versionlib-1-6-1170-0.bin").unlink()
    assert _codigos(_correr_ok(ctx_sin)) == {"address_library_ausente"}

    # SE 1.5.97 usa version-1-5-97-0.bin
    ctx_se = _crear_entorno_valido(
        tmp_path / "se",
        skse_dll="skse64_1_5_97.dll",
        address_lib_bin="version-1-5-97-0.bin",
    )
    assert _correr_ok(ctx_se, version="1.5.97.0").ok is True


# ---------------------------------------------------------------------------
# 5. juego_en_ejecucion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("proceso", ["SkyrimSE.exe", "skyrimse.exe", "skse64_loader.exe", "SKSE64_LOADER.EXE"])
def test_bloquea_juego_en_ejecucion(tmp_path: pathlib.Path, proceso: str) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    res = _correr_ok(ctx, procesos=("explorer.exe", proceso))

    assert _codigos(res) == {"juego_en_ejecucion"}


def test_juego_en_ejecucion_falla_cerrado_si_detector_lanza(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)

    def _detector_roto() -> list[str]:
        raise RuntimeError("fallo al enumerar procesos")

    res = ejecutar_preflight_grass(
        ctx,
        process_lister=_detector_roto,
        version_reader=lambda _exe: "1.6.1170.0",
    )

    assert _codigos(res) == {"juego_en_ejecucion"}


# ---------------------------------------------------------------------------
# 6. ini_globales (D3: HOLD bloqueante cuando LocalSettings=false)
# ---------------------------------------------------------------------------


def test_bloquea_ini_globales_cuando_local_settings_es_false(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path, con_settings_ini=True, local_settings_value="false")

    res = _correr_ok(ctx)

    assert _codigos(res) == {"ini_globales"}


def test_bloquea_ini_globales_si_falta_settings_y_falta_skyrim_ini_en_perfil(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path, con_settings_ini=False, con_skyrim_ini=False)

    res = _correr_ok(ctx)

    assert _codigos(res) == {"ini_globales"}


def test_bloquea_ini_globales_si_modorganizer_ini_declara_profile_local_inis_false(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path, con_settings_ini=False, con_skyrim_ini=True)
    (ctx.data_root / "ModOrganizer.ini").write_text(
        "[Settings]\nprofile_local_inis=false\n",
        encoding="utf-8",
    )

    res = _correr_ok(ctx)

    assert _codigos(res) == {"ini_globales"}


def test_acepta_perfil_mo2_sin_settings_ini_pero_con_skyrim_ini_propio(tmp_path: pathlib.Path) -> None:
    """En MO2 2.5.2 real, un perfil con INIs locales puede no tener settings.ini pero sí Skyrim.ini propio."""
    ctx = _crear_entorno_valido(tmp_path, con_settings_ini=False, con_skyrim_ini=True)

    res = _correr_ok(ctx)

    assert res.ok is True


def test_bloquea_ini_globales_si_settings_ini_tiene_valor_invalido(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path, con_settings_ini=True, local_settings_value="quizas")

    res = _correr_ok(ctx)

    assert _codigos(res) == {"ini_globales"}


def test_settings_txt_del_perfil_no_decide_local_settings(tmp_path: pathlib.Path) -> None:
    """MO2 lee LocalSettings de ``settings.ini``; un ``settings.txt`` sobrante no tapa a ModOrganizer.ini."""
    ctx = _crear_entorno_valido(tmp_path)
    (ctx.profile_dir / "settings.ini").write_text("[General]\n", encoding="utf-8")
    (ctx.profile_dir / "settings.txt").write_text("[General]\nLocalSettings=true\n", encoding="utf-8")
    (ctx.install_root / "ModOrganizer.ini").write_text(
        "[General]\ngameName=Skyrim Special Edition\n\n[Settings]\nprofile_local_inis=false\n",
        encoding="utf-8",
    )

    assert _codigos(_correr_ok(ctx)) == {"ini_globales"}


# ---------------------------------------------------------------------------
# 7. runtime_no_soportado
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("version", ["", "1.6.640.0", "1.9.32.0", "desconocida"])
def test_bloquea_runtime_desconocido_o_le(tmp_path: pathlib.Path, version: str) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    res = _correr_ok(ctx, version=version)

    assert "runtime_no_soportado" in _codigos(res)


def test_bloquea_skyrim_vr(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    (ctx.game_path / "SkyrimSE.exe").unlink()
    (ctx.game_path / "SkyrimVR.exe").write_bytes(b"MZ_VR")

    res = _correr_ok(ctx)

    assert "runtime_no_soportado" in _codigos(res)
    bloqueo_rt = next(b for b in res.bloqueos if b.codigo is BloqueoPreflightGrass.RUNTIME_NO_SOPORTADO)
    assert "vr" in bloqueo_rt.mensaje.lower()


# ---------------------------------------------------------------------------
# 7b. plugin_activo_sin_proveedor (#1154)
# ---------------------------------------------------------------------------


def _agregar_mod_con_plugin(ctx: ContextoPreflightGrass, nombre_mod: str, plugin: str) -> None:
    carpeta = ctx.mods_dir / nombre_mod
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / plugin).write_bytes(b"TES4")


def _bloqueo(res: ResultadoPreflightGrass, codigo: BloqueoPreflightGrass) -> BloqueoDetectado:
    encontrados = [b for b in res.bloqueos if b.codigo is codigo]
    assert len(encontrados) == 1, res.codigos_de_bloqueo
    return encontrados[0]


def test_plugin_activo_provisto_solo_por_mod_excluido_bloquea(tmp_path: pathlib.Path) -> None:
    """El caso del issue: el clon pierde al único proveedor y el worker rechazaría el load order."""
    ctx = _crear_entorno_valido(tmp_path)
    _agregar_mod_con_plugin(ctx, "ENB Helper", "EnbHelper.esp")
    ctx.modlist_txt.write_text("+ENB Helper\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*EnbHelper.esp\n", encoding="utf-8")
    assert _correr_ok(ctx).ok is True

    res = _correr_ok(dataclasses.replace(ctx, mods_excluidos=("enb helper",)))

    assert _codigos(res) == {"plugin_activo_sin_proveedor"}
    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "enbhelper.esp" in bloqueo.mensaje.lower()
    # El mensaje nombra al mod excluido, que es lo accionable para el usuario.
    assert "ENB Helper" in bloqueo.mensaje
    assert res.to_dict()["blocks_mutations"] is True


def test_plugin_activo_con_otro_proveedor_no_excluido_no_bloquea(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    _agregar_mod_con_plugin(ctx, "ENB Helper", "EnbHelper.esp")
    _agregar_mod_con_plugin(ctx, "ENB Helper Respaldo", "ENBHELPER.ESP")
    ctx.modlist_txt.write_text(
        "+ENB Helper Respaldo\n+ENB Helper\n+No Grass In Objects\n+Address Library\n",
        encoding="utf-8",
    )
    ctx.plugins_txt.write_text("*EnbHelper.esp\n", encoding="utf-8")

    assert _correr_ok(dataclasses.replace(ctx, mods_excluidos=("ENB Helper",))).ok is True


@pytest.mark.parametrize("ubicacion", ["data", "overwrite"])
def test_plugin_activo_en_data_u_overwrite_no_necesita_mod(tmp_path: pathlib.Path, ubicacion: str) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    destino = ctx.game_path / "Data" if ubicacion == "data" else ctx.overwrite_efectivo
    (destino / "Suelto.esp").write_bytes(b"TES4")
    ctx.plugins_txt.write_text("*Suelto.esp\n", encoding="utf-8")

    assert _correr_ok(ctx).ok is True


def test_plugin_activo_sin_ningun_proveedor_bloquea(tmp_path: pathlib.Path) -> None:
    """Mod deshabilitado en modlist.txt con su plugin activo: tampoco hay quien lo monte."""
    ctx = _crear_entorno_valido(tmp_path)
    _agregar_mod_con_plugin(ctx, "Mod Apagado", "Apagado.esp")
    ctx.modlist_txt.write_text("-Mod Apagado\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*Apagado.esp\n", encoding="utf-8")

    res = _correr_ok(ctx)

    assert _codigos(res) == {"plugin_activo_sin_proveedor"}
    assert "apagado.esp" in _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR).mensaje.lower()


def test_plugin_listado_sin_asterisco_no_se_exige(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    ctx.plugins_txt.write_text("*Skyrim.esm\nInactivo.esp\n", encoding="utf-8")

    assert _correr_ok(ctx).ok is True


def test_master_oficial_ausente_de_data_bloquea(tmp_path: pathlib.Path) -> None:
    """Los masters oficiales son activos aunque plugins.txt no los nombre: el worker los exige igual."""
    ctx = _crear_entorno_valido(tmp_path)
    (ctx.game_path / "Data" / "Dawnguard.esm").unlink()

    res = _correr_ok(ctx)

    assert _codigos(res) == {"plugin_activo_sin_proveedor"}
    assert "dawnguard.esm" in _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR).mensaje.lower()


def test_plugins_txt_ausente_solo_exige_los_masters_oficiales(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    ctx.plugins_txt.unlink()

    assert _correr_ok(ctx).ok is True


def test_plugins_txt_corrupto_falla_cerrado_en_plugins_activos(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    ctx.plugins_txt.write_bytes(b"*NoEsUnPlugin.txt\n")

    res = _correr_ok(ctx)

    assert "plugin_activo_sin_proveedor" in _codigos(res)
    assert "fail-closed" in _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR).mensaje


@pytest.mark.skipif(os.name == "nt", reason="symlinks de archivo requieren privilegios en Windows")
def test_plugin_activo_enlazado_en_su_unica_capa_falla_cerrado(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    real = tmp_path / "afuera.esp"
    real.write_bytes(b"TES4")
    carpeta = ctx.mods_dir / "Mod Enlazado"
    carpeta.mkdir()
    (carpeta / "Enlazado.esp").symlink_to(real)
    ctx.modlist_txt.write_text("+Mod Enlazado\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*Enlazado.esp\n", encoding="utf-8")

    res = _correr_ok(ctx)

    assert "plugin_activo_sin_proveedor" in _codigos(res)


@pytest.mark.skipif(os.name == "nt", reason="crear symlinks en Windows requiere privilegios")
def test_plugin_activo_con_copia_ganadora_enlazada_bloquea_aunque_data_tenga_una_real(
    tmp_path: pathlib.Path,
) -> None:
    """La copia de mayor prioridad tapa a la de Data en el overlay; si es un enlace, el worker no la ve."""
    ctx = _crear_entorno_valido(tmp_path)
    (ctx.game_path / "Data" / "Sombra.esp").write_bytes(b"TES4")
    real = tmp_path / "afuera.esp"
    real.write_bytes(b"TES4")
    carpeta = ctx.mods_dir / "Mod Sombra"
    carpeta.mkdir()
    (carpeta / "Sombra.esp").symlink_to(real)
    ctx.modlist_txt.write_text("+Mod Sombra\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*Sombra.esp\n", encoding="utf-8")

    res = _correr_ok(ctx)

    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "Sombra.esp" in bloqueo.mensaje
    assert "Mod Sombra" in bloqueo.mensaje
    assert "enlace" in bloqueo.mensaje


@pytest.mark.skipif(os.name == "nt", reason="crear symlinks en Windows requiere privilegios")
def test_un_plugin_enlazado_no_corta_la_busqueda_de_los_demas_en_la_misma_capa(
    tmp_path: pathlib.Path,
) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    real = tmp_path / "afuera.esp"
    real.write_bytes(b"TES4")
    carpeta = ctx.mods_dir / "Mod Mixto"
    carpeta.mkdir()
    (carpeta / "Alfa.esp").symlink_to(real)
    (carpeta / "Beta.esp").write_bytes(b"TES4")
    ctx.modlist_txt.write_text("+Mod Mixto\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*Alfa.esp\n*Beta.esp\n", encoding="utf-8")

    res = _correr_ok(ctx)

    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "Alfa.esp" in bloqueo.mensaje
    # Beta.esp tiene una copia real en la misma capa: no debe figurar como faltante.
    assert "Beta.esp" not in bloqueo.mensaje


@pytest.mark.skipif(os.name == "nt", reason="crear symlinks en Windows requiere privilegios")
def test_diagnostico_del_mod_excluido_sobrevive_a_un_enlace_ajeno_en_su_carpeta(
    tmp_path: pathlib.Path,
) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    _agregar_mod_con_plugin(ctx, "ENB Helper", "EnbHelper.esp")
    real = tmp_path / "leeme.txt"
    real.write_text("x", encoding="utf-8")
    (ctx.mods_dir / "ENB Helper" / "leeme.txt").symlink_to(real)
    ctx.modlist_txt.write_text("+ENB Helper\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*EnbHelper.esp\n", encoding="utf-8")

    res = _correr_ok(dataclasses.replace(ctx, mods_excluidos=("ENB Helper",)))

    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "solo lo provee el mod excluido 'ENB Helper'" in bloqueo.mensaje


def _simular_enlaces(monkeypatch: pytest.MonkeyPatch, *nombres: str) -> None:
    """Hace que ``_es_archivo_regular_real`` trate esos nombres como enlaces, sin crear symlinks.

    Así los tests de copia ganadora corren también en Windows, donde CI ejecuta este archivo
    y crear symlinks requiere privilegios.
    """
    from sky_claw.local.tools import grass_preflight as gp

    original = gp._es_archivo_regular_real
    enlazados = {nombre.lower() for nombre in nombres}

    def _falso(ruta: pathlib.Path) -> bool:
        if ruta.name.lower() in enlazados:
            raise gp._EnlaceDetectadoError(f"{ruta} es un enlace (simulado)")
        return original(ruta)

    monkeypatch.setattr(gp, "_es_archivo_regular_real", _falso)


def test_copia_ganadora_enlazada_bloquea_aunque_data_tenga_una_real_en_cualquier_so(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La copia del mod gana sobre la de Data; si es un enlace no cuenta, aunque Data tenga una sana."""
    ctx = _crear_entorno_valido(tmp_path)
    (ctx.game_path / "Data" / "Sombra.esp").write_bytes(b"TES4")
    _agregar_mod_con_plugin(ctx, "Mod Sombra", "Sombra.esp")
    ctx.modlist_txt.write_text("+Mod Sombra\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*Sombra.esp\n", encoding="utf-8")
    assert _correr_ok(ctx).ok is True
    _simular_enlaces(monkeypatch, "Sombra.esp")

    res = _correr_ok(ctx)

    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "Sombra.esp" in bloqueo.mensaje
    assert "Mod Sombra" in bloqueo.mensaje


def test_un_enlace_simulado_no_corta_la_busqueda_de_los_demas_en_cualquier_so(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    _agregar_mod_con_plugin(ctx, "Mod Mixto", "Alfa.esp")
    _agregar_mod_con_plugin(ctx, "Mod Mixto", "Beta.esp")
    ctx.modlist_txt.write_text("+Mod Mixto\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*Alfa.esp\n*Beta.esp\n", encoding="utf-8")
    _simular_enlaces(monkeypatch, "Alfa.esp")

    res = _correr_ok(ctx)

    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "Alfa.esp" in bloqueo.mensaje
    assert "Beta.esp" not in bloqueo.mensaje


def test_diagnostico_del_mod_excluido_sobrevive_a_un_enlace_simulado_en_cualquier_so(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    _agregar_mod_con_plugin(ctx, "ENB Helper", "EnbHelper.esp")
    (ctx.mods_dir / "ENB Helper" / "leeme.txt").write_text("x", encoding="utf-8")
    ctx.modlist_txt.write_text("+ENB Helper\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*EnbHelper.esp\n", encoding="utf-8")
    _simular_enlaces(monkeypatch, "leeme.txt")

    res = _correr_ok(dataclasses.replace(ctx, mods_excluidos=("ENB Helper",)))

    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "solo lo provee el mod excluido 'ENB Helper'" in bloqueo.mensaje


def test_plugin_enlazado_simulado_en_su_unica_capa_bloquea_en_cualquier_so(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    _agregar_mod_con_plugin(ctx, "Mod Enlazado", "Enlazado.esp")
    ctx.modlist_txt.write_text("+Mod Enlazado\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*Enlazado.esp\n", encoding="utf-8")
    _simular_enlaces(monkeypatch, "Enlazado.esp")

    res = _correr_ok(ctx)

    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "Enlazado.esp" in bloqueo.mensaje


def test_capa_ganadora_que_no_se_puede_listar_falla_cerrado_aunque_el_plugin_este_en_data(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Overwrite gana sobre Data: si no se pudo listar, podría tapar la copia sana (fail-closed)."""
    from sky_claw.local.tools import grass_preflight as gp

    ctx = _crear_entorno_valido(tmp_path)
    (ctx.game_path / "Data" / "Suelto.esp").write_bytes(b"TES4")
    ctx.plugins_txt.write_text("*Suelto.esp\n", encoding="utf-8")
    assert _correr_ok(ctx).ok is True

    bloqueada = ctx.overwrite_efectivo
    scandir_original = gp.os.scandir

    def _scandir(ruta: Any) -> Any:
        if pathlib.Path(ruta) == bloqueada:
            raise PermissionError(f"acceso denegado (simulado): {ruta}")
        return scandir_original(ruta)

    monkeypatch.setattr(gp.os, "scandir", _scandir)

    res = _correr_ok(ctx)

    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "fail-closed" in bloqueo.mensaje
    assert "acceso denegado (simulado)" in bloqueo.detalle


def test_error_de_e_s_en_la_copia_ganadora_no_se_diagnostica_como_enlace(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un permiso denegado no es un enlace: va al detalle y no habilita la copia de abajo."""
    from sky_claw.local.tools import grass_preflight as gp

    ctx = _crear_entorno_valido(tmp_path)
    (ctx.game_path / "Data" / "Suelto.esp").write_bytes(b"TES4")
    (ctx.overwrite_efectivo / "Suelto.esp").write_bytes(b"TES4")
    ctx.plugins_txt.write_text("*Suelto.esp\n", encoding="utf-8")
    assert _correr_ok(ctx).ok is True

    original = gp._es_archivo_regular_real
    ilegible = ctx.overwrite_efectivo / "Suelto.esp"

    def _falso(ruta: pathlib.Path) -> bool:
        if ruta == ilegible:
            raise PermissionError(f"acceso denegado (simulado): {ruta}")
        return original(ruta)

    monkeypatch.setattr(gp, "_es_archivo_regular_real", _falso)

    res = _correr_ok(ctx)

    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "fail-closed" in bloqueo.mensaje
    assert "es un enlace" not in bloqueo.mensaje
    assert "acceso denegado (simulado)" in bloqueo.detalle


def test_faltante_y_enlazado_juntos_piden_las_dos_acciones(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    (ctx.game_path / "Data" / "Enlazado.esp").write_bytes(b"TES4")
    ctx.plugins_txt.write_text("*Enlazado.esp\n*Ausente.esp\n", encoding="utf-8")
    _simular_enlaces(monkeypatch, "Enlazado.esp")

    res = _correr_ok(ctx)

    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "ausente.esp" in bloqueo.mensaje.lower()
    assert "Enlazado.esp" in bloqueo.mensaje
    assert "reemplazá el enlace" in bloqueo.mensaje.lower()
    assert "habilitá el mod" in bloqueo.mensaje.lower()


def test_mod_excluido_y_enlazado_juntos_piden_las_dos_acciones(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    _agregar_mod_con_plugin(ctx, "ENB Helper", "EnbHelper.esp")
    (ctx.game_path / "Data" / "Enlazado.esp").write_bytes(b"TES4")
    ctx.modlist_txt.write_text("+ENB Helper\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*EnbHelper.esp\n*Enlazado.esp\n", encoding="utf-8")
    _simular_enlaces(monkeypatch, "Enlazado.esp")

    res = _correr_ok(dataclasses.replace(ctx, mods_excluidos=("ENB Helper",)))

    mensaje = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR).mensaje
    assert "conflicting_mods" in mensaje
    assert "reemplazá el enlace" in mensaje.lower()
    assert "habilitá" not in mensaje.lower()


def test_sin_carpeta_data_cuenta_el_creation_club_igual_que_el_runner(tmp_path: pathlib.Path) -> None:
    """El runner usa ``game_path / "Data"`` aunque no exista: ``Skyrim.ccc`` del juego suma primarios."""
    ctx = _crear_entorno_valido(tmp_path)
    base = ctx.mods_dir / "Base"
    base.mkdir()
    for master in (ctx.game_path / "Data").iterdir():
        master.rename(base / master.name)
    (ctx.game_path / "Data").rmdir()
    (ctx.game_path / "Skyrim.ccc").write_text("ccPrueba.esl\n", encoding="utf-8")
    ctx.modlist_txt.write_text("+Base\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")

    res = _correr_ok(ctx)

    bloqueo = _bloqueo(res, BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR)
    assert "ccprueba.esl" in bloqueo.mensaje.lower()


def test_runner_y_preflight_derivan_los_plugins_esperados_de_la_misma_primitiva() -> None:
    """Ancla de paridad: si el runner deja de usar ``read_enabled_plugins``, el preflight queda desfasado."""
    raiz = pathlib.Path(__file__).resolve().parents[1] / "sky_claw" / "local" / "tools"
    for nombre in ("grass_cache_runner.py", "grass_preflight.py"):
        arbol = ast.parse((raiz / nombre).read_text(encoding="utf-8"))
        llamadas = {
            nodo.func.id for nodo in ast.walk(arbol) if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name)
        } | {nodo.id for nodo in ast.walk(arbol) if isinstance(nodo, ast.Name) and isinstance(nodo.ctx, ast.Load)}
        # También ``modulo.read_enabled_plugins(...)``: importar el módulo no rompe el ancla.
        llamadas |= {nodo.attr for nodo in ast.walk(arbol) if isinstance(nodo, ast.Attribute)}
        assert "read_enabled_plugins" in llamadas, nombre


# ---------------------------------------------------------------------------
# 8. Fail-closed ante enlaces / junctions
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name != "nt", reason="los junctions son de Windows")
def test_un_junction_en_mod_habilitado_falla_cerrado(tmp_path: pathlib.Path) -> None:
    import _winapi

    ctx = _crear_entorno_valido(tmp_path)
    afuera = tmp_path / "afuera"
    afuera.mkdir()
    _winapi.CreateJunction(str(afuera), str(ctx.mods_dir / "ModEnlazado"))
    ctx.modlist_txt.write_text(
        "+ModEnlazado\n+No Grass In Objects\n+Address Library\n",
        encoding="utf-8",
    )

    res = _correr_ok(ctx)

    assert not res.ok
    assert "grass_cache_fixes_presente" in _codigos(res)


@pytest.mark.skipif(os.name == "nt", reason="en Windows lo cubre el test del junction")
def test_un_symlink_en_mod_habilitado_falla_cerrado(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    afuera = tmp_path / "afuera"
    afuera.mkdir()
    (ctx.mods_dir / "ModEnlazado").symlink_to(afuera, target_is_directory=True)
    ctx.modlist_txt.write_text(
        "+ModEnlazado\n+No Grass In Objects\n+Address Library\n",
        encoding="utf-8",
    )

    res = _correr_ok(ctx)

    assert not res.ok
    assert "grass_cache_fixes_presente" in _codigos(res)


# ---------------------------------------------------------------------------
# 9. Clasificación de Seasons (seasons_presente ⇒ plan_estacional)
# ---------------------------------------------------------------------------


def test_seasons_solo_dll_activa_plan_estacional_con_las_cuatro_estaciones(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    seasons_dir = ctx.mods_dir / "Seasons of Skyrim" / "SKSE" / "Plugins"
    seasons_dir.mkdir(parents=True)
    (seasons_dir / "po3_SeasonsOfSkyrim.dll").write_bytes(b"SEASONS_DLL")
    ctx.modlist_txt.write_text(
        "+Seasons of Skyrim\n+No Grass In Objects\n+Address Library\n",
        encoding="utf-8",
    )

    res = _correr_ok(ctx)

    assert res.ok is True
    assert res.seasons_presente is True
    assert res.plan_estacional is True
    assert res.estaciones_plan == ESTACIONES_POR_DEFECTO


def test_seasons_lee_ini_ganador_del_overlay_y_respeta_grass_true(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    mod_bajo = ctx.mods_dir / "Seasons Mod" / "SKSE" / "Plugins"
    mod_bajo.mkdir(parents=True)
    (mod_bajo / "po3_SeasonsOfSkyrim.dll").write_bytes(b"DLL")
    (mod_bajo / "po3_SeasonsOfSkyrim.ini").write_text(
        "[Winter]\nGrass = true\n[Spring]\nGrass = true\n[Summer]\nGrass = true\n[Autumn]\nGrass = true\n",
        encoding="utf-8",
    )
    # overwrite gana sobre el mod y desactiva Spring y Summer
    ow_plugins = ctx.overwrite_efectivo / "SKSE" / "Plugins"
    ow_plugins.mkdir(parents=True)
    (ow_plugins / "po3_SeasonsOfSkyrim.ini").write_text(
        "[Winter]\nGrass = true\n[Spring]\nGrass = false\n[Summer]\nGrass = false\n[Autumn]\nGrass = true\n",
        encoding="utf-8",
    )
    ctx.modlist_txt.write_text(
        "+Seasons Mod\n+No Grass In Objects\n+Address Library\n",
        encoding="utf-8",
    )

    res = _correr_ok(ctx)

    assert res.ok is True
    assert res.seasons_presente is True
    assert res.plan_estacional is True
    assert res.estaciones_plan == ("WIN", "AUT")


def test_seasons_respeta_prioridad_modlist_alto_gana_sobre_bajo(tmp_path: pathlib.Path) -> None:
    """En modlist.txt la primera línea habilitada tiene MAYOR prioridad: ModAlto gana sobre ModBajo."""
    ctx = _crear_entorno_valido(tmp_path)
    bajo = ctx.mods_dir / "Seasons Bajo" / "SKSE" / "Plugins"
    bajo.mkdir(parents=True)
    (bajo / "po3_SeasonsOfSkyrim.dll").write_bytes(b"DLL")
    (bajo / "po3_SeasonsOfSkyrim.ini").write_text(
        "[Winter]\nGrass = false\n[Spring]\nGrass = false\n[Summer]\nGrass = false\n[Autumn]\nGrass = false\n",
        encoding="utf-8",
    )
    alto = ctx.mods_dir / "Seasons Alto" / "SKSE" / "Plugins"
    alto.mkdir(parents=True)
    (alto / "po3_SeasonsOfSkyrim.ini").write_text(
        "[Winter]\nGrass = true\n[Spring]\nGrass = false\n[Summer]\nGrass = true\n[Autumn]\nGrass = false\n",
        encoding="utf-8",
    )
    ctx.modlist_txt.write_text(
        "+Seasons Alto\n+Seasons Bajo\n+No Grass In Objects\n+Address Library\n",
        encoding="utf-8",
    )

    res = _correr_ok(ctx)

    assert res.ok is True
    assert res.seasons_presente is True
    assert res.plan_estacional is True
    assert res.estaciones_plan == ("WIN", "SUM")


def test_seasons_todas_las_estaciones_en_false_no_arma_plan_estacional(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    seasons_dir = ctx.mods_dir / "Seasons" / "SKSE" / "Plugins"
    seasons_dir.mkdir(parents=True)
    (seasons_dir / "po3_SeasonsOfSkyrim.dll").write_bytes(b"DLL")
    (seasons_dir / "po3_SeasonsOfSkyrim.ini").write_text(
        "[Winter]\nGrass = false\n[Spring]\nGrass = false\n[Summer]\nGrass = false\n[Autumn]\nGrass = false\n",
        encoding="utf-8",
    )
    ctx.modlist_txt.write_text(
        "+Seasons\n+No Grass In Objects\n+Address Library\n",
        encoding="utf-8",
    )

    res = _correr_ok(ctx)

    assert res.ok is True
    assert res.seasons_presente is True
    assert res.plan_estacional is False
    assert res.estaciones_plan == ()


def test_seasons_seccion_o_clave_ausente_en_ini_existente_no_activa_estacion(tmp_path: pathlib.Path) -> None:
    """Semántica GCH 1.0.3 / ``seasons_ini``: en un INI existente solo cuentan estaciones con ``Grass == 'true'``."""
    ctx = _crear_entorno_valido(tmp_path)
    seasons_dir = ctx.mods_dir / "Seasons" / "SKSE" / "Plugins"
    seasons_dir.mkdir(parents=True)
    (seasons_dir / "po3_SeasonsOfSkyrim.dll").write_bytes(b"DLL")
    (seasons_dir / "po3_SeasonsOfSkyrim.ini").write_text(
        "[Winter]\nGrass = true\n[Spring]\n# clave Grass ausente\n",
        encoding="utf-8",
    )
    ctx.modlist_txt.write_text(
        "+Seasons\n+No Grass In Objects\n+Address Library\n",
        encoding="utf-8",
    )

    res = _correr_ok(ctx)

    assert res.ok is True
    assert res.seasons_presente is True
    assert res.plan_estacional is True
    assert res.estaciones_plan == ("WIN",)

    # Un INI existente pero vacío tampoco activa estaciones (paridad con seasons_ini.parsear_seasons_ini).
    (seasons_dir / "po3_SeasonsOfSkyrim.ini").write_text("[Settings]\nSeason Type = 5\n", encoding="utf-8")
    res_vacio = _correr_ok(ctx)
    assert res_vacio.seasons_presente is True
    assert res_vacio.plan_estacional is False
    assert res_vacio.estaciones_plan == ()


def test_paridad_semantica_seasons_entre_preflight_y_seasons_ini(tmp_path: pathlib.Path) -> None:
    """Ancla puente PR-C ↔ PR-G: ambos lectores de ``po3_SeasonsOfSkyrim.ini`` acuerdan exactamente."""
    from sky_claw.local.tools.grass_preflight import _estaciones_desde_ini_seasons
    from sky_claw.local.tools.seasons_ini import parsear_seasons_ini

    casos = (
        "[Settings]\nSeason Type = 5\n",
        "[Winter]\nGrass = true\n[Spring]\n# clave ausente\n",
        "[Winter]\nGrass = True\n[Summer]\nGrass = true\n[Autumn]\nGrass = false\n",
        "[Winter]\nGrass = true\n[Spring]\nGrass = true\n[Summer]\nGrass = true\n[Autumn]\nGrass = true\n",
        "[Winter]\nGrass = false\n[Spring]\nGrass = false\n[Summer]\nGrass = false\n[Autumn]\nGrass = false\n",
        "[Winter]\nGrass = true ; nota\n[Summer]\nGrass = true\n",
        "[Winter]\ngrass = true\n[Autumn]\nGRASS = true\n",
    )
    ini_path = tmp_path / "po3_SeasonsOfSkyrim.ini"
    for texto in casos:
        ini_path.write_text(texto, encoding="utf-8")
        assert _estaciones_desde_ini_seasons(ini_path) == parsear_seasons_ini(texto).estaciones_con_pasto_activo()


def test_seasons_ini_residual_en_overwrite_sin_dll_no_activa_plan_estacional(tmp_path: pathlib.Path) -> None:
    """F0-E7: al deshabilitar Seasons queda po3_SeasonsOfSkyrim.ini en overwrite sin la DLL; no debe activar Seasons."""
    ctx = _crear_entorno_valido(tmp_path)
    ow_plugins = ctx.overwrite_efectivo / "SKSE" / "Plugins"
    ow_plugins.mkdir(parents=True)
    (ow_plugins / "po3_SeasonsOfSkyrim.ini").write_text(
        "[Winter]\nGrass = true\n[Spring]\nGrass = true\n",
        encoding="utf-8",
    )

    res = _correr_ok(ctx)

    assert res.ok is True
    assert res.seasons_presente is False
    assert res.plan_estacional is False
    assert res.estaciones_plan == ()
    assert any("po3_SeasonsOfSkyrim" in adv for adv in res.advertencias)


def test_seasons_ini_ilegible_en_capa_ganadora_no_cae_a_capas_inferiores(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un INI de Seasons ilegible arriba no se reemplaza por el de una capa inferior: fail-closed a 4 estaciones."""
    from sky_claw.local.tools import grass_preflight as gp

    ctx = _crear_entorno_valido(tmp_path)
    ow_plugins = ctx.overwrite_efectivo / "SKSE" / "Plugins"
    ow_plugins.mkdir(parents=True)
    (ow_plugins / "po3_SeasonsOfSkyrim.dll").write_bytes(b"DLL")
    (ow_plugins / "po3_SeasonsOfSkyrim.ini").write_text("[Winter]\nGrass = true\n", encoding="utf-8")
    bajo = ctx.mods_dir / "Seasons Bajo" / "SKSE" / "Plugins"
    bajo.mkdir(parents=True)
    (bajo / "po3_SeasonsOfSkyrim.ini").write_text("[Summer]\nGrass = true\n", encoding="utf-8")
    ctx.modlist_txt.write_text("+Seasons Bajo\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")

    original = gp._resolver_subruta_real

    def _ini_ilegible_en_overwrite(raiz: pathlib.Path, partes: tuple[str, ...], **kwargs: Any) -> Any:
        if raiz == ctx.overwrite_efectivo and partes[-1] == "po3_SeasonsOfSkyrim.ini":
            raise PermissionError("acceso denegado")
        return original(raiz, partes, **kwargs)

    monkeypatch.setattr(gp, "_resolver_subruta_real", _ini_ilegible_en_overwrite)

    res = _correr_ok(ctx)

    assert res.seasons_presente is True
    assert res.estaciones_plan == ESTACIONES_POR_DEFECTO
    assert any("acceso denegado" in adv for adv in res.advertencias)


def test_ini_globales_consulta_modorganizer_ini_en_install_root_si_difiere_de_data_root(
    tmp_path: pathlib.Path,
) -> None:
    ctx = _crear_entorno_valido(tmp_path, con_settings_ini=False, con_skyrim_ini=True)
    (ctx.data_root / "ModOrganizer.ini").unlink()
    install_root = tmp_path / "MO2_Install"
    install_root.mkdir()
    (install_root / "ModOrganizer.ini").write_text(
        "[Settings]\nprofile_local_inis=false\n",
        encoding="utf-8",
    )
    ctx_separado = ContextoPreflightGrass(
        game_path=ctx.game_path,
        install_root=install_root,
        data_root=ctx.data_root,
        mods_dir=ctx.mods_dir,
        profile_name=ctx.profile_name,
        overwrite_dir=ctx.overwrite_efectivo,
    )

    res = _correr_ok(ctx_separado)

    assert _codigos(res) == {"ini_globales"}


# ---------------------------------------------------------------------------
# 10. Reporte informativo de Data/Grass físico y .bsa (PR-B nota)
# ---------------------------------------------------------------------------


def test_reporta_cache_fisico_en_data_y_bsas_informativamente(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    carpeta_fisica = ctx.game_path / "Data" / "grass"
    carpeta_fisica.mkdir(parents=True)
    (carpeta_fisica / "Tamrielx0001y0002.cgid").write_bytes(b"CGID")
    (carpeta_fisica / "Tamrielx0001y0002.WIN.cgid").write_bytes(b"WIN_CGID")
    (ctx.mods_dir / "No Grass In Objects" / "CustomAssets.bsa").write_bytes(b"BSA\x00")
    (ctx.game_path / "Data" / "Skyrim - Misc.bsa").write_bytes(b"VANILLA")
    (ctx.game_path / "Data" / "ExtraMod.bsa").write_bytes(b"EXTRA")

    res = _correr_ok(ctx)

    # PR-D (I-2): la caché suelta en Data real BLOQUEA (NGIO la borraría); el resumen sigue informando.
    assert _codigos(res) == {"cache_fisico_en_data"}
    assert res.cache_fisico_data.presente is True
    assert res.cache_fisico_data.normales == 1
    assert dict(res.cache_fisico_data.estacionales) == {"WIN": 1}
    assert any("CustomAssets.bsa" in b for b in res.bsas_detectados)
    assert any("ExtraMod.bsa" in b for b in res.bsas_detectados)
    # Los BSAs vanilla base de Data/ no ensucian el listado
    assert not any("Skyrim - Misc.bsa" in b for b in res.bsas_detectados)


# ---------------------------------------------------------------------------
# 11. Integración en GrassCacheService (generate ANTES del fence + analyze_prerequisites)
# ---------------------------------------------------------------------------


def _journal_loot_ok() -> AsyncMock:
    journal = AsyncMock()
    simular_loot_vigente(journal)
    journal.begin_transaction.return_value = 99
    return journal


def _servicio_con_preflight(
    tmp_path: pathlib.Path,
    *,
    preflight_runner: Any,
) -> tuple[GrassCacheService, dict[str, Any]]:
    ctx = _crear_entorno_valido(tmp_path)
    pm = AsyncMock()
    pm.install_root = ctx.install_root
    pm.data_root = ctx.data_root
    pm.mods_dir = ctx.mods_dir
    pm.source_profile = ctx.profile_name
    pm.clone_profile = "SkyClaw-GrassCache"
    pm.config_mod_path = ctx.mods_dir / "SkyClaw - Grass Precache Config"
    pm.teardown.return_value = []
    pm.excluir_proveedores_de_grass.return_value = EvidenciaI2("Default", "SkyClaw-GrassCache", (), (), False, None)
    pm.mundos_salteados_por_ngio.return_value = ()

    analyzer = AsyncMock()
    analyzer.list_grass_worldspaces.return_value = GrassWorldspaceReport(
        worldspaces=[GrassWorldspace(form_id="0000003C", editor_id="Tamriel", plugin="Skyrim.esm")],
        summary={"grass_worldspaces": 1},
    )
    analyzer.detect_zero_bound_grass.return_value = ZeroBoundReport(findings=[], summary={"zero_bounds": 0})

    def _lock_fake(**_kw: Any) -> MagicMock:
        tx = MagicMock()
        tx.__aenter__ = AsyncMock(return_value=tx)
        tx.__aexit__ = AsyncMock(return_value=False)
        tx.assert_owned = AsyncMock(return_value=None)
        return tx

    runner_factory = MagicMock()
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=_journal_loot_ok(),
        profile_manager=pm,
        analyzer=analyzer,
        xedit_runner_provider=lambda: MagicMock(xedit_path=tmp_path / "SSEEdit.exe"),
        mo2=AsyncMock(),
        game_path=ctx.game_path,
        overwrite_grass_dir=ctx.overwrite_efectivo / "Grass",
        runner_factory=runner_factory,
        lock_factory=_lock_fake,
        vfs_broker=AsyncMock(admite_ngio=True),
        preflight_runner=preflight_runner,
    )
    return service, {"pm": pm, "runner_factory": runner_factory, "ctx": ctx}


async def test_generate_bloquea_en_preflight_antes_del_fence(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orden: list[str] = []

    def _preflight_bloqueado(_ctx: ContextoPreflightGrass) -> ResultadoPreflightGrass:
        orden.append("preflight")
        return ResultadoPreflightGrass(
            bloqueos=(
                BloqueoDetectado(
                    codigo=BloqueoPreflightGrass.GRASS_CACHE_FIXES_PRESENTE,
                    mensaje="Grass Cache Fixes detectado.",
                ),
            )
        )

    def _fence_espia(*_args: Any, **_kwargs: Any) -> None:
        orden.append("fence")
        return None

    monkeypatch.setattr(gcs, "bloqueo_por_fence_scope", _fence_espia)
    service, col = _servicio_con_preflight(tmp_path, preflight_runner=_preflight_bloqueado)

    res = await service.generate({"worldspaces": ["Tamriel"], "ack_usvfs_no_verificado": True})

    assert res["success"] is False
    assert "grass_cache_fixes_presente" in res["bloqueos"]
    assert res["preflight"]["ok"] is False
    assert normalize_tool_result(res)["message"] != "error desconocido"
    assert orden == ["preflight"], "El preflight DEBE cortar ANTES de consultar bloqueo_por_fence_scope"
    col["pm"].create_clone_profile.assert_not_awaited()
    col["runner_factory"].assert_not_called()


async def test_analyze_prerequisites_y_strategy_reflejan_bloqueo_de_preflight(tmp_path: pathlib.Path) -> None:
    def _preflight_bloqueado(_ctx: ContextoPreflightGrass) -> ResultadoPreflightGrass:
        return ResultadoPreflightGrass(
            bloqueos=(
                BloqueoDetectado(
                    codigo=BloqueoPreflightGrass.INI_GLOBALES,
                    mensaje="El perfil usa INIs globales.",
                ),
            ),
            seasons_presente=True,
            plan_estacional=True,
            estaciones_plan=ESTACIONES_POR_DEFECTO,
        )

    service, _ = _servicio_con_preflight(tmp_path, preflight_runner=_preflight_bloqueado)
    strategy = AnalyzeGrassPrerequisitesStrategy(service=service)

    res = await strategy.execute({"plugins": ["Skyrim.esm"]})

    assert res["success"] is True
    assert res["ready"] is False
    assert res["preflight"]["ok"] is False
    assert res["preflight"]["seasons_presente"] is True
    assert res["preflight"]["plan_estacional"] is True
    assert res["bloqueos"] == ["ini_globales"]


async def test_analyze_prerequisites_con_preflight_ok_marca_ready_true(tmp_path: pathlib.Path) -> None:
    service, _ = _servicio_con_preflight(
        tmp_path,
        preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
    )

    res = await service.analyze_prerequisites(["Skyrim.esm"])

    assert res["success"] is True
    assert res["ready"] is True
    assert res["preflight"]["ok"] is True
    assert res["bloqueos"] == []


async def test_analyze_prerequisites_sin_deps_mo2_falla_cerrado_en_ready(tmp_path: pathlib.Path) -> None:
    analyzer = AsyncMock()
    analyzer.list_grass_worldspaces.return_value = GrassWorldspaceReport(
        worldspaces=[GrassWorldspace(form_id="0000003C", editor_id="Tamriel", plugin="Skyrim.esm")],
        summary={"grass_worldspaces": 1},
    )
    analyzer.detect_zero_bound_grass.return_value = ZeroBoundReport(findings=[], summary={"zero_bounds": 0})
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        analyzer=analyzer,
        xedit_runner_provider=lambda: MagicMock(xedit_path=tmp_path / "SSEEdit.exe"),
        vfs_broker=AsyncMock(),
    )

    res = await service.analyze_prerequisites(["Skyrim.esm"])

    assert res["success"] is False
    assert res["ready"] is False
    assert res["preflight"]["ok"] is False
    assert res["preflight"]["disponible"] is False


async def test_generate_error_inesperado_en_preflight_cumple_contrato_y_no_llega_al_fence(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fence_llamado = False

    def _fence(*_args: Any, **_kwargs: Any) -> None:
        nonlocal fence_llamado
        fence_llamado = True
        return None

    def _preflight_explosivo(_ctx: ContextoPreflightGrass) -> ResultadoPreflightGrass:
        raise RuntimeError("fallo inesperado de lectura")

    monkeypatch.setattr(gcs, "bloqueo_por_fence_scope", _fence)
    service, _ = _servicio_con_preflight(tmp_path, preflight_runner=_preflight_explosivo)

    res = await service.generate({"worldspaces": ["Tamriel"], "ack_usvfs_no_verificado": True})

    assert res["success"] is False
    assert "fallo inesperado de lectura" in res["message"]
    assert normalize_tool_result(res)["message"] != "error desconocido"
    assert fence_llamado is False


async def test_generate_y_analyze_pasan_conflicting_mods_al_preflight(tmp_path: pathlib.Path) -> None:
    contextos: list[ContextoPreflightGrass] = []
    bloqueado = ResultadoPreflightGrass(
        bloqueos=(BloqueoDetectado(codigo=BloqueoPreflightGrass.NGIO_AUSENTE, mensaje="NGIO no encontrado."),)
    )

    def _capturar(ctx: ContextoPreflightGrass) -> ResultadoPreflightGrass:
        contextos.append(ctx)
        return bloqueado

    service, _ = _servicio_con_preflight(tmp_path, preflight_runner=_capturar)

    await service.generate(
        {
            "worldspaces": ["Tamriel"],
            "ack_usvfs_no_verificado": True,
            "conflicting_mods": ["No Grass In Objects"],
        }
    )
    await service.analyze_prerequisites(["Skyrim.esm"])
    await service.analyze_prerequisites(["Skyrim.esm"], conflicting_mods=["No Grass In Objects"])

    # analyze sin conflicting_mods evalúa el perfil de origen; con ellos, el mismo overlay que generate.
    assert [c.mods_excluidos for c in contextos] == [("No Grass In Objects",), (), ("No Grass In Objects",)]


async def test_analyze_prerequisites_conserva_reportes_si_falla_el_preflight(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Un fallo del preflight no descarta los reportes de xEdit ya completos: ready=False con la causa."""

    def _preflight_explosivo(_ctx: ContextoPreflightGrass) -> ResultadoPreflightGrass:
        raise RuntimeError("mods_dir no disponible")

    service, _ = _servicio_con_preflight(tmp_path, preflight_runner=_preflight_explosivo)
    with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"):
        res = await service.analyze_prerequisites(["Skyrim.esm"])

    assert res["success"] is True
    assert res["editor_ids"] == ["Tamriel"]
    assert res["ready"] is False
    assert res["preflight"]["disponible"] is False
    assert "mods_dir no disponible" in res["preflight"]["mensaje"]
    registros = [r for r in caplog.records if getattr(r, "pipeline_stage", None) == 8]
    assert len(registros) == 1
    assert registros[0].tx_id is None


async def test_analyze_prerequisites_conserva_reportes_si_falla_el_provider_de_deps(tmp_path: pathlib.Path) -> None:
    analyzer = AsyncMock()
    analyzer.list_grass_worldspaces.return_value = GrassWorldspaceReport(
        worldspaces=[GrassWorldspace(form_id="0000003C", editor_id="Tamriel", plugin="Skyrim.esm")],
        summary={"grass_worldspaces": 1},
    )
    analyzer.detect_zero_bound_grass.return_value = ZeroBoundReport(findings=[], summary={"zero_bounds": 0})

    def _provider() -> Any:
        raise RuntimeError("carpeta de mods declarada no existe")

    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        analyzer=analyzer,
        xedit_runner_provider=lambda: MagicMock(xedit_path=tmp_path / "SSEEdit.exe"),
        runtime_deps_provider=_provider,
        vfs_broker=AsyncMock(),
    )

    res = await service.analyze_prerequisites(["Skyrim.esm"])

    assert res["success"] is False
    assert res["ready"] is False
    assert "carpeta de mods declarada no existe" in res["preflight"]["mensaje"]


# ---------------------------------------------------------------------------
# 12. Anclas estructurales (I-6 mypy, paridad de llamadores, producción real)
# ---------------------------------------------------------------------------


def test_ancla_i6_todos_los_modulos_grass_estan_en_mypy_estricto() -> None:
    """Invariante I-6: todo ``sky_claw/**/*grass*.py`` nace en el override estricto de mypy."""
    pyproject = tomllib.loads((RAIZ_REPO / "pyproject.toml").read_text(encoding="utf-8"))
    overrides = pyproject["tool"]["mypy"]["overrides"]
    modulos_estrictos: set[str] = set()
    for override in overrides:
        if override.get("ignore_errors") is False and (
            override.get("strict") is True or override.get("disallow_untyped_defs") is True
        ):
            modulos_estrictos.update(override.get("module", []))

    modulos_grass = {
        ruta.relative_to(RAIZ_REPO).with_suffix("").as_posix().replace("/", ".")
        for ruta in sorted((RAIZ_REPO / "sky_claw").rglob("*grass*.py"))
    }
    faltantes = sorted(modulos_grass - modulos_estrictos)
    assert faltantes == [], f"Módulos de grass sin override estricto de mypy (I-6): {faltantes}"


def test_paridad_de_llamadores_generate_y_analyze_usan_el_mismo_preflight() -> None:
    """Ancla de hermanos: tanto ``generate`` como ``analyze_prerequisites`` llaman a ``_ejecutar_preflight``."""
    ruta = RAIZ_REPO / "sky_claw" / "local" / "tools" / "grass_cache_service.py"
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    clase = next(n for n in arbol.body if isinstance(n, ast.ClassDef) and n.name == "GrassCacheService")
    metodos = {n.name: n for n in clase.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for nombre in ("generate", "analyze_prerequisites"):
        assert nombre in metodos
        llamadas = {
            nodo.func.attr
            for nodo in ast.walk(metodos[nombre])
            if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute)
        }
        assert "_ejecutar_preflight" in llamadas, f"{nombre} no invoca _ejecutar_preflight"


def test_default_de_grass_cache_service_usa_preflight_real() -> None:
    """En producción no hay no-op: sin inyección explícita el servicio ejecuta el preflight real."""
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
    )
    assert service._preflight_runner is ejecutar_preflight_grass


# ---------------------------------------------------------------------------
# 13. Regresión P1 de revisión (Codex / CodeRabbit / Qodo)
# ---------------------------------------------------------------------------


def test_address_library_exige_binario_compatible_con_runtime_version(tmp_path: pathlib.Path) -> None:
    """Un binario de Address Library de otra versión (ej. 1.6.640 en runtime 1.6.1170) bloquea."""
    ctx = _crear_entorno_valido(tmp_path)
    al_dir = ctx.mods_dir / "Address Library" / "SKSE" / "Plugins"
    for f in al_dir.iterdir():
        f.unlink()
    (al_dir / "versionlib-1-6-640-0.bin").write_bytes(b"AL_VIEJA")

    res_incomp = _correr_ok(ctx, version="1.6.1170.0")
    assert _codigos(res_incomp) == {"address_library_ausente"}

    # Un binario 1.5.97 (prefijo version-) sirve para 1.5.97.0, NO para 1.6.1170.0.
    (al_dir / "versionlib-1-6-640-0.bin").unlink()
    (al_dir / "version-1-5-97-0.bin").write_bytes(b"AL_SE")
    (ctx.game_path / "skse64_1_5_97.dll").write_bytes(b"SKSE_SE")

    assert _codigos(_correr_ok(ctx, version="1.6.1170.0")) == {"address_library_ausente"}
    assert _correr_ok(ctx, version="1.5.97.0").ok is True


@pytest.mark.parametrize("binario", ["versionlib-1-6-1170-old.bin", "versionlib-1-6-1170-0-backup.bin"])
def test_address_library_exige_nombre_exacto_del_runtime(tmp_path: pathlib.Path, binario: str) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    al_dir = ctx.mods_dir / "Address Library" / "SKSE" / "Plugins"
    (al_dir / "versionlib-1-6-1170-0.bin").unlink()
    (al_dir / binario).write_bytes(b"AL_BACKUP")

    assert _codigos(_correr_ok(ctx, version="1.6.1170.0")) == {"address_library_ausente"}


def test_address_library_con_runtime_de_tres_segmentos_usa_build_cero(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)

    assert _correr_ok(ctx, version="1.6.1170").ok is True


@pytest.mark.skipif(os.name != "nt", reason="CreateJunction requiere NTFS en Windows")
def test_enlace_en_capa_superior_corta_ngio_y_address_library_sin_fallback(tmp_path: pathlib.Path) -> None:
    """Si ``SKSE/Plugins`` de un mod de MAYOR prioridad es un junction, NGIO y Address Library fallan cerrado."""
    import _winapi

    ctx = _crear_entorno_valido(tmp_path)
    afuera = tmp_path / "afuera_enlazado"
    afuera.mkdir(parents=True)
    mod_superior = ctx.mods_dir / "ModSuperiorEnlazado" / "SKSE"
    mod_superior.mkdir(parents=True)
    _winapi.CreateJunction(str(afuera), str(mod_superior / "Plugins"))
    ctx.modlist_txt.write_text(
        "+ModSuperiorEnlazado\n+No Grass In Objects\n+Address Library\n",
        encoding="utf-8",
    )

    res = _correr_ok(ctx)

    assert not res.ok
    assert {"ngio_ausente", "address_library_ausente"}.issubset(_codigos(res))


def test_data_grass_ilegible_marca_ilegible_y_emite_advertencia(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si os.scandir sobre Data/Grass físico lanza OSError, reporta ilegible=True y advertencia."""
    ctx = _crear_entorno_valido(tmp_path)
    carpeta_fisica = ctx.game_path / "Data" / "Grass"
    carpeta_fisica.mkdir(parents=True)
    (carpeta_fisica / "Tamrielx0001y0002.cgid").write_bytes(b"CGID")

    scandir_real = os.scandir
    objetivo = os.path.normcase(str(carpeta_fisica))

    def _scandir_fallando(ruta: Any = ".") -> Any:
        if os.path.normcase(str(ruta)) == objetivo:
            raise PermissionError("acceso denegado a Data/Grass")
        return scandir_real(ruta)

    monkeypatch.setattr(os, "scandir", _scandir_fallando)

    res = _correr_ok(ctx)

    # PR-D (I-2): un Data/Grass ilegible no permite afirmar que NGIO no tenga nada que borrar ⇒ bloquea.
    assert _codigos(res) == {"cache_fisico_en_data"}
    assert res.cache_fisico_data.presente is False
    assert res.cache_fisico_data.ilegible is True
    assert any("Data/Grass" in adv for adv in res.advertencias)


async def test_contrato_preflight_compatible_con_panel_gui(tmp_path: pathlib.Path) -> None:
    """``result['preflight']`` produce status/blocks_mutations/checks fieles en el panel GUI."""
    bloqueado = ResultadoPreflightGrass(
        bloqueos=(
            BloqueoDetectado(
                codigo=BloqueoPreflightGrass.INI_GLOBALES,
                mensaje="El perfil usa INIs globales.",
            ),
        ),
    )
    vm_rojo = build_preflight_view_model(bloqueado.to_dict())
    assert vm_rojo["status"] == "red"
    assert vm_rojo["blocks_mutations"] is True
    assert any(c["name"] == "ini_globales" and c["status"] == "red" for c in vm_rojo["checks"])

    ok_con_aviso = ResultadoPreflightGrass(advertencias=("Aviso menor",))
    vm_amarillo = build_preflight_view_model(ok_con_aviso.to_dict())
    assert vm_amarillo["status"] == "yellow"
    assert vm_amarillo["blocks_mutations"] is False

    ok_limpio = ResultadoPreflightGrass()
    vm_verde = build_preflight_view_model(ok_limpio.to_dict())
    assert vm_verde["status"] == "green"
    assert vm_verde["blocks_mutations"] is False

    # Sin dependencias de MO2: analyze_prerequisites también emite contrato rojo para GUI.
    analyzer = AsyncMock()
    analyzer.list_grass_worldspaces.return_value = GrassWorldspaceReport(
        worldspaces=[GrassWorldspace(form_id="0000003C", editor_id="Tamriel", plugin="Skyrim.esm")],
        summary={"grass_worldspaces": 1},
    )
    analyzer.detect_zero_bound_grass.return_value = ZeroBoundReport(findings=[], summary={"zero_bounds": 0})
    service_sin_mo2 = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        analyzer=analyzer,
        xedit_runner_provider=lambda: MagicMock(xedit_path=tmp_path / "SSEEdit.exe"),
        vfs_broker=AsyncMock(),
    )
    res_sin_mo2 = await service_sin_mo2.analyze_prerequisites(["Skyrim.esm"])
    vm_sin_mo2 = build_preflight_view_model(res_sin_mo2["preflight"])
    assert vm_sin_mo2["status"] == "red"
    assert vm_sin_mo2["blocks_mutations"] is True
    assert res_sin_mo2["preflight"]["disponible"] is False


async def test_logs_de_bloqueo_y_error_de_preflight_incluyen_pipeline_stage_y_tx_id(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Todo registro de fallo con ``pipeline_stage`` lleva también ``tx_id`` (AGENTS.md)."""
    bloqueado = ResultadoPreflightGrass(
        bloqueos=(
            BloqueoDetectado(
                codigo=BloqueoPreflightGrass.NGIO_AUSENTE,
                mensaje="NGIO no encontrado.",
            ),
        )
    )
    service, _ = _servicio_con_preflight(tmp_path, preflight_runner=lambda _ctx: bloqueado)
    with caplog.at_level(logging.WARNING, logger="sky_claw.local.tools.grass_cache_service"):
        res = await service.generate({"worldspaces": ["Tamriel"], "ack_usvfs_no_verificado": True})
    assert res["success"] is False
    registros = [r for r in caplog.records if getattr(r, "pipeline_stage", None) == 8]
    assert registros
    assert all(hasattr(r, "tx_id") and r.tx_id is None for r in registros)


async def test_analyze_prerequisites_no_promete_ready_si_el_clon_pierde_el_unico_proveedor(
    tmp_path: pathlib.Path,
) -> None:
    """#1154: con el preflight real, ``analyze`` deja de decir "listo" cuando ``generate`` fallaría."""
    service, col = _servicio_con_preflight(tmp_path, preflight_runner=lambda ctx: _correr_ok(ctx))
    ctx: ContextoPreflightGrass = col["ctx"]
    _agregar_mod_con_plugin(ctx, "ENB Helper", "EnbHelper.esp")
    ctx.modlist_txt.write_text("+ENB Helper\n+No Grass In Objects\n+Address Library\n", encoding="utf-8")
    ctx.plugins_txt.write_text("*EnbHelper.esp\n", encoding="utf-8")

    sin_excluir = await service.analyze_prerequisites(["Skyrim.esm"])
    excluyendo = await service.analyze_prerequisites(["Skyrim.esm"], conflicting_mods=["ENB Helper"])

    assert sin_excluir["ready"] is True
    assert excluyendo["success"] is True
    assert excluyendo["ready"] is False
    assert excluyendo["bloqueos"] == ["plugin_activo_sin_proveedor"]


# ---------------------------------------------------------------------------
# 12. PR-D — proveedores de grass/ por la tabla I-2 (D-D4)
# ---------------------------------------------------------------------------

_MOD_PROPIO = "SkyClaw - Grass Cache [Default]"
_CELDA = "Tamrielx0001y-002.cgid"


def _con_mods(ctx: ContextoPreflightGrass, *nombres: str) -> None:
    """Agrega mods habilitados con la prioridad MÁS ALTA (primeras líneas del modlist)."""
    actual = ctx.modlist_txt.read_text(encoding="utf-8")
    ctx.modlist_txt.write_text("".join(f"+{n}\n" for n in nombres) + actual, encoding="utf-8")


def _cgid(carpeta: pathlib.Path) -> None:
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / _CELDA).write_bytes(b"CGID")


def _publicar_mod_propio(ctx: ContextoPreflightGrass) -> pathlib.Path:
    mod = ctx.mods_dir / _MOD_PROPIO
    _cgid(mod / "grass")
    (mod / "skyclaw_grass_manifest.json").write_text("{}", encoding="utf-8")
    plugins = mod / "SKSE" / "Plugins"
    plugins.mkdir(parents=True)
    (plugins / "GrassControl.ini").write_text("[GrassConfig]\n", encoding="utf-8")
    (plugins / "GrassCacheHelperNG.ini").write_text("[Settings]\nSetGrassLoadCreate = 0\n", encoding="utf-8")
    return mod


def _clasificacion(ctx: ContextoPreflightGrass) -> tuple[Any, ...]:
    from sky_claw.local.mo2.grass_overlay import clasificar_proveedores_de_grass

    return clasificar_proveedores_de_grass(
        perfil=ctx.profile_name,
        modlist_txt=ctx.modlist_txt,
        mods_dir=ctx.mods_dir,
        overwrite_dir=ctx.overwrite_efectivo,
        game_path=ctx.game_path,
    )


def test_preflight_sobre_p_activado_no_bloquea_por_el_mod_de_cache_propio(tmp_path: pathlib.Path) -> None:
    """P tal como lo deja PR-L: ``[P]`` habilitado es EXCLUIBLE (el ritual lo apaga en el clon)."""
    ctx = _crear_entorno_valido(tmp_path)
    _publicar_mod_propio(ctx)
    _con_mods(ctx, _MOD_PROPIO)

    res = _correr_ok(ctx)

    assert res.ok is True, res.resumen_bloqueos()


def test_preflight_no_bloquea_por_un_mod_solo_cache_ni_por_overwrite(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    _cgid(ctx.mods_dir / "Pasto Suelto" / "Grass")
    _cgid(ctx.overwrite_efectivo / "grass")
    _con_mods(ctx, "Pasto Suelto")

    assert _correr_ok(ctx).ok is True


@pytest.mark.parametrize(
    ("preparar", "codigo"),
    [
        pytest.param("hibrido", "proveedor_grass_no_excluible", id="hibrido"),
        pytest.param("ajeno", "proveedor_grass_no_excluible", id="ajeno"),
        pytest.param("propio_contaminado", "proveedor_grass_no_excluible", id="propio_contaminado"),
        pytest.param("data_fisico", "cache_fisico_en_data", id="data_fisico"),
    ],
)
def test_preflight_bloquea_los_proveedores_bloqueantes_con_el_mensaje_del_clasificador(
    tmp_path: pathlib.Path, preparar: str, codigo: str
) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    if preparar == "hibrido":
        _cgid(ctx.mods_dir / "Pasto Con Plugin" / "grass")
        (ctx.mods_dir / "Pasto Con Plugin" / "Pasto.esp").write_bytes(b"TES4")
        _con_mods(ctx, "Pasto Con Plugin")
    elif preparar == "ajeno":
        ajeno = "SkyClaw - Grass Cache [Otro]"
        _cgid(ctx.mods_dir / ajeno / "grass")
        _con_mods(ctx, ajeno)
    elif preparar == "propio_contaminado":
        mod = _publicar_mod_propio(ctx)
        (mod / "Intruso.esp").write_bytes(b"TES4")
        _con_mods(ctx, _MOD_PROPIO)
    else:
        _cgid(ctx.game_path / "Data" / "Grass")

    res = _correr_ok(ctx)
    clasificados = [p for p in _clasificacion(ctx) if p.veredicto.value == "bloqueante"]

    assert _codigos(res) == {codigo}
    assert len(clasificados) == 1
    # El mensaje accionable es el del clasificador: una sola redacción para preflight y post-clon.
    assert [b.mensaje for b in res.bloqueos] == [clasificados[0].mensaje]


@pytest.mark.parametrize("estado", ["grass_vacio", "grass_ausente"])
@pytest.mark.parametrize(
    ("caso", "codigos"),
    [
        pytest.param("propio_legitimo", set(), id="propio_legitimo"),
        pytest.param("propio_contaminado", {"proveedor_grass_no_excluible"}, id="propio_contaminado"),
        pytest.param("ajeno", {"proveedor_grass_no_excluible"}, id="ajeno"),
    ],
)
def test_preflight_clasifica_los_mods_de_cache_sin_cache_igual_que_el_clon(
    tmp_path: pathlib.Path, estado: str, caso: str, codigos: set[str]
) -> None:
    """Revisión de CodeRabbit sobre 9f98c113: sin artefactos, los INIs de ``[P]``/``[Q]`` siguen en juego."""
    ctx = _crear_entorno_valido(tmp_path)
    mod = _publicar_mod_propio(ctx)
    if caso == "ajeno":
        mod = mod.rename(ctx.mods_dir / "SkyClaw - Grass Cache [Otro]")
    for artefacto in (mod / "grass").iterdir():
        artefacto.unlink()
    if estado == "grass_ausente":
        (mod / "grass").rmdir()
    if caso == "propio_contaminado":
        (mod / "Intruso.esp").write_bytes(b"TES4")
    _con_mods(ctx, mod.name)

    res = _correr_ok(ctx)

    assert _codigos(res) == codigos
    bloqueantes = [p for p in _clasificacion(ctx) if p.veredicto.value == "bloqueante"]
    assert [b.mensaje for b in res.bloqueos] == [p.mensaje for p in bloqueantes]


def test_preflight_bloquea_un_enlace_en_grass_de_un_mod(tmp_path: pathlib.Path) -> None:
    ctx = _crear_entorno_valido(tmp_path)
    destino = tmp_path / "fuera"
    _cgid(destino)
    mod = ctx.mods_dir / "Pasto Enlazado"
    mod.mkdir(parents=True)
    try:
        os.symlink(destino, mod / "grass", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("la plataforma no permite crear symlinks")
    _con_mods(ctx, "Pasto Enlazado")

    assert _codigos(_correr_ok(ctx)) == {"proveedor_grass_no_excluible"}


def test_cada_bloqueante_del_clasificador_es_un_bloqueo_del_preflight(tmp_path: pathlib.Path) -> None:
    """Enumera, no muestrea: con varios bloqueantes a la vez, el preflight emite uno por cada uno."""
    ctx = _crear_entorno_valido(tmp_path)
    _cgid(ctx.game_path / "Data" / "grass")
    _cgid(ctx.mods_dir / "Hibrido" / "grass")
    (ctx.mods_dir / "Hibrido" / "Assets.bsa").write_bytes(b"BSA\x00")
    _cgid(ctx.mods_dir / "SkyClaw - Grass Cache [Otro]" / "grass")
    _publicar_mod_propio(ctx)
    _con_mods(ctx, "Hibrido", "SkyClaw - Grass Cache [Otro]", _MOD_PROPIO)

    res = _correr_ok(ctx)
    esperados = [
        ("cache_fisico_en_data" if p.origen == "data" else "proveedor_grass_no_excluible", p.mensaje)
        for p in _clasificacion(ctx)
        if p.veredicto.value == "bloqueante"
    ]

    assert len(esperados) == 3
    assert [(b.codigo.value, b.mensaje) for b in res.bloqueos] == esperados


def test_preflight_descuenta_los_mods_excluidos_del_clon(tmp_path: pathlib.Path) -> None:
    """Un híbrido listado en ``conflicting_mods`` no se monta al generar: no bloquea (revisión de #1222)."""
    ctx = dataclasses.replace(_crear_entorno_valido(tmp_path), mods_excluidos=("pasto con plugin",))
    _cgid(ctx.mods_dir / "Pasto Con Plugin" / "grass")
    (ctx.mods_dir / "Pasto Con Plugin" / "Pasto.esp").write_bytes(b"TES4")
    _con_mods(ctx, "Pasto Con Plugin")

    assert _correr_ok(ctx).ok is True
