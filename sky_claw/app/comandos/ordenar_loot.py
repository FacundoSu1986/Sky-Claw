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
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final

from sky_claw.app.core.models import LootExecutionParams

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


@asynccontextmanager
async def ventana_de_aprobacion(servicio: Any, params: LootExecutionParams) -> AsyncIterator[None]:
    """Prepara la atestación y garantiza su limpieza al salir (mismo orden que el gate de la GUI)."""
    await preparar_aprobacion(servicio, params)
    try:
        yield
    finally:
        limpiar_aprobacion(servicio, params)
