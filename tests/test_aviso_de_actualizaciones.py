"""Lo que se le dice al usuario después de «Buscar actualizaciones», en el panel y en Telegram (#1277, paso 3).

Propiedad: *un mod que no se pudo comparar no cuenta como al día*.
"""

from __future__ import annotations

import pytest

from sky_claw.app.comms.telegram import _format_update_payload
from sky_claw.app.gui.sky_claw_gui import _updates_feedback
from sky_claw.app.orchestrator.sync_engine import UpdatePayload, UpdateScanResult
from sky_claw.local.mo2.version_de_mod import MOTIVO_SIN_COMPARAR

_PENDIENTE = {"name": "SkyUI", "nexus_id": 12604, "local_version": "5.1", "nexus_version": "5.2"}
_FALLIDO = {"name": "SMIM", "nexus_id": 659, "error": "sin red"}


@pytest.mark.parametrize(
    ("resultado", "texto", "tipo"),
    [
        (UpdateScanResult(checked=4, up_to_date=4), "Todos los mods están al día (4 consultados).", "positive"),
        (UpdateScanResult(checked=4, updates=[_PENDIENTE]), "1 mod(s) con actualización disponible.", "warning"),
        (
            UpdateScanResult(checked=4, failed=[_FALLIDO]),
            "No se pudieron consultar 1 mod(s) — revisá la Nexus API key en Ajustes.",
            "warning",
        ),
        (UpdateScanResult(checked=4, up_to_date=4, unknown=["Parche"]), "4 mod(s) al día.", "positive"),
        # Nexus contestó por los cuatro, pero de uno no dijo la versión.
        (UpdateScanResult(checked=4, up_to_date=3, unknown=["SkyUI"]), "3 mod(s) al día.", "positive"),
        (UpdateScanResult(checked=1, unknown=["SkyUI"]), "No se pudo comparar ningún mod con Nexus.", "warning"),
        (UpdateScanResult(unknown=["Parche"]), "No se pudo comparar ningún mod con Nexus.", "warning"),
    ],
    ids=[
        "todo-al-dia",
        "pendiente",
        "fallido",
        "uno-sin-comparar",
        "nexus-no-dice-una",
        "nexus-no-dice-ninguna",
        "ninguno-comparable",
    ],
)
def test_el_panel_dice_lo_que_se_pudo_comprobar(resultado: UpdateScanResult, texto: str, tipo: str) -> None:
    aviso = _updates_feedback(resultado)

    assert aviso["type"] == tipo
    assert aviso["text"].startswith(texto)
    assert (f"Sin comparar: 1. {MOTIVO_SIN_COMPARAR}." in aviso["text"]) is bool(resultado.unknown)


def test_telegram_tambien() -> None:
    assert MOTIVO_SIN_COMPARAR not in _format_update_payload(UpdatePayload(up_to_date_mods=["SkyUI"]))

    informe = _format_update_payload(UpdatePayload(up_to_date_mods=["SkyUI"], unknown_mods=["Parche", "Otro"]))

    assert "Al día:</b> 1" in informe
    assert f"Sin comparar:</b> 2. {MOTIVO_SIN_COMPARAR}." in informe
