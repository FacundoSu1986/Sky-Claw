"""BodySlide PR 4b2a/4b2b — la superficie GUI de BodySlide en el dispatcher (D-L del brief PR 4).

Brief: ``docs/design/specs/2026-12-06-bodyslide-pr4-brief.md`` §3 (D-I, D-J, D-J2, D-K, D-L).

Las cuatro tools trabajan sobre el MISMO ``CableadoDeBodySlide`` que usa el agente LLM: lo publica el
``AsyncToolRegistry`` y ``AppContext`` se lo entrega al supervisor. Ninguna resuelve el ejecutable, el
destino ni los presets por su cuenta. Las dos que tocan el servicio lo construyen con los mismos
argumentos que la tool del agente (``tests/test_bodyslide_superficie_gui.py`` lo verifica por AST).

- ``listar_grupos_bodyslide`` — solo lectura, sin gate (PR 4b2b): los grupos del catálogo que el runner
  acepta, para que la vista ofrezca una lista en vez de un campo de texto.
- ``leer_eleccion_bodyslide`` — solo lectura, sin gate: la lista verificada del grupo (D-J), el preset
  guardado, la sugerencia (D-J2, D-K) y los choques de salida con su ganador (D-N7). Nunca escribe ni elige.
- ``guardar_preset_bodyslide`` — sin gate HITL: al dispatcher solo llega la GUI (``ritual_runner``) y la
  confirmación es el clic del operador en la vista (D-I). Guarda con la MISMA función que la tool
  ``save_bodyslide_preset`` del agente, que relee el disco y cambia solo la entrada del grupo.
- ``guardar_ganador_bodyslide`` — sin gate HITL, por el mismo motivo: la confirmación es el clic
  del operador al elegir el outfit ganador de la clave en conflicto (D-N7). Guarda con la MISMA
  función que la tool ``save_bodyslide_winner`` del agente, que relee el disco y cambia solo la
  entrada de la clave.
- ``run_bodyslide`` — destructiva, en ``DESTRUCTIVE_TOOL_PATTERNS``: corre
  ``BodySlidePipelineService.ejecutar``, el mismo dueño del lock, el journal, el destino y la
  certificación que usa el agente. El preset es OBLIGATORIO (PR 4b2b, review Codex #1122): el cartel de
  aprobación nombra el preset exacto y la corrida usa ese valor, así que guardar otro mientras se espera
  la aprobación no cambia lo que se construye (con la barrera alta, el servicio rechaza un preset distinto
  del guardado sin spawn).

El grupo, el preset y ``build_morphs`` salen del payload; el perfil, la instancia MO2 y el ejecutable no:
son los de la sesión.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sky_claw.local.tools.bodyslide_cableado import CableadoDeBodySlide

logger = logging.getLogger(__name__)

#: Sin cableado no hay BodySlide en esta sesión (tests, arranque sin el registry del agente).
MOTIVO_SIN_CABLEADO = "BodySlide no está disponible en esta sesión: falta su configuración."


def _fallo(mensaje: str, **campos: Any) -> dict[str, Any]:
    return {"success": False, "message": mensaje, **campos}


def _exigir_claves(payload: dict[str, Any], *, obligatorias: set[str], opcionales: set[str]) -> str | None:
    """El motivo del rechazo si el payload trae claves de más o le falta alguna; ``None`` si está bien."""
    sobrantes = payload.keys() - obligatorias - opcionales
    if sobrantes:
        return f"Claves no admitidas: {sorted(sobrantes)}."
    faltantes = obligatorias - payload.keys()
    if faltantes:
        return f"Faltan claves: {sorted(faltantes)}."
    return None


def _grupo_del_payload(payload: dict[str, Any]) -> str | None:
    grupo = payload.get("group")
    if not isinstance(grupo, str) or not grupo.strip():
        return None
    return grupo


async def _servicio(cableado: CableadoDeBodySlide, *, lock_manager: Any, snapshot_manager: Any) -> Any:
    """El servicio de la sesión, con los mismos argumentos que construye la tool del agente."""
    from sky_claw.local.tools.bodyslide_service import BodySlidePipelineService

    # El runner valida el ejecutable contra el sandbox y el destino lee la identidad de la máquina:
    # los dos tocan el disco, así que corren fuera del event loop de la GUI.
    runner = await asyncio.to_thread(cableado.runner)
    publicacion = await asyncio.to_thread(cableado.destino)
    return BodySlidePipelineService(
        runner=runner,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        publicacion=publicacion,
        presets=cableado.presets,
        ganadores=cableado.ganadores,
    )


class ListarGruposBodySlideStrategy:
    """Los grupos que la vista ofrece: los del catálogo del perfil que el runner acepta. Solo lectura."""

    name = "listar_grupos_bodyslide"

    def __init__(self, *, cableado: CableadoDeBodySlide | None, lock_manager: Any, snapshot_manager: Any) -> None:
        self._cableado = cableado
        self._lock_manager = lock_manager
        self._snapshot_manager = snapshot_manager

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        motivo = _exigir_claves(payload_dict, obligatorias=set(), opcionales=set())
        if motivo is not None:
            return _fallo(motivo)
        if self._cableado is None:
            return _fallo(MOTIVO_SIN_CABLEADO)
        from sky_claw.local.tools.bodyslide_sugerencia import PresetsNoLegiblesError

        servicio = await _servicio(
            self._cableado, lock_manager=self._lock_manager, snapshot_manager=self._snapshot_manager
        )
        try:
            grupos = await servicio.grupos_disponibles()
        except PresetsNoLegiblesError as exc:
            # Sin catálogo legible no se ofrece una lista inventada: la vista muestra el motivo.
            return _fallo(f"No se pudo leer la lista de grupos de BodySlide: {exc}")
        return {"success": True, "message": "", "grupos": list(grupos)}


class LeerEleccionBodySlideStrategy:
    """La vista de elección de un grupo: lista verificada, preset guardado y sugerencia. Solo lectura."""

    name = "leer_eleccion_bodyslide"

    def __init__(self, *, cableado: CableadoDeBodySlide | None, lock_manager: Any, snapshot_manager: Any) -> None:
        self._cableado = cableado
        self._lock_manager = lock_manager
        self._snapshot_manager = snapshot_manager

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        motivo = _exigir_claves(payload_dict, obligatorias={"group"}, opcionales=set())
        grupo = _grupo_del_payload(payload_dict)
        if motivo is not None or grupo is None:
            return _fallo(motivo or "Falta 'group'.")
        if self._cableado is None:
            return _fallo(MOTIVO_SIN_CABLEADO)
        from sky_claw.local.tools.bodyslide_sugerencia import PresetsNoLegiblesError, eleccion_como_dict

        servicio = await _servicio(
            self._cableado, lock_manager=self._lock_manager, snapshot_manager=self._snapshot_manager
        )
        try:
            eleccion = await servicio.eleccion_de_preset(grupo)
        except PresetsNoLegiblesError as exc:
            # Sin lista verificada no se ofrece una inventada: la vista muestra el motivo.
            return _fallo(f"No se pudo leer la lista de presets del grupo: {exc}", group=grupo)
        return {
            "success": True,
            "message": "",
            **eleccion_como_dict(eleccion),
            "ganadores": await self._choques(servicio, grupo),
        }

    @staticmethod
    async def _choques(servicio: Any, grupo: str) -> dict[str, Any]:
        """D-N7: los choques del grupo para el selector. Si no se pueden leer, la lista de presets sigue."""
        from sky_claw.local.tools.bodyslide_catalogo import CatalogoError
        from sky_claw.local.tools.bodyslide_sugerencia import PresetsNoLegiblesError

        try:
            choques = await servicio.eleccion_de_ganadores(grupo)
        except (CatalogoError, PresetsNoLegiblesError, OSError, ValueError) as exc:
            logger.warning("No se pudieron leer los choques de BodySlide del grupo %s: %s", grupo, exc)
            motivo = f"No se pudieron leer los choques del grupo: {exc}"
            return {"choques": [], "sin_clave_comun": [], "error": motivo}
        return {**choques, "error": None}


class GuardarPresetBodySlideStrategy:
    """Guarda el preset que el operador eligió en la vista, con la función que usa el agente (D-H, D-I)."""

    name = "guardar_preset_bodyslide"

    def __init__(self, *, cableado: CableadoDeBodySlide | None) -> None:
        self._cableado = cableado

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        motivo = _exigir_claves(payload_dict, obligatorias={"group", "preset"}, opcionales=set())
        if motivo is not None:
            return _fallo(motivo)
        grupo, preset = payload_dict["group"], payload_dict["preset"]
        if not isinstance(grupo, str) or not isinstance(preset, str):
            return _fallo("'group' y 'preset' tienen que ser texto.")
        if self._cableado is None:
            return _fallo(MOTIVO_SIN_CABLEADO)
        if self._cableado.config_path is None:
            return _fallo("No hay archivo de configuración donde guardar el preset de BodySlide.")
        from sky_claw.local.tools.bodyslide_presets import (
            PresetNoGuardableError,
            PresetsIlegiblesError,
            guardar_preset_de_grupo_bloqueante,
            validar_par_guardable,
        )

        try:
            validar_par_guardable(grupo, preset)
        except PresetNoGuardableError as exc:
            return _fallo(f"El preset no se guardó: {exc}")
        try:
            await guardar_preset_de_grupo_bloqueante(self._cableado.config_path, grupo, preset)
        # Los mismos errores que atrapa ``save_bodyslide_preset`` del agente.
        except (PresetNoGuardableError, PresetsIlegiblesError, OSError, ValueError) as exc:
            logger.warning("No se pudo guardar el preset de BodySlide del grupo %s: %s", grupo, exc)
            return _fallo(f"El preset no se guardó: {exc}")
        return {"success": True, "message": "", "group": grupo, "preset": preset}


class GuardarGanadorBodySlideStrategy:
    """Guarda el outfit ganador que el operador eligió para una clave en conflicto, con la función que usa el agente (D-N7)."""

    name = "guardar_ganador_bodyslide"

    def __init__(self, *, cableado: CableadoDeBodySlide | None) -> None:
        self._cableado = cableado

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        motivo = _exigir_claves(payload_dict, obligatorias={"group", "key", "outfit"}, opcionales=set())
        if motivo is not None:
            return _fallo(motivo)
        grupo, clave, outfit = payload_dict["group"], payload_dict["key"], payload_dict["outfit"]
        if not all(isinstance(v, str) for v in (grupo, clave, outfit)):
            return _fallo("'group', 'key' y 'outfit' tienen que ser texto.")
        if self._cableado is None:
            return _fallo(MOTIVO_SIN_CABLEADO)
        if self._cableado.config_path is None:
            return _fallo("No hay archivo de configuración donde guardar el ganador de BodySlide.")
        if self._cableado.destino is None:
            return _fallo("El ganador no se guardó: sin destino no se puede validar contra el catálogo vigente.")
        from sky_claw.local.tools.bodyslide_catalogo import CatalogoError
        from sky_claw.local.tools.bodyslide_headless import HeadlessContractError, validar_nombre_de_grupo
        from sky_claw.local.tools.bodyslide_presets import (
            GanadoresIlegiblesError,
            GanadorNoGuardableError,
            _validar_ganador,
            guardar_ganador_de_clave_bloqueante,
        )
        from sky_claw.local.tools.bodyslide_seleccion import validar_candidato_de_choque
        from sky_claw.local.tools.bodyslide_service import salidas_vigentes_de_grupo
        from sky_claw.local.tools.bodyslide_sugerencia import PresetsNoLegiblesError

        try:
            validar_nombre_de_grupo(grupo)
        except HeadlessContractError as exc:
            return _fallo(f"El ganador no se guardó: el grupo no cumple el contrato de nombres ({exc})")
        try:
            _validar_ganador(grupo, clave, outfit)
        except GanadorNoGuardableError as exc:
            return _fallo(f"El ganador no se guardó: {exc}")
        try:
            destino = self._cableado.destino

            def _candidatos() -> Any:
                assert destino is not None
                return salidas_vigentes_de_grupo(destino(), grupo).conflictos_de_clave

            validar_candidato_de_choque(await asyncio.to_thread(_candidatos), clave, outfit)
        except (HeadlessContractError, CatalogoError, PresetsNoLegiblesError, OSError, ValueError) as exc:
            return _fallo(f"El ganador no se guardó: {exc}")
        try:
            await guardar_ganador_de_clave_bloqueante(self._cableado.config_path, grupo, clave, outfit)
        # Los mismos errores que atrapa ``save_bodyslide_winner`` del agente.
        except (GanadorNoGuardableError, GanadoresIlegiblesError, OSError, ValueError) as exc:
            logger.warning("No se pudo guardar el ganador de BodySlide del grupo %s: %s", grupo, exc)
            return _fallo(f"El ganador no se guardó: {exc}")
        return {"success": True, "message": "", "group": grupo, "key": clave, "outfit": outfit}


class RunBodySlideStrategy:
    """Corre BodySlide para un grupo por el servicio compartido. Destructiva: la protege el gate HITL."""

    name = "run_bodyslide"

    def __init__(self, *, cableado: CableadoDeBodySlide | None, lock_manager: Any, snapshot_manager: Any) -> None:
        self._cableado = cableado
        self._lock_manager = lock_manager
        self._snapshot_manager = snapshot_manager

    def validate_for_approval(self, payload_dict: dict[str, Any]) -> None:
        """El gate rechaza antes de preguntar lo que la corrida no honraría (review Qodo #1122: sin cableado)."""
        motivo = self._motivo_de_rechazo(payload_dict)
        if motivo is None and self._cableado is None:
            motivo = MOTIVO_SIN_CABLEADO
        if motivo is not None:
            raise ValueError(motivo)

    def describe_for_approval(self, payload_dict: dict[str, Any]) -> str:
        """El cartel nombra el preset exacto que la corrida va a usar: el del payload, que es obligatorio."""
        return (
            f"Construir las mallas de BodySlide del grupo {payload_dict.get('group')!r} "
            f"con el preset {payload_dict.get('preset')!r}."
        )

    @staticmethod
    def _motivo_de_rechazo(payload_dict: dict[str, Any]) -> str | None:
        motivo = _exigir_claves(payload_dict, obligatorias={"group", "preset"}, opcionales={"build_morphs"})
        if motivo is not None:
            return motivo
        if _grupo_del_payload(payload_dict) is None:
            return "Falta 'group'."
        preset = payload_dict.get("preset")
        if not isinstance(preset, str) or not preset.strip():
            # Review Codex #1122: sin preset, lo que se construye no es lo que el operador aprobó.
            return "Falta 'preset': la corrida usa el preset que el operador eligió y aprobó."
        if not isinstance(payload_dict.get("build_morphs", True), bool):
            return "'build_morphs' tiene que ser verdadero o falso."
        return None

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        motivo = self._motivo_de_rechazo(payload_dict)
        if motivo is not None:
            return _fallo(motivo)
        if self._cableado is None:
            return _fallo(MOTIVO_SIN_CABLEADO)
        servicio = await _servicio(
            self._cableado, lock_manager=self._lock_manager, snapshot_manager=self._snapshot_manager
        )
        resultado = await servicio.ejecutar(
            group=payload_dict["group"],
            preset=payload_dict["preset"],
            build_morphs=payload_dict.get("build_morphs", True),
        )
        # PR 3c (D-F): el veredicto del contrato viaja primero y aparte de ``success``/``message``, igual
        # que en la tool del agente.
        salida = {"estado_contrato": resultado.estado.value, **resultado.payload}
        if "success" not in salida:
            # Las ramas legacy del servicio (runner ausente, protección faltante) traen solo ``error``. Esta
            # tool es nueva y emite el contrato ``success``/``message`` de AGENTS.md; la traducción la hace
            # la única pieza que conoce las claves legacy. La clave ``error`` se conserva.
            from sky_claw.local.tools.tool_result import normalize_tool_result

            normalizado = normalize_tool_result(salida)
            salida["success"] = normalizado["success"]
            salida["message"] = normalizado["message"]
        return salida


__all__ = [
    "MOTIVO_SIN_CABLEADO",
    "GuardarGanadorBodySlideStrategy",
    "GuardarPresetBodySlideStrategy",
    "LeerEleccionBodySlideStrategy",
    "ListarGruposBodySlideStrategy",
    "RunBodySlideStrategy",
]
