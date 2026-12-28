"""Recarga explícita tras LOOT. Separada de health, que nunca modifica la vista."""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import vista_activa as viva

TIPO = "asentar_orden_loot"
_LIMITE_NS = 5_000_000_000


def _exigir(job: str, antes: str, despues: str) -> None:
    if (
        not isinstance(job, str)
        or str(uuid.UUID(job, version=4)) != job
        or any(not isinstance(h, str) or not re.fullmatch("[a-f0-9]{64}", h) for h in (antes, despues))
        or antes == despues
    ):
        raise ValueError("Entrega de LOOT sin identificar")


def solicitud(
    ident: str, perfil: str, rutas: list[str], job: str, antes: str, despues: str, plazo: float
) -> dict[str, Any]:
    _exigir(job, antes, despues)
    return {
        **viva.consulta(ident, perfil, rutas),
        "type": TIPO,
        "job_id": job,
        "antes": antes,
        "despues": despues,
        "vence_ns": time.monotonic_ns() + min(int(plazo * 1e9), _LIMITE_NS),
    }


def asentar(
    mensaje: Mapping[str, Any],
    mo: Path,
    organizador: Any,
    consumir: Callable[[str, str], bool] | None,
    enviar: Callable[[dict[str, Any]], None],
    aplazar: Callable[[Callable[[], None]], None],
) -> None:
    """Una única recarga sin guardar la lista antigua. Responder en el hilo de Qt."""
    consulta = {k: mensaje.get(k) for k in ("protocol_version", "wb315")}
    consulta["type"] = "health"
    listo = False
    iniciado = False
    avisado = False

    def terminar(*, comprobar: bool = False) -> None:
        nonlocal listo
        if listo:
            return
        listo = True
        respuesta = viva.responder(consulta, mo, organizador if comprobar and iniciado else None)
        if respuesta["wb315"]["huella"] != mensaje.get("despues"):
            respuesta["wb315"]["huella"] = None
        enviar(respuesta)

    def aviso() -> None:
        # En MO2 2.5.2, onDirectoryRefreshed emite onNextRefresh ANTES de
        # refreshLists. Devolver el control a Qt antes de consultar pluginList.
        nonlocal avisado
        if listo or avisado:
            return
        avisado = True
        if not iniciado:
            terminar()
            return
        try:
            aplazar(lambda: terminar(comprobar=True))
        except (RuntimeError, TypeError):
            terminar()

    try:
        if (
            set(mensaje) != {*consulta, "job_id", "antes", "despues", "vence_ns"}
            or mensaje["type"] != TIPO
            or organizador is None
            or consumir is None
        ):
            terminar()
            return
        _exigir(mensaje["job_id"], mensaje["antes"], mensaje["despues"])
        vieja = viva.responder(consulta, mo, organizador)["wb315"]["huella"]
        vence = mensaje["vence_ns"]
        if (
            vieja != mensaje["antes"]
            or type(vence) is not int
            or not 0 < vence - time.monotonic_ns() <= _LIMITE_NS
            or not consumir(mensaje["job_id"], mensaje["wb315"]["perfil"])
            or organizador.onNextRefresh(aviso, False) is not True
            or listo
            or time.monotonic_ns() >= vence
        ):
            terminar()
            return
        iniciado = True
        organizador.refresh(False)
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        terminar()
