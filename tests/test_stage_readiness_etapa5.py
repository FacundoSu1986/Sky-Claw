"""P0-C: evidencia de frescura del perfil en el ``FlightReport`` de LOOT.

La captura autenticada permite que los guards 5→6, 5→8 y la etapa 9 re-hasheen
AMBOS lados (la captura persistida y el perfil vivo) con ``outputs_plugins`` /
``outputs_mods`` explícitos. Un split de Synthesis generado DESPUÉS del sort no
puede convertirse en un falso ``STALE``; un cambio real de load order sí.
"""

from __future__ import annotations

import base64
import logging
import pathlib
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.db.journal_contracts import FLIGHT_REPORT_KIND, TX_STATUS_COMMITTED
from sky_claw.local.tools import stage_readiness
from sky_claw.local.tools.stage_readiness import (
    ESQUEMA_HUELLA_PERFIL,
    OUTPUTS_MODS_POSTERIORES,
    OUTPUTS_PLUGINS_POSTERIORES,
    StageReadinessState,
    capturar_perfil,
    construir_evidencia_frescura,
    evaluar_frescura_de_informe,
    evaluar_guard_etapa5,
)


def _perfil(ruta: pathlib.Path) -> None:
    """Bytes crudos y LF explícitos: en Windows ``write_text`` cambia los fines de línea."""
    ruta.mkdir(parents=True, exist_ok=True)
    (ruta / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n")
    (ruta / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\n")
    (ruta / "modlist.txt").write_bytes(b"+Base\n+Otro Mod\n")


def _evidencia(ruta: pathlib.Path) -> dict[str, Any]:
    return construir_evidencia_frescura(capturar_perfil(ruta))


def test_esquema_y_constantes_canonicas() -> None:
    assert ESQUEMA_HUELLA_PERFIL == "skyclaw/dag/perfil/v1"
    minusculas = {nombre.casefold() for nombre in OUTPUTS_PLUGINS_POSTERIORES}
    assert {"synthesis.esp", "nograssias.esp", "dyndolod.esp", "occlusion.esp"} <= minusculas
    mods = {nombre.casefold() for nombre in OUTPUTS_MODS_POSTERIORES}
    assert {
        "synthesis output",
        "sky-claw synthesis output",
        "texgen output",
        "texgen_output",
        "dyndolod output",
        "dyndolod_output",
        "skyclaw - grass precache config",
    } <= mods


def test_evidencia_contiene_captura_autenticada_y_listas_explicitas(tmp_path: pathlib.Path) -> None:
    _perfil(tmp_path)
    evidencia = _evidencia(tmp_path)

    assert evidencia["esquema"] == ESQUEMA_HUELLA_PERFIL
    assert set(evidencia["captura"]) == {"plugins.txt", "loadorder.txt", "modlist.txt"}
    assert base64.b64decode(evidencia["captura"]["plugins.txt"], validate=True) == (b"*Skyrim.esm\n*Update.esm\n")
    assert evidencia["huella_base"] == stage_readiness.huella_de_captura(capturar_perfil(tmp_path), outputs_plugins=())
    assert {n.casefold() for n in evidencia["outputs_plugins"]} >= {"synthesis.esp"}
    assert evidencia["outputs_mods"]
    assert evidencia["huella"] == stage_readiness.huella_de_captura(
        capturar_perfil(tmp_path),
        outputs_plugins=evidencia["outputs_plugins"],
        outputs_mods=evidencia["outputs_mods"],
    )


def test_perfil_sin_cambios_es_committed_fresh(tmp_path: pathlib.Path) -> None:
    _perfil(tmp_path)
    assert evaluar_frescura_de_informe(_evidencia(tmp_path), perfil=tmp_path) is (StageReadinessState.COMMITTED_FRESH)


@pytest.mark.parametrize(
    "archivo,contenido",
    [
        ("plugins.txt", b"*Skyrim.esm\n*Update.esm\n*Otro.esp\n"),
        ("loadorder.txt", b"Skyrim.esm\nOtro.esp\nUpdate.esm\n"),
        ("modlist.txt", b"+Base\n+Otro Mod\n+Mod Nuevo\n"),
    ],
)
def test_cambio_real_en_entradas_produce_stale(tmp_path: pathlib.Path, archivo: str, contenido: bytes) -> None:
    _perfil(tmp_path)
    evidencia = _evidencia(tmp_path)
    (tmp_path / archivo).write_bytes(contenido)
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.STALE


def test_outputs_de_etapas_posteriores_no_invalidan_la_frescura(tmp_path: pathlib.Path) -> None:
    _perfil(tmp_path)
    evidencia = _evidencia(tmp_path)
    (tmp_path / "plugins.txt").write_bytes(
        b"*Skyrim.esm\n*Update.esm\n*Bashed Patch, 0.esp\n*Synthesis.esp\n*Synthesis_2.esp\n"
        b"*NoGrassIAS.esp\n*DynDOLOD.esm\n*DynDOLOD.esp\n*Occlusion.esp\n"
    )
    (tmp_path / "loadorder.txt").write_bytes(
        b"Skyrim.esm\nUpdate.esm\nBashed Patch, 0.esp\nSynthesis.esp\nSynthesis_2.esp\n"
        b"NoGrassIAS.esp\nDynDOLOD.esm\nDynDOLOD.esp\nOcclusion.esp\n"
    )
    (tmp_path / "modlist.txt").write_bytes(
        b"+Base\n+Otro Mod\n+Synthesis Output\n+Sky-Claw Synthesis Output\n"
        b"+TexGen Output\n+TexGen_Output\n+DynDOLOD Output\n+DynDOLOD_Output\n"
        b"+SkyClaw - Grass Precache Config\n"
    )
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is (StageReadinessState.COMMITTED_FRESH)


def test_split_preexistente_al_sort_no_produce_falso_stale(tmp_path: pathlib.Path) -> None:
    """P0-C (review): un split/DynDOLOD YA presente al sortear LOOT no es output nuevo.

    ``construir_evidencia_frescura`` no conoce los nombres dinámicos: la huella
    commiteada los incluye. Re-hashear la captura guardada con la lista EXTENDIDA
    y compararla contra esa huella daba ``STALE`` permanente. La comparación
    correcta es SIMÉTRICA entre ``actual`` y ``guardada``.
    """
    _perfil(tmp_path)
    (tmp_path / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*Synthesis_2.esp\n*DynDOLOD_3.esp\n")
    (tmp_path / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\nSynthesis_2.esp\nDynDOLOD_3.esp\n")
    evidencia = _evidencia(tmp_path)

    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.COMMITTED_FRESH
    # Quitar el split tampoco invalida: está excluido en AMBOS lados por venir
    # de la captura autenticada, no por inferirse del disco vivo.
    (tmp_path / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*DynDOLOD_3.esp\n")
    (tmp_path / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\nDynDOLOD_3.esp\n")
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.COMMITTED_FRESH


def test_grupo_custom_preexistente_al_sort_no_produce_falso_stale(tmp_path: pathlib.Path) -> None:
    """Igual que el split de Synthesis, pero con un grupo V2 explícito."""
    _perfil(tmp_path)
    (tmp_path / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*Requiem Patch.esp\n*Requiem Patch_2.esp\n")
    (tmp_path / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\nRequiem Patch.esp\nRequiem Patch_2.esp\n")
    evidencia = _evidencia(tmp_path)
    grupos = ("Requiem Patch",)

    assert (
        evaluar_frescura_de_informe(evidencia, perfil=tmp_path, grupos_synthesis=grupos)
        is StageReadinessState.COMMITTED_FRESH
    )
    (tmp_path / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*Requiem Patch.esp\n")
    (tmp_path / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\nRequiem Patch.esp\n")
    assert (
        evaluar_frescura_de_informe(evidencia, perfil=tmp_path, grupos_synthesis=grupos)
        is StageReadinessState.COMMITTED_FRESH
    )


def test_plugin_ajeno_alterado_con_outputs_preexistentes_sigue_siendo_stale(tmp_path: pathlib.Path) -> None:
    """La comparación simétrica no puede relajar un cambio real de load order."""
    _perfil(tmp_path)
    (tmp_path / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*Synthesis_2.esp\n")
    (tmp_path / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\nSynthesis_2.esp\n")
    evidencia = _evidencia(tmp_path)

    (tmp_path / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*Synthesis_2.esp\n*Otro.esp\n")
    (tmp_path / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\nSynthesis_2.esp\nOtro.esp\n")
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.STALE


def test_huella_forjada_con_otra_exclusion_no_se_autentica(tmp_path: pathlib.Path) -> None:
    """La huella commiteada debe resistir las listas ORIGINALES, no sólo la base."""
    _perfil(tmp_path)
    evidencia = _evidencia(tmp_path)
    evidencia["huella"] = stage_readiness.huella_de_captura(
        capturar_perfil(tmp_path),
        outputs_plugins=(*evidencia["outputs_plugins"], "Update.esm"),
        outputs_mods=evidencia["outputs_mods"],
    )
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.STALE


def test_split_de_grupo_explicito_generado_despues_no_invalida(tmp_path: pathlib.Path) -> None:
    """El nombre del grupo llega por parámetro explícito, nunca inferido de cwd."""
    _perfil(tmp_path)
    evidencia = _evidencia(tmp_path)
    (tmp_path / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*Requiem Patch.esp\n*Requiem Patch_2.esp\n")
    (tmp_path / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\nRequiem Patch.esp\nRequiem Patch_2.esp\n")
    assert (
        evaluar_frescura_de_informe(evidencia, perfil=tmp_path, grupos_synthesis=("Requiem Patch",))
        is StageReadinessState.COMMITTED_FRESH
    )
    # Sin el parámetro explícito el plugin nuevo es un cambio real ⇒ fail-closed.
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.STALE


def test_informe_legado_sin_evidencia_es_missing(tmp_path: pathlib.Path) -> None:
    _perfil(tmp_path)
    assert evaluar_frescura_de_informe(None, perfil=tmp_path) is StageReadinessState.MISSING
    assert evaluar_frescura_de_informe({}, perfil=tmp_path) is StageReadinessState.STALE


@pytest.mark.parametrize(
    "mutacion",
    [
        lambda e: e.update(esquema="skyclaw/dag/perfil/v0"),
        lambda e: e.update(huella="0" * 64),
        lambda e: e.update(huella_base="0" * 64),
        lambda e: e.update(captura={**e["captura"], "plugins.txt": base64.b64encode(b"*Otro.esp\n").decode()}),
        lambda e: e.update(outputs_plugins="Synthesis.esp"),
        lambda e: e.update(outputs_mods=[1, 2]),
        lambda e: e.pop("captura"),
    ],
)
def test_evidencia_invalida_es_stale(tmp_path: pathlib.Path, mutacion: Any) -> None:
    _perfil(tmp_path)
    evidencia = _evidencia(tmp_path)
    mutacion(evidencia)
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.STALE


def test_error_interno_se_registra_y_devuelve_stale(tmp_path: pathlib.Path, caplog: Any, monkeypatch: Any) -> None:
    _perfil(tmp_path)
    evidencia = _evidencia(tmp_path)

    def fallar(*_args: Any, **_kwargs: Any) -> Any:
        raise ValueError("captura corrupta")

    monkeypatch.setattr(stage_readiness, "capturar_perfil", fallar)
    with caplog.at_level(logging.WARNING):
        assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.STALE
    assert any("captura corrupta" in registro.getMessage() for registro in caplog.records)


def test_no_relee_modlist_del_disco_tras_capturar(tmp_path: pathlib.Path, monkeypatch: Any) -> None:
    """Cero TOCTOU: los mods salen de los bytes capturados, no de ``read_enabled_mods``."""
    import sky_claw.local.mo2.vfs_attestation as vfs

    _perfil(tmp_path)
    evidencia = _evidencia(tmp_path)

    def prohibido(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("read_enabled_mods no debe releer el disco")

    monkeypatch.setattr(vfs, "read_enabled_mods", prohibido)
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is (StageReadinessState.COMMITTED_FRESH)


def test_captura_cambiada_entre_lecturas_es_stale(tmp_path: pathlib.Path, monkeypatch: Any) -> None:
    _perfil(tmp_path)
    evidencia = _evidencia(tmp_path)
    real = stage_readiness.capturar_perfil
    llamadas = 0

    def inyectar(ruta: pathlib.Path) -> dict[str, bytes | None]:
        nonlocal llamadas
        llamadas += 1
        if llamadas == 2:
            (ruta / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*Tercero.esp\n")
        return real(ruta)

    monkeypatch.setattr(stage_readiness, "capturar_perfil", inyectar)
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.STALE


def _journal_vigente(evidencia: dict[str, Any] | None) -> AsyncMock:
    journal = AsyncMock()
    informe = MagicMock(
        metadata={
            "kind": FLIGHT_REPORT_KIND,
            "transaction_status": TX_STATUS_COMMITTED,
            "ritual_id": "loot-sort-7",
            "evidencia_frescura": evidencia,
        },
        transaction_id=7,
    )
    manifiesto = MagicMock(metadata={"ritual_id": "loot-sort-7", "tool": "LOOT"})

    async def _ultima(agent_id: str, statuses: Any = None, *, bajo_raiz: Any = None, excluir_kind: Any = None) -> Any:
        return manifiesto if excluir_kind == FLIGHT_REPORT_KIND else informe

    journal.get_last_operation.side_effect = _ultima
    return journal


@pytest.mark.asyncio
async def test_guard_etapa5_exige_vigente_y_frescura(tmp_path: pathlib.Path) -> None:
    _perfil(tmp_path)
    evidencia = _evidencia(tmp_path)
    veredicto = await evaluar_guard_etapa5(
        journal=_journal_vigente(evidencia),
        agent_id="loot-sorting-service",
        raiz=tmp_path,
        perfil=tmp_path,
    )
    assert veredicto.estado is StageReadinessState.COMMITTED_FRESH
    assert veredicto.tx_id == 7


@pytest.mark.asyncio
async def test_guard_etapa5_rechaza_informe_legado_commiteado_de_misma_tx(tmp_path: pathlib.Path) -> None:
    """Un ``FlightReport`` COMMITTED de la MISMA TX pero sin huella NO libera la etapa."""
    _perfil(tmp_path)
    veredicto = await evaluar_guard_etapa5(
        journal=_journal_vigente(None),
        agent_id="loot-sorting-service",
        raiz=tmp_path,
        perfil=tmp_path,
    )
    assert veredicto.estado is StageReadinessState.MISSING


@pytest.mark.asyncio
async def test_guard_etapa5_rechaza_informe_de_otra_tx(tmp_path: pathlib.Path) -> None:
    _perfil(tmp_path)
    journal = _journal_vigente(_evidencia(tmp_path))

    async def _ultima(agent_id: str, statuses: Any = None, *, bajo_raiz: Any = None, excluir_kind: Any = None) -> Any:
        return MagicMock(metadata={"ritual_id": "loot-sort-99", "tool": "LOOT"})

    journal.get_last_operation.side_effect = _ultima
    veredicto = await evaluar_guard_etapa5(
        journal=journal, agent_id="loot-sorting-service", raiz=tmp_path, perfil=tmp_path
    )
    assert veredicto.estado is StageReadinessState.MISSING


# ---------------------------------------------------------------------------
# Patrón doble etapa (§11.1): (a) pre-lock SOLO LECTURA, (b) re-evaluación
# autoritativa bajo el lock, antes de begin_transaction / snapshots / clon /
# spawn. Ambos invocan el MISMO helper; acá se prueban las dos superficies.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_guard_prelock_de_solo_lectura_no_crea_artefactos(tmp_path: pathlib.Path) -> None:
    """La denegación pre-lock no crea DBs, directorios, lockfiles ni snapshots."""
    from sky_claw.local.tools.grass_cache_service import GrassCacheService
    from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService

    journal = AsyncMock()
    journal.get_last_operation.return_value = None
    perfil = tmp_path / "mo2" / "profiles" / "P"
    antes = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")}

    wrye = WryeBashPipelineService(path_resolver=MagicMock(), journal=journal)
    assert await wrye._stage_guard(profile="P") is not None
    grass = GrassCacheService(lock_manager=MagicMock(), snapshot_manager=MagicMock(), journal=journal)
    assert await grass._stage_guard(force=False, perfil=perfil) is not None

    despues = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")}
    assert despues == antes, f"el pre-lock creó artefactos: {despues - antes}"


@pytest.mark.asyncio
async def test_guard_5_a_8_reevalua_bajo_lock_y_bloquea_toctou(tmp_path: pathlib.Path, monkeypatch: Any) -> None:
    """Si LOOT se desactualiza ENTRE la consulta pre-lock y el lock, el ritual corta."""
    from sky_claw.local.tools import grass_cache_service as modulo
    from tests.test_grass_cache_service import _PAYLOAD, _journal_con_loot_completado, _servicio

    service, colab = _servicio(tmp_path, journal=_journal_con_loot_completado())
    llamadas: list[int] = []

    async def cambiante(**_kwargs: Any) -> Any:
        llamadas.append(1)
        estado = StageReadinessState.COMMITTED_FRESH if len(llamadas) == 1 else StageReadinessState.STALE
        return stage_readiness.VeredictoEtapa5(estado, "cambio de perfil bajo lock", 77)

    monkeypatch.setattr(modulo, "evaluar_guard_etapa5", cambiante)
    resultado = await service.generate(_PAYLOAD)

    assert len(llamadas) == 2, "la etapa (b) no re-evaluó bajo el lock"
    assert resultado["success"] is False
    assert "Guard Stage 5→8" in resultado["message"]
    colab["profile_manager"].create_clone_profile.assert_not_awaited()
    colab["runner_factory"].assert_not_called()
    service._journal.begin_transaction.assert_not_awaited()


@pytest.mark.asyncio
async def test_guard_5_a_6_reevalua_en_el_punto_unico_y_bloquea_toctou(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """5→6: UN solo guard en el punto único de enrutado, antes de delegar.

    ADR 0016 describe este camino como de SOLO LECTURA (sin lock distribuido ni
    TX). No hay preflight ni adquisición de lock entre una consulta y otra, así
    que dos `_stage_guard` seguidos sólo abrían el journal dos veces sin valor
    anti-TOCTOU. El bloqueo debe ocurrir en esa única invocación.
    """
    from sky_claw.local.tools import wrye_bash_service as modulo

    journal = AsyncMock()
    journal.get_last_operation.return_value = None
    resolver = MagicMock()
    resolver.get_mo2_instance_data_root.return_value = tmp_path
    resolver.get_skyrim_path.return_value = tmp_path / "Skyrim"
    servicio = modulo.WryeBashPipelineService(path_resolver=resolver, journal=journal)
    monkeypatch.setattr(modulo.WryeBashPipelineService, "_ensure_preflight", lambda self, **kwargs: None)
    preparar = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(servicio, "preparar_etapa_asistida", preparar)

    llamadas: list[int] = []

    async def permitir(**_kwargs: Any) -> Any:
        llamadas.append(1)
        return stage_readiness.VeredictoEtapa5(StageReadinessState.COMMITTED_FRESH, "fresco", 77)

    monkeypatch.setattr(modulo, "evaluar_guard_etapa5", permitir)
    resultado = await servicio.ejecutar_fase_asistida(profile="P")
    assert resultado["success"] is True
    assert len(llamadas) == 1, "dos consultas seguidas sin lock no aportan anti-TOCTOU"
    preparar.assert_awaited_once()

    # El MISMO punto único también bloquea antes de delegar cuando la evidencia
    # no está fresca (fail-closed), sin necesidad de una segunda invocación.
    llamadas.clear()
    preparar.reset_mock()

    async def denegar(**_kwargs: Any) -> Any:
        llamadas.append(1)
        return stage_readiness.VeredictoEtapa5(StageReadinessState.STALE, "perfil desactualizado", 77)

    monkeypatch.setattr(modulo, "evaluar_guard_etapa5", denegar)
    bloqueado = await servicio.ejecutar_fase_asistida(profile="P")
    assert len(llamadas) == 1
    assert bloqueado["reason"] == "EtapaPreviaFaltante"
    preparar.assert_not_awaited()


# ---------------------------------------------------------------------------
# M1 (auditoría #1183): las salidas de DynDOLOD se excluyen por NOMBRE EXACTO.
# Un patrón por prefijo (``DynDOLOD*``) excluía también plugins de TERCEROS que
# LOOT sí ordena, y moverlos después del sort devolvía ``COMMITTED_FRESH``.
# ---------------------------------------------------------------------------


def test_las_salidas_de_dyndolod_son_exactamente_las_de_la_guia() -> None:
    """Fuente única: la exclusión de DynDOLOD es la lista de ``dyndolod_guia``, sin patrones."""
    from sky_claw.local.tools.dyndolod_guia import PLUGINS_DE_SALIDA_DE_DYNDOLOD

    dyndolod = {n.casefold() for n in OUTPUTS_PLUGINS_POSTERIORES if n.casefold().startswith(("dyndolod", "occlusion"))}
    assert dyndolod == {n.casefold() for n in PLUGINS_DE_SALIDA_DE_DYNDOLOD}
    # Ningún patrón por prefijo sobrevive en el módulo: la clase se cierra por construcción.
    assert not [v for v in vars(stage_readiness).values() if isinstance(v, re.Pattern) and "DynDOLOD" in v.pattern]


@pytest.mark.parametrize(
    "plugin_de_terceros",
    ["DynDOLOD Seasons Patch.esp", "DynDOLOD_3.esp", "DynDOLODFix.esm", "Occlusion Fix.esp"],
)
def test_mover_un_plugin_de_terceros_con_nombre_dyndolod_es_stale(
    tmp_path: pathlib.Path, plugin_de_terceros: str
) -> None:
    _perfil(tmp_path)
    nombre = plugin_de_terceros.encode()
    (tmp_path / "plugins.txt").write_bytes(b"*Skyrim.esm\n*A.esp\n*" + nombre + b"\n*Update.esm\n")
    (tmp_path / "loadorder.txt").write_bytes(b"Skyrim.esm\nA.esp\n" + nombre + b"\nUpdate.esm\n")
    evidencia = _evidencia(tmp_path)
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.COMMITTED_FRESH

    # El usuario lo adelanta DESPUÉS del sort: el load order cambió de verdad.
    (tmp_path / "plugins.txt").write_bytes(b"*Skyrim.esm\n*" + nombre + b"\n*A.esp\n*Update.esm\n")
    (tmp_path / "loadorder.txt").write_bytes(b"Skyrim.esm\n" + nombre + b"\nA.esp\nUpdate.esm\n")
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.STALE


def test_habilitar_un_plugin_de_terceros_con_nombre_dyndolod_es_stale(tmp_path: pathlib.Path) -> None:
    _perfil(tmp_path)
    evidencia = _evidencia(tmp_path)
    (tmp_path / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*DynDOLOD Seasons Patch.esp\n")
    (tmp_path / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\nDynDOLOD Seasons Patch.esp\n")
    assert evaluar_frescura_de_informe(evidencia, perfil=tmp_path) is StageReadinessState.STALE


# ---------------------------------------------------------------------------
# Grupos propios de Synthesis (CodeRabbit #1183): el guard compartido 5→6/5→8
# descubre los grupos del perfil de Synthesis configurado, igual que la etapa 9.
# ---------------------------------------------------------------------------


def _settings_de_synthesis(ruta: pathlib.Path, *grupos: str) -> pathlib.Path:
    import json

    ruta.write_text(
        json.dumps(
            {
                "Version": 2,
                "Profiles": [
                    {
                        "Nickname": "Default",
                        "Groups": [
                            {"Name": grupo, "On": True, "Patchers": [{"ID": f"p{i}", "On": True}]}
                            for i, grupo in enumerate(grupos)
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return ruta


async def _guard(perfil: pathlib.Path, evidencia: dict[str, Any]) -> StageReadinessState:
    veredicto = await evaluar_guard_etapa5(
        journal=_journal_vigente(evidencia),
        agent_id="loot-sorting-service",
        raiz=perfil,
        perfil=perfil,
    )
    return veredicto.estado


@pytest.mark.asyncio
async def test_guard_compartido_ignora_las_salidas_de_un_grupo_propio_de_synthesis(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """Un grupo ``Gameplay`` genera ``Gameplay.esp``/``Gameplay_2.esp`` DESPUÉS de LOOT: no es un cambio real."""
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER", raising=False)
    monkeypatch.setenv(
        "SYNTHESIS_PIPELINE_SETTINGS", str(_settings_de_synthesis(tmp_path / "PipelineSettings.json", "Gameplay"))
    )
    perfil = tmp_path / "profiles" / "Default"
    _perfil(perfil)
    evidencia = _evidencia(perfil)
    (perfil / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*Gameplay.esp\n*Gameplay_2.esp\n")
    (perfil / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\nGameplay.esp\nGameplay_2.esp\n")
    assert await _guard(perfil, evidencia) is StageReadinessState.COMMITTED_FRESH


@pytest.mark.asyncio
async def test_con_grupo_propio_un_plugin_ajeno_nuevo_sigue_siendo_stale(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER", raising=False)
    monkeypatch.setenv(
        "SYNTHESIS_PIPELINE_SETTINGS", str(_settings_de_synthesis(tmp_path / "PipelineSettings.json", "Gameplay"))
    )
    perfil = tmp_path / "profiles" / "Default"
    _perfil(perfil)
    evidencia = _evidencia(perfil)
    (perfil / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*Gameplay.esp\n*Mod Ajeno.esp\n")
    (perfil / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\nGameplay.esp\nMod Ajeno.esp\n")
    assert await _guard(perfil, evidencia) is StageReadinessState.STALE


@pytest.mark.asyncio
async def test_sin_settings_de_synthesis_un_grupo_desconocido_es_stale(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """Sin configuración no se adivinan grupos (ni por ``cwd``): sólo la familia ``Synthesis`` es canónica."""
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER", raising=False)
    monkeypatch.delenv("SYNTHESIS_PIPELINE_SETTINGS", raising=False)
    _settings_de_synthesis(tmp_path / "PipelineSettings.json", "Gameplay")
    monkeypatch.chdir(tmp_path)
    perfil = tmp_path / "profiles" / "Default"
    _perfil(perfil)
    evidencia = _evidencia(perfil)
    (perfil / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n*Gameplay.esp\n")
    (perfil / "loadorder.txt").write_bytes(b"Skyrim.esm\nUpdate.esm\nGameplay.esp\n")
    assert await _guard(perfil, evidencia) is StageReadinessState.STALE
