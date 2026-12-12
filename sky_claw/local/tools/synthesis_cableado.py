"""Cableado de arranque del backend de Synthesis (PR-4a, ADR 0019 §3.2).

``AppContext`` resuelve UNA vez por arranque qué recibe ``SynthesisPipelineService``: el selector
``synthesis_backend`` de la config, el broker VFS, el ``instance_id`` y el ``PreparadorFase1`` con rutas
reales. La cadena ``AppContext → bootloader → SupervisorAgent → composición`` lo lleva sin
reinterpretarlo a los dos constructores del servicio y a la strategy del dispatcher.

Reglas (paridad E3-R3 con ``_resolver_estrategia_de_dyndolod``):

- El backend sale SOLO de la clave explícita. ``standalone`` no recibe broker, ``instance_id`` ni Fase 1
  aunque existan: su presencia no elige el backend.
- Pedir otro backend y no poder cumplirlo no degrada. Sin ``dotnet`` x64 válido, ``git`` existente o
  ``HITLGuard``, el cableado queda sin preparador (el servicio falla cerrado sin Fase 1). Un selector
  inválido se conserva como texto y el guard del servicio lo rechaza: nunca se convierte en
  ``standalone``.
- La ejecución brokered pasa por la barrera ``_CONTENCION_SYNTHESIS_VERIFICADA`` (ADR 0019 §4). Este
  módulo no la mira ni la cambia.
"""

from __future__ import annotations

import logging
import pathlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sky_claw.config import SystemPaths
from sky_claw.local.mo2.brokered_synthesis import dominio_de_visibilidad_del_backend

if TYPE_CHECKING:
    from sky_claw.app.security.hitl import HITLGuard
    from sky_claw.local.mo2.brokered_synthesis import VfsBrokerProtocol
    from sky_claw.local.tools.synthesis_fase1 import PreparadorFase1Protocol

logger = logging.getLogger(__name__)

#: Subcarpeta de la caché de la Fase 1 bajo el estado durable por usuario (ORC-005).
_SUBCARPETA_DE_CACHE = "synthesis_cache"
#: Subcarpeta de los ``SynthesisPreset`` por ``(settings, perfil)`` (PR-4b3).
_SUBCARPETA_DE_PRESETS = "synthesis_presets"


@dataclass(frozen=True, slots=True)
class CableadoDeSynthesis:
    """Lo que recibe ``SynthesisPipelineService`` en este arranque. ``motivo`` explica una Fase 1 ausente."""

    backend: str
    vfs_broker: VfsBrokerProtocol | None
    instance_id: str | None
    preparador_fase1: PreparadorFase1Protocol | None
    motivo: str | None

    def como_kwargs_del_servicio(self) -> dict[str, Any]:
        """Los cuatro kwargs del backend que exige el censo de constructores del servicio."""
        return {
            "synthesis_backend": self.backend,
            "vfs_broker": self.vfs_broker,
            "instance_id": self.instance_id,
            "preparador_fase1": self.preparador_fase1,
        }


def raiz_de_cache_de_synthesis() -> pathlib.Path:
    """Caché persistente de la Fase 1, independiente del ``cwd`` (no ``.skyclaw_backups/``)."""
    return SystemPaths.runtime_state_dir() / _SUBCARPETA_DE_CACHE


def raiz_de_presets_de_synthesis() -> pathlib.Path:
    """Presets por ``(settings, perfil)``: la Fase 1 los lee y ``fijar_preset_synthesis`` los escribe."""
    return SystemPaths.runtime_state_dir() / _SUBCARPETA_DE_PRESETS


def _ruta_absoluta(valor: object) -> pathlib.Path | None:
    if not isinstance(valor, (str, pathlib.Path)) or not str(valor).strip():
        return None
    ruta = pathlib.Path(str(valor).strip())
    return ruta if ruta.is_absolute() else None


def validar_rutas_de_synthesis(
    *, dotnet: object, git: object
) -> tuple[tuple[pathlib.Path, pathlib.Path] | None, str | None]:
    """``(dotnet, git)`` validados, o ``None`` con el motivo. Nunca lanza.

    Es la ÚNICA regla de admisión de las rutas de la toolchain de Synthesis: la comparten el
    cableado del arranque (Fase 1) y ``setup_tools(tool="synthesis")`` del agente. Dos reglas
    distintas dejarían instalar con una toolchain que el arranque después rechaza (o al revés).
    """
    from sky_claw.local.tools.synthesis_shim import ShimConfigError, validar_dotnet_x64

    ruta_dotnet = _ruta_absoluta(dotnet)
    if ruta_dotnet is None:
        return None, "synthesis_dotnet_path vacío o no absoluto"
    try:
        ruta_dotnet = validar_dotnet_x64(ruta_dotnet)
    except (ShimConfigError, OSError) as exc:
        return None, f"synthesis_dotnet_path inválido: {exc}"
    ruta_git = _ruta_absoluta(git)
    if ruta_git is None:
        return None, "synthesis_git_path vacío o no absoluto"
    try:
        git_existe = ruta_git.is_file()
    except OSError as exc:
        return None, f"synthesis_git_path ilegible: {exc}"
    if not git_existe:
        return None, f"synthesis_git_path no existe: {ruta_git}"
    return (ruta_dotnet, ruta_git), None


def _preparador(
    *,
    dotnet: object,
    git: object,
    cache_raiz: pathlib.Path,
    hitl: HITLGuard | None,
) -> tuple[PreparadorFase1Protocol | None, str | None]:
    """El ``PreparadorFase1`` real, o ``None`` con el motivo. Nunca lanza."""
    from sky_claw.local.tools.synthesis_fase1 import PreparadorFase1

    if hitl is None:
        return None, "sin HITLGuard: la Fase 1 exige aprobar el egress de red"
    rutas, motivo = validar_rutas_de_synthesis(dotnet=dotnet, git=git)
    if rutas is None:
        return None, motivo
    ruta_dotnet, ruta_git = rutas
    preparador = PreparadorFase1(
        dotnet=ruta_dotnet,
        git=ruta_git,
        cache_raiz=cache_raiz,
        hitl=hitl,
        directorio_de_presets=raiz_de_presets_de_synthesis(),
    )
    return preparador, None


def resolver_cableado_de_synthesis(
    *,
    backend: object,
    broker: VfsBrokerProtocol | None,
    instance_id: str | None,
    dotnet: object,
    git: object,
    cache_raiz: pathlib.Path,
    hitl: HITLGuard | None,
) -> CableadoDeSynthesis:
    """Resuelve el cableado del arranque sin lanzar nunca (ver las reglas del módulo)."""
    selector = backend if isinstance(backend, str) else repr(backend)
    if dominio_de_visibilidad_del_backend(selector) == "physical":
        return CableadoDeSynthesis(
            backend=selector, vfs_broker=None, instance_id=None, preparador_fase1=None, motivo=None
        )
    preparador, motivo = _preparador(dotnet=dotnet, git=git, cache_raiz=cache_raiz, hitl=hitl)
    if motivo is not None:
        logger.warning(
            "Synthesis %r sin Fase 1 (el servicio fallará cerrado): %s",
            selector,
            motivo,
            extra={"pipeline_stage": 7, "tx_id": None},
        )
    return CableadoDeSynthesis(
        backend=selector,
        vfs_broker=broker,
        instance_id=instance_id,
        preparador_fase1=preparador,
        motivo=motivo,
    )


__all__ = [
    "CableadoDeSynthesis",
    "raiz_de_cache_de_synthesis",
    "raiz_de_presets_de_synthesis",
    "resolver_cableado_de_synthesis",
    "validar_rutas_de_synthesis",
]
