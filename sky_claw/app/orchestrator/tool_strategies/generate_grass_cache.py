"""Strategy destructiva del precache de grass (PR-5) — gate HITL obligatorio.

Lanza el ritual completo (Fases B→D): perfil clonado + mod de config +
crash-loop de SkyrimSE.exe durante horas. Es una operación de larga duración
que muta el árbol MO2, así que:

- vive en ``DESTRUCTIVE_TOOL_PATTERNS`` (gate único, PR #173);
- ``validate_for_approval`` corta payloads malformados ANTES de molestar al
  operador (worldspaces vacío escanearía TODO el load order);
- ``describe_for_approval`` resume lo que el humano aprueba: worldspaces, mods
  a desactivar, presupuestos, y — crítico — si se saltea el guard Stage 5→8.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sky_claw.app.orchestrator.tool_strategies.base import ResultadoAntesDeAprobarError
from sky_claw.local.tools.grass_cache_service import GenerateGrassCacheParams

if TYPE_CHECKING:
    from sky_claw.local.tools.grass_cache_service import GrassCacheService


class GenerateGrassCacheStrategy:
    """Adaptador delgado servicio→dispatcher con capacidades HITL."""

    name = "generate_grass_cache"

    def __init__(self, service: GrassCacheService) -> None:
        self.service = service

    def validate_for_approval(self, payload_dict: dict[str, Any]) -> None:
        """Levanta si el payload es inválido — sin prompt HITL en vano."""
        self._parse_params(payload_dict)

    async def prepare_for_approval(self, payload_dict: dict[str, Any]) -> None:
        rechazo = self.service.rechazo_de_generacion()
        if rechazo is not None:
            raise ResultadoAntesDeAprobarError(rechazo)

    def describe_for_approval(self, payload_dict: dict[str, Any]) -> str:
        """Resumen operador-legible de lo que se aprueba (sin claves sensibles)."""
        params = self._parse_params(payload_dict)
        partes = [
            f"worldspaces={params.worldspaces!r}",
            f"conflicting_mods={params.conflicting_mods!r}",
            f"mode={params.mode!r}",
        ]
        if params.mode == "rebuild":
            # Lo que el humano tiene que saber ANTES de aprobar: esto borra.
            if getattr(self.service, "tiene_vfs_broker", None) is True and not params.ack_usvfs_no_verificado:
                partes.append(
                    "REBUILD: regenera el caché desde cero (NGIO borra el anterior); con VFS Broker se exigirá "
                    "verificación I-2 del clon y atestación del perfil antes de lanzar NGIO (fail-closed)"
                )
            else:
                partes.append("REBUILD: regenera el caché desde cero (NGIO borra el anterior)")
        if params.mode == "new":
            # NEW también escribe el flag vacío: el mismo disparador de borrado.
            # Como describe_for_approval corre ANTES de clonar, no afirma que I-2 ya esté verificada.
            if getattr(self.service, "tiene_vfs_broker", None) is True and not params.ack_usvfs_no_verificado:
                partes.append(
                    "NEW: escribe el flag vacío — con VFS Broker se exigirá verificación I-2 del clon "
                    "y atestación del perfil antes de lanzar NGIO (fail-closed)"
                )
            else:
                partes.append(
                    "NEW: escribe el flag vacío — cobertura USVFS sin demostrar: puede borrar .cgid de mods habilitados"
                )
        if params.ack_usvfs_no_verificado:
            # El respaldo cubre overwrite/Grass, no el overlay de los mods.
            partes.append(
                "ack_usvfs_no_verificado=True (el respaldo NO cubre .cgid de mods habilitados: cobertura VFS sin demostrar)"
            )
        if params.max_runtime_s is not None:
            partes.append(f"max_runtime_s={params.max_runtime_s!r}")
        if params.max_restarts is not None:
            partes.append(f"max_restarts={params.max_restarts!r}")
        if params.force_stage_guard:
            # P0-C: el campo quedó INERTE. Se declara igual para que el operador
            # no crea que el guard LOOT→grass puede saltearse.
            partes.append("force_stage_guard=True (INERTE: el guard LOOT→grass NO se saltea)")
        return ", ".join(partes)

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        return await self.service.generate(payload_dict)

    @staticmethod
    def _parse_params(payload_dict: dict[str, Any]) -> GenerateGrassCacheParams:
        return GenerateGrassCacheParams(**payload_dict)
