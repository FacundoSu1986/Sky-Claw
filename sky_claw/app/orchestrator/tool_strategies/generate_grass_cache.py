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

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from sky_claw.app.orchestrator.tool_strategies.base import ResultadoAntesDeAprobarError
from sky_claw.app.orchestrator.tool_strategies.middleware import hitl_invocation_state
from sky_claw.local.tools.grass_cache_service import GenerateGrassCacheParams
from sky_claw.local.tools.grass_preparacion import PlanDeGeneracion, resumir_mundos

if TYPE_CHECKING:
    from sky_claw.local.tools.grass_cache_service import GrassCacheService


class GenerateGrassCacheStrategy:
    """Adaptador delgado servicio→dispatcher con capacidades HITL."""

    name = "generate_grass_cache"

    def __init__(self, service: GrassCacheService, perfil: Callable[[], str] | None = None) -> None:
        self.service = service
        self._perfil = perfil

    def validate_for_approval(self, payload_dict: dict[str, Any]) -> None:
        """Levanta si el payload es inválido — sin prompt HITL en vano."""
        self._parse_params(payload_dict)

    async def prepare_for_approval(self, payload_dict: dict[str, Any]) -> None:
        parametros = self._parse_params(payload_dict)
        preparado = await self.service.preparar_generacion(payload_dict)
        if not isinstance(preparado, PlanDeGeneracion):
            raise ResultadoAntesDeAprobarError(preparado)
        # La lista de xEdit también termina en el INI. Se valida igual que una lista explícita.
        self._parse_params({**payload_dict, "worldspaces": list(preparado.mundos)})
        estado = hitl_invocation_state()
        if estado is None:
            raise RuntimeError("Falta la solicitud de aprobación de la caché de pasto.")
        estado[self.name] = (parametros, preparado)

    def clear_approval_preparation(self, payload_dict: dict[str, Any]) -> None:
        if (estado := hitl_invocation_state()) is not None:
            estado.pop(self.name, None)

    def describe_for_approval(self, payload_dict: dict[str, Any]) -> str:
        """Resumen operador-legible de lo que se aprueba (sin claves sensibles)."""
        params = self._parse_params(payload_dict)
        estado = hitl_invocation_state()
        preparado: PlanDeGeneracion | None = estado[self.name][1] if estado and self.name in estado else None
        mundos = preparado.mundos if preparado else tuple(params.worldspaces or ())
        perfil = f" para {self._perfil()}" if self._perfil else ""
        partes = [
            f"Generar la caché de pasto{perfil} (mode={params.mode!r}).",
            "Se abrirá Skyrim y se reiniciará si se cae. Puede tardar horas.",
        ]
        if params.mode == "rebuild":
            # Lo que el humano tiene que saber ANTES de aprobar: esto borra.
            if getattr(self.service, "tiene_vfs_broker", None) is True and not params.ack_usvfs_no_verificado:
                partes.append(
                    "REBUILD regenera desde cero. NGIO borra la caché anterior. Antes de abrir Skyrim se exigirá "
                    "un respaldo verificado, la comprobación del clon (I-2) y la del perfil."
                )
            else:
                partes.append("REBUILD: regenera el caché desde cero (NGIO borra el anterior)")
        if params.mode == "new":
            # NEW también escribe el flag vacío: el mismo disparador de borrado.
            # Como describe_for_approval corre ANTES de clonar, no afirma que I-2 ya esté verificada.
            if getattr(self.service, "tiene_vfs_broker", None) is True and not params.ack_usvfs_no_verificado:
                partes.append(
                    "NEW crea una caché nueva. Antes de abrir Skyrim se exigirá comprobar el perfil y que el clon "
                    "aísle las cachés de los mods (I-2)."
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
        if params.mode == "resume":
            partes.append("Continuar desde el progreso comprobado.")
        # El primer aviso incluye el cambio de INI, cuando lo hay. Debe entrar incluso si se corta la lista de mundos.
        if preparado and preparado.avisos:
            partes.append(preparado.avisos[0])
        partes.append(f"Mundos ({len(mundos)}): {resumir_mundos(mundos)}")
        if params.conflicting_mods:
            partes.append(f"Desactivar sólo en la copia: {resumir_mundos(params.conflicting_mods)}")
        if preparado:
            partes.extend(preparado.avisos[1:])
        if params.max_runtime_s is not None:
            partes.append(f"max_runtime_s={params.max_runtime_s!r}")
        if params.max_restarts is not None:
            partes.append(f"max_restarts={params.max_restarts!r}")
        if params.force_stage_guard:
            # P0-C: el campo quedó INERTE. Se declara igual para que el operador
            # no crea que el guard LOOT→grass puede saltearse.
            partes.append("force_stage_guard=True (INERTE: el guard LOOT→grass NO se saltea)")
        return "\n".join(partes)

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        estado = hitl_invocation_state()
        if estado is None:
            return await self.service.generate(payload_dict)
        parametros, plan = estado[self.name]
        if self._parse_params(payload_dict) != parametros:
            return {"success": False, "message": "Cambió el pedido durante la aprobación. Volvé a solicitarlo."}
        return await self.service.generate(payload_dict, plan=plan)

    @staticmethod
    def _parse_params(payload_dict: dict[str, Any]) -> GenerateGrassCacheParams:
        return GenerateGrassCacheParams(**payload_dict)


class EstadoGrassStrategy:
    """El diagnóstico de la caché local es de sólo lectura y no necesita iniciar xEdit."""

    name = "grass_status"

    def __init__(self, service: GrassCacheService) -> None:
        self.service = service

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        if payload_dict:
            raise ValueError("La consulta de la caché no recibe parámetros.")
        return await self.service.estado()


class ConsumoGrassStrategy:
    """Publicar y activar o desactivar la caché del perfil de sesión, con MO2 cerrado."""

    def __init__(self, service: GrassCacheService, perfil: Callable[[], str], *, activar: bool) -> None:
        self.service = service
        self._perfil = perfil
        self._activar = activar
        self.name = "activate_grass_cache" if activar else "deactivate_grass_cache"

    def validate_for_approval(self, payload_dict: dict[str, Any]) -> None:
        if payload_dict:
            raise ValueError("La activación y la desactivación usan exclusivamente el perfil de la sesión.")

    async def prepare_for_approval(self, payload_dict: dict[str, Any]) -> None:
        preparado = await self.service.preparar_conmutacion(activar=self._activar)
        if isinstance(preparado, dict):
            raise ResultadoAntesDeAprobarError(preparado)
        estado = hitl_invocation_state()
        if estado is None:
            raise RuntimeError("Falta la solicitud de aprobación de la caché de pasto.")
        estado[self.name] = preparado

    def clear_approval_preparation(self, payload_dict: dict[str, Any]) -> None:
        if (estado := hitl_invocation_state()) is not None:
            estado.pop(self.name, None)

    def describe_for_approval(self, payload_dict: dict[str, Any]) -> str:
        if self._activar:
            # Va antes que el resto: el detalle se corta por el final y esto cambia lo que hay ahora en disco.
            pendientes: tuple[str, ...] = (hitl_invocation_state() or {}).get(self.name, ())
            recuperar = (
                f"Antes, intentar recuperar una operación que quedó a medias: {'; '.join(pendientes)}. "
                "Si no se puede, no se activa. "
                if pendientes
                else ""
            )
            return (
                f"Publicar y activar la caché de pasto certificada de {self._perfil()}. {recuperar}Se apartarán sus archivos "
                "de overwrite y se habilitarán el mod de caché y Grass Cache Helper NG en el perfil. "
                "Si GrassControl.ini está en overwrite, pasará al mod que lo provee y se conservará su versión anterior."
            )
        return (
            f"Desactivar la caché de pasto y Grass Cache Helper NG en {self._perfil()}. "
            "Los archivos generados se conservan."
        )

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        self.validate_for_approval(payload_dict)
        return await self.service.activar() if self._activar else await self.service.desactivar()
