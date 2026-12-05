"""Tests TDD para H-02: paridad visual en la GUI del resultado estructurado de LOOT."""

from __future__ import annotations

import pathlib
from typing import Any

from sky_claw.app.agent.tools.system_tools import _CLAVES_DEL_SERVICIO
from sky_claw.app.gui.controllers.loot_resultado import (
    CLAVES_ESTRUCTURADAS_LOOT,
    extraer_resumen_loot,
    resolve_loot_resultado,
)
from sky_claw.app.gui.controllers.ritual_runner import (
    clear_ritual_result_owned,
    publicar_resultado_de_ritual,
)
from sky_claw.app.gui.state.reactive_store import ReactiveStore


def test_ancla_paridad_claves_gui_vs_agente_loot() -> None:
    """Enumera: la GUI debe cubrir exactamente las mismas claves estructuradas que la tool del agente."""
    assert frozenset(_CLAVES_DEL_SERVICIO) == CLAVES_ESTRUCTURADAS_LOOT


def test_resumen_loot_r0_r1_changed_con_masterlist_y_verificacion() -> None:
    resultado: dict[str, Any] = {
        "success": True,
        "outcome": "changed",
        "outcome_detail": "LOOT aplicó un load order distinto.",
        "rolled_back": False,
        "rollback_vetoed": False,
        "masterlist": {
            "acciones": {"prelude": "descargado", "masterlist": "descargado"},
            "avisos": [],
        },
        "verification": {
            "execution_witness": "fresh",
            "load_order_rewritten": True,
            "active_plugins_preserved": True,
        },
    }

    resumen = extraer_resumen_loot(resultado)
    assert resumen is not None
    assert resumen.tono == "positive"
    assert "actualizado" in resumen.titulo.lower()
    assert resumen.detalle == "LOOT aplicó un load order distinto."
    assert resumen.motivo_fallo is None
    assert resumen.rollback_vetado is False
    assert resumen.restaurado is False
    assert resumen.snapshots == ()
    assert ("prelude", "descargado") in resumen.masterlist_acciones
    assert ("masterlist", "descargado") in resumen.masterlist_acciones
    assert resumen.verificacion_testigo == "fresh"
    assert resumen.plugins_activos_preservados is True


def test_resumen_loot_r2_no_change_y_r5a_avisos_masterlist() -> None:
    resultado_r2: dict[str, Any] = {
        "success": True,
        "outcome": "no_change",
        "outcome_detail": "El orden ya era óptimo.",
        "rolled_back": False,
        "rollback_vetoed": False,
        "masterlist": {"acciones": {"prelude": "vigente", "masterlist": "vigente"}, "avisos": []},
    }
    res_r2 = extraer_resumen_loot(resultado_r2)
    assert res_r2 is not None
    assert res_r2.tono == "positive"
    assert "sin cambios" in res_r2.titulo.lower()

    resultado_r5a: dict[str, Any] = {
        "success": True,
        "outcome": "no_change",
        "outcome_detail": "El orden ya era óptimo.",
        "rolled_back": False,
        "rollback_vetoed": False,
        "masterlist": {
            "acciones": {"prelude": "vigente", "masterlist": "copia_anterior"},
            "avisos": ["Sin red: se reutilizó copia previa del masterlist."],
        },
        "verification": {
            "execution_witness": "fresh",
            "load_order_rewritten": False,
            "active_plugins_preserved": True,
        },
    }

    resumen = extraer_resumen_loot(resultado_r5a)
    assert resumen is not None
    assert resumen.tono == "warning"
    assert "sin cambios" in resumen.titulo.lower()
    assert resumen.masterlist_avisos == ("Sin red: se reutilizó copia previa del masterlist.",)


def test_resumen_loot_r3_execution_not_attributable_y_r4_log_fatal() -> None:
    resultado_r3: dict[str, Any] = {
        "success": False,
        "outcome": "fail",
        "failure_reason": "execution_not_attributable",
        "outcome_detail": "LOOT ya estaba abierto.",
        "rolled_back": True,
        "rollback_vetoed": False,
        "verification": {
            "execution_witness": "sentinel_intact",
            "load_order_rewritten": False,
            "active_plugins_preserved": None,
        },
    }
    res_r3 = extraer_resumen_loot(resultado_r3)
    assert res_r3 is not None
    assert res_r3.tono == "negative"
    assert res_r3.motivo_fallo is not None
    assert "execution_not_attributable" in res_r3.motivo_fallo
    assert res_r3.restaurado is True
    assert res_r3.verificacion_testigo == "sentinel_intact"

    resultado_r4: dict[str, Any] = {
        "success": False,
        "outcome": "fail",
        "failure_reason": "timeout",
        "outcome_detail": "LOOT no terminó dentro de 120s.",
        "rolled_back": True,
        "rollback_vetoed": False,
        "loot_log": {
            "fatales": ["[error]: Failed to sort plugins. Details: Cyclic interaction detected"],
            "errores": ["[error]: Failed to sort plugins. Details: Cyclic interaction detected"],
        },
    }
    res_r4 = extraer_resumen_loot(resultado_r4)
    assert res_r4 is not None
    assert res_r4.tono == "negative"
    assert res_r4.restaurado is True
    assert res_r4.log_fatales == ("[error]: Failed to sort plugins. Details: Cyclic interaction detected",)


def test_resumen_loot_r8_rollback_vetado_expone_snapshots_sin_afirmar_restauracion() -> None:
    resultado: dict[str, Any] = {
        "success": False,
        "outcome": "fail",
        "failure_reason": "timeout",
        "outcome_detail": "El rollback automático se VETÓ.",
        "rolled_back": False,
        "rollback_vetoed": True,
        "snapshots": [
            {"original_path": r"G:\mo2\profiles\P\plugins.txt", "snapshot_path": r"G:\backups\plugins.snap"},
            {"original_path": r"G:\mo2\profiles\P\loadorder.txt", "snapshot_path": r"G:\backups\loadorder.snap"},
        ],
    }

    resumen = extraer_resumen_loot(resultado)
    assert resumen is not None
    assert resumen.tono == "critical"
    assert resumen.rollback_vetado is True
    assert resumen.restaurado is False
    assert resumen.snapshots == (
        (r"G:\mo2\profiles\P\plugins.txt", r"G:\backups\plugins.snap"),
        (r"G:\mo2\profiles\P\loadorder.txt", r"G:\backups\loadorder.snap"),
    )


def test_extraer_resumen_loot_ignora_payloads_vacios_o_no_estructurados() -> None:
    assert extraer_resumen_loot(None) is None
    assert extraer_resumen_loot({}) is None
    assert extraer_resumen_loot({"success": True, "message": ""}) is None


def test_resolve_loot_resultado_respeta_ownership_por_pestana_y_tool_key() -> None:
    store = ReactiveStore()
    payload_loot: dict[str, Any] = {
        "success": True,
        "outcome": "no_change",
        "outcome_detail": "Sin cambios.",
        "masterlist": {"acciones": {"masterlist": "vigente"}, "avisos": []},
    }
    publicar_resultado_de_ritual(store, tool_key="loot", resultado=payload_loot, tab_id="tab-A")

    assert resolve_loot_resultado(store, "tab-A") is not None
    assert resolve_loot_resultado(store, "tab-B") is None

    # Otro ritual (ej. dyndolod) no produce resumen de LOOT
    publicar_resultado_de_ritual(store, tool_key="dyndolod", resultado={"outcome": "changed"}, tab_id="tab-B")
    assert resolve_loot_resultado(store, "tab-B") is None

    # Limpiar desde tab-A borra solo tab-A
    clear_ritual_result_owned(store, "tab-A")
    assert resolve_loot_resultado(store, "tab-A") is None

    # Resultado sin dueño (owner_tab=None) es visible para cualquier pestaña
    publicar_resultado_de_ritual(store, tool_key="loot", resultado=payload_loot, tab_id=None)
    assert resolve_loot_resultado(store, "tab-A") is not None


def test_gui_cablea_panel_de_resultado_loot_en_store_y_dashboard() -> None:
    raiz = pathlib.Path(__file__).resolve().parents[1] / "sky_claw" / "app" / "gui"
    dashboard = (raiz / "views" / "forge_dashboard.py").read_text(encoding="utf-8")
    gui_main = (raiz / "sky_claw_gui.py").read_text(encoding="utf-8")

    assert "def _ritual_loot_result_panel" in dashboard
    assert "_ritual_loot_result_panel()" in dashboard
    assert "_ritual_loot_result_panel.refresh" in gui_main
