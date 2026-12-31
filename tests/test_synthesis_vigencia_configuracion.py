"""La publicación y el control de DynDOLOD deben comprobar la configuración efectiva de Synthesis."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.core.event_bus import CoreEventBus
from sky_claw.app.core.path_resolver import RaicesDeInstanciaMO2
from sky_claw.app.db.journal import OperationJournal
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.local.tools.stage_readiness import StageReadinessState
from sky_claw.local.tools.synthesis_service import SynthesisPipelineService
from tests.test_brokered_synthesis import (
    _escenario_mo2,
    _PreparadorFalso,
    _resolver_para_servicio,
    _sembrar_etapa6_synthesis,
)
from tests.test_etapas_previas_lods import _resolver, _servicio
from tests.test_synthesis_cableado_productivo import _strategy
from tests.test_synthesis_promocion_administrada import _ESP_VALIDO, _SALIDA_OK, _BrokerConCli


@pytest.fixture
def rutas(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNTHESIS_PIPELINE_SETTINGS", raising=False)
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER", raising=False)
    rutas = _escenario_mo2(tmp_path)
    _sembrar_etapa6_synthesis(rutas)
    plugins = rutas["plugins"]
    plugins.with_name("modlist.txt").write_bytes(b"+Sky-Claw Synthesis Output\n+CanaryMod\n")
    plugins.write_bytes(plugins.read_bytes() + b"*Synthesis.esp\n")
    return rutas


async def _publicar(tmp_path, rutas, *, lods=None, **configuracion):
    """La estrategia ejecuta el servicio y el worker reales con un CLI de prueba."""

    async def cli(args, **_kwargs):
        destino = Path(args[args.index("--OutputDirectory") + 1])
        (destino / "Synthesis.esp").write_bytes(_ESP_VALIDO)
        return _SALIDA_OK, b"", 0

    locks = DistributedLockManager(tmp_path / "locks.db", default_ttl=10.0, max_retries=1)
    snapshots = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots")
    eventos = CoreEventBus()

    def fabrica(output_path, journal):
        return SynthesisPipelineService(
            lock_manager=locks,
            snapshot_manager=snapshots,
            journal=journal,
            path_resolver=_resolver_para_servicio(rutas),
            event_bus=eventos,
            output_path=output_path,
            vfs_broker=_BrokerConCli(rutas, cli),
            instance_id="portable-main",
            synthesis_backend="brokered",
            preparador_fase1=_PreparadorFalso(rutas["mo2"] / "fase1"),
            **configuracion,
        )

    await snapshots.initialize()
    await locks.initialize()
    await eventos.start()
    try:
        async with OperationJournal(db_path=tmp_path / "journal.db") as journal:
            estrategia = _strategy(
                "brokered",
                service_factory=fabrica,
                real_journal_provider=lambda: journal,
                raices_mo2_provider=lambda: RaicesDeInstanciaMO2(rutas["mo2"], rutas["mo2"], rutas["mods"]),
                game_path_provider=lambda: rutas["game"],
                registrar_publicacion=lods.registrar_publicacion_synthesis if lods else None,
            )
            resultado = await estrategia.execute({"patcher_ids": ["PatcherA"]})
    finally:
        await eventos.stop()
        await locks.close()
    assert resultado.get("build_success") is True, resultado
    return resultado


def _lods(rutas):
    resolver = _resolver(rutas["mo2"])
    resolver.get_skyrim_path.return_value = rutas["game"]
    return _servicio(resolver)


def _asignar_perfil_propio(settings):
    # El perfil de MO2 sigue siendo Default. No puede sustituir al que seleccionó el servicio.
    config = json.loads(settings.read_bytes())
    config["Profiles"][0]["Nickname"] = "Perfil de prueba"
    settings.write_text(json.dumps(config), encoding="utf-8")


def _cambiar_patcher(settings):
    # El grupo y el perfil siguen siendo válidos. Sólo la huella de la configuración puede delatar el cambio.
    config = json.loads(settings.read_bytes())
    config["Profiles"][0]["Groups"][0]["Patchers"][0]["Nickname"] = "OtroPatcher"
    settings.write_text(json.dumps(config), encoding="utf-8")


@pytest.mark.parametrize("origen", ["predeterminado", "constructor"])
async def test_dyndolod_no_acredita_ajustes_modificados_sin_variable_de_entorno(tmp_path, rutas, monkeypatch, origen):
    settings = rutas["settings"]
    opciones = {}
    if origen == "predeterminado":
        monkeypatch.chdir(settings.parent)
    else:
        opciones["synthesis_settings_path"] = settings
    sesion = _lods(rutas)
    resultado = await _publicar(tmp_path, rutas, lods=sesion, **opciones)
    assert resultado["perfil_listo"] is True, resultado
    assert sesion.verificar_etapas_previas().estados["7"] is StageReadinessState.COMMITTED_FRESH

    # Control positivo con una fuente explícita e independiente del recibo.
    with monkeypatch.context() as entorno:
        entorno.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(settings))
        previa = _lods(rutas).verificar_etapas_previas()
        assert previa.estados["7"] is StageReadinessState.COMMITTED_FRESH, previa.faltantes

    # La etapa 9 puede arrancar desde otro directorio con una copia idéntica a la original.
    # Esa copia no acredita los ajustes que usó efectivamente la corrida.
    otro = tmp_path / "otro"
    otro.mkdir()
    (otro / settings.name).write_bytes(settings.read_bytes())
    monkeypatch.chdir(otro)
    assert sesion.verificar_etapas_previas().estados["7"] is StageReadinessState.COMMITTED_FRESH
    _cambiar_patcher(settings)
    posterior = sesion.verificar_etapas_previas()
    assert posterior.estados["6"] is StageReadinessState.COMMITTED_FRESH, posterior.faltantes
    assert "7" in posterior.dependencias_bloqueantes(), posterior
    assert any("Cambió PipelineSettings.json" in motivo for motivo in posterior.faltantes)
    # Sin dato de sesión ni configuración explícita tampoco se puede acreditar la vigencia.
    reinicio = _lods(rutas)
    assert "7" in reinicio.verificar_etapas_previas().dependencias_bloqueantes()
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(otro / settings.name))
    assert "7" in reinicio.verificar_etapas_previas().dependencias_bloqueantes()


async def test_el_identificador_con_espacios_se_normaliza_al_publicar_y_al_verificar(tmp_path, rutas, monkeypatch):
    _asignar_perfil_propio(rutas["settings"])
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(rutas["settings"]))
    monkeypatch.setenv("SYNTHESIS_PROFILE_IDENTIFIER", "  Perfil de prueba  ")

    resultado = await _publicar(tmp_path, rutas)
    previa = _lods(rutas).verificar_etapas_previas()

    assert resultado["perfil_listo"] is True, resultado
    assert previa.estados["7"] is StageReadinessState.COMMITTED_FRESH, previa.faltantes


async def test_la_activacion_respeta_el_perfil_y_los_ajustes_del_constructor(tmp_path, rutas, monkeypatch):
    ajeno = tmp_path / "otro.json"
    ajeno.write_bytes(rutas["settings"].read_bytes())
    _cambiar_patcher(ajeno)
    _asignar_perfil_propio(rutas["settings"])
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(ajeno))
    monkeypatch.setenv("SYNTHESIS_PROFILE_IDENTIFIER", "Default")

    sesion = _lods(rutas)
    resultado = await _publicar(
        tmp_path,
        rutas,
        lods=sesion,
        synthesis_settings_path=rutas["settings"],
        synthesis_profile_identifier="Perfil de prueba",
    )

    assert resultado["perfil_listo"] is True, resultado
    previa = sesion.verificar_etapas_previas()
    assert previa.estados["7"] is StageReadinessState.COMMITTED_FRESH, previa.faltantes
    _cambiar_patcher(rutas["settings"])
    assert "7" in sesion.verificar_etapas_previas().dependencias_bloqueantes()


async def test_los_cambios_explicitos_del_entorno_se_verifican_en_la_sesion(tmp_path, rutas, monkeypatch):
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(rutas["settings"]))
    sesion = _lods(rutas)
    resultado = await _publicar(tmp_path, rutas, lods=sesion)
    assert resultado["perfil_listo"] is True, resultado
    # La generación rechaza un identificador explícitamente vacío. El control debe hacer lo mismo.
    for identificador in ("Otro perfil", "", "   "):
        monkeypatch.setenv("SYNTHESIS_PROFILE_IDENTIFIER", identificador)
        assert "7" in sesion.verificar_etapas_previas().dependencias_bloqueantes()
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER")
    assert sesion.verificar_etapas_previas().estados["7"] is StageReadinessState.COMMITTED_FRESH
    monkeypatch.setenv("SYNTHESIS_PROFILE_IDENTIFIER", "  Default  ")
    assert sesion.verificar_etapas_previas().estados["7"] is StageReadinessState.COMMITTED_FRESH
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(tmp_path / "ausente.json"))
    assert "7" in sesion.verificar_etapas_previas().dependencias_bloqueantes()


@pytest.mark.parametrize("promovido", [True, False])
@pytest.mark.parametrize("cancelar_informe", [True, False])
async def test_standalone_solo_transfiere_los_ajustes_despues_de_promover(tmp_path, rutas, promovido, cancelar_informe):

    from sky_claw.local.tools.synthesis_configuracion import PerfilDeSynthesis
    from tests.test_execute_synthesis_flight_report import _fake_clone, _FlowFake

    sesion = _lods(rutas)
    servicio = MagicMock()
    servicio.perfil_ejecutado = PerfilDeSynthesis("Default", "Default", rutas["settings"])
    servicio.execute_pipeline = AsyncMock(return_value={"success": True, "output_esps": ["Synthesis.esp"]})
    registrar = MagicMock(wraps=sesion.registrar_publicacion_synthesis)
    estrategia = _strategy(
        "standalone",
        flow_provider=lambda: _FlowFake(_fake_clone(tmp_path), promoted=promovido),
        service_factory=lambda _o, _j: servicio,
        registrar_publicacion=registrar,
        raices_mo2_provider=lambda: RaicesDeInstanciaMO2(rutas["mo2"], rutas["mo2"], rutas["mods"]),
    )
    estrategia._emit_flight_report = AsyncMock(side_effect=asyncio.CancelledError if cancelar_informe else None)
    if cancelar_informe:
        with pytest.raises(asyncio.CancelledError):
            await estrategia.execute({"patcher_ids": ["PatcherA"]})
    else:
        await estrategia.execute({"patcher_ids": ["PatcherA"]})
    if promovido:
        registrar.assert_called_once_with(servicio.perfil_ejecutado)
    else:
        registrar.assert_not_called()


async def test_cancelar_el_informe_conserva_la_configuracion_publicada(tmp_path, rutas, monkeypatch):
    from sky_claw.app.orchestrator.tool_strategies.execute_synthesis import ExecuteSynthesisPipelineStrategy

    sesion = _lods(rutas)
    informe = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(ExecuteSynthesisPipelineStrategy, "_emit_flight_report", informe)
    with pytest.raises(asyncio.CancelledError):
        await _publicar(tmp_path, rutas, lods=sesion, synthesis_settings_path=rutas["settings"])
    informe.assert_awaited_once()
    assert sesion.verificar_etapas_previas().estados["7"] is StageReadinessState.COMMITTED_FRESH
    assert "7" in _lods(rutas).verificar_etapas_previas().dependencias_bloqueantes()
    _cambiar_patcher(rutas["settings"])
    assert "7" in sesion.verificar_etapas_previas().dependencias_bloqueantes()


async def test_cancelar_el_evento_final_conserva_la_publicacion_confirmada(tmp_path, rutas, monkeypatch):
    sesion = _lods(rutas)
    publicar = CoreEventBus.publish
    inicio = asyncio.Event()

    async def detener(bus, evento):
        if evento.topic == "synthesis.pipeline.completed":
            assert evento.payload["success"]
            inicio.set()
            await asyncio.Event().wait()
        return await publicar(bus, evento)

    monkeypatch.setattr(CoreEventBus, "publish", detener)
    corrida = asyncio.create_task(_publicar(tmp_path, rutas, lods=sesion, synthesis_settings_path=rutas["settings"]))
    try:
        await asyncio.wait_for(inicio.wait(), 10)
    finally:
        corrida.cancel()
        with pytest.raises(asyncio.CancelledError):
            await corrida
    assert sesion.verificar_etapas_previas().estados["7"] is StageReadinessState.COMMITTED_FRESH
    _cambiar_patcher(rutas["settings"])
    assert "7" in sesion.verificar_etapas_previas().dependencias_bloqueantes()


@pytest.mark.parametrize(
    "caso", ["activo", "pendiente", "deriva", "sin_recibo", "pendiente_sin_recibo", "informe_cancelado"]
)
async def test_repeticion_identica_verifica_la_salida_real_sin_activar(rutas, caso):
    import hashlib

    from sky_claw.app.orchestrator.sandbox_promotion import SandboxPromotionFlow
    from sky_claw.local.mo2.profile_sandbox import ProfileSandbox
    from sky_claw.local.tools.stage_readiness import capturar_perfil
    from sky_claw.local.tools.synthesis_configuracion import PerfilDeSynthesis
    from sky_claw.local.tools.synthesis_recibo import guardar_recibos_synthesis

    mo2 = rutas["mo2"]
    perfil = rutas["plugins"].parent
    (perfil / "modlist.txt").write_bytes(b"+CanaryMod\n")
    if caso in ("pendiente", "pendiente_sin_recibo"):
        rutas["plugins"].write_bytes(rutas["plugins"].read_bytes().replace(b"*Synthesis.esp", b"Synthesis.esp"))
    captura = capturar_perfil(perfil)
    ajustes = PerfilDeSynthesis("Default", "Default", rutas["settings"])
    real = mo2 / "overwrite"
    real.mkdir(exist_ok=True)

    def generar(destino):
        esp = destino / "Synthesis.esp"
        esp.write_bytes(_ESP_VALIDO)
        guardar_recibos_synthesis(
            (esp,),
            perfil,
            captura,
            "Default",
            hashlib.sha256(rutas["settings"].read_bytes()).hexdigest(),
            ("Synthesis",),
            rutas["settings"],
        )
        return esp

    original = generar(real)
    historial = AsyncMock()
    historial.begin_transaction.return_value = 17

    def fabrica(destino, journal):
        async def repetir(**kwargs):
            tx = await journal.begin_transaction(description="synthesis_pipeline")
            esp = generar(destino)
            await journal.commit_transaction(tx)
            if caso == "deriva":
                original.write_bytes(b"modificado")
            if caso in ("sin_recibo", "pendiente_sin_recibo"):
                next(real.glob("*.json.mohidden")).unlink()
            return {"success": True, "output_esps": [str(esp)], "output_esp": str(esp)}

        return MagicMock(perfil_ejecutado=ajustes, execute_pipeline=AsyncMock(side_effect=repetir))

    sesion = _lods(rutas)
    registrar = MagicMock(wraps=sesion.registrar_publicacion_synthesis)
    estrategia = _strategy(
        "standalone",
        service_factory=fabrica,
        real_journal_provider=lambda: historial,
        registrar_publicacion=registrar,
        flow_provider=lambda: SandboxPromotionFlow(sandbox=ProfileSandbox(mo2_root=mo2), hitl_guard=MagicMock()),
        raices_mo2_provider=lambda: RaicesDeInstanciaMO2(mo2, mo2, rutas["mods"]),
        game_path_provider=lambda: rutas["game"],
    )
    estrategia._emit_flight_report = AsyncMock()
    if caso == "informe_cancelado":
        estrategia._emit_flight_report = AsyncMock(side_effect=asyncio.CancelledError)
        with pytest.raises(asyncio.CancelledError):
            await estrategia.execute({})
        registrar.assert_called_once_with(ajustes)
        return
    resultado = await estrategia.execute({})
    historial.mark_transaction_rolled_back.assert_awaited_once_with(17)
    historial.commit_transaction.assert_not_awaited()
    assert resultado["sandbox"]["decision"] == "empty_diff"
    assert resultado["sandbox"]["promoted"] is False
    assert capturar_perfil(perfil) == captura
    assert resultado["perfil_listo"] is (caso == "activo"), resultado
    assert resultado["success"] is (caso == "activo")
    if caso in ("deriva", "sin_recibo", "pendiente_sin_recibo"):
        registrar.assert_not_called()
    else:
        registrar.assert_called_once_with(ajustes)
        assert resultado["output_esps"] == [str(original)]
    if caso == "activo":
        assert sesion.verificar_etapas_previas().estados["7"] is StageReadinessState.COMMITTED_FRESH
    else:
        assert resultado["reason"] == "Stage7ActivacionPendiente"


async def test_cancelar_antes_de_confirmar_el_historial_no_registra_el_perfil(tmp_path, rutas, monkeypatch):
    sesion = _lods(rutas)
    registrar = MagicMock(wraps=sesion.registrar_publicacion_synthesis)
    monkeypatch.setattr(sesion, "registrar_publicacion_synthesis", registrar)
    confirmar = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr("sky_claw.local.tools.synthesis_service.commitear_o_avisar", confirmar)
    with pytest.raises(asyncio.CancelledError):
        await _publicar(tmp_path, rutas, lods=sesion, synthesis_settings_path=rutas["settings"])
    confirmar.assert_awaited_once()
    registrar.assert_not_called()
    assert "7" in sesion.verificar_etapas_previas().dependencias_bloqueantes()


async def test_cancelacion_tardia_no_reemplaza_el_perfil_del_lote_posterior(tmp_path):
    from sky_claw.local.tools.synthesis_configuracion import PerfilDeSynthesis

    esperando = asyncio.Event()
    anterior, nuevo = (PerfilDeSynthesis("Default", grupo, tmp_path / grupo) for grupo in ("Alpha", "Beta"))
    perfiles = iter([anterior, nuevo])
    journal = AsyncMock()
    journal.begin_transaction.side_effect = [1, 2]
    registrar = MagicMock()

    def fabrica(_destino, historial):
        servicio = MagicMock(perfil_ejecutado=next(perfiles))

        async def ejecutar():
            servicio.tx_publicada = await historial.begin_transaction()
            if servicio.tx_publicada == 1:
                esperando.set()
                await asyncio.Event().wait()
            return {"success": True}

        servicio.execute_pipeline = ejecutar
        return servicio

    estrategia = _strategy(
        "brokered", service_factory=fabrica, real_journal_provider=lambda: journal, registrar_publicacion=registrar
    )
    estrategia._emit_flight_report = AsyncMock()
    estrategia._inspeccionar_activacion = MagicMock(
        return_value={"disponible": True, "perfil_listo": True, "cambios_requeridos": []}
    )
    primera = asyncio.create_task(estrategia.execute({}))
    try:
        await asyncio.wait_for(esperando.wait(), 5)
        await estrategia.execute({})
    finally:
        primera.cancel()
        with pytest.raises(asyncio.CancelledError):
            await primera
    registrar.assert_called_once_with(nuevo)
