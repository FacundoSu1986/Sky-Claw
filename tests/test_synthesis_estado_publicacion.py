"""Un parche generado que MO2 no puede cargar deja pendiente la etapa en las dos superficies."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent.tools.synthesis_tools import GestorDeTrabajosDeSynthesis, _estado_serializado, synthesis_status
from sky_claw.app.gui.controllers.ritual_runner import summarize_ritual_result
from sky_claw.app.orchestrator.tool_strategies.execute_synthesis import ExecuteSynthesisPipelineStrategy
from sky_claw.local.tools.stage_readiness import capturar_perfil
from sky_claw.local.tools.synthesis_recibo import guardar_recibos_synthesis
from tests.test_brokered_synthesis import _escenario_mo2
from tests.test_execute_synthesis_flight_report import _fake_clone, _FlowFake
from tests.test_synthesis_promocion_administrada import _ESP_VALIDO


@pytest.mark.parametrize("backend", ["brokered", "standalone"])
@pytest.mark.parametrize(
    "caso", ["listo", "inactivo", "incomprobable", "alterado", "sin_esp", "sin_recibo", "grupo_faltante"]
)
async def test_estado_posterior_a_publicar_en_ambas_superficies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str, caso: str
):
    rutas = _escenario_mo2(tmp_path)
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(rutas["settings"]))
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER", raising=False)
    perfil = rutas["plugins"].parent
    raiz = rutas["output"] if backend == "brokered" else rutas["mo2"] / "overwrite"
    raiz.mkdir(exist_ok=True)
    esp = raiz / "Synthesis.esp"
    esp.write_bytes(_ESP_VALIDO)
    if caso == "grupo_faltante":
        settings = json.loads(rutas["settings"].read_bytes())
        grupos = settings["Profiles"][0]["Groups"]
        segundo = json.loads(json.dumps(grupos[0]))
        segundo["Name"] = "OtroGrupo"
        segundo["Patchers"][0].update(ID="parche-dos", Nickname="Dos")
        grupos.append(segundo)
        rutas["settings"].write_text(json.dumps(settings), encoding="utf-8")
    if backend == "brokered":
        (perfil / "modlist.txt").write_bytes(b"+Sky-Claw Synthesis Output\n+CanaryMod\n")
    orden = rutas["plugins"].read_bytes()
    rutas["plugins"].write_bytes(orden + (b"" if caso == "inactivo" else b"*") + b"Synthesis.esp\n")
    if caso != "sin_recibo":
        guardar_recibos_synthesis(
            (esp,),
            perfil,
            capturar_perfil(perfil),
            "Default",
            hashlib.sha256(rutas["settings"].read_bytes()).hexdigest(),
            ("Synthesis", "OtroGrupo") if caso == "grupo_faltante" else ("Synthesis",),
        )
    if caso == "incomprobable":
        (perfil / "modlist.txt").unlink()
    elif caso == "sin_esp":
        esp.unlink()
    elif caso == "alterado":
        esp.write_bytes(_ESP_VALIDO + b"cambiado")

    servicio = MagicMock()
    servicio.execute_pipeline = AsyncMock(return_value={"success": True, "message": "", "output_esps": [str(esp)]})
    estrategia = ExecuteSynthesisPipelineStrategy(
        flow_provider=lambda: _FlowFake(_fake_clone(tmp_path), promoted=True),
        service_factory=lambda _o, _j: servicio,
        real_journal_provider=MagicMock(),
        synthesis_backend=backend,
        raices_mo2_provider=lambda: SimpleNamespace(data_root=rutas["mo2"], mods_dir=rutas["mods"]),
        profile_getter=lambda: "Default",
        game_path_provider=lambda: rutas["game"],
    )
    estrategia._emit_flight_report = AsyncMock()
    avisar = AsyncMock()
    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: estrategia.execute, notificar=avisar)
    respuesta = gestor.iniciar(parametros={})
    assert respuesta["success"] and respuesta["estado"] == "en_curso"
    await gestor.actual.tarea
    trabajo = json.loads(await synthesis_status(gestor))["trabajo"]
    resultado = trabajo["resultado"]
    assert resultado["build_success"] is True
    mensaje, clase = summarize_ritual_result("synthesis", resultado)
    aviso = avisar.await_args.args[0]
    assert resultado["perfil_listo"] is (caso == "listo")
    if caso == "listo":
        assert resultado["success"] is True
        assert trabajo["estado"] == "exitoso"
        assert clase == "positive" and "✅" in aviso
        assert "perfil" in aviso.lower()
        return
    assert resultado["success"] is False
    assert trabajo["estado"] == "pendiente_activacion"
    assert resultado["pendiente"] is True and resultado["reason"] == "Stage7ActivacionPendiente"
    assert "✅" not in aviso and "⚠" in aviso and "gener" in aviso.lower()
    assert clase == "warning" and "gener" in mensaje.lower()
    if caso == "grupo_faltante":
        assert "OtroGrupo.esp" in mensaje
    else:
        assert "Synthesis.esp" in mensaje or "modlist" in mensaje
    assert json.loads(_estado_serializado(gestor.actual, limite=250))["trabajo"]["resultado"]["perfil_listo"] is False
    if caso == "inactivo":
        assert resultado["activacion"]["plugins_inactivos"] == ["Synthesis.esp"]
        if backend == "standalone":
            assert "Sky-Claw Synthesis Output" not in mensaje


async def test_el_aviso_de_denegacion_nombra_el_cortacircuitos_sin_inventar_un_error_del_cli():
    entrada = AsyncMock(
        return_value={"status": "error", "reason": "CircuitBreakerTripped", "details": "Loop detectado"}
    )
    avisar = AsyncMock()
    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: entrada, notificar=avisar)
    gestor.iniciar(parametros={})
    await gestor.actual.tarea
    trabajo = json.loads(await synthesis_status(gestor))["trabajo"]
    assert trabajo["estado"] == "fallido" and trabajo["resultado"]["success"] is False
    assert trabajo["resultado"]["reason"] == "CircuitBreakerTripped"
    assert "bucle" in avisar.await_args.args[0].lower()


async def test_exito_del_dispatcher_sin_confirmacion_de_activacion_no_marca_listo():
    entrada = AsyncMock(return_value={"success": True, "message": "", "output_esps": ["Synthesis.esp"]})
    avisar = AsyncMock()
    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: entrada, notificar=avisar)
    gestor.iniciar(parametros={})
    await gestor.actual.tarea
    assert gestor.actual.estado == "pendiente_activacion"
    assert "✅" not in avisar.await_args.args[0]
