"""Synthesis desde el agente LLM como trabajo en segundo plano (PR-4b1, ADR 0019 §2.6).

**El problema.** El round de tools del router corta cada llamada a ``DEFAULT_TOOL_ROUND_TIMEOUT``
(120 s) cancelándola, y una corrida de Synthesis (Fase 1 + CLI, con su HITL post-run en standalone)
dura más. Mismo patrón que la etapa 9 (#661), la admisión al xEdit Bridge (ADR 0018) y BodySlide
(PR 2c-2a): ``run_synthesis`` lanza un TRABAJO, uno a la vez, y responde enseguida con su
``trabajo_id``. El resultado llega por ``HITLGuard.notify_operator`` y se consulta con
``synthesis_status``.

**Un recurso, una autoridad.** El trabajo no construye ningún ``SynthesisPipelineService``: corre la
MISMA entrada del dispatcher del supervisor que usa la GUI (:data:`TOOL_DEL_DISPATCHER`), así que hereda
su middleware, el sandbox con HITL post-run en standalone, la raíz administrada en brokered, el lock,
el journal, el FlightReport y el HOLD. El bootloader publica esa entrada en ``AppContext`` recién con
el supervisor listo; sin ella (p. ej. ``--mode telegram``) la tool falla cerrada sin lanzar nada.

**Instalación del CLI (PR-4b2).** ``setup_tools(tool="synthesis")`` lanza un trabajo de tipo
``instalacion`` en este MISMO gestor (:meth:`GestorDeTrabajosDeSynthesis.iniciar_instalacion`): la
primera instalación espera aprobaciones humanas y compila, más que el round del router (review Codex
#1079). Una sola ranura para los dos tipos: instalar el CLI y correr el pipeline nunca se pisan.

**Apagado.** ``AppContext`` registra :meth:`GestorDeTrabajosDeSynthesis.cerrar` en su cleanup: cancela
la corrida viva (la strategy resuelve su TX diferida bajo shield) y no admite otra durante el cierre.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from sky_claw.app.agent.tools.job_ids import nuevo_id_de_trabajo

logger = logging.getLogger(__name__)

EstadoDeTrabajo = Literal["en_curso", "exitoso", "fallido", "cancelado"]
TipoDeTrabajo = Literal["corrida", "instalacion"]

#: Cómo se nombra cada tipo de trabajo en los avisos al operador.
_NOMBRE_DEL_TRABAJO: dict[TipoDeTrabajo, str] = {
    "corrida": "Synthesis",
    "instalacion": "La instalación del Synthesis CLI",
}

#: Entrada del dispatcher de la GUI en la que delega el trabajo (``ExecuteSynthesisPipelineStrategy.name``).
TOOL_DEL_DISPATCHER = "execute_synthesis_pipeline"

#: Cota del aviso de cancelación: corre DURANTE el apagado, y un canal lento no puede retenerlo.
PLAZO_DEL_AVISO_DE_CANCELACION_S = 3.0

MOTIVO_SIN_GESTOR = (
    "Synthesis no está disponible en esta sesión: corre como trabajo en segundo plano y esta sesión "
    "no tiene gestor de trabajos de Synthesis. No se lanzó nada."
)
MOTIVO_SIN_ENTRADA = (
    "Synthesis no está disponible todavía: el supervisor de la GUI no publicó su dispatcher (no arrancó, "
    "o esta sesión no lo levanta). No se lanzó nada."
)

_MAXIMO_DETALLE = 600
#: Cuántas salidas y errores viajan en el estado (el router trunca toda respuesta a 4000 caracteres).
_MAXIMO_ITEMS = 10
#: Cuántas claves de un dict anidado (``sandbox``, ``activacion``) viajan en el estado.
_MAXIMO_CLAVES = 20
#: Presupuesto de la respuesta ENTERA de ``synthesis_status``, por debajo del recorte del router
#: (``MAX_TOOL_RESULT_CHARS``), que corta por posición y deja JSON inválido (review CodeRabbit #1045).
#: Mismo número y misma razón que ``xedit_bridge_tools.PRESUPUESTO_RESULTADO_LLM``.
PRESUPUESTO_RESULTADO_LLM = 3500
#: Escalones de cota (largo de texto, cantidad de ítems) que se prueban en orden hasta que el JSON entra.
#: Los contadores ``*_total`` se calculan sobre el resultado original: el modelo sabe cuánto se omitió.
_ESCALONES_DE_COTA = ((_MAXIMO_DETALLE, _MAXIMO_ITEMS), (300, 5), (120, 2), (40, 1))
#: Claves del resultado del dispatcher que viajan en ``synthesis_status``; la salida de consola
#: (``stdout``/``stderr``) se omite: es lo que reventaba el límite y ocultaba el veredicto (review Codex #1045).
_CLAVES_DEL_ESTADO = (
    "success",
    "message",
    "reason",
    "return_code",
    "output_esp",
    "patchers_executed",
    "sandbox",
    "activacion",
    # Instalación del CLI (PR-4b2): lo que ``setup_tools`` devolvía en línea.
    "status",
    "exe_path",
    "version",
    "aviso",
)

#: La entrada del dispatcher: ``payload → resultado``.
EntradaDeSynthesis = Callable[[dict[str, Any]], Awaitable[Any]]


@dataclass
class TrabajoDeSynthesis:
    """Una corrida de Synthesis lanzada desde el agente LLM."""

    id: str
    parametros: dict[str, Any]
    iniciado_en: float
    estado: EstadoDeTrabajo = "en_curso"
    tipo: TipoDeTrabajo = "corrida"
    terminado_en: float | None = None
    resultado: dict[str, Any] | None = None
    tarea: asyncio.Task[None] | None = field(default=None, repr=False)

    def resumen(self, *, detalle: int = _MAXIMO_DETALLE, items: int = _MAXIMO_ITEMS) -> dict[str, Any]:
        """Estado serializable para ``synthesis_status`` (sin la task), con textos y listas acotados."""
        datos: dict[str, Any] = {
            "trabajo_id": self.id,
            "tipo": self.tipo,
            "estado": self.estado,
            "parametros": _parametros_acotados(self.parametros, detalle=detalle, items=items),
            "iniciado_en": self.iniciado_en,
            "duracion_segundos": round((self.terminado_en or time.time()) - self.iniciado_en, 1),
        }
        if self.resultado is not None:
            datos["resultado"] = _resultado_acotado(self.resultado, detalle=detalle, items=items)
        return datos


def _resultado_normalizado(crudo: object) -> dict[str, Any]:
    """El dict del dispatcher. Algo que no sea un objeto es un fallo, nunca un éxito."""
    if not isinstance(crudo, dict):
        return {"success": False, "message": "la corrida devolvió una respuesta que no es un objeto"}
    return crudo


def _acotar(valor: object, *, detalle: int = _MAXIMO_DETALLE, items: int = _MAXIMO_ITEMS) -> object:
    """Acota textos, listas y dicts a cualquier profundidad (``sandbox``/``activacion`` son anidados)."""
    if isinstance(valor, str):
        return valor[:detalle]
    if isinstance(valor, (list, tuple)):
        return [_acotar(v, detalle=detalle, items=items) for v in valor[:items]]
    if isinstance(valor, dict):
        return {
            str(k)[:detalle]: _acotar(v, detalle=detalle, items=items) for k, v in list(valor.items())[:_MAXIMO_CLAVES]
        }
    return valor


def _parametros_acotados(parametros: dict[str, Any], *, detalle: int, items: int) -> dict[str, Any]:
    """Los parámetros del pedido: hasta 64 ids de 128 caracteres no entran enteros en el límite del router."""
    acotado: dict[str, Any] = {
        clave: _acotar(valor, detalle=detalle, items=items) for clave, valor in parametros.items()
    }
    ids = parametros.get("patcher_ids")
    if isinstance(ids, list) and len(ids) > items:
        acotado["patcher_ids_total"] = len(ids)
    return acotado


def _resultado_acotado(
    resultado: dict[str, Any], *, detalle: int = _MAXIMO_DETALLE, items: int = _MAXIMO_ITEMS
) -> dict[str, Any]:
    """El veredicto sin la consola: entra en el límite del router y conserva lo que decide el operador."""
    acotado: dict[str, Any] = {
        clave: _acotar(resultado[clave], detalle=detalle, items=items)
        for clave in _CLAVES_DEL_ESTADO
        if clave in resultado
    }
    for clave in ("output_esps", "errors"):
        lista = resultado.get(clave)
        if isinstance(lista, list):
            acotado[clave] = _acotar(lista, detalle=detalle, items=items)
            acotado[f"{clave}_total"] = len(lista)
    return acotado


def _estado_serializado(trabajo: TrabajoDeSynthesis | None, limite: int = PRESUPUESTO_RESULTADO_LLM) -> str:
    """JSON VÁLIDO del estado que entra en ``limite``: aprieta las cotas por escalones.

    Se mide DESPUÉS de serializar (lo que corta el router es el texto). Si ni el escalón más chico entra,
    queda el veredicto mínimo —``success``/``reason`` y el estado del trabajo—, que nunca se pierde.
    """
    if trabajo is None:
        return json.dumps({"success": True, "message": "", "trabajo": None}, ensure_ascii=False)
    for detalle, items in _ESCALONES_DE_COTA:
        texto = json.dumps(
            {"success": True, "message": "", "trabajo": trabajo.resumen(detalle=detalle, items=items)},
            ensure_ascii=False,
            default=str,
        )
        if len(texto) <= limite:
            return texto
    crudo = trabajo.resultado or {}
    minimo: dict[str, Any] = {
        "trabajo_id": trabajo.id,
        "tipo": trabajo.tipo,
        "estado": trabajo.estado,
        "detalle_omitido": True,
    }
    if trabajo.resultado is not None:
        minimo["resultado"] = {
            "success": crudo.get("success"),
            "reason": str(crudo.get("reason") or "")[:120],
            "message": str(crudo.get("message") or "")[:300],
        }
    return json.dumps({"success": True, "message": "", "trabajo": minimo}, ensure_ascii=False, default=str)


def _aviso_de_fin(trabajo: TrabajoDeSynthesis) -> str:
    duracion = round(((trabajo.terminado_en or time.time()) - trabajo.iniciado_en) / 60, 1)
    nombre = _NOMBRE_DEL_TRABAJO[trabajo.tipo]
    if trabajo.estado == "exitoso":
        return f"✅ {nombre} terminó en {duracion} min."
    if trabajo.estado == "cancelado":
        return f"⏹️ {nombre} se canceló tras {duracion} min (Sky-Claw se cerró)."
    detalle = str((trabajo.resultado or {}).get("message") or "error sin detalle")[:_MAXIMO_DETALLE]
    return f"❌ {nombre} falló tras {duracion} min: {detalle}"


class GestorDeTrabajosDeSynthesis:
    """Una corrida de Synthesis a la vez, fuera del round del router, con aviso al terminar.

    ``proveedor_de_entrada`` devuelve la entrada del dispatcher que publicó el bootloader (o ``None``
    mientras no exista). ``notificar`` es ``HITLGuard.notify_operator``: best-effort, nunca decide el
    resultado.
    """

    def __init__(
        self,
        *,
        proveedor_de_entrada: Callable[[], EntradaDeSynthesis | None],
        notificar: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._proveedor_de_entrada = proveedor_de_entrada
        self._notificar = notificar
        self._actual: TrabajoDeSynthesis | None = None
        self._tareas: set[asyncio.Task[None]] = set()
        # La admisión se cierra ANTES de la foto de pendientes (mismo criterio que BodySlide, review #1024).
        self._cerrado = False

    @property
    def actual(self) -> TrabajoDeSynthesis | None:
        return self._actual

    def en_curso(self) -> TrabajoDeSynthesis | None:
        trabajo = self._actual
        if trabajo is None or trabajo.estado != "en_curso":
            return None
        return trabajo

    def _rechazo(self) -> dict[str, Any] | None:
        """Motivo para no admitir un trabajo nuevo (cierre o ranura ocupada), o ``None``."""
        if self._cerrado:
            return {"success": False, "message": "Sky-Claw se está cerrando: no se lanzó Synthesis"}
        vivo = self.en_curso()
        if vivo is not None:
            que = "una corrida" if vivo.tipo == "corrida" else "una instalación del CLI"
            return {
                "success": False,
                "message": f"ya hay {que} de Synthesis en curso ({vivo.id}): esperá su aviso",
                "trabajo_id": vivo.id,
                "estado": vivo.estado,
            }
        return None

    def _ocupar(
        self,
        *,
        tipo: TipoDeTrabajo,
        parametros: dict[str, Any],
        ejecutar: Callable[[], Awaitable[Any]],
        instrucciones: str,
    ) -> dict[str, Any]:
        """Crea el trabajo y su task. Llamar SIN ``await`` desde el chequeo de :meth:`_rechazo`."""
        trabajo = TrabajoDeSynthesis(
            id=nuevo_id_de_trabajo("synthesis"), parametros=dict(parametros), iniciado_en=time.time(), tipo=tipo
        )
        trabajo.tarea = asyncio.create_task(self._correr(trabajo, ejecutar), name=f"synthesis-{trabajo.id}")
        self._tareas.add(trabajo.tarea)
        trabajo.tarea.add_done_callback(self._tareas.discard)
        self._actual = trabajo
        return {
            "success": True,
            "message": "",
            "estado": trabajo.estado,
            "trabajo_id": trabajo.id,
            "instrucciones": instrucciones,
        }

    def iniciar(self, *, parametros: dict[str, Any]) -> dict[str, Any]:
        """Lanza la corrida y responde YA. Sin ``await`` entre el chequeo y la ocupación: no hay carrera."""
        rechazo = self._rechazo()
        if rechazo is not None:
            return rechazo
        entrada = self._proveedor_de_entrada()
        if entrada is None:
            return {"success": False, "message": MOTIVO_SIN_ENTRADA}
        payload = dict(parametros)
        return self._ocupar(
            tipo="corrida",
            parametros=parametros,
            ejecutar=lambda: entrada(dict(payload)),
            instrucciones=(
                "Synthesis corre en segundo plano: Sky-Claw le avisa al operador por su canal cuando termina, y "
                "synthesis_status devuelve el estado y el resultado. En standalone el resultado se aplica recién "
                "cuando alguien lo aprueba en el panel de aprobaciones de la GUI; sin esa aprobación vence y se "
                "descarta. No vuelvas a lanzarlo mientras tanto."
            ),
        )

    def iniciar_instalacion(
        self, *, parametros: dict[str, Any], instalar: Callable[[], Awaitable[Any]]
    ) -> dict[str, Any]:
        """Lanza la instalación del CLI (PR-4b2) en la MISMA ranura y responde YA.

        No necesita la entrada del dispatcher: instalar no corre el pipeline. ``instalar`` devuelve el
        resultado con el contrato ``success``/``message``.
        """
        rechazo = self._rechazo()
        if rechazo is not None:
            return rechazo
        return self._ocupar(
            tipo="instalacion",
            parametros=parametros,
            ejecutar=instalar,
            instrucciones=(
                "La instalación del Synthesis CLI corre en segundo plano: cada acceso de red (fuentes por git, "
                "restore de NuGet) pide aprobación al operador, Sky-Claw le avisa por su canal cuando termina y "
                "synthesis_status devuelve el estado y el resultado. No la vuelvas a lanzar mientras tanto."
            ),
        )

    async def _correr(self, trabajo: TrabajoDeSynthesis, ejecutar: Callable[[], Awaitable[Any]]) -> None:
        try:
            resultado = _resultado_normalizado(await ejecutar())
        except asyncio.CancelledError:
            await self._registrar_cancelacion(trabajo)
            raise
        except Exception as exc:  # noqa: BLE001 -- frontera del trabajo: el dispatcher no debería lanzar
            logger.exception(
                "el trabajo de Synthesis (%s) lanzó en vez de devolver su resultado",
                trabajo.id,
                extra={"pipeline_stage": 7, "tx_id": None},
            )
            resultado = {"success": False, "message": f"error inesperado de Synthesis: {exc}"}
        trabajo.resultado = resultado
        trabajo.estado = "exitoso" if resultado.get("success") is True else "fallido"
        trabajo.terminado_en = time.time()
        await self._avisar(_aviso_de_fin(trabajo))

    async def _registrar_cancelacion(self, trabajo: TrabajoDeSynthesis) -> None:
        if trabajo.estado != "en_curso":
            return
        trabajo.estado = "cancelado"
        trabajo.terminado_en = time.time()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._avisar(_aviso_de_fin(trabajo)), timeout=PLAZO_DEL_AVISO_DE_CANCELACION_S)

    async def _avisar(self, mensaje: str) -> None:
        if self._notificar is None:
            logger.info("Synthesis remoto: %s", mensaje)
            return
        try:
            await self._notificar(mensaje)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- aviso best-effort
            logger.warning("no se pudo avisar al operador del fin de la corrida de Synthesis", exc_info=True)

    async def cerrar(self) -> None:
        """Shutdown: cierra la admisión, cancela TODA tarea sin terminar y las espera."""
        self._cerrado = True
        pendientes = [tarea for tarea in self._tareas if not tarea.done()]
        for tarea in pendientes:
            tarea.cancel()
        for tarea in pendientes:
            try:
                await tarea
            except asyncio.CancelledError:
                actual = asyncio.current_task()
                if actual is not None and actual.cancelling():
                    raise
            except Exception:  # noqa: BLE001 -- shutdown best-effort
                logger.warning("una corrida de Synthesis terminó con error durante el cierre", exc_info=True)
        if self._actual is not None:
            await self._registrar_cancelacion(self._actual)


async def synthesis_status(gestor: GestorDeTrabajosDeSynthesis | None) -> str:
    """Tool ``synthesis_status``: la corrida en curso o la última, con su resultado (solo lectura)."""
    if gestor is None:
        return json.dumps({"success": False, "message": MOTIVO_SIN_GESTOR}, ensure_ascii=False)
    return _estado_serializado(gestor.actual)


async def iniciar_run_synthesis(
    gestor: GestorDeTrabajosDeSynthesis | None,
    *,
    patcher_ids: list[str] | None,
    create_snapshot: bool,
) -> str:
    """Tool ``run_synthesis``: lanza la corrida como trabajo y responde con su ``trabajo_id``.

    ``patcher_ids=None`` no viaja: el servicio usa los patchers habilitados (contrato de
    ``execute_pipeline``). Sin gestor falla cerrada.
    """
    if gestor is None:
        return json.dumps({"success": False, "message": MOTIVO_SIN_GESTOR}, ensure_ascii=False)
    parametros: dict[str, Any] = {"create_snapshot": create_snapshot}
    if patcher_ids is not None:
        parametros = {"patcher_ids": list(patcher_ids), **parametros}
    return json.dumps(gestor.iniciar(parametros=parametros), ensure_ascii=False)


__all__ = [
    "MOTIVO_SIN_ENTRADA",
    "MOTIVO_SIN_GESTOR",
    "TOOL_DEL_DISPATCHER",
    "EntradaDeSynthesis",
    "GestorDeTrabajosDeSynthesis",
    "TipoDeTrabajo",
    "TrabajoDeSynthesis",
    "iniciar_run_synthesis",
    "synthesis_status",
]
