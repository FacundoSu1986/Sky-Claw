"""Tests TDD para H-02: paridad visual en la GUI del resultado estructurado de LOOT."""

from __future__ import annotations

import ast
import pathlib
from typing import Any

from sky_claw.app.agent.tools.system_tools import _CLAVES_DEL_SERVICIO
from sky_claw.app.gui.controllers.loot_resultado import (
    _ETIQUETAS_MOTIVO_FALLO,
    CLAVES_ESTRUCTURADAS_LOOT,
    clear_loot_result_owned,
    extraer_resumen_loot,
    resolve_loot_resultado,
)
from sky_claw.app.gui.controllers.ritual_runner import (
    clear_ritual_result_owned,
    publicar_resultado_de_ritual,
    resolve_ritual_resume_action,
)
from sky_claw.app.gui.state.reactive_store import ReactiveStore
from sky_claw.local.loot.outcome import LootSortFailureReason


def test_ancla_paridad_claves_gui_vs_agente_loot() -> None:
    """Enumera: la GUI debe cubrir exactamente las mismas claves estructuradas que la tool del agente."""
    assert frozenset(_CLAVES_DEL_SERVICIO) == CLAVES_ESTRUCTURADAS_LOOT


def test_ancla_etiquetas_cubren_todas_las_razones_de_fallo_de_loot() -> None:
    """Enumera: toda LootSortFailureReason del contrato tiene etiqueta legible en la GUI."""
    esperadas = {razon.value for razon in LootSortFailureReason}
    assert set(_ETIQUETAS_MOTIVO_FALLO) == esperadas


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


def test_resumen_loot_sin_clave_success_no_es_verde() -> None:
    """Fail-closed (P2-1): un dict sin ``success=True`` explícito nunca se muestra verde."""
    resumen = extraer_resumen_loot({"outcome": "changed", "outcome_detail": "Sin clave success"})
    assert resumen is not None
    assert resumen.tono == "negative"


def test_resumen_loot_exito_con_errores_en_log_es_warning() -> None:
    """P2-2: un sort exitoso con errores en loot_log se muestra en amarillo (warning)."""
    resumen = extraer_resumen_loot(
        {
            "success": True,
            "outcome": "changed",
            "outcome_detail": "Orden actualizado.",
            "loot_log": {"fatales": [], "errores": ["[error]: plugin warning"]},
        }
    )
    assert resumen is not None
    assert resumen.tono == "warning"


def test_resumen_loot_expone_telemetria_masterlist_y_degrada_a_warning_si_hay_sucios() -> None:
    """Telemetría masterlist (PR-C): plugins sucios confirmados degradan a warning; Bash Tags se preservan."""
    resumen = extraer_resumen_loot(
        {
            "success": True,
            "outcome": "changed",
            "outcome_detail": "Orden actualizado.",
            "masterlist_telemetria": {
                "plugins_analizados": 3,
                "sucios": [
                    {
                        "plugin": "Update.esm",
                        "crc": "0x22923819",
                        "itm": 92,
                        "udr": 3,
                        "nav": 0,
                        "util": "SSEEdit 4.0.4",
                    }
                ],
                "bash_tags": [{"plugin": "Uno.esp", "tags": ["Relev", "-Delev"]}],
                "tags_condicionales_omitidos": 1,
                "sin_verificar_crc": 0,
                "avisos": [],
            },
        }
    )
    assert resumen is not None
    assert resumen.tono == "warning"
    assert resumen.plugins_sucios == (("Update.esm", 92, 3, 0, "SSEEdit 4.0.4"),)
    assert resumen.bash_tags_plugins == (("Uno.esp", ("Relev", "-Delev")),)
    assert resumen.telemetria_avisos == ()
    assert resumen.tags_condicionales_omitidos == 1
    assert resumen.sin_verificar_crc == 0

    # Sin sucios ni avisos, con Bash Tags recomendados -> sigue verde (positive)
    limpio = extraer_resumen_loot(
        {
            "success": True,
            "outcome": "no_change",
            "outcome_detail": "Sin cambios.",
            "masterlist_telemetria": {
                "plugins_analizados": 2,
                "sucios": [],
                "bash_tags": [{"plugin": "Uno.esp", "tags": ["Relev"]}],
                "tags_condicionales_omitidos": 0,
                "sin_verificar_crc": 0,
                "avisos": [],
            },
        }
    )
    assert limpio is not None
    assert limpio.tono == "positive"
    assert limpio.plugins_sucios == ()
    assert limpio.bash_tags_plugins == (("Uno.esp", ("Relev",)),)


def test_la_x_del_panel_de_loot_no_borra_el_resultado_de_otro_ritual() -> None:
    """P1-A: ``clear_loot_result_owned`` es fail-closed y jamás borra una acción de otro ritual."""
    store = ReactiveStore()
    publicar_resultado_de_ritual(
        store,
        tool_key="loot",
        resultado={"success": True, "outcome": "no_change", "outcome_detail": "Sin cambios."},
        tab_id=None,
    )
    publicar_resultado_de_ritual(
        store,
        tool_key="dyndolod",
        resultado={"success": True, "needs_deployment": True, "texgen_mod_path": r"G:\mods\TexGen Output"},
        tab_id="tab-A",
    )

    assert resolve_ritual_resume_action(store, "tab-A") is not None
    # Llamar al cierre de LOOT con tab-A (cuyo slot es dyndolod) NO debe borrar dyndolod
    assert clear_loot_result_owned(store, "tab-A") is False
    assert resolve_ritual_resume_action(store, "tab-A") is not None
    # En cambio, con tab-B (que cae al slot ownerless de LOOT) sí limpia el LOOT ownerless
    assert clear_loot_result_owned(store, "tab-B") is True
    assert resolve_loot_resultado(store, "tab-B") is None
    assert resolve_ritual_resume_action(store, "tab-A") is not None


def test_gui_cablea_panel_de_resultado_loot_en_store_y_dashboard() -> None:
    """Verifica por AST el montaje del panel y su suscripción a STORE_KEY_RITUAL_LAST_RESULT."""
    raiz = pathlib.Path(__file__).resolve().parents[1] / "sky_claw" / "app" / "gui"
    dashboard = (raiz / "views" / "forge_dashboard.py").read_text(encoding="utf-8")
    gui_tree = ast.parse((raiz / "sky_claw_gui.py").read_text(encoding="utf-8"))

    assert "def _ritual_loot_result_panel" in dashboard
    assert "_ritual_loot_result_panel()" in dashboard

    suscripto_a_last_result = any(
        isinstance(nodo, ast.Call)
        and isinstance(nodo.func, ast.Attribute)
        and nodo.func.attr == "subscribe"
        and len(nodo.args) == 2
        and isinstance(nodo.args[0], ast.Name)
        and nodo.args[0].id == "STORE_KEY_RITUAL_LAST_RESULT"
        and isinstance(nodo.args[1], ast.Attribute)
        and nodo.args[1].attr == "refresh"
        and isinstance(nodo.args[1].value, ast.Name)
        and nodo.args[1].value.id == "_ritual_loot_result_panel"
        for nodo in ast.walk(gui_tree)
    )
    assert suscripto_a_last_result, (
        "falta store.subscribe(STORE_KEY_RITUAL_LAST_RESULT, _ritual_loot_result_panel.refresh)"
    )
