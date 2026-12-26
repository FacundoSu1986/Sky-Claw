"""Tests de las strategies de grass cache (PR-5): registro, gate HITL y adaptación.

- ``analyze_grass_prerequisites``: read-only, SIN gate (como preview_chain).
- ``generate_grass_cache``: destructiva — vive en ``DESTRUCTIVE_TOOL_PATTERNS``,
  el gate la deniega fail-closed sin ``HITLGuard``, y expone
  ``validate_for_approval``/``describe_for_approval`` para el prompt HITL.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.orchestrator.tool_strategies.analyze_grass_prerequisites import (
    AnalyzeGrassPrerequisitesStrategy,
)
from sky_claw.app.orchestrator.tool_strategies.base import (
    ApprovalPayloadDescriber,
    ApprovalPayloadValidator,
)
from sky_claw.app.orchestrator.tool_strategies.generate_grass_cache import (
    GenerateGrassCacheStrategy,
)
from sky_claw.app.orchestrator.tool_strategies.middleware import (
    DESTRUCTIVE_TOOL_PATTERNS,
    HitlGateMiddleware,
)
from tests._orchestration_dispatcher_dependencies import crear_dependencias_desde_doble

_PAYLOAD = {"worldspaces": ["Tamriel"], "conflicting_mods": ["ENB Helper"]}


def test_generate_esta_en_los_patrones_destructivos() -> None:
    assert GenerateGrassCacheStrategy.name in DESTRUCTIVE_TOOL_PATTERNS


def test_analyze_no_esta_en_los_patrones_destructivos() -> None:
    assert AnalyzeGrassPrerequisitesStrategy.name not in DESTRUCTIVE_TOOL_PATTERNS


def test_generate_implementa_las_capacidades_hitl() -> None:
    strategy = GenerateGrassCacheStrategy(service=AsyncMock())
    assert isinstance(strategy, ApprovalPayloadValidator)
    assert isinstance(strategy, ApprovalPayloadDescriber)


async def test_gate_deniega_generate_sin_guard_fail_closed() -> None:
    service = AsyncMock()
    strategy = GenerateGrassCacheStrategy(service=service)
    gate = HitlGateMiddleware()  # sin guard, sin allow_unattended

    resultado = await gate(strategy, _PAYLOAD, AsyncMock())

    assert resultado["status"] == "error"
    assert resultado["reason"] == "HITLGateUnavailable"
    service.generate.assert_not_awaited(), "rechazo HITL = cero mutaciones"


def test_validate_for_approval_rechaza_sin_worldspaces() -> None:
    strategy = GenerateGrassCacheStrategy(service=AsyncMock())

    with pytest.raises(Exception, match="worldspaces"):
        strategy.validate_for_approval({"worldspaces": []})


def test_describe_for_approval_es_operador_legible_y_sin_secretos() -> None:
    strategy = GenerateGrassCacheStrategy(service=AsyncMock())

    descripcion = strategy.describe_for_approval(
        {
            "worldspaces": ["Tamriel", "DLC2SolstheimWorld"],
            "conflicting_mods": ["ENB Helper"],
            "max_runtime_s": 7200,
            "force_stage_guard": True,
        }
    )

    assert "Tamriel" in descripcion
    assert "ENB Helper" in descripcion
    assert "force_stage_guard=True" in descripcion, "el intento de bypass debe ser visible al operador"
    assert "INERTE" in descripcion, "el prompt HITL debe aclarar que el guard NO se saltea"
    for prohibido in ("token", "password", "api_key"):
        assert prohibido not in descripcion.lower()


async def test_generate_execute_delega_al_servicio() -> None:
    service = AsyncMock()
    service.generate.return_value = {"success": True, "message": ""}
    strategy = GenerateGrassCacheStrategy(service=service)

    resultado = await strategy.execute(dict(_PAYLOAD))

    assert resultado == {"success": True, "message": ""}
    service.generate.assert_awaited_once_with(dict(_PAYLOAD))


async def test_analyze_execute_delega_al_servicio() -> None:
    service = AsyncMock()
    service.analyze_prerequisites.return_value = {"success": True, "message": "", "ready": True}
    strategy = AnalyzeGrassPrerequisitesStrategy(service=service)

    resultado = await strategy.execute({"plugins": ["Skyrim.esm"], "timeout": 1800})

    assert resultado["ready"] is True
    service.analyze_prerequisites.assert_awaited_once_with(["Skyrim.esm"], timeout=1800, conflicting_mods=[])


async def test_analyze_execute_reenvia_conflicting_mods() -> None:
    """``ready`` de la Fase A debe evaluar el mismo overlay que lanzará ``generate`` (clon sin esos mods)."""
    service = AsyncMock()
    service.analyze_prerequisites.return_value = {"success": True, "message": "", "ready": False}
    strategy = AnalyzeGrassPrerequisitesStrategy(service=service)

    await strategy.execute({"plugins": ["Skyrim.esm"], "conflicting_mods": ["No Grass In Objects"]})

    service.analyze_prerequisites.assert_awaited_once_with(
        ["Skyrim.esm"], timeout=None, conflicting_mods=["No Grass In Objects"]
    )


async def test_analyze_execute_payload_invalido_lanza() -> None:
    strategy = AnalyzeGrassPrerequisitesStrategy(service=AsyncMock())

    with pytest.raises(Exception, match="plugins"):
        await strategy.execute({"plugins": []})


def test_dispatcher_registra_generate_gateada_y_analyze_libre() -> None:
    # Espejo del harness de tests/test_hitl_destructive_gate.py.
    from unittest.mock import MagicMock

    from sky_claw.app.orchestrator.supervisor import SupervisorAgent
    from sky_claw.app.orchestrator.tool_dispatcher import build_orchestration_dispatcher

    sup = SupervisorAgent.__new__(SupervisorAgent)
    sup.scraper = MagicMock()
    sup.tools = MagicMock()
    sup.interface = MagicMock()
    sup._loot_service = MagicMock()
    sup._synthesis_service = MagicMock()
    sup._xedit_service = MagicMock()
    sup._dyndolod_service = MagicMock()
    sup._pandora_service = MagicMock()
    sup._grass_cache_service = MagicMock()
    sup.profile_name = "TestProfile"
    gate = HitlGateMiddleware(allow_unattended=True)

    dispatcher = build_orchestration_dispatcher(
        crear_dependencias_desde_doble(sup),
        hitl_gate=gate,
    )

    gated = {name for name, chain in dispatcher._middleware.items() if any(mw is gate for mw in chain)}
    assert GenerateGrassCacheStrategy.name in gated
    assert AnalyzeGrassPrerequisitesStrategy.name in dispatcher._middleware, "analyze debe registrarse (con wrapping)"
    assert AnalyzeGrassPrerequisitesStrategy.name not in gated


def test_describe_for_approval_hace_visible_el_modo() -> None:
    # El modo decide si el ritual puede BORRAR el caché: el operador tiene que
    # verlo en el prompt, igual que ve force_stage_guard (P0 SAFE CACHE).
    strategy = GenerateGrassCacheStrategy(service=AsyncMock())

    texto = strategy.describe_for_approval(_PAYLOAD)

    assert "mode='new'" in texto


def test_describe_for_approval_avisa_que_rebuild_borra() -> None:
    strategy = GenerateGrassCacheStrategy(service=AsyncMock())

    texto = strategy.describe_for_approval({**_PAYLOAD, "mode": "rebuild", "rebuild_approval": "REBUILD"})

    assert "mode='rebuild'" in texto
    assert "desde cero" in texto and "borra" in texto.lower()


def test_validate_for_approval_rechaza_rebuild_sin_aprobacion() -> None:
    # Un payload destructivo malformado no debe llegar a molestar al operador.
    strategy = GenerateGrassCacheStrategy(service=AsyncMock())

    with pytest.raises(ValueError, match="rebuild"):
        strategy.validate_for_approval({**_PAYLOAD, "mode": "rebuild"})


def test_describe_for_approval_avisa_que_el_respaldo_no_cubre_los_mods() -> None:
    # COBERTURA USVFS: si el operador reconoce el riesgo, el prompt lo dice con
    # todas las letras; el respaldo es de overwrite/Grass, no del overlay.
    strategy = GenerateGrassCacheStrategy(service=AsyncMock())

    texto = strategy.describe_for_approval(
        {**_PAYLOAD, "mode": "rebuild", "rebuild_approval": "REBUILD", "ack_usvfs_no_verificado": True}
    )

    assert "ack_usvfs_no_verificado=True" in texto
    assert "NO cubre" in texto and "mods habilitados" in texto


def test_describe_for_approval_advierte_cobertura_usvfs_en_new() -> None:
    # B5: NEW también escribe el flag vacío; el prompt no puede presentarlo
    # como inofensivo mientras la cobertura USVFS siga sin demostrar.
    strategy = GenerateGrassCacheStrategy(service=AsyncMock())

    texto = strategy.describe_for_approval(dict(_PAYLOAD))

    assert "NEW" in texto
    assert "cobertura USVFS" in texto


async def test_p1_execute_no_reinterpreta_el_veredicto() -> None:
    """C5: la strategy es un adaptador delgado. Los veredictos sobreviven intactos (D1)."""
    veredicto = {
        "success": True,
        "message": "",
        "outcome": "completed",
        "verdict": "completed_unverified",
        "certificado": False,
        "verdict_razones": ["fallos_de_celda_atribuibles"],
        "alcance_certificado": "ninguno",
        "evidencia": {"archivos_heredados": 0},
    }
    servicio = MagicMock()
    servicio.generate = AsyncMock(return_value=veredicto)
    strategy = GenerateGrassCacheStrategy(service=servicio)

    resultado = await strategy.execute({"worldspaces": ["Tamriel"], "ack_usvfs_no_verificado": True})

    assert resultado is veredicto
    assert resultado["certificado"] is False
    assert resultado["verdict"] == "completed_unverified"


def test_describe_for_approval_con_broker_es_honesto_y_sin_broker_advierte() -> None:
    # Con VFS Broker configurado y ack=False: no afirma que I-2 ya esté verificada; explica la exigencia previa al lanzamiento.
    servicio_broker = MagicMock()
    servicio_broker.tiene_vfs_broker = True
    strategy_broker = GenerateGrassCacheStrategy(service=servicio_broker)
    texto_broker = strategy_broker.describe_for_approval(dict(_PAYLOAD))
    assert "I-2" in texto_broker
    assert "exigirá" in texto_broker
    assert "ya verificada" not in texto_broker.lower()

    # REBUILD con broker y ack=False: mantiene aviso destructivo + nota honesta sobre verificación previa al lanzamiento.
    texto_rebuild_broker = strategy_broker.describe_for_approval(
        {**_PAYLOAD, "mode": "rebuild", "rebuild_approval": "REBUILD"}
    )
    assert "borra" in texto_rebuild_broker.lower()
    assert "I-2" in texto_rebuild_broker
    assert "exigirá" in texto_rebuild_broker
    assert "ya verificada" not in texto_rebuild_broker.lower()

    # Sin broker: mantiene el aviso explícito de cobertura USVFS sin demostrar.
    servicio_sin_broker = MagicMock()
    servicio_sin_broker.tiene_vfs_broker = False
    strategy_sin_broker = GenerateGrassCacheStrategy(service=servicio_sin_broker)
    texto_sin_broker = strategy_sin_broker.describe_for_approval(dict(_PAYLOAD))
    assert "cobertura USVFS sin demostrar" in texto_sin_broker

    # Con ack=True incluso con broker: mantiene el aviso de riesgo aceptado.
    texto_ack = strategy_broker.describe_for_approval({**_PAYLOAD, "ack_usvfs_no_verificado": True})
    assert "ack_usvfs_no_verificado=True" in texto_ack
    assert "NO cubre" in texto_ack

    # En REBUILD con broker: conserva siempre el aviso destructivo obligatorio.
    texto_rebuild = strategy_broker.describe_for_approval(
        {**_PAYLOAD, "mode": "rebuild", "rebuild_approval": "REBUILD"}
    )
    assert "desde cero" in texto_rebuild and "borra" in texto_rebuild.lower()
