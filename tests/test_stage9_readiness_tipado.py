"""P0-C / Stage 9: estados tipados por dependencia y overlay desde bytes capturados.

Dos contratos nuevos, ambos fail-closed:

1. ``EvidenciaDeEtapasPrevias`` expone ``estados`` (dependencia →
   ``StageReadinessState``) y conserva ``.faltantes``. La etapa 6 deja de mirar
   sólo ``plugins.txt``: con perfil/game/mo2 disponibles delega en
   ``stage_readiness.evaluar_etapa6`` (recibo CAS + huella con outputs 7/8/9
   explícitos + SHA-256 del ganador).
2. ``grass_overlay`` acepta ``modlist_bytes`` capturados y los interpreta con
   ``parsear_modlist_bytes``. ``None`` significa AUSENCIA PROBADA (no relee el
   disco); el centinela ``_SIN_MODLIST`` conserva el camino histórico por ruta.

Corridas parciales: ``run_texgen=False`` ⇒ ``NOT_APPLICABLE``; override HITL
aprobado en asistido/remoto ⇒ ``SKIPPED_EXPLICIT``; jamás en desatendido.
"""

from __future__ import annotations

import ast
import logging
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.local.mo2 import grass_overlay, vfs_attestation
from sky_claw.local.mo2.grass_overlay import (
    hay_cache_de_pasto_visible,
    proveedores_de_grass,
)
from sky_claw.local.tools import stage_readiness
from sky_claw.local.tools.etapa6_testigos import AlmacenJSON, clave_de_testigo
from sky_claw.local.tools.stage_readiness import StageReadinessState
from sky_claw.local.tools.wrye_bash_asistida import TestigoPrevio, huella_de_contexto
from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen
from sky_claw.local.validators.etapas_previas_lods import (
    CLASIFICACION_DE_MOTIVOS,
    DEPENDENCIA_ETAPA_6,
    DEPENDENCIA_ETAPA_7,
    DEPENDENCIA_ETAPA_8,
    DEPENDENCIA_TEXGEN,
    DEPENDENCIAS_ETAPA_9,
    CodigoDeMotivo,
    EvidenciaDeEtapasPrevias,
    MotivoDeEtapaPrevia,
    estados_para_publicar,
    evidencia_de_etapas_previas,
    evidencia_desde_motivos,
    marcar_corrida_parcial,
    marcar_override_hitl,
    verificar_etapas_previas_de_lods,
)
from tests._perfil_mo2_sintetico import sembrar_synthesis


def _evidencia(
    *motivos: tuple[CodigoDeMotivo, tuple[str, ...], StageReadinessState, str],
) -> EvidenciaDeEtapasPrevias:
    """Doble TIPADO: la evidencia que produciría el verificador con estos motivos (P1-C)."""
    return evidencia_desde_motivos(
        [MotivoDeEtapaPrevia(codigo=c, dependencias=d, estado=e, texto=t) for c, d, e, t in motivos]
    )


#: «Falta la etapa 6»: el Bashed Patch no está habilitado (MISSING).
_FALTA_ETAPA6 = _evidencia(
    (CodigoDeMotivo.BASHED_PATCH_NO_HABILITADO, (DEPENDENCIA_ETAPA_6,), StageReadinessState.MISSING, "etapa 6: falta")
)

# ---------------------------------------------------------------------------
# 1. Overlay de grass desde bytes CAPTURADOS (cero relectura de modlist.txt)
# ---------------------------------------------------------------------------


def _raiz(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    mods = tmp_path / "mods"
    overwrite = tmp_path / "overwrite"
    mods.mkdir()
    overwrite.mkdir()
    return mods, overwrite


def _mod_con_grass(mods: pathlib.Path, nombre: str, contenido: bytes = b"cgid") -> None:
    carpeta = mods / nombre / "Grass"
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / "Tamrielx0001y0002.cgid").write_bytes(contenido)


def test_proveedores_usan_los_bytes_capturados_y_no_el_archivo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mods, overwrite = _raiz(tmp_path)
    _mod_con_grass(mods, "DesdeBytes")
    _mod_con_grass(mods, "DesdeDisco")
    vivo = tmp_path / "perfil" / "modlist.txt"
    vivo.parent.mkdir()
    vivo.write_bytes(b"+DesdeDisco\n")

    def prohibido(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("read_enabled_mods no debe releer el disco")

    monkeypatch.setattr(vfs_attestation, "read_enabled_mods", prohibido)
    proveedores = proveedores_de_grass(
        modlist_txt=vivo,
        mods_dir=mods,
        overwrite_dir=overwrite,
        modlist_bytes=b"+DesdeBytes\n",
    )
    assert [p.mod for p in proveedores if p.origen == "mod"] == ["DesdeBytes"]


def test_modlist_bytes_none_es_ausencia_probada_y_no_hace_fallback_a_disco(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C-01 de #1170: ``None`` = archivo ausente PROBADO; no se puede caer en relectura."""
    mods, overwrite = _raiz(tmp_path)
    _mod_con_grass(mods, "ModHabilitadoEnDisco")
    vivo = tmp_path / "perfil" / "modlist.txt"
    vivo.parent.mkdir()
    vivo.write_bytes(b"+ModHabilitadoEnDisco\n")

    def prohibido(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("ausencia probada: no se debe releer modlist.txt")

    monkeypatch.setattr(vfs_attestation, "read_enabled_mods", prohibido)
    proveedores = proveedores_de_grass(
        modlist_txt=vivo,
        mods_dir=mods,
        overwrite_dir=overwrite,
        modlist_bytes=None,
    )
    assert [p.mod for p in proveedores if p.origen == "mod"] == []
    assert not hay_cache_de_pasto_visible(modlist_txt=vivo, mods_dir=mods, overwrite_dir=overwrite, modlist_bytes=None)


def test_hay_cache_visible_respeta_prioridad_de_los_bytes(tmp_path: pathlib.Path) -> None:
    mods, overwrite = _raiz(tmp_path)
    _mod_con_grass(mods, "Baja", b"valido")
    _mod_con_grass(mods, "Alta", b"")  # .cgid vacío gana y tapa al válido
    # MO2 escribe mayor prioridad PRIMERO; parsear_modlist_bytes invierte.
    assert not hay_cache_de_pasto_visible(
        modlist_txt=None,
        mods_dir=mods,
        overwrite_dir=overwrite,
        modlist_bytes=b"+Alta\n+Baja\n",
    )
    _mod_con_grass(mods, "Alta", b"valido")
    assert hay_cache_de_pasto_visible(
        modlist_txt=None,
        mods_dir=mods,
        overwrite_dir=overwrite,
        modlist_bytes=b"+Alta\n+Baja\n",
    )


def test_camino_historico_por_ruta_sigue_igual(tmp_path: pathlib.Path) -> None:
    mods, overwrite = _raiz(tmp_path)
    _mod_con_grass(mods, "Mod")
    vivo = tmp_path / "perfil" / "modlist.txt"
    vivo.parent.mkdir()
    vivo.write_bytes(b"+Mod\n")
    assert hay_cache_de_pasto_visible(modlist_txt=vivo, mods_dir=mods, overwrite_dir=overwrite)
    assert grass_overlay._SIN_MODLIST is not None


# ---------------------------------------------------------------------------
# 2. Evidencia tipada de la etapa 9
# ---------------------------------------------------------------------------


def test_la_evidencia_expone_mapa_tipado_y_conserva_faltantes() -> None:
    evidencia = EvidenciaDeEtapasPrevias(
        faltantes=("etapa 7 (Synthesis): falta",),
        estados={DEPENDENCIA_ETAPA_6: StageReadinessState.STALE, DEPENDENCIA_ETAPA_7: StageReadinessState.MISSING},
    )
    assert evidencia.faltantes == ("etapa 7 (Synthesis): falta",)
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_6) is StageReadinessState.STALE
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_8) is StageReadinessState.MISSING
    assert evidencia.dependencias_bloqueantes() == (DEPENDENCIA_ETAPA_6, DEPENDENCIA_ETAPA_7)
    assert not evidencia.completas()


def test_estados_no_bloqueantes_no_cambian_el_contrato_legado() -> None:
    evidencia = EvidenciaDeEtapasPrevias(faltantes=())
    assert evidencia.completas()
    assert evidencia.dependencias_bloqueantes() == ()
    assert evidencia.estados == {}


def _perfil_completo(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    mo2 = tmp_path / "MO2"
    perfil = mo2 / "profiles" / "Default"
    perfil.mkdir(parents=True)
    (perfil / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Bashed Patch, 0.esp\n*Synthesis.esp\n")
    (perfil / "loadorder.txt").write_bytes(b"Skyrim.esm\nBashed Patch, 0.esp\nSynthesis.esp\n")
    (perfil / "modlist.txt").write_bytes(b"+Base\n")
    overwrite = mo2 / "overwrite"
    (overwrite / "Grass").mkdir(parents=True)
    sembrar_synthesis(overwrite)
    (overwrite / "Grass" / "Tamrielx0001y0002.cgid").write_bytes(b"cgid")
    return {
        "perfil": perfil,
        "mo2": mo2,
        "overwrite_dir": overwrite,
        "mods_dir": mo2 / "mods",
        "plugins_txt": perfil / "plugins.txt",
        "modlist_txt": perfil / "modlist.txt",
    }


def _legacy(rutas: dict[str, pathlib.Path]) -> dict[str, pathlib.Path]:
    return {k: rutas[k] for k in ("plugins_txt", "modlist_txt", "mods_dir", "overwrite_dir")}


def _sembrar_recibo(rutas: dict[str, pathlib.Path], tmp_path: pathlib.Path) -> AlmacenJSON:
    game = tmp_path / "game"
    (game / "Data").mkdir(parents=True)
    rutas["game"] = game
    plugins = rutas["plugins_txt"]
    parche = game / "Data" / "Bashed Patch, 0.esp"
    parche.write_bytes(b"parche ganador")
    almacen = AlmacenJSON(tmp_path / "estado" / "etapa6_testigos.json")
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=parche)
    almacen.guardar(clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins))
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=parche, testigo_previo=None, almacen=almacen
    )
    return almacen


def test_etapas_7_y_8_mapean_artefactos_reales_a_estados(tmp_path: pathlib.Path) -> None:
    rutas = _perfil_completo(tmp_path)
    evidencia = verificar_etapas_previas_de_lods(**_legacy(rutas))
    assert evidencia.completas()
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_7) is StageReadinessState.COMMITTED_FRESH
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_8) is StageReadinessState.COMMITTED_FRESH

    (rutas["overwrite_dir"] / "Grass" / "Tamrielx0001y0002.cgid").unlink()
    rota = verificar_etapas_previas_de_lods(**_legacy(rutas))
    assert rota.estado_de(DEPENDENCIA_ETAPA_8) is StageReadinessState.MISSING
    assert any("etapa 8" in f for f in rota.faltantes)


def test_etapa_6_usa_evaluar_etapa6_con_recibo_real(tmp_path: pathlib.Path) -> None:
    rutas = _perfil_completo(tmp_path)
    almacen = _sembrar_recibo(rutas, tmp_path)
    evidencia = verificar_etapas_previas_de_lods(
        **_legacy(rutas),
        perfil=rutas["perfil"],
        game=rutas["game"],
        mo2=rutas["mo2"],
        almacen=almacen,
        plugins_de_synthesis=("Synthesis.esp",),
    )
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_6) is StageReadinessState.COMMITTED_FRESH
    assert evidencia.completas()


def test_etapa_6_sin_recibo_es_missing_no_solo_plugins_txt(tmp_path: pathlib.Path) -> None:
    """Con perfil/game/mo2 disponibles, ``plugins.txt`` habilitado NO alcanza."""
    rutas = _perfil_completo(tmp_path)
    game = tmp_path / "game"
    (game / "Data").mkdir(parents=True)
    almacen = AlmacenJSON(tmp_path / "estado" / "vacio.json")
    evidencia = verificar_etapas_previas_de_lods(
        **_legacy(rutas),
        perfil=rutas["perfil"],
        game=game,
        mo2=rutas["mo2"],
        almacen=almacen,
        plugins_de_synthesis=("Synthesis.esp",),
    )
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_6) is StageReadinessState.MISSING
    assert any("etapa 6" in f for f in evidencia.faltantes)


def test_etapa_6_stale_cuando_el_parche_ganador_cambio(tmp_path: pathlib.Path) -> None:
    rutas = _perfil_completo(tmp_path)
    almacen = _sembrar_recibo(rutas, tmp_path)
    (rutas["game"] / "Data" / "Bashed Patch, 0.esp").write_bytes(b"alterado")
    evidencia = verificar_etapas_previas_de_lods(
        **_legacy(rutas),
        perfil=rutas["perfil"],
        game=rutas["game"],
        mo2=rutas["mo2"],
        almacen=almacen,
        plugins_de_synthesis=("Synthesis.esp",),
    )
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_6) is StageReadinessState.STALE


def test_modlist_capturado_se_parsea_sin_releer_el_disco(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rutas = _perfil_completo(tmp_path)
    captura = stage_readiness.capturar_perfil(rutas["perfil"])
    monkeypatch.setattr(stage_readiness, "capturar_perfil", lambda _perfil: captura)

    def prohibido(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("read_enabled_mods no debe releer el disco tras capturar_perfil")

    monkeypatch.setattr(vfs_attestation, "read_enabled_mods", prohibido)
    evidencia = verificar_etapas_previas_de_lods(
        **_legacy(rutas),
        perfil=rutas["perfil"],
        game=tmp_path / "game",
        mo2=rutas["mo2"],
        almacen=MagicMock(),
        plugins_de_synthesis=("Synthesis.esp",),
    )
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_8) is StageReadinessState.COMMITTED_FRESH


def test_modlist_capturado_invalido_no_puede_quedar_como_completa(tmp_path: pathlib.Path) -> None:
    """Un ``STALE`` de la etapa 8 jamás puede convivir con ``completas() is True``."""
    rutas = _perfil_completo(tmp_path)
    # La caché de overwrite está presente, pero la captura de modlist.txt es
    # inválida: no hay evidencia verificable del overlay → fail-closed.
    rutas["modlist_txt"].write_bytes(b"linea-sin-mas\n")
    evidencia = verificar_etapas_previas_de_lods(
        **_legacy(rutas),
        perfil=rutas["perfil"],
        game=tmp_path / "game",
        mo2=rutas["mo2"],
        almacen=MagicMock(),
        plugins_de_synthesis=("Synthesis.esp",),
    )
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_8) is StageReadinessState.STALE
    assert not evidencia.completas()
    assert any("etapa 8" in f for f in evidencia.faltantes)
    assert DEPENDENCIA_ETAPA_8 in evidencia.dependencias_bloqueantes()


def test_captura_fallida_con_raices_no_cae_al_camino_legado(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Con perfil/game/mo2 disponibles, fallar la captura es STALE, no legado verde."""
    rutas = _perfil_completo(tmp_path)

    def fallar(_perfil: pathlib.Path) -> dict[str, bytes | None]:
        raise OSError("disco no disponible")

    monkeypatch.setattr(stage_readiness, "capturar_perfil", fallar)
    evidencia = verificar_etapas_previas_de_lods(
        **_legacy(rutas),
        perfil=rutas["perfil"],
        game=tmp_path / "game",
        mo2=rutas["mo2"],
        almacen=MagicMock(),
        plugins_de_synthesis=("Synthesis.esp",),
    )
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_6) is StageReadinessState.STALE
    # P1-C L4: sin captura tampoco hay load order para la etapa 7 (no se relee el disco).
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_7) is StageReadinessState.STALE
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_8) is StageReadinessState.STALE
    assert any("etapa 6" in f for f in evidencia.faltantes)
    assert any("etapa 8" in f for f in evidencia.faltantes)
    assert not evidencia.completas()


# ---------------------------------------------------------------------------
# 3. Corridas parciales y override HITL
# ---------------------------------------------------------------------------


def test_run_texgen_falso_marca_not_applicable() -> None:
    evidencia = EvidenciaDeEtapasPrevias(faltantes=())
    parcial = marcar_corrida_parcial(evidencia, run_texgen=False)
    assert parcial.estado_de(DEPENDENCIA_TEXGEN) is StageReadinessState.NOT_APPLICABLE
    assert parcial.dependencias_bloqueantes() == ()
    completa = marcar_corrida_parcial(evidencia, run_texgen=True)
    assert completa.estado_de(DEPENDENCIA_TEXGEN) is StageReadinessState.MISSING


def test_override_hitl_aprobado_en_asistido_marca_skipped_explicit() -> None:
    evidencia = EvidenciaDeEtapasPrevias(
        faltantes=("etapa 6: falta",),
        estados={DEPENDENCIA_ETAPA_6: StageReadinessState.STALE},
    )
    marcada = marcar_override_hitl(evidencia, interaction_mode="asistido")
    assert marcada.estado_de(DEPENDENCIA_ETAPA_6) is StageReadinessState.SKIPPED_EXPLICIT
    assert marcada.faltantes == evidencia.faltantes
    assert marcada.dependencias_bloqueantes() == ()


def test_override_hitl_en_remoto_tambien_es_valido() -> None:
    evidencia = EvidenciaDeEtapasPrevias(
        faltantes=("etapa 7: falta",), estados={DEPENDENCIA_ETAPA_7: StageReadinessState.MISSING}
    )
    assert (
        marcar_override_hitl(evidencia, interaction_mode="remoto").estado_de(DEPENDENCIA_ETAPA_7)
        is StageReadinessState.SKIPPED_EXPLICIT
    )


# ---------------------------------------------------------------------------
# 4. Cableado: las superficies declaran los estados tipados
# ---------------------------------------------------------------------------


async def test_el_desatendido_devuelve_estados_y_jamas_skipped_explicit() -> None:
    from sky_claw.app.orchestrator.tool_strategies.generate_lods import GenerateLodsStrategy
    from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend

    servicio = MagicMock()
    servicio.execute = MagicMock()
    servicio.verificar_backend_listo = MagicMock(return_value=PreflightDeBackend.ok())
    servicio.verificar_etapas_previas = MagicMock(return_value=_FALTA_ETAPA6)
    from unittest.mock import AsyncMock

    servicio.execute = AsyncMock(return_value={"success": True})
    servicio.verificar_backend_listo = AsyncMock(return_value=PreflightDeBackend.ok())

    resultado = await GenerateLodsStrategy(servicio).execute({"preset": "Medium", "interaction_mode": "desatendido"})
    assert resultado["success"] is False
    estados = resultado["estados_etapas_previas"]
    assert estados[DEPENDENCIA_ETAPA_6] == "MISSING"
    assert estados[DEPENDENCIA_ETAPA_7] == "COMMITTED_FRESH"
    assert "SKIPPED_EXPLICIT" not in estados.values()


@pytest.mark.parametrize(
    "codigo",
    sorted((c for c, clase in CLASIFICACION_DE_MOTIVOS.items() if StageReadinessState.STALE in clase.estados), key=str),
    ids=str,
)
def test_un_motivo_stale_se_publica_stale_sin_mirar_su_texto(codigo: CodigoDeMotivo) -> None:
    """P0-C (review) + P1-C: ``STALE`` no puede degradarse a ``MISSING`` al publicar el mapa.

    Enumera TODOS los códigos que admiten ``STALE`` y les da un texto SIN ningún marcador: el
    parser textual los habría publicado ``MISSING``; el estado sale del código.
    """
    dependencias = tuple(sorted(CLASIFICACION_DE_MOTIVOS[codigo].dependencias))
    evidencia = _evidencia((codigo, dependencias, StageReadinessState.STALE, "motivo redactado sin marcador"))

    publicados = estados_para_publicar(evidencia, run_texgen=True)

    for dep in DEPENDENCIAS_ETAPA_9:
        esperado = "STALE" if dep in dependencias else "COMMITTED_FRESH"
        assert publicados[dep] == esperado, (codigo, dep)
        if dep in dependencias:
            assert dep in evidencia.dependencias_bloqueantes()


async def test_el_desatendido_preserva_stale_en_estados_etapas_previas() -> None:
    from sky_claw.app.orchestrator.tool_strategies.generate_lods import GenerateLodsStrategy
    from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend

    servicio = MagicMock()
    servicio.execute = AsyncMock(return_value={"success": True})
    servicio.verificar_backend_listo = AsyncMock(return_value=PreflightDeBackend.ok())
    servicio.verificar_etapas_previas = MagicMock(
        return_value=_evidencia(
            (
                CodigoDeMotivo.ETAPA6_SIN_FRESCURA,
                (DEPENDENCIA_ETAPA_6,),
                StageReadinessState.STALE,
                "etapa 6 (Wrye Bash): STALE — el SHA-256 del ganador cambió",
            )
        )
    )
    resultado = await GenerateLodsStrategy(servicio).execute({"preset": "Medium", "interaction_mode": "desatendido"})
    assert resultado["success"] is False
    assert resultado["estados_etapas_previas"][DEPENDENCIA_ETAPA_6] == "STALE"
    assert resultado["estados_etapas_previas"][DEPENDENCIA_ETAPA_7] == "COMMITTED_FRESH"


async def test_corrida_parcial_run_texgen_falso_marca_not_applicable_en_el_resultado() -> None:
    from unittest.mock import AsyncMock

    from sky_claw.app.orchestrator.tool_strategies.generate_lods import GenerateLodsStrategy
    from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend

    servicio = MagicMock()
    servicio.execute = AsyncMock(return_value={"success": True})
    servicio.verificar_backend_listo = AsyncMock(return_value=PreflightDeBackend.ok())
    servicio.verificar_etapas_previas = MagicMock(
        return_value=_evidencia(
            (
                CodigoDeMotivo.SYNTHESIS_NO_HABILITADO,
                (DEPENDENCIA_ETAPA_7,),
                StageReadinessState.MISSING,
                "etapa 7: falta",
            )
        )
    )
    resultado = await GenerateLodsStrategy(servicio).execute({"run_texgen": False, "interaction_mode": "desatendido"})
    assert resultado["estados_etapas_previas"][DEPENDENCIA_TEXGEN] == "NOT_APPLICABLE"
    assert resultado["estados_etapas_previas"][DEPENDENCIA_ETAPA_7] == "MISSING"


async def test_override_aprobado_en_asistido_deja_constancia_de_skipped_explicit(caplog: Any) -> None:
    from sky_claw.app.orchestrator.tool_strategies.generate_lods import GenerateLodsStrategy
    from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend
    from sky_claw.local.tools.dyndolod_uia_gate import ResultadoConfirmacion

    servicio = MagicMock()
    servicio.execute = AsyncMock(return_value={"success": True})
    servicio.verificar_backend_listo = AsyncMock(return_value=PreflightDeBackend.ok())
    servicio.verificar_etapas_previas = MagicMock(return_value=_FALTA_ETAPA6)

    async def aprobar(_faltantes: tuple[str, ...]) -> ResultadoConfirmacion:
        return ResultadoConfirmacion.APROBADA

    with caplog.at_level(logging.WARNING):
        resultado = await GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=aprobar).execute(
            {"preset": "Medium", "interaction_mode": "asistido"}
        )
    assert resultado is None or resultado["success"] is True
    registros = [r for r in caplog.records if "SKIPPED_EXPLICIT" in r.getMessage()]
    assert len(registros) == 1
    assert "[SKIPPED_EXPLICIT: 6]" in registros[0].getMessage()
    assert getattr(registros[0], "pipeline_stage", None) == 9
    assert "tx_id" in vars(registros[0])


def test_la_ficha_de_etapas_previas_no_carga_datos_que_el_checklist_no_publica() -> None:
    """La ficha es exactamente la de ``chequear_etapas_previas``: sin datos que ``to_dict()`` descarte.

    El mapa tipado ya no se inyecta en ``datos``: ``ResultadoDePrecondicion.to_dict()`` no
    serializa ``datos``, así que ni la GUI ni el agente lo veían. La autoridad es ``faltantes``,
    y el usuario lee en la tarjeta qué etapa falta y cómo arreglarla.
    """
    from sky_claw.local.tools.dyndolod_guia import Estado, chequear_etapas_previas
    from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService

    faltantes = ("etapa 6 (Wrye Bash): STALE",)
    servicio = object.__new__(DynDOLODPipelineService)
    servicio.verificar_etapas_previas = MagicMock(  # type: ignore[method-assign]
        return_value=EvidenciaDeEtapasPrevias(
            faltantes=faltantes,
            estados={
                DEPENDENCIA_ETAPA_6: StageReadinessState.STALE,
                DEPENDENCIA_TEXGEN: StageReadinessState.NOT_APPLICABLE,
            },
        )
    )
    ficha = servicio._chequear_etapas_previas(run_texgen=False)
    assert ficha.estado is Estado.FALLA
    assert ficha == chequear_etapas_previas(faltantes)
    assert "estados" not in dict(ficha.datos)
    # La corrida parcial (sin TexGen) sigue llegando al verificador.
    servicio.verificar_etapas_previas.assert_called_once_with(run_texgen=False)


async def test_override_remoto_aprobado_deja_constancia_de_skipped_explicit(caplog: Any) -> None:
    """El canal remoto (tool del agente) declara el mismo estado que el asistido."""
    from sky_claw.app.agent.tools.lod_tools import GestorDeTrabajosDeLods, TrabajoDeLods
    from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend
    from sky_claw.local.tools.dyndolod_uia_gate import ResultadoConfirmacion

    servicio = MagicMock()
    servicio.verificar_etapas_previas = MagicMock(return_value=_FALTA_ETAPA6)
    servicio.verificar_backend_listo = AsyncMock(return_value=PreflightDeBackend.ok())
    servicio.execute = AsyncMock(return_value={"success": True})

    async def aprobar(_faltantes: tuple[str, ...]) -> ResultadoConfirmacion:
        return ResultadoConfirmacion.APROBADA

    gestor = GestorDeTrabajosDeLods(
        proveedor_de_servicio=lambda: servicio,
        aprobar_sin_etapas_previas=aprobar,
    )
    trabajo = TrabajoDeLods(
        id="trabajo-remoto",
        parametros={"run_texgen": False},
        iniciado_en=0.0,
        etapas_faltantes=_FALTA_ETAPA6.faltantes,
        evidencia_etapas_previas=_FALTA_ETAPA6,
    )

    with caplog.at_level(logging.WARNING):
        aprobado = await gestor._operador_aprueba_seguir(trabajo)
    assert aprobado is True
    registros = [r for r in caplog.records if "SKIPPED_EXPLICIT" in r.getMessage()]
    assert len(registros) == 1, "el override remoto aprobado debe dejar constancia de SKIPPED_EXPLICIT"
    assert "[SKIPPED_EXPLICIT: 6]" in registros[0].getMessage()
    assert getattr(registros[0], "pipeline_stage", None) == 9
    assert "tx_id" in vars(registros[0])


def test_override_hitl_jamas_en_desatendido(tmp_path: pathlib.Path, caplog: Any) -> None:
    evidencia = EvidenciaDeEtapasPrevias(
        faltantes=("etapa 6: falta",), estados={DEPENDENCIA_ETAPA_6: StageReadinessState.STALE}
    )
    with caplog.at_level(logging.WARNING):
        marcada = marcar_override_hitl(evidencia, interaction_mode="desatendido")
    assert marcada is evidencia or marcada.estado_de(DEPENDENCIA_ETAPA_6) is StageReadinessState.STALE
    assert marcada.dependencias_bloqueantes() == (DEPENDENCIA_ETAPA_6,)
    assert any("desatendido" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------------------
# CodeRabbit #1183 + P1-C: no poder verificar nunca deja una dependencia «fresca»
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("override", [False, True], ids=["sin_override", "override_asistido"])
async def test_un_fallo_de_verificacion_no_deja_dependencias_frescas(override: bool) -> None:
    """Cuando la verificación lanza, la compuerta única devuelve ``VERIFICACION_FALLIDA``: las tres
    dependencias ``STALE`` (y ``SKIPPED_EXPLICIT`` sólo con un override aprobado). Antes quedaban
    ``COMMITTED_FRESH`` porque el motivo no nombraba ninguna etapa."""

    def explota() -> EvidenciaDeEtapasPrevias:
        raise OSError("disco no disponible")

    evidencia = await evidencia_de_etapas_previas(explota)
    publicados = estados_para_publicar(evidencia, run_texgen=True, override_hitl=override, interaction_mode="asistido")

    esperado = "SKIPPED_EXPLICIT" if override else "STALE"
    assert {dep: publicados[dep] for dep in DEPENDENCIAS_ETAPA_9} == dict.fromkeys(DEPENDENCIAS_ETAPA_9, esperado)


def test_un_motivo_atribuido_no_contamina_a_las_otras_etapas() -> None:
    """Un motivo sólo mueve las dependencias que su código nombra."""
    evidencia = _evidencia(
        (
            CodigoDeMotivo.GRASS_CACHE_NO_VISIBLE,
            (DEPENDENCIA_ETAPA_8,),
            StageReadinessState.MISSING,
            "etapa 8 (No Grass In Objects): no hay cache de grass",
        )
    )
    assert evidencia.estados["6"] is StageReadinessState.COMMITTED_FRESH
    assert evidencia.estados["7"] is StageReadinessState.COMMITTED_FRESH
    assert evidencia.estados["8"] is StageReadinessState.MISSING


# ---------------------------------------------------------------------------
# P1-C L3: simetría GUI ↔ agente. La propiedad: TODA respuesta que publica
# ``etapas_faltantes`` publica también ``estados_etapas_previas``, con el mismo
# esquema y la misma semántica en las dos superficies; ``SKIPPED_EXPLICIT``
# sólo después de un override humano aprobado (asistido o remoto).
# ---------------------------------------------------------------------------

_RAIZ_DEL_REPO = pathlib.Path(__file__).resolve().parents[1]
_GUI = "sky_claw/app/orchestrator/tool_strategies/generate_lods.py"
_AGENTE = "sky_claw/app/agent/tools/lod_tools.py"

#: Las funciones de cada superficie que publican ``etapas_faltantes``, congeladas por igualdad: un
#: sitio nuevo rompe el ancla hasta que se decide (y se verifica abajo) su mapa tipado.
SITIOS_QUE_PUBLICAN_FALTANTES = {
    _GUI: {
        "GenerateLodsStrategy.execute",
        "GenerateLodsStrategy._guard_de_etapas_previas_del_asistido",
        "GenerateLodsStrategy._corte_por_backend_no_listo",
    },
    _AGENTE: {
        "TrabajoDeLods.resumen",
        "_resultado_por_backend_no_listo",
        "GestorDeTrabajosDeLods.iniciar",
    },
}


_CLAVE_FALTANTES = "etapas_faltantes"
_CLAVE_MAPA = "estados_etapas_previas"
_AMBITOS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _subindices_del_bloque(sentencias: list[ast.stmt]) -> list[set[str]]:
    """Claves asignadas por subíndice (``x["clave"] = ...``) DIRECTAMENTE en un bloque, por variable.

    Sólo las sentencias del mismo bloque forman una respuesta: una asignación dentro de un ``if``
    del bloque es OTRO camino de respuesta y no completa el par."""
    por_destino: dict[str, set[str]] = {}
    for sentencia in sentencias:
        if not isinstance(sentencia, ast.Assign):
            continue
        for objetivo in sentencia.targets:
            if (
                isinstance(objetivo, ast.Subscript)
                and isinstance(objetivo.slice, ast.Constant)
                and isinstance(objetivo.slice.value, str)
            ):
                por_destino.setdefault(ast.unparse(objetivo.value), set()).add(objetivo.slice.value)
    return list(por_destino.values())


def _publicaciones(ambito: ast.AST) -> list[set[str]]:
    """Grupos de claves str que un ámbito publica JUNTAS, sin entrar a funciones ni clases anidadas
    (cada una es su propio ámbito): un grupo por dict literal y uno por variable subindexada DENTRO
    de cada bloque de sentencias (``body``/``orelse``/``finalbody``, incluidos los ``except`` y los
    ``case``). Las lambdas no abren ámbito: su cuerpo cuenta para el que las contiene."""
    grupos: list[set[str]] = []
    pendientes: list[ast.AST] = [ambito]
    while pendientes:
        nodo = pendientes.pop()
        for campo in ("body", "orelse", "finalbody"):
            bloque = getattr(nodo, campo, None)
            if isinstance(bloque, list):
                grupos.extend(_subindices_del_bloque(bloque))
        for hijo in ast.iter_child_nodes(nodo):
            if isinstance(hijo, _AMBITOS):
                continue
            if isinstance(hijo, ast.Dict):
                grupos.append({k.value for k in hijo.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)})
            pendientes.append(hijo)
    return grupos


def _ambitos_hijos(nodo: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef]:
    """Funciones y clases directamente contenidas (a cualquier profundidad de bloques, sin cruzar otro ámbito)."""
    hijos: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = []
    pendientes = list(ast.iter_child_nodes(nodo))
    while pendientes:
        actual = pendientes.pop()
        if isinstance(actual, _AMBITOS):
            hijos.append(actual)
        else:
            pendientes.extend(ast.iter_child_nodes(actual))
    return hijos


def _sitios_que_publican_faltantes(arbol: ast.Module) -> tuple[set[str], list[str]]:
    """Recorre TODOS los ámbitos del módulo (nivel de módulo, clases, métodos y funciones anidadas).

    Devuelve los ámbitos que publican ``etapas_faltantes`` y, de ellos, los que lo hacen en alguna
    respuesta (dict o variable) que NO lleva ``estados_etapas_previas`` al lado."""
    sitios: set[str] = set()
    ofensas: list[str] = []

    def visitar(ambito: ast.AST, nombre: str) -> None:
        grupos = _publicaciones(ambito)
        if any(_CLAVE_FALTANTES in grupo for grupo in grupos):
            sitios.add(nombre)
            if any(_CLAVE_FALTANTES in grupo and _CLAVE_MAPA not in grupo for grupo in grupos):
                ofensas.append(nombre)
        for hijo in _ambitos_hijos(ambito):
            visitar(hijo, f"{nombre}.{hijo.name}" if nombre != "<módulo>" else hijo.name)

    visitar(arbol, "<módulo>")
    return sitios, sorted(ofensas)


def test_cada_respuesta_con_etapas_faltantes_publica_su_mapa_tipado() -> None:
    """Ancla AST (enumera, no muestrea): recorre TODO ``sky_claw/``. Los sitios que publican
    ``etapas_faltantes`` están congelados por igualdad y en cada respuesta (mismo dict o misma
    variable) ``estados_etapas_previas`` sale al lado. Una superficie nueva rompe el ancla."""
    encontrados: dict[str, set[str]] = {}
    ofensas: list[str] = []
    for ruta in sorted((_RAIZ_DEL_REPO / "sky_claw").rglob("*.py")):
        relativa = ruta.relative_to(_RAIZ_DEL_REPO).as_posix()
        sitios, sin_mapa = _sitios_que_publican_faltantes(ast.parse(ruta.read_text(encoding="utf-8")))
        if sitios:
            encontrados[relativa] = sitios
        ofensas.extend(f"{relativa}:{nombre}" for nombre in sin_mapa)
    assert ofensas == []
    assert encontrados == SITIOS_QUE_PUBLICAN_FALTANTES


@pytest.mark.parametrize(
    ("fuente", "ofensa"),
    [
        pytest.param(
            "def f():\n    return {'etapas_faltantes': []}\n",
            "f",
            id="dict_sin_mapa",
        ),
        pytest.param(
            "def f(a):\n    x = {'etapas_faltantes': a}\n    y = {'estados_etapas_previas': {}}\n    return x, y\n",
            "f",
            id="claves_en_dicts_distintos",
        ),
        pytest.param(
            "def f(a):\n    r = {}\n    r['etapas_faltantes'] = a\n    otro = {}\n    otro['estados_etapas_previas'] = {}\n",
            "f",
            id="subindices_sobre_variables_distintas",
        ),
        pytest.param(
            "class C:\n    def g(self):\n        def h():\n            return {'etapas_faltantes': []}\n        return h\n",
            "C.g.h",
            id="funcion_anidada",
        ),
        pytest.param(
            "def f(a, c):\n    r = {}\n    r['etapas_faltantes'] = a\n    if c:\n"
            "        r['estados_etapas_previas'] = {}\n    return r\n",
            "f",
            id="mapa_en_una_rama_condicional",
        ),
        pytest.param(
            "def f(a, c):\n    r = {}\n    if c:\n        r['etapas_faltantes'] = a\n    else:\n"
            "        r['estados_etapas_previas'] = {}\n    return r\n",
            "f",
            id="claves_en_ramas_distintas",
        ),
    ],
)
def test_el_ancla_rompe_con_una_publicacion_sin_su_mapa_tipado(fuente: str, ofensa: str) -> None:
    """Caso sintético: publicar ``etapas_faltantes`` sin ``estados_etapas_previas`` EN LA MISMA respuesta
    (mismo dict literal o misma variable subindexada) tiene que aparecer como ofensa."""
    sitios, ofensas = _sitios_que_publican_faltantes(ast.parse(fuente))
    assert ofensa in sitios
    assert ofensas == [ofensa]


def test_el_ancla_acepta_las_dos_formas_emparejadas() -> None:
    fuente = (
        "def f(a):\n    return {'etapas_faltantes': a, 'estados_etapas_previas': {}}\n"
        "def g(a):\n    r = {}\n    r['etapas_faltantes'] = a\n    r['estados_etapas_previas'] = {}\n    return r\n"
        "def h(a, c):\n    r = {}\n    if c:\n        r['etapas_faltantes'] = a\n"
        "        r['estados_etapas_previas'] = {}\n    return r\n"
    )
    sitios, ofensas = _sitios_que_publican_faltantes(ast.parse(fuente))
    assert sitios == {"f", "g", "h"}
    assert ofensas == []


#: Evidencias TIPADAS de prueba: ausente, desactualizada y no verificable (las tres clases de bloqueo).
_EVIDENCIAS_DE_SIMETRIA = {
    "missing_6": _FALTA_ETAPA6,
    "stale_6_missing_8": _evidencia(
        (
            CodigoDeMotivo.ETAPA6_SIN_FRESCURA,
            (DEPENDENCIA_ETAPA_6,),
            StageReadinessState.STALE,
            "etapa 6 (Wrye Bash): STALE — el recibo no acredita frescura",
        ),
        (CodigoDeMotivo.GRASS_CACHE_NO_VISIBLE, (DEPENDENCIA_ETAPA_8,), StageReadinessState.MISSING, "etapa 8: falta"),
    ),
    "verificacion_fallida": _evidencia(
        (
            CodigoDeMotivo.VERIFICACION_FALLIDA,
            DEPENDENCIAS_ETAPA_9,
            StageReadinessState.STALE,
            "no se pudieron verificar las etapas previas: disco",
        )
    ),
}


def _esperado(evidencia: EvidenciaDeEtapasPrevias, *, run_texgen: bool, override: bool) -> dict[str, str]:
    """El mapa esperado, escrito SIN el publicador bajo prueba."""
    esperado: dict[str, str] = {}
    for dep in DEPENDENCIAS_ETAPA_9:
        estado = evidencia.estado_de(dep)
        bloquea = estado in (StageReadinessState.MISSING, StageReadinessState.STALE)
        esperado[dep] = "SKIPPED_EXPLICIT" if (override and bloquea) else estado.value
    if not run_texgen:
        esperado[DEPENDENCIA_TEXGEN] = "NOT_APPLICABLE"
    return esperado


def _servicio_de_lods(evidencia: EvidenciaDeEtapasPrevias, *, backend_listo: bool = True) -> MagicMock:
    from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend

    servicio = MagicMock()
    servicio.verificar_etapas_previas = MagicMock(return_value=evidencia)
    servicio.verificar_backend_listo = AsyncMock(
        return_value=PreflightDeBackend.ok() if backend_listo else PreflightDeBackend.bloqueado("bridge caído")
    )
    servicio.execute = AsyncMock(return_value={"success": True, "message": ""})
    return servicio


def _aprobador(decision: Any) -> Any:
    async def aprobar(_faltantes: tuple[str, ...]) -> Any:
        return decision

    return aprobar


_IDS_DE_EVIDENCIA = list(_EVIDENCIAS_DE_SIMETRIA)


@pytest.mark.parametrize("run_texgen", [True, False], ids=["completa", "parcial"])
@pytest.mark.parametrize("nombre", _IDS_DE_EVIDENCIA)
@pytest.mark.parametrize(
    "camino",
    ["gui_desatendido", "gui_asistido_denegado", "gui_asistido_sin_canal", "gui_asistido_backend_no_listo"],
)
async def test_la_gui_publica_el_mapa_tipado_en_cada_corte(camino: str, nombre: str, run_texgen: bool) -> None:
    from sky_claw.app.orchestrator.tool_strategies.generate_lods import GenerateLodsStrategy
    from sky_claw.local.tools.dyndolod_uia_gate import ResultadoConfirmacion

    evidencia = _EVIDENCIAS_DE_SIMETRIA[nombre]
    servicio = _servicio_de_lods(evidencia, backend_listo=camino != "gui_asistido_backend_no_listo")
    aprobar = None if camino == "gui_asistido_sin_canal" else _aprobador(ResultadoConfirmacion.DENEGADA)
    modo = "desatendido" if camino == "gui_desatendido" else "asistido"

    resultado = await GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=aprobar).execute(
        {"preset": "Medium", "run_texgen": run_texgen, "interaction_mode": modo}
    )

    assert resultado["success"] is False
    assert resultado["etapas_faltantes"] == list(evidencia.faltantes)
    assert resultado["estados_etapas_previas"] == _esperado(evidencia, run_texgen=run_texgen, override=False)
    servicio.execute.assert_not_awaited()


@pytest.mark.parametrize("run_texgen", [True, False], ids=["completa", "parcial"])
@pytest.mark.parametrize("nombre", _IDS_DE_EVIDENCIA)
@pytest.mark.parametrize(
    "camino", ["agente_sin_canal", "agente_denegado", "agente_backend_no_listo", "agente_aprobado"]
)
async def test_el_agente_publica_el_mismo_mapa_tipado_en_cada_camino(
    camino: str, nombre: str, run_texgen: bool
) -> None:
    """El hermano remoto: mismas evidencias, mismo esquema, misma corrida parcial; ``SKIPPED_EXPLICIT``
    sólo en el ``lods_status`` posterior al override aprobado."""
    from sky_claw.app.agent.tools.lod_tools import GestorDeTrabajosDeLods
    from sky_claw.local.tools.dyndolod_uia_gate import ResultadoConfirmacion

    evidencia = _EVIDENCIAS_DE_SIMETRIA[nombre]
    servicio = _servicio_de_lods(evidencia, backend_listo=camino != "agente_backend_no_listo")
    decision = ResultadoConfirmacion.APROBADA if camino == "agente_aprobado" else ResultadoConfirmacion.DENEGADA
    gestor = GestorDeTrabajosDeLods(
        proveedor_de_servicio=lambda: servicio,
        aprobar_sin_etapas_previas=None if camino == "agente_sin_canal" else _aprobador(decision),
    )
    sin_override = _esperado(evidencia, run_texgen=run_texgen, override=False)

    respuesta = await gestor.iniciar(
        preset="Medium", run_texgen=run_texgen, create_snapshot=False, interaction_mode="desatendido"
    )

    assert respuesta["etapas_faltantes"] == list(evidencia.faltantes)
    assert respuesta["estados_etapas_previas"] == sin_override
    if camino == "agente_sin_canal":
        assert respuesta["success"] is False
        assert gestor.actual is None
        return
    trabajo = gestor.actual
    assert trabajo is not None and trabajo.tarea is not None
    assert gestor.estado()["estados_etapas_previas"] == sin_override  # esperando la aprobación
    await trabajo.tarea

    resumen = gestor.estado()
    assert resumen["etapas_faltantes"] == list(evidencia.faltantes)
    if camino == "agente_aprobado":
        assert resumen["estados_etapas_previas"] == _esperado(evidencia, run_texgen=run_texgen, override=True)
        servicio.execute.assert_awaited_once()
        return
    assert resumen["estados_etapas_previas"] == sin_override
    assert "SKIPPED_EXPLICIT" not in resumen["estados_etapas_previas"].values()
    servicio.execute.assert_not_awaited()
    if camino == "agente_backend_no_listo":
        assert trabajo.resultado is not None
        assert trabajo.resultado["estados_etapas_previas"] == sin_override


def test_un_trabajo_sin_etapas_faltantes_no_publica_mapa() -> None:
    """Sin faltantes no hay nada que tipar: el resumen conserva su contrato previo."""
    from sky_claw.app.agent.tools.lod_tools import TrabajoDeLods

    resumen = TrabajoDeLods(id="t", parametros={}, iniciado_en=0.0).resumen()
    assert "etapas_faltantes" not in resumen
    assert "estados_etapas_previas" not in resumen
