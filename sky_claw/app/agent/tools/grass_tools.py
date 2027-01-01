"""Etapa 8 en segundo plano. El dispatcher es el dueño del preflight, las aprobaciones y la ejecución."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from sky_claw.app.agent.tools.job_ids import nuevo_id_de_trabajo
from sky_claw.app.agent.tools.schemas import GenerarGrassParams, SinParametrosGrass
from sky_claw.local.tools.tool_result import normalize_tool_result

if TYPE_CHECKING:
    from sky_claw.app.core.event_bus import Event

logger = logging.getLogger(__name__)
EntradaGrass = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
GENERAR = "generate_grass_cache"
ANALIZAR = "analyze_grass_prerequisites"
ESTADO = "grass_status"
DESCRIPCIONES_GRASS = {
    ANALIZAR: "Analyze grass prerequisites and worldspaces in the active MO2 profile in the background. Check grass_status.",
    GENERAR: (
        "Start unattended grass cache generation in MO2 after LOOT and explicit human approval. "
        "Use resume for interrupted runs. Rebuild replaces the cache. Poll grass_status for the job result. "
        "Activation is a separate step with MO2 closed."
    ),
    "activate_grass_cache": "Publish and enable the certified grass cache with human approval and MO2 closed. Check grass_status.",
    "deactivate_grass_cache": "Disable grass cache consumption with human approval and MO2 closed. Files are kept. Check grass_status.",
    ESTADO: "Read the active profile's grass cache state and current or last job. An accepted job may still fail.",
}
ENTRADAS_GRASS = frozenset(DESCRIPCIONES_GRASS)
_SIN_ENTRADA = "Falta el supervisor de Sky-Claw. Abrí la interfaz y esperá a que esté lista."
_CERRADO = "Sky-Claw se está cerrando."
_PROGRESO = frozenset({"phase", "crash_count", "cgid_count", "cache_size_mb", "elapsed_s"})
_RESULTADO = _PROGRESO | {
    "outcome",
    "verdict",
    "certificado",
    "alcance_certificado",
    "mode",
    "ready",
    "estado",
    "activa",
    "cancelled",
    "stalled",
    "progreso_perdido",
    "flag_residual",
    "flag_alternativo_residual",
}
_ALCANCES = {"new": "corrida_completa", "rebuild": "corrida_completa", "resume": "trabajo_de_la_corrida"}
_LISTAS = ("motivos", "bloqueos", "avisos", "verdict_razones", "teardown_failures", "limpieza_errores", "editor_ids")


def _error(motivo: str) -> dict[str, Any]:
    return {"success": False, "message": motivo}


def _texto_remoto(texto: str) -> str:
    """La orden de recuperación y el identificador de la reserva quedan en el diagnóstico local de la Forja."""
    if any(
        marca in texto.casefold()
        for marca in (
            "--reservation-token",
            "load-order-cutover",
            "reserva de load-order",
            "e/s indeterminada de load-order",
        )
    ):
        return "Revisá la reserva del orden de carga en la Forja antes de continuar."
    return texto


def _datos_remotos(valor: Any) -> Any:
    # Una operación rechazada puede repetir el diagnóstico en el mensaje o en el resultado del último trabajo.
    if isinstance(valor, str):
        return _texto_remoto(valor)
    if isinstance(valor, dict):
        return {k: _datos_remotos(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_datos_remotos(v) for v in valor]
    return valor


def mensaje_de_certificacion(resultado: dict[str, Any]) -> str:
    """Al reanudar NGIO sólo hay evidencia del trabajo nuevo."""
    if resultado.get("alcance_certificado") == "trabajo_de_la_corrida":
        return "Sólo se certificó el trabajo de esta corrida. El progreso anterior quedó sin verificar."
    return "Caché certificada."


def _resultado(nombre: str, crudo: Any, *, modo: str | None) -> dict[str, Any]:
    """Sólo información de uso. Una generación sin evidencia suficiente nunca se ofrece para activar."""
    if not isinstance(crudo, dict):
        return _error("La etapa 8 no devolvió un resultado válido.")
    normal = normalize_tool_result(crudo)
    salida = {k: crudo[k] for k in _RESULTADO if k in crudo}
    salida.update(success=normal["success"], message=normal["message"][:700])
    for clave in _LISTAS:
        if isinstance(valores := crudo.get(clave), (list, tuple)) and valores:
            salida[clave] = [str(x)[:220] for x in valores[:6]]
            if clave == "editor_ids":
                salida["cantidad_mundos"] = len(valores)
    for clave in ("aviso", "aviso_historial"):
        if aviso := crudo.get(clave):
            salida[clave] = str(aviso)[:450]
    if nombre == GENERAR:
        cantidad = crudo.get("cgid_count")
        salida["publicable"] = (
            salida["success"] is True
            and crudo.get("outcome") == "completed"
            and crudo.get("verdict") == "completed_verified"
            and crudo.get("certificado") is True
            and modo in _ALCANCES
            and crudo.get("mode") == modo
            and crudo.get("alcance_certificado") == _ALCANCES[modo]
            and type(cantidad) is int
            and cantidad > 0
            and not crudo.get("cancelled")
            and not crudo.get("stalled")
            and not crudo.get("flag_residual")
            and not crudo.get("flag_alternativo_residual")
            and not crudo.get("progreso_perdido")
            and not crudo.get("reserva_load_order_pendiente")
            and not crudo.get("io_load_order_indeterminada")
            and crudo.get("incidente_seguridad_usvfs") is None
            and bool(crudo.get("certificado_de_publicacion"))
            and not crudo.get("certificado_de_publicacion_error")
            and not crudo.get("teardown_failures")
            and not crudo.get("limpieza_errores")
        )
        if salida["success"] and not salida["publicable"]:
            if crudo.get("incidente_seguridad_usvfs") is not None:
                motivo = "Se detectó un incidente de integridad en los mods. Revisá el diagnóstico del perfil."
            elif crudo.get("reserva_load_order_pendiente") or crudo.get("io_load_order_indeterminada"):
                motivo = "Quedó pendiente el cierre de la operación sobre el orden de carga. Revisá el historial."
            else:
                motivo = (
                    crudo.get("certificado_de_publicacion_error")
                    or "Falta una generación certificada y sin errores de limpieza."
                )
            salida.update(_error(f"La caché no se puede publicar. {motivo}"[:700]))
    return salida


@dataclass(slots=True)
class TrabajoGrass:
    nombre: str
    id: str = field(default_factory=lambda: nuevo_id_de_trabajo("grass"))
    inicio_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    estado: str = "en_curso"
    progreso: dict[str, Any] = field(default_factory=dict)
    resultado: dict[str, Any] | None = None
    tarea: asyncio.Task[None] = field(init=False)


class GestorDeTrabajosDeGrass:
    """Una sola operación larga en curso, compartida por pestañas y agente. El estado se consulta sin ocuparla."""

    def __init__(
        self,
        *,
        proveedor_de_entrada: Callable[[], EntradaGrass | None],
        notificar: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._entrada = proveedor_de_entrada
        self._notificar = notificar
        self._cerrado = False
        self.actual: TrabajoGrass | None = None

    def en_curso(self) -> TrabajoGrass | None:
        trabajo = self.actual
        return trabajo if trabajo is not None and not trabajo.tarea.done() else None

    def resumen(self) -> dict[str, Any] | None:
        trabajo = self.actual
        if trabajo is None:
            return None
        return {
            "id": trabajo.id,
            "nombre": trabajo.nombre,
            "estado": trabajo.estado,
            "progreso": dict(trabajo.progreso),
            "resultado": deepcopy(trabajo.resultado),
        }

    async def recibir_progreso(self, evento: Event) -> None:
        trabajo = self.en_curso()
        if (
            trabajo is not None
            and trabajo.nombre == GENERAR
            and trabajo.estado == "en_curso"
            and evento.source == "grass-cache-service"
            and evento.topic == "pipeline.grass_cache.progress"
            and evento.timestamp_ms >= trabajo.inicio_ms
        ):
            trabajo.progreso = {k: v for k, v in evento.payload.items() if k in _PROGRESO}

    def iniciar(
        self, nombre: str, parametros: dict[str, Any], *, entrada_gui: EntradaGrass | None = None
    ) -> dict[str, Any]:
        """Sin await entre comprobar y ocupar. Sólo la GUI aporta una entrada con dueño de pestaña."""
        if self._cerrado:
            return _error(_CERRADO)
        if nombre not in ENTRADAS_GRASS or nombre == ESTADO:
            return _error("Operación de pasto desconocida.")
        if vivo := self.en_curso():
            return {**_error("Ya hay una operación de pasto en curso."), "trabajo_id": vivo.id}
        entrada = self._entrada()
        if entrada is None:
            return _error(_SIN_ENTRADA)
        modelo = GenerarGrassParams if nombre == GENERAR else SinParametrosGrass
        try:
            payload = modelo.model_validate(parametros).model_dump(exclude_none=True)
        except ValidationError as exc:
            return _error(str(exc))
        if nombre == ANALIZAR:
            from sky_claw.local.tools.grass_cache_service import PLUGINS_DE_ANALISIS

            payload["plugins"] = list(PLUGINS_DE_ANALISIS)
        trabajo = TrabajoGrass(nombre)
        trabajo.tarea = asyncio.create_task(
            self._correr(trabajo, entrada_gui or entrada, payload, avisar=entrada_gui is None), name=trabajo.id
        )
        self.actual = trabajo
        return {
            "success": True,
            "message": "",
            "estado": "en_curso",
            "trabajo_id": trabajo.id,
            "instrucciones": "Se recibió el pedido. Consultá grass_status para conocer el resultado y las aprobaciones pendientes.",
        }

    async def consultar(self, *, entrada_gui: EntradaGrass | None = None) -> dict[str, Any]:
        if self._cerrado:
            return _error(_CERRADO)
        entrada = self._entrada()
        if entrada is None:
            return _error(_SIN_ENTRADA)
        # Durante la generación el overlay es transitorio. Consultarlo repite además los chequeos del dispatcher.
        if self.en_curso() is not None:
            return {"success": True, "message": "", "trabajo": self.resumen()}
        try:
            estado = await (entrada_gui or entrada)(ESTADO, {})
            if not isinstance(estado, dict):
                raise TypeError
            normal = normalize_tool_result(estado)
            return {**estado, "success": normal["success"], "message": normal["message"], "trabajo": self.resumen()}
        except Exception:
            logger.exception("No se pudo consultar el estado de la etapa 8.")
            return {**_error("No se pudo consultar la caché de pasto."), "trabajo": self.resumen()}

    async def _correr(
        self, trabajo: TrabajoGrass, entrada: EntradaGrass, payload: dict[str, Any], *, avisar: bool
    ) -> None:
        try:
            modo = payload.get("mode")
            resultado = _resultado(trabajo.nombre, await entrada(trabajo.nombre, payload), modo=modo)
        except asyncio.CancelledError:
            trabajo.estado = "cancelado"
            trabajo.resultado = _error("Se canceló la operación de pasto.")
            raise
        except Exception:
            logger.exception("Falló el trabajo de pasto %s.", trabajo.id)
            resultado = _error("No se pudo completar la operación de pasto. Revisá el registro de Sky-Claw.")
        trabajo.resultado = resultado
        trabajo.estado = "exitoso" if resultado["success"] else "fallido"
        if resultado.get("cancelled"):
            trabajo.estado = "cancelado"
        if avisar and self._notificar is not None:
            detalle = _texto_remoto(resultado["message"]) or "Consultá grass_status para ver el resultado."
            if resultado.get("publicable"):
                detalle = f"{mensaje_de_certificacion(resultado)} Cerrá MO2 y Skyrim antes de solicitar la activación."
            for clave in ("aviso", "aviso_historial"):
                if aviso := resultado.get(clave):
                    detalle += f"\n{_texto_remoto(aviso)}"
            try:
                await self._notificar(f"Pasto · {trabajo.nombre} · {trabajo.estado}. {detalle}")
            except Exception:
                logger.warning("No se pudo avisar el fin de %s.", trabajo.id, exc_info=True)

    async def cerrar(self) -> None:
        """Cancelar y drenar antes de que se cierren el supervisor, sus locks y su journal."""
        self._cerrado = True
        if trabajo := self.en_curso():
            trabajo.tarea.cancel()
            await asyncio.gather(trabajo.tarea, return_exceptions=True)
            if trabajo.estado == "en_curso":
                # La tarea pudo cancelarse antes de entrar en _correr.
                trabajo.estado = "cancelado"
                trabajo.resultado = _error("Sky-Claw se cerró antes de iniciar la operación de pasto.")


def _serializar(estado: dict[str, Any]) -> str:
    """Conservar el contrato, la certificación y el aviso de historial bajo el límite de 4000 del router."""

    estado = _datos_remotos(estado)

    def codificar() -> str:
        return json.dumps(estado, ensure_ascii=False, default=str)

    texto = codificar()
    if len(texto) <= 4000:
        return texto
    estado["resumido"] = True
    estado.pop("detalles", None)
    for clave in ("message", "explicacion"):
        if clave in estado:
            estado[clave] = str(estado[clave])[:450]
    if isinstance(generar := estado.get("generar"), dict):
        estado["generar"] = {**generar, "motivo": str(generar.get("motivo", ""))[:350]}
    if resultado := (estado.get("trabajo") or {}).get("resultado"):
        for clave in _LISTAS:
            if resultado.get(clave):
                resultado[clave] = [str(resultado[clave][0])[:120]]
    texto = codificar()
    if len(texto) <= 4000:
        return texto

    # Algunos caracteres ocupan seis posiciones en JSON. Resumir campos completos, nunca cortar el JSON.
    def campos(origen: dict[str, Any], claves: tuple[str, ...]) -> dict[str, Any]:
        return {
            k: " ".join(str(v)[:100].split()) if isinstance(v, str) else v
            for k in claves
            if (v := origen.get(k)) is not None
        }

    basico = campos(estado, ("success", "message", "estado", "trabajo_id", "resumido"))
    if trabajo := estado.get("trabajo"):
        ficha = campos(trabajo, ("id", "nombre", "estado"))
        if resultado := trabajo.get("resultado"):
            ficha["resultado"] = campos(
                resultado,
                (
                    "success",
                    "message",
                    "mode",
                    "verdict",
                    "certificado",
                    "alcance_certificado",
                    "cgid_count",
                    "publicable",
                    "aviso",
                    "aviso_historial",
                ),
            )
        basico["trabajo"] = ficha
    return json.dumps(basico, ensure_ascii=False)


async def ejecutar_grass(gestor: GestorDeTrabajosDeGrass | None, nombre: str, **parametros: Any) -> str:
    if gestor is None:
        return _serializar(_error(_SIN_ENTRADA))
    if nombre == ESTADO:
        return _serializar(await gestor.consultar())
    return _serializar(gestor.iniciar(nombre, parametros))
