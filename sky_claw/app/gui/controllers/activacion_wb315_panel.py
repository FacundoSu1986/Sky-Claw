"""Flujo por conexión de la salida privada de WB315. No expone acciones de herramienta."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sky_claw.app.gui.controllers import ritual_runner as ritual
from sky_claw.local.mo2.wb315_calculo_lectura import cliente_verificador
from sky_claw.local.mo2.wb315_externo import DiagnosticoIncompletoError

if TYPE_CHECKING:
    from sky_claw.app.gui.state import ReactiveStore
    from sky_claw.local.mo2.wb315_activacion import ActivacionWB315, VistaPrevia

logger = logging.getLogger(__name__)


def _conexion(cliente: Any) -> tuple[str, str] | None:
    # En NiceGUI la pestaña sobrevive a F5 y has_socket_connection puede
    # conservarse durante la reconexión. Se exige un único socket original.
    conexiones = getattr(cliente, "_socket_to_document_id", None)
    if not isinstance(conexiones, dict) or len(conexiones) != 1:
        return None
    socket, documento = next(iter(conexiones.items()))
    if not isinstance(socket, str) or not socket or not isinstance(documento, str) or not documento:
        return None
    return socket, documento


@dataclass(frozen=True, slots=True, eq=False)
class Ventana:
    cliente: Any
    tab_id: str | None
    conexion: tuple[str, str] | None

    @classmethod
    def capturar(cls, cliente: Any) -> Ventana:
        return cls(cliente, getattr(cliente, "tab_id", None), _conexion(cliente))

    @property
    def has_socket_connection(self) -> bool:
        return bool(
            isinstance(self.tab_id, str)
            and self.tab_id
            and self.tab_id == getattr(self.cliente, "tab_id", None)
            and self.conexion is not None
            and self.conexion == _conexion(self.cliente)
        )


def _propia(ventana: Ventana, store: ReactiveStore, payload: dict[str, Any]) -> bool:
    if not ventana.has_socket_connection:
        return False
    accion = ritual.resolve_ritual_resume_action(store, ventana.tab_id, exigir_propietario=True)
    return bool(
        accion is not None
        and accion["tool_key"] == "wrye_bash"
        and accion["payload"] == payload
        and isinstance(payload.get("run_id_esperado"), str)
        and payload["run_id_esperado"].strip()
    )


async def verificar_y_ofrecer(
    ventana: Ventana,
    store: ReactiveStore,
    servicio: ActivacionWB315,
    payload: dict[str, Any],
    verificar: Callable[[], Awaitable[dict[str, Any] | None]],
    preguntar: Callable[[VistaPrevia, Ventana], Awaitable[object]],
) -> dict[str, Any] | None:
    """No esperar con locks ni heredar el modo local de la verificación.

    La relectura no modifica nada y se despacha siempre, también si el resultado lo
    publicó el agente sin pestaña. Al terminar pertenece a la que la pidió. Recién
    entonces se exige esa pertenencia y una única conexión para ofrecer la activación.
    """
    token = cliente_verificador.set(ventana)
    try:
        resultado = await verificar()
    finally:
        cliente_verificador.reset(token)
    if (
        not _propia(ventana, store, payload)
        or not resultado
        or resultado.get("run_id") != payload["run_id_esperado"]
        or not ritual.es_parche_privado_verificado(resultado)
    ):
        return None
    try:
        vista = await servicio.prever(payload["run_id_esperado"], ventana)
    except Exception as exc:
        logger.warning(
            "No se pudo preparar la activación (%s)", type(exc).__name__, extra={"pipeline_stage": 6, "tx_id": None}
        )
        motivo = "No se pudo preparar la activación. Comprobá la copia y volvé a verificar."
        if isinstance(exc, DiagnosticoIncompletoError):
            motivo = str(exc)
        store.set(ritual.STORE_KEY_RITUAL_FEEDBACK, {"type": "warning", "text": f"El parche sigue inactivo. {motivo}"})
        return None
    aceptar = False
    try:
        if _propia(ventana, store, payload):
            decision = await preguntar(vista, ventana)
            aceptar = decision is True and _propia(ventana, store, payload)
    finally:
        respuesta = await servicio.responder(vista, ventana, aceptar)
    exito = aceptar and respuesta.get("success") is True and respuesta.get("patch_active") is True
    if (exito or respuesta.get("recuperacion_pendiente")) and _propia(ventana, store, payload):
        ritual.clear_ritual_result_owned(store, ventana.tab_id)
    store.set(
        ritual.STORE_KEY_RITUAL_FEEDBACK,
        {"type": "positive" if exito else ("negative" if aceptar else "warning"), "text": respuesta["message"]},
    )
    return respuesta


async def comprobar(
    ventana: Ventana,
    servicio: ActivacionWB315,
    supervisor: Any,
    mostrar: Callable[[Ventana, dict[str, Any], dict[str, Any]], None],
) -> None:
    """Los dos controles se ejecutan en serie. Ninguno hereda los bloqueos del otro."""
    if not ventana.has_socket_connection:
        return
    activa = await servicio.consultar()
    entrada: dict[str, Any] = {}
    if activa.get("success") is True and ventana.has_socket_connection:
        try:
            entrada = await supervisor.consultar_entrada_etapa6()
            claves = ("run_id", "perfil", "generacion", "tx_loot", "tx_calculo", "tx_activacion", "sha256", "etapa5")
            if entrada.get("success") is True and (
                entrada.get("etapa6") != "COMMITTED_FRESH"
                or entrada.get("motor_ejecutado") is not False
                or any(k not in activa or activa[k] != entrada.get(k) for k in claves)
            ):
                entrada = {"success": False, "message": "El control de Synthesis corresponde a otra salida."}
        except Exception as exc:
            logger.warning(
                "Consulta de entrada no disponible (%s)", type(exc).__name__, extra={"pipeline_stage": 7, "tx_id": None}
            )
            entrada = {"success": False, "message": "No se pudo consultar el control de Synthesis."}
    if ventana.has_socket_connection:
        mostrar(ventana, activa, entrada)
