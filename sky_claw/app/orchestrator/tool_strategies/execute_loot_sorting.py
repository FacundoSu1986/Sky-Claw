"""Strategy for the `execute_loot_sorting` tool.

The shared dispatcher HITL gate owns operator approval. This strategy owns
payload validation and the lock-protected LOOT service call.

Perfil MO2: el payload que manda el Ritual de la GUI es ``{}``
(``ritual_runner.dispatch_ritual`` → ``supervisor.dispatch_tool(tool, {})``), así que
sin ``default_profile_getter`` ``LootExecutionParams`` caía a su default de pydantic
(``"Default"``) y ``LootSortingService._ensure_loot_runner`` rebindeaba el runner a
ESE perfil — ``BrokeredLootRunner.for_profile`` devuelve ``self`` solo cuando el
perfil coincide, así que el ``profile=active_profile`` con el que ``app_context``
construye el runner quedaba descartado. Resultado: la GUI ordenaba el load order de
``Default`` mientras el agente LLM ordenaba el de la sesión, sobre el MISMO
``plugins.txt``/``loadorder.txt``; el modal HITL nombraba ``Default``; y el
snapshot/rollback obtiene sus targets desde ``mutation_targets`` del runner YA
rebindeado (``LootSortingService._resolve_load_order_for_runner``): con LOOT
rebindeado a ``Default``, ordenaba Y protegía ``Default`` — no ``PathResolver``.
El desplazamiento era coherente, no un archivo mutado sin red.

El mecanismo es el mismo que ya usan los dos hermanos de esta carpeta:
``ValidatePluginLimitStrategy`` (``default_profile_getter``) y
``GenerateBashedPatchStrategy`` (``profile or get_active_profile()``). Ancla:
``tests/test_perfil_sesion_ritual_gui.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from sky_claw.app.comandos import ordenar_loot
from sky_claw.app.orchestrator.tool_strategies.base import ResultadoAntesDeAprobarError

if TYPE_CHECKING:
    from sky_claw.app.core.models import LootExecutionParams
    from sky_claw.local.tools.loot_service import LootSortingService


class ExecuteLootSortingStrategy:
    """Adaptador de la GUI: la definición del comando vive en ``sky_claw.app.comandos.ordenar_loot``."""

    name = ordenar_loot.NOMBRE_GUI

    def __init__(
        self,
        service: LootSortingService,
        default_profile_getter: Callable[[], str],
    ) -> None:
        self.service = service
        self.default_profile_getter = default_profile_getter

    def validate_for_approval(self, payload_dict: dict[str, Any]) -> None:
        self._parse_params(payload_dict)

    def describe_for_approval(self, payload_dict: dict[str, Any]) -> str:
        return ordenar_loot.texto_de_aprobacion(self._parse_params(payload_dict)).detalle

    async def prepare_for_approval(self, payload_dict: dict[str, Any]) -> None:
        params = self._parse_params(payload_dict)
        # H-6: si el backend no puede servir la corrida, se corta acá, antes del gate: no se pregunta, y el
        # gate devuelve la respuesta tipada del servicio tal cual (la misma forma que si hubiera corrido).
        sin_correr = await ordenar_loot.respuesta_si_no_puede_correr(self.service, params)
        if sin_correr is not None:
            raise ResultadoAntesDeAprobarError(sin_correr)
        await ordenar_loot.preparar_aprobacion(self.service, params)

    def clear_approval_preparation(self, payload_dict: dict[str, Any]) -> None:
        ordenar_loot.limpiar_aprobacion(self.service, self._parse_params(payload_dict))

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        return await self.service.sort_load_order(self._parse_params(payload_dict))

    def _parse_params(self, payload_dict: dict[str, Any]) -> LootExecutionParams:
        return ordenar_loot.armar_parametros(payload_dict, self.default_profile_getter)
