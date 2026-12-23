"""El rechazo de breakaway del bridge le llega al operador con la remediación, no solo con el diagnóstico.

El preflight del bridge (``verify_mo2_breakaway_allowed``) rechaza el launch cuando ``ModOrganizer.exe``
hereda un Job Object sin ``BREAKAWAY_OK``. Rechazar es lo correcto (fail-closed), pero el texto solo
nombraba los flags de Win32: un agente que lanzó el arnés desde un shell propio (IDE, terminal de
agente) no sabía que la salida era relanzar fuera de ese Job. El host agrega la pista sin tocar el
bundle del bridge, porque su identidad está anclada.
"""

from __future__ import annotations

import asyncio
import pathlib

import pytest

from sky_claw.local.mo2.vfs_broker import VfsBridgeLaunchError, VfsExecutionBroker, pista_de_lanzamiento
from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION
from sky_claw.local.mo2.vfs_job_identity import generar_nombre_de_job

_RECHAZO_BREAKAWAY = (
    "ModOrganizer.exe corre dentro de un Job Object sin permiso de breakaway (LimitFlags=0x0); "
    "MO2/USVFS pasa CREATE_BREAKAWAY_FROM_JOB y requiere JOB_OBJECT_LIMIT_BREAKAWAY_OK"
)


def test_el_rechazo_de_breakaway_agrega_la_remediacion() -> None:
    detalle = pista_de_lanzamiento(_RECHAZO_BREAKAWAY)

    assert detalle.startswith(_RECHAZO_BREAKAWAY)
    assert "fuera" in detalle and "proceso que lanza MO2" in detalle
    # Un MO2 que ya corre dentro del Job no cambia relanzando solo el arnés: hay que cerrarlo.
    assert "Cerrá el ModOrganizer.exe" in detalle


@pytest.mark.parametrize(
    "otro",
    ["AssignProcessToJobObject falló: 5", "manifiesto inválido", "startApplication falló"],
)
def test_otros_rechazos_quedan_intactos(otro: str) -> None:
    assert pista_de_lanzamiento(otro) == otro


async def test_el_broker_entrega_la_pista_en_el_error_de_launch(tmp_path: pathlib.Path) -> None:
    # Arrange: un job pendiente cuyo launch el bridge rechaza por breakaway.
    broker = VfsExecutionBroker(instance_id="mo2-pista", state_dir=tmp_path / "estado")
    loop = asyncio.get_running_loop()
    broker._pending["job-1"] = loop.create_future()
    broker._worker_exit["job-1"] = loop.create_future()
    broker._job_objects["job-1"] = generar_nombre_de_job()

    # Act
    broker._handle_bridge_message(
        {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "event",
            "event": "bridge_error",
            "command": "launch_worker",
            "job_id": "job-1",
            "job_object": broker._job_objects["job-1"],
            "launch_not_started": True,
            "message": _RECHAZO_BREAKAWAY,
        }
    )

    # Assert
    with pytest.raises(VfsBridgeLaunchError) as info:
        broker._pending["job-1"].result()
    assert str(info.value) == pista_de_lanzamiento(_RECHAZO_BREAKAWAY)
    assert str(info.value) != _RECHAZO_BREAKAWAY
    assert broker._worker_exit["job-1"].result() is None
    assert broker.quarantine_reason is None
