"""Comando «ordenar el load order con LOOT»: definición única para las dos superficies.

**La propiedad.** Lo que el operador aprueba y lo que se ejecuta salen del MISMO lugar en la GUI
(``ExecuteLootSortingStrategy``) y en el agente LLM (``run_loot_sort``): los parámetros, el texto del
pedido de aprobación y la preparación de la atestación VFS. Antes el agente pedía aprobación sin
capturar la atestación, así que el fingerprint del VFS se tomaba DESPUÉS de la espera humana y un
cambio en los mods durante esa espera no se detectaba; la GUI sí la capturaba antes. Ancla:
``tests/test_comando_ordenar_loot.py`` (enumera las dos superficies).
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final

from sky_claw.app.core.models import LootExecutionParams

logger = logging.getLogger(__name__)

#: Nombre del comando en cada superficie. Congelado por igualdad en el ancla.
NOMBRE_GUI: Final = "execute_loot_sorting"
NOMBRE_AGENTE: Final = "run_loot_sort"


def armar_parametros(payload: Mapping[str, Any], perfil_de_la_sesion: Callable[[], str]) -> LootExecutionParams:
    """Parámetros del sort: el perfil explícito del payload gana; si falta, el de la sesión.

    El getter solo se evalúa cuando el payload no trae perfil.
    """
    if "profile_name" in payload:
        return LootExecutionParams(**payload)
    return LootExecutionParams(**payload, profile_name=perfil_de_la_sesion())


def parametros_del_agente(perfil: str) -> LootExecutionParams:
    """El agente LLM no recibe argumentos: perfil de la sesión y sin descarga de masterlist (sin red)."""
    return armar_parametros({"profile_name": perfil, "update_masterlist": False}, lambda: perfil)


@dataclass(frozen=True)
class TextoDeAprobacion:
    motivo: str
    detalle: str


def texto_de_aprobacion(params: LootExecutionParams) -> TextoDeAprobacion:
    """Lo que ve el operador, igual venga el pedido de la GUI o del agente."""
    masterlist = (
        "Antes descarga la masterlist actualizada de LOOT."
        if params.update_masterlist
        else "Usa la masterlist que ya está descargada."
    )
    return TextoDeAprobacion(
        motivo=f"Ordenar el load order del perfil {params.profile_name!r} con LOOT",
        detalle=(
            f"Perfil: {params.profile_name!r}  |  LOOT reescribe el orden de los plugins del perfil; "
            f"antes se guarda una copia para poder volver atrás. {masterlist}"
        ),
    )


async def preparar_aprobacion(servicio: Any, params: LootExecutionParams) -> None:
    """Captura la atestación VFS ANTES de la espera humana (lo aprobado es lo que se ejecuta)."""
    preparado = servicio.prepare_vfs_attestation(params)
    if inspect.isawaitable(preparado):
        await preparado


def limpiar_aprobacion(servicio: Any, params: LootExecutionParams) -> None:
    """Descarta la atestación preparada, se haya aprobado, denegado o cancelado."""
    servicio.clear_vfs_attestation(params)


async def respuesta_si_no_puede_correr(servicio: Any, params: LootExecutionParams) -> dict[str, Any] | None:
    """H-6: la respuesta FAIL del servicio si LOOT no puede correr, ANTES de preguntarle al operador.

    Cubre el runner que no se puede construir (LOOT sin configurar, guardia F8) y el broker que rechazaría
    el job (instancia en cuarentena, bridge de MO2 sin conectar). El agente devuelve esta respuesta sin
    pedir aprobación; la GUI la convierte en :class:`LootNoPuedeCorrerError` desde ``prepare_for_approval``
    (:func:`exigir_que_pueda_correr`), antes del gate. Un servicio que no la ofrece (dobles de test) se
    trata como «puede correr»: decide el sort, como antes.
    """
    consultar = getattr(servicio, "respuesta_si_no_puede_correr", None)
    if not callable(consultar):
        return None
    respuesta = consultar(params)
    if inspect.isawaitable(respuesta):
        respuesta = await respuesta
    return respuesta if isinstance(respuesta, dict) else None


class LootNoPuedeCorrerError(RuntimeError):
    """La corrida no puede servirse: la GUI la levanta antes de preguntar y el dispatcher devuelve el motivo."""


async def exigir_que_pueda_correr(servicio: Any, params: LootExecutionParams) -> None:
    """La versión de la GUI de :func:`respuesta_si_no_puede_correr`: lanza con el motivo en vez de devolverlo."""
    respuesta = await respuesta_si_no_puede_correr(servicio, params)
    if respuesta is not None:
        raise LootNoPuedeCorrerError(str(respuesta.get("message") or "LOOT no puede correr."))


@asynccontextmanager
async def ventana_de_aprobacion_del_agente(servicio: Any, params: LootExecutionParams) -> AsyncIterator[None]:
    """Prepara la atestación antes de preguntar y la limpia siempre (mismo orden que el gate de la GUI).

    Si la preparación falla (MO2 sin modlist, runner sin atestación, LOOT sin configurar) el agente
    sigue como antes de este cambio: pregunta y el sort, que reconstruye la atestación y corre el
    preflight, devuelve el error canónico con ``success``/``message``. Fallar acá devolvería un error
    crudo y escondería el mensaje del preflight. Que el backend no pueda servir (H-6) lo resuelve
    :func:`respuesta_si_no_puede_correr` antes de abrir esta ventana.
    """
    try:
        await preparar_aprobacion(servicio, params)
    except Exception as exc:  # frontera deliberada: el sort reporta la causa con el contrato canónico
        logger.warning("No se pudo preparar la atestación VFS de LOOT antes de la aprobación: %s", exc)
    try:
        yield
    finally:
        limpiar_aprobacion(servicio, params)
