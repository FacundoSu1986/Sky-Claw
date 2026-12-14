"""BodySlide desde el agente LLM como trabajo en segundo plano (PR 2c-2a, R-8 del brief).

**El problema que cierra.** El round de tools del router corta cada llamada a
``DEFAULT_TOOL_ROUND_TIMEOUT`` (120 s) **cancelándola**. Desde 2c-1, una
cancelación con el proceso de BodySlide lanzado deja el journal de la config en
``LANZADO`` (HOLD sin restaurar, hasta tener evidencia de terminalidad). Con la
corrida dentro del round, un build de más de 120 s terminaba siempre en HOLD.

**La forma.** El mismo patrón que la admisión al xEdit Bridge (ADR 0018) y la
etapa 9 (#661): ``run_bodyslide`` lanza un TRABAJO, uno a la vez, y responde
enseguida con su ``trabajo_id``. El resultado llega por la superficie de avisos
del guard (``HITLGuard.notify_operator``).

**Un recurso, una autoridad.** El trabajo no orquesta nada: ejecuta
``run_bodyslide_batch``, que delega en el único ``BodySlidePipelineService``
(lock ``bodyslide-meshes``, journal, cuarentena y move-aside). El gestor solo
decide CUÁNDO corre, nunca CÓMO.

**Apagado.** ``AppContext`` registra :meth:`GestorDeTrabajosDeBodySlide.cerrar`
en su cleanup. Cancelar la task viva sigue la regla de 2c-1: si el proceso ya
estaba lanzado, el journal queda en ``LANZADO`` (HOLD); nunca se restaura a
ciegas.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import pathlib
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from sky_claw.app.agent.tools.aprobacion_corridas import Aprobador
from sky_claw.app.agent.tools.job_ids import nuevo_id_de_trabajo
from sky_claw.app.agent.tools.system_tools import run_bodyslide_batch
from sky_claw.app.security.hitl import Decision, new_hitl_request_id
from sky_claw.app.security.sanitize import sanitize_for_prompt

logger = logging.getLogger(__name__)

EstadoDeTrabajo = Literal["en_curso", "exitoso", "fallido", "cancelado"]

#: Cota del aviso de cancelación: corre DURANTE el apagado, y un canal lento no puede retenerlo.
PLAZO_DEL_AVISO_DE_CANCELACION_S = 3.0

#: Lo que ve el agente si la sesión no armó el gestor (fail-closed: sin gestor no hay corrida).
MOTIVO_SIN_GESTOR = (
    "BodySlide no está disponible en esta sesión: corre como trabajo en segundo plano y esta sesión "
    "no tiene gestor de trabajos de BodySlide. No se lanzó nada."
)

#: Largo máximo del detalle de fallo dentro del aviso (el canal remoto no es un log).
_MAXIMO_DETALLE = 600


@dataclass
class TrabajoDeBodySlide:
    """Una corrida de BodySlide lanzada desde el agente LLM."""

    id: str
    parametros: dict[str, Any]
    iniciado_en: float
    estado: EstadoDeTrabajo = "en_curso"
    terminado_en: float | None = None
    resultado: dict[str, Any] | None = None
    tarea: asyncio.Task[None] | None = field(default=None, repr=False)

    def resumen(self) -> dict[str, Any]:
        """Estado serializable para ``bodyslide_status`` (sin la task)."""
        datos: dict[str, Any] = {
            "trabajo_id": self.id,
            "estado": self.estado,
            "parametros": dict(self.parametros),
            "iniciado_en": self.iniciado_en,
            "duracion_segundos": round((self.terminado_en or time.time()) - self.iniciado_en, 1),
        }
        if self.resultado is not None:
            datos["resultado"] = dict(self.resultado)
        return datos


def _detalle_de_fallo(resultado: dict[str, Any]) -> str:
    detalle = resultado.get("message") or resultado.get("error") or "error sin detalle"
    return str(detalle)[:_MAXIMO_DETALLE]


def _aviso_de_fin(trabajo: TrabajoDeBodySlide) -> str:
    """El aviso que recibe el operador cuando la corrida termina."""
    grupo = trabajo.parametros.get("group") or "-"
    duracion = round(((trabajo.terminado_en or time.time()) - trabajo.iniciado_en) / 60, 1)
    if trabajo.estado == "exitoso":
        return f"✅ BodySlide ({grupo}) terminó en {duracion} min."
    if trabajo.estado == "cancelado":
        return (
            f"⏹️ BodySlide ({grupo}) se canceló tras {duracion} min (Sky-Claw se cerró). Si el proceso ya estaba "
            "lanzado, la config de BodySlide queda en espera hasta tener evidencia de que terminó."
        )
    return f"❌ BodySlide ({grupo}) falló tras {duracion} min: {_detalle_de_fallo(trabajo.resultado or {})}"


#: ``estado_contrato`` (D-F de PR 3c) de los resultados que arma el gestor sin respuesta del servicio. Son
#: valores de ``EstadoBodySlide``; este módulo no importa el servicio (censo de importadores), así que el
#: test los verifica contra el vocabulario.
_SIN_ESTADO = "RESULT_WITHOUT_STATE"
_ERROR_DE_EJECUCION = "EXECUTION_ERROR"
#: El mismo veredicto que da el servicio cuando le faltan el lock o los snapshots.
_SIN_PROTECCION = "PROTECTION_MISSING"


def _resultado_desde_json(crudo: str) -> dict[str, Any]:
    """El dict de ``run_bodyslide_batch``. Algo que no sea un objeto JSON es un fallo, nunca un éxito."""
    try:
        datos = json.loads(crudo)
    except (TypeError, ValueError):
        return {
            "estado_contrato": _SIN_ESTADO,
            "success": False,
            "message": "la corrida devolvió una respuesta ilegible",
        }
    if not isinstance(datos, dict):
        return {
            "estado_contrato": _SIN_ESTADO,
            "success": False,
            "message": "la corrida devolvió una respuesta que no es un objeto",
        }
    return datos


class GestorDeTrabajosDeBodySlide:
    """Una corrida de BodySlide a la vez, fuera del round del router, con aviso al terminar.

    ``notificar`` es la superficie de avisos del guard (``HITLGuard.notify_operator``): es
    best-effort y nunca decide el resultado. Lo construye el ``AppContext``, que registra
    :meth:`cerrar` en su cleanup.
    """

    def __init__(self, *, notificar: Callable[[str], Awaitable[None]] | None = None) -> None:
        self._notificar = notificar
        self._actual: TrabajoDeBodySlide | None = None
        # Toda tarea sin terminar, no solo la actual: una corrida queda en estado terminal ANTES de que
        # termine su aviso de fin, y si entra otra en esa ventana, la anterior no puede quedar huérfana.
        self._tareas: set[asyncio.Task[None]] = set()
        # Review CodeRabbit #1024: ``cerrar`` cierra la admisión ANTES de la foto de pendientes. Sin esto, una
        # tool despachada mientras ``cerrar`` espera lanzaría una corrida fuera de la foto: no se cancelaría y
        # sobreviviría al cierre del lock manager y del journal, que ocurre después de este cleanup.
        self._cerrado = False

    @property
    def actual(self) -> TrabajoDeBodySlide | None:
        return self._actual

    def en_curso(self) -> TrabajoDeBodySlide | None:
        """El trabajo vivo, si hay uno."""
        trabajo = self._actual
        if trabajo is None or trabajo.estado != "en_curso":
            return None
        return trabajo

    def iniciar(self, ejecutar: Callable[[], Awaitable[str]], *, parametros: dict[str, Any]) -> dict[str, Any]:
        """Lanza la corrida y responde YA. Sin ``await`` entre el chequeo y la ocupación: no hay carrera."""
        if self._cerrado:
            return {
                "success": False,
                "message": "Sky-Claw se está cerrando: no se lanzó BodySlide",
            }
        vivo = self.en_curso()
        if vivo is not None:
            return {
                "success": False,
                "message": f"ya hay una corrida de BodySlide en curso ({vivo.id}): esperá su aviso",
                "trabajo_id": vivo.id,
                "estado": vivo.estado,
            }
        trabajo = TrabajoDeBodySlide(
            id=nuevo_id_de_trabajo("bodyslide"),
            parametros=dict(parametros),
            iniciado_en=time.time(),
        )
        trabajo.tarea = asyncio.create_task(self._correr(trabajo, ejecutar), name=f"bodyslide-{trabajo.id}")
        self._tareas.add(trabajo.tarea)
        trabajo.tarea.add_done_callback(self._tareas.discard)
        self._actual = trabajo
        return {
            "success": True,
            "message": "",
            "estado": trabajo.estado,
            "trabajo_id": trabajo.id,
            "instrucciones": (
                "BodySlide corre en segundo plano: antes de construir, Sky-Claw le pide la aprobación al operador; "
                "le avisa por su canal cuando termina, y bodyslide_status devuelve el estado y el resultado. No "
                "vuelvas a lanzarlo mientras tanto."
            ),
        }

    async def _correr(self, trabajo: TrabajoDeBodySlide, ejecutar: Callable[[], Awaitable[str]]) -> None:
        try:
            resultado = _resultado_desde_json(await ejecutar())
        except asyncio.CancelledError:
            await self._registrar_cancelacion(trabajo)
            raise
        except Exception as exc:  # noqa: BLE001 -- frontera del trabajo: la tool no debería lanzar
            logger.exception("la corrida de BodySlide (%s) lanzó en vez de devolver su resultado", trabajo.id)
            resultado = {
                "estado_contrato": _ERROR_DE_EJECUCION,
                "success": False,
                "message": f"error inesperado de BodySlide: {exc}",
            }
        await self._terminar(trabajo, resultado)

    async def _terminar(self, trabajo: TrabajoDeBodySlide, resultado: dict[str, Any]) -> None:
        trabajo.resultado = resultado
        trabajo.estado = "exitoso" if resultado.get("success") is True else "fallido"
        trabajo.terminado_en = time.time()
        await self._avisar(_aviso_de_fin(trabajo))

    async def _registrar_cancelacion(self, trabajo: TrabajoDeBodySlide) -> None:
        """Cierra el trabajo como ``cancelado`` y avisa UNA vez (acotado: corre durante el apagado)."""
        if trabajo.estado != "en_curso":
            return
        trabajo.estado = "cancelado"
        trabajo.terminado_en = time.time()
        # Solo el plazo se absorbe: una cancelación de quien espera el aviso (``cerrar`` cancelado, o la corrida
        # cancelada otra vez) se propaga. Review CodeRabbit #1024.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._avisar(_aviso_de_fin(trabajo)), timeout=PLAZO_DEL_AVISO_DE_CANCELACION_S)

    async def _avisar(self, mensaje: str) -> None:
        if self._notificar is None:
            logger.info("BodySlide remoto: %s", mensaje)
            return
        try:
            await self._notificar(mensaje)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- aviso best-effort
            logger.warning("no se pudo avisar al operador del fin de la corrida de BodySlide", exc_info=True)

    async def cerrar(self) -> None:
        """Shutdown: cierra la admisión, cancela TODA tarea sin terminar (la corrida viva y avisos) y las espera."""
        self._cerrado = True
        pendientes = [tarea for tarea in self._tareas if not tarea.done()]
        for tarea in pendientes:
            tarea.cancel()
        for tarea in pendientes:
            try:
                await tarea
            except asyncio.CancelledError:
                # Se absorbe solo la cancelación pedida acá; si cancelaron a quien cierra, es suya y se propaga.
                actual = asyncio.current_task()
                if actual is not None and actual.cancelling():
                    raise
            except Exception:  # noqa: BLE001 -- shutdown best-effort
                logger.warning("una corrida de BodySlide terminó con error durante el cierre", exc_info=True)
        # Una task cancelada ANTES de entrar a `_correr` nunca ejecuta su handler. No-op si ya cerró.
        if self._actual is not None:
            await self._registrar_cancelacion(self._actual)


async def bodyslide_status(gestor: GestorDeTrabajosDeBodySlide | None) -> str:
    """Tool ``bodyslide_status``: la corrida en curso o la última, con su resultado (solo lectura).

    Review Codex #1024: el aviso de fin viaja por ``notify_operator``, que sin Telegram no
    entrega nada. Desde ``/api/chat`` el resultado se perdía, incluido el de una config que
    quedó en HOLD. Mismo cierre que ``lods_status`` en la etapa 9: el resultado se consulta.
    """
    if gestor is None:
        return json.dumps({"success": False, "message": MOTIVO_SIN_GESTOR}, ensure_ascii=False)
    trabajo = gestor.actual
    return json.dumps(
        {"success": True, "message": "", "trabajo": None if trabajo is None else trabajo.resumen()},
        ensure_ascii=False,
        default=str,
    )


async def iniciar_run_bodyslide(
    gestor: GestorDeTrabajosDeBodySlide | None,
    runner: Any,
    *,
    group: str,
    output_path: str,
    preset: str | None,
    build_morphs: bool,
    lock_manager: Any | None,
    snapshot_manager: Any | None,
    destino: Callable[[], Any] | None = None,
    presets: Callable[[], Mapping[str, str]] | None = None,
    ganadores: Callable[[], Mapping[str, Mapping[str, str]]] | None = None,
    aprobar: Aprobador | None = None,
) -> str:
    """Tool ``run_bodyslide``: lanza la corrida como trabajo y responde con su ``trabajo_id``.

    Sin runner configurado responde enseguida (no hay nada que correr ni que esperar). Sin
    gestor falla cerrada: correr dentro del round del router es justo lo que este módulo evita.
    ``destino`` arma el ``DestinoDePublicacion`` de la instancia MO2 del registry (2d-2c-2c).
    ``presets`` lee los presets que eligió el operador (PR 4a); el servicio resuelve con él.
    ``aprobar`` (ver ``aprobacion_corridas``) se espera DENTRO del trabajo, antes de la corrida: la
    decisión del operador no compite con el round del router. Un rechazo es el resultado del trabajo.
    """
    if runner is None:
        return await run_bodyslide_batch(None, group, output_path, preset, build_morphs)
    if gestor is None:
        return json.dumps({"success": False, "message": MOTIVO_SIN_GESTOR, "error": MOTIVO_SIN_GESTOR})
    if aprobar is not None:
        # Como en LOOT y Pandora: sin las protecciones que el servicio exige, la corrida falla igual
        # (PROTECTION_MISSING), así que no se le pide al operador que apruebe algo que no va a correr
        # (review CodeRabbit #1187). Mismo veredicto y mismo texto que el servicio.
        faltan = [
            nombre
            for nombre, gestor_de_proteccion in (("lock_manager", lock_manager), ("snapshot_manager", snapshot_manager))
            if gestor_de_proteccion is None
        ]
        if faltan:
            detalle = f"BodySlide requiere protección; faltan: {', '.join(faltan)}"
            return json.dumps(
                {
                    "estado_contrato": _SIN_PROTECCION,
                    "success": False,
                    "message": detalle,
                    "error": detalle,
                }
            )

    async def _ejecutar() -> str:
        if aprobar is not None:
            rechazo = await aprobar()
            if rechazo is not None:
                return rechazo
        # 2d-2c-2c: el destino se resuelve al correr (lee la identidad de la máquina), en un hilo.
        publicacion = None if destino is None else await asyncio.to_thread(destino)
        return await run_bodyslide_batch(
            runner,
            group,
            output_path,
            preset,
            build_morphs,
            lock_manager=lock_manager,
            snapshot_manager=snapshot_manager,
            publicacion=publicacion,
            presets=presets,
            ganadores=ganadores,
        )

    parametros = {"group": group, "preset": preset, "build_morphs": build_morphs}
    return json.dumps(gestor.iniciar(_ejecutar, parametros=parametros))


async def guardar_preset_bodyslide(
    hitl: Any | None,
    config_path: pathlib.Path | None,
    *,
    group: str,
    preset: str,
) -> str:
    """Tool ``save_bodyslide_preset``: guarda el preset que el operador eligió para ``group`` (PR 4a).

    Los argumentos del agente NO cuentan como confirmación: el agente podría pasar un grupo o un
    preset que el operador no eligió, y después ese valor pasaría por elección del operador (D-I). Por
    eso la tool valida los nombres y pide aprobación explícita mostrando el par exacto. Sin canal de
    aprobación, rechazada o vencida, no escribe nada. Guarda por la misma función que usará la GUI
    (PR 4b), que relee el disco y cambia solo la entrada del grupo.
    """
    from sky_claw.local.tools.bodyslide_presets import (
        PresetNoGuardableError,
        PresetsIlegiblesError,
        guardar_preset_de_grupo_bloqueante,
        validar_par_guardable,
    )

    def _fallo(mensaje: str) -> str:
        return json.dumps({"success": False, "message": sanitize_for_prompt(mensaje)})

    if config_path is None:
        return _fallo("No hay archivo de configuración donde guardar el preset de BodySlide.")
    try:
        validar_par_guardable(group, preset)
    except PresetNoGuardableError as exc:
        return _fallo(f"El preset no se guardó: {exc}")
    if hitl is None:
        return _fallo("El preset no se guardó: no hay canal para pedir la aprobación del operador.")
    decision = await hitl.request_approval(
        request_id=new_hitl_request_id("bodyslide-preset"),
        reason=f"Guardar el preset de BodySlide {preset!r} para el grupo {group!r}",
        detail=(
            f"Grupo: {group!r}  |  Preset: {preset!r}  |  Se aplica cuando la contención de BodySlide esté "
            "activa; hasta entonces BodySlide conserva su propio preset seleccionado."
        ),
        category="tool_execution",
    )
    if decision is not Decision.APPROVED:
        return _fallo(f"El preset no se guardó: el operador no lo aprobó ({decision.value}).")
    try:
        await guardar_preset_de_grupo_bloqueante(config_path, group, preset)
    except (PresetNoGuardableError, PresetsIlegiblesError, OSError, ValueError) as exc:
        return _fallo(f"El preset no se guardó: {exc}")
    return json.dumps({"success": True, "message": "", "group": group, "preset": preset})


async def guardar_ganador_bodyslide(
    hitl: Any | None,
    config_path: pathlib.Path | None,
    *,
    group: str,
    key: str,
    outfit: str,
    destino: Callable[[], Any] | None = None,
) -> str:
    """Tool ``save_bodyslide_winner``: guarda el outfit ganador de ``key`` en ``group`` (PR 4c-2).

    La salida de un ``CONFLICT_IN_GROUP`` nombra la clave y sus candidatos; el operador elige
    uno. Los argumentos del agente NO cuentan como confirmación: el agente podría pasar una
    clave o un outfit que el operador no eligió. Por eso la tool valida el triple contra la
    copia vigente del catálogo y pide aprobación explícita mostrándolo exacto. Sin canal de
    aprobación, rechazada o vencida, no escribe nada. Guarda por la misma función que usará la
    GUI, que relee el disco y cambia solo la entrada de la clave.
    """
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

    def _fallo(mensaje: str) -> str:
        return json.dumps({"success": False, "message": sanitize_for_prompt(mensaje)})

    if config_path is None:
        return _fallo("No hay archivo de configuración donde guardar el ganador de BodySlide.")
    try:
        validar_nombre_de_grupo(group)
    except HeadlessContractError as exc:
        return _fallo(f"El ganador no se guardó: el grupo no cumple el contrato de nombres ({exc})")
    try:
        _validar_ganador(group, key, outfit)
    except GanadorNoGuardableError as exc:
        return _fallo(f"El ganador no se guardó: {exc}")
    if destino is None:
        return _fallo("El ganador no se guardó: sin destino no se puede validar contra el catálogo vigente.")
    try:

        def _candidatos() -> Any:
            return salidas_vigentes_de_grupo(destino(), group).conflictos_de_clave

        validar_candidato_de_choque(await asyncio.to_thread(_candidatos), key, outfit)
    except (HeadlessContractError, CatalogoError, PresetsNoLegiblesError, OSError, ValueError) as exc:
        return _fallo(f"El ganador no se guardó: {exc}")
    if hitl is None:
        return _fallo("El ganador no se guardó: no hay canal para pedir la aprobación del operador.")
    decision = await hitl.request_approval(
        request_id=new_hitl_request_id("bodyslide-ganador"),
        reason=f"Guardar el outfit {outfit!r} como ganador de {key!r} en el grupo {group!r}",
        detail=(
            f"Grupo: {group!r}  |  Clave: {key!r}  |  Outfit: {outfit!r}  |  Se aplica en la próxima "
            "corrida al resolver los choques del grupo; hasta entonces BodySlide conserva su propio estado."
        ),
        category="tool_execution",
    )
    if decision is not Decision.APPROVED:
        return _fallo(f"El ganador no se guardó: el operador no lo aprobó ({decision.value}).")
    try:
        await guardar_ganador_de_clave_bloqueante(config_path, group, key, outfit)
    except (GanadorNoGuardableError, GanadoresIlegiblesError, OSError, ValueError) as exc:
        return _fallo(f"El ganador no se guardó: {exc}")
    return json.dumps({"success": True, "message": "", "group": group, "key": key, "outfit": outfit})


__all__ = [
    "MOTIVO_SIN_GESTOR",
    "GestorDeTrabajosDeBodySlide",
    "TrabajoDeBodySlide",
    "bodyslide_status",
    "guardar_ganador_bodyslide",
    "guardar_preset_bodyslide",
    "iniciar_run_bodyslide",
]
