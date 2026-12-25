"""Operations Hub panel for the aggregated preflight semaphore (T-16).

El panel consume el contrato ``PreflightReport.to_dict()`` que expone el
agregador :class:`sky_claw.local.validators.preflight.PreflightService` — el
semáforo verde/amarillo/rojo que gobierna a los Rituales mutantes (T-15). Es la
"puerta de entrada": se muestra ANTES de lanzar cualquier Ritual, con un banner
del veredicto agregado (incluido el bloqueo cuando ``blocks_mutations``) y un
bloque por sensor (vfs, LOOT, masters, límites, overwrite, permisos, composición)
con su severidad, resumen y los ``details`` accionables.

VIEW PURO — la lógica de display vive en :func:`build_preflight_view_model` (un
transform puro, unit-testeado); :func:`create_preflight_panel` es glue fino de
NiceGUI.
"""

from __future__ import annotations

from typing import Any

from nicegui import ui

#: Etiqueta del banner agregado por estado del semáforo. El banner nunca sale
#: vacío: un estado desconocido cae al mensaje verde.
_BANNER_LABELS: dict[str, str] = {
    "green": "Listo para lanzar: preflight en verde.",
    "yellow": "Precaución: revisá las advertencias antes de lanzar.",
    "red": "Bloqueado: resolvé los checks en rojo antes de lanzar el Ritual.",
}

#: Color por estado (el del veredicto y el del rombo de cada check): el mismo lenguaje que el resto de la Forja.
_STATUS_COLORS: dict[str, str] = {"green": "#8fcb9e", "yellow": "#e0b341", "red": "#ee9088"}
_DEFAULT_COLOR = "#b8b1a0"


def build_preflight_view_model(report: dict[str, Any]) -> dict[str, Any]:
    """Transforma un ``PreflightReport.to_dict()`` en un modelo listo para render.

    Puro y defensivo: campos ausentes colapsan a vacíos/verde, así el panel
    renderiza aunque el reporte llegue parcial, y el banner agregado nunca sale
    vacío (criterio "visible antes de lanzar cualquier Ritual").
    """
    status = report.get("status") or "green"
    blocks = bool(report.get("blocks_mutations", False))
    checks = [
        {
            "name": check.get("name", ""),
            "status": check.get("status") or "green",
            "summary": check.get("summary") or "",
            # ``details`` puede faltar en un payload parcial; nunca ``None``.
            "details": list(check.get("details") or []),
        }
        for check in report.get("checks") or []
    ]
    return {
        "status": status,
        "blocks_mutations": blocks,
        "banner": {
            "status": status,
            "blocks": blocks,
            "label": _BANNER_LABELS.get(status, _BANNER_LABELS["green"]),
        },
        "checks": checks,
    }


def create_preflight_panel(report: dict[str, Any]) -> None:
    """Renderiza el semáforo de preflight antes de lanzar un Ritual mutante (T-16).

    Muestra el banner del veredicto agregado + un bloque por sensor (punto de
    color según severidad, ``summary`` y los ``details`` accionables como
    bullets). VIEW PURO — la lógica vive en :func:`build_preflight_view_model`;
    esta función es glue fino de NiceGUI.
    """
    vm = build_preflight_view_model(report)
    tono = _STATUS_COLORS.get(vm["status"], _DEFAULT_COLOR)

    # Sin caja propia: la placa y la × las pone el aviso que lo contiene (``_ritual_preflight_panel``).
    ui.label("Preflight").classes("sc-seccion-titulo")

    # --- Banner agregado: el veredicto del semáforo de un vistazo ---
    ui.label(vm["banner"]["label"]).classes("sc-preflight-veredicto").style(f"--sc-tono:{tono};")

    # --- Un bloque por sensor: severidad + resumen + remediación ---
    for check in vm["checks"]:
        color = _STATUS_COLORS.get(check["status"], _DEFAULT_COLOR)
        with ui.element("div").classes("sc-preflight-check"):
            ui.label("◆").props('aria-hidden="true"').style(f"color:{color}; font-size:11px; line-height:22px;")
            with ui.element("div").style("flex:1; min-width:0;"):
                ui.label(f"{check['name']}: {check['summary']}")
                for detail in check["details"]:
                    ui.label(detail).classes("sc-preflight-detalle")
