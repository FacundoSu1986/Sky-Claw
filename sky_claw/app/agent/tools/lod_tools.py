"""Etapa 9 (TexGen + DynDOLOD) desde la superficie REMOTA: Telegram / ``/api/chat`` (#661).

**El problema que cierra.** La etapa 9 no era alcanzable desde el agente LLM: el
registro de tools no tenía ninguna de DynDOLOD, y aunque la tuviera, el round de
tools del router corta a los 120 s (``DEFAULT_TOOL_ROUND_TIMEOUT``) mientras una
corrida real dura de minutos a horas. Cancelar la tool a los 120 s mataría la
generación a mitad.

**La forma.** Un TRABAJO en segundo plano, uno a la vez:

* ``generate_lods`` en modo ``desatendido`` lanza enseguida (``estado="iniciado"``)
  y delega la aprobación al pipeline; en modo ``asistido`` verifica el preflight
  del backend y espera la autorización de la corrida (hasta
  ``PLAZO_APROBACION_EN_ROUND_S``) dentro del round antes de lanzar el trabajo.
  Las aprobaciones remotas (configuración desatendida, modales) y el resultado
  llegan después por la superficie de avisos del ``HITLGuard`` —Telegram—.
* ``lods_status`` responde el estado del trabajo en curso o el último.

**Un recurso, una autoridad.** El trabajo NO construye un servicio propio:
delega en el MISMO ``DynDOLODPipelineService`` que el ``SupervisorAgent`` armó en
el composition root (lock de etapa 9, coordinación cross-process, workspace con
su lease, readiness y capacidad desatendida), publicado en el ``AppContext`` por
el bootloader de la GUI. Sin ese servicio (``--mode telegram`` no levanta el
supervisor) la tool responde ``success=false`` con la razón; no hay segundo
constructor del servicio que pudiera divergir.

**Guard de etapas previas (SOP §5 regla 2).** Todo camino nuevo de LODs tiene
que probar que Wrye Bash, Synthesis y el grass cache ya corrieron. Antes de
lanzar, el gestor le pide al servicio la evidencia
(``verificar_etapas_previas``, que lee el MISMO perfil que alimenta el ``-p:``).
Si falta algo, la etapa 9 no arranca sola: el override es una aprobación del
OPERADOR por el canal remoto (``aprobar_sin_etapas_previas``), no un parámetro de
la tool que el modelo pueda poner. Sin canal, se corta antes de lanzar.

**Autorización de la corrida (SEC-01).** Antes de ocupar el lugar del trabajo, el
gestor le pide al operador que autorice ESTA corrida
(:data:`MOTIVO_DE_APROBACION_DE_LA_CORRIDA`), con el plazo del round y el mismo
``Aprobador`` de :mod:`sky_claw.app.agent.tools.aprobacion_corridas` que usan LOOT,
Pandora y BodySlide. Sin canal de aprobación no arranca: falla cerrado, igual que
ellas. La corrida muta el perfil (snapshot, move-aside de los mods de salida,
publicación) y un modelo puede pedirla por un texto que leyó, no por el operador;
la GUI ya la preguntaba por su ``HitlGateMiddleware`` y esta capa no.

Dos cosas van antes de esa pregunta, en la misma compuerta
(:meth:`GestorDeTrabajosDeLods._rechazo_antes_de_lanzar`): el **preflight del
backend** —no se pregunta por una corrida que no puede arrancar (H-6/B-3,
``sky_claw/local/mo2/AGENTS.md``)— y el **estado del apagado**, que manda sobre
la respuesta del operador.

La excepción a la pregunta es el modo ``desatendido``: ahí la aprobación la pide
el propio pipeline, con la configuración EXACTA y una categoría no auto-aprobable
(``dyndolod_desatendido``), y preguntar dos veces lo mismo sería ruido. La
condición vive en el gestor y no en el cableado, para que un segundo caller de
``iniciar`` no la saltee.

El resto de la política de esta capa sigue siendo lock-only, sin middleware
general (#217): lo que se mudó a la compuerta es la autorización de la corrida.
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
from sky_claw.local.tools.dyndolod_guia import (
    FaseEnCurso,
    checklist_temprano,
    rechazo_temprano_por_corrida_en_curso,
)
from sky_claw.local.tools.dyndolod_progreso import progreso_en_hechos
from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend
from sky_claw.local.tools.dyndolod_uia_contrato import (
    CodigoDesatendido,
    ModoDeInteraccion,
    modo_de_interaccion_desde,
)
from sky_claw.local.tools.dyndolod_uia_gate import ResultadoConfirmacion
from sky_claw.local.tools.stage_readiness import StageReadinessState
from sky_claw.local.tools.tool_result import aviso_de_historial
from sky_claw.local.validators.etapas_previas_lods import (
    EvidenciaDeEtapasPrevias,
    estados_para_publicar,
    evidencia_de_etapas_previas,
)

logger = logging.getLogger(__name__)

#: Correlación estructural de la etapa 9 (SOP §5 regla 5). Estos registros
#: ocurren ANTES de abrir una transacción del servicio: ``tx_id=None`` es el
#: valor honesto de «sin TX», no la ausencia de la clave.
_EXTRA_DE_LA_ETAPA = {"pipeline_stage": 9, "tx_id": None}

EstadoDeTrabajo = Literal["iniciado", "esperando_aprobacion", "en_curso", "exitoso", "fallido", "cancelado"]

#: Cota del aviso de cancelación. Corre DURANTE el apagado de la app (que le da
#: 5 s a todo el cierre del trabajo): un Telegram lento no puede retenerlo.
PLAZO_DEL_AVISO_DE_CANCELACION_S = 3.0

#: Estados de un trabajo vivo (ocupa el único lugar del gestor).
_ESTADOS_VIVOS = frozenset({"iniciado", "esperando_aprobacion", "en_curso"})

_SKIPPED_EXPLICIT = StageReadinessState.SKIPPED_EXPLICIT.value

#: Override humano del guard de etapas previas: recibe las etapas faltantes.
AprobadorDeEtapasPrevias = Callable[[tuple[str, ...]], Awaitable[ResultadoConfirmacion]]

#: Autorización humana de la corrida. Contrato idéntico al de
#: :mod:`sky_claw.app.agent.tools.aprobacion_corridas`: ``None`` = aprobada, o el
#: JSON de rechazo (``success: false``, ``status: denied``, ``message``) que se le
#: devuelve al modelo tal cual.
AprobadorDeLaCorrida = Callable[[], Awaitable[str | None]]


def detalle_de_la_corrida(*, preset: str, run_texgen: bool, create_snapshot: bool) -> str:
    """Lo que el operador necesita para decidir, armado con los argumentos ya validados.

    Texto fijo + parámetros: el modelo NO aporta prosa acá. Lo que el operador tiene que ver es
    qué va a pasar con el perfil si dice que sí, incluida la reversibilidad.
    """
    snapshot = (
        "se apartan los mods de LOD previos (se puede revertir)"
        if create_snapshot
        else "SIN snapshot: los mods de LOD previos no se apartan y la corrida no se puede revertir"
    )
    return (
        f"Preset: {preset!r}  |  TexGen: {'sí' if run_texgen else 'no'}  |  Snapshot: {snapshot}. "
        "La corrida escribe los mods de salida en el perfil y opera TexGen/DynDOLOD; en modo "
        "asistido alguien tiene que estar en la PC para operar la ventana."
    )


def _dict_de_rechazo(crudo: str) -> dict[str, Any]:
    """El rechazo del aprobador como dict, que es lo que devuelve el gestor.

    ``crear_aprobador`` siempre devuelve JSON válido. Si un aprobador hecho a mano devolviera otra
    cosa, se degrada a un rechazo legible con el texto crudo adentro: nunca se le propaga una
    excepción al modelo, y nunca se deja correr por un contrato roto (fail-closed).
    """
    try:
        datos = json.loads(crudo)
    except (TypeError, ValueError):
        datos = None
    if not isinstance(datos, dict):
        return {"success": False, "status": "denied", "message": str(crudo)}
    return datos


#: Lo que el operador lee si la corrida asistida no tiene a quién pedirle la aprobación.
#: Falla cerrado: sin canal humano la etapa 9 no muta el perfil.
MOTIVO_SIN_APROBACION = (
    "La etapa 9 (TexGen/DynDOLOD) no se ejecutó: en modo asistido necesita la aprobación del operador "
    "y no hay canal de aprobación configurado. La corrida mueve los mods de salida y escribe en el "
    "perfil, así que no arranca sin que alguien la autorice."
)

#: El pedido de aprobación de ESTA corrida (SEC-01). Contiene «lods» a propósito: el ancla de
#: ``tests/test_aprobacion_corridas_agente.py`` exige que el motivo nombre la herramienta.
MOTIVO_DE_APROBACION_DE_LA_CORRIDA = "Generar los LODs de distancia (etapa 9: TexGen + DynDOLOD)"

#: Lo que el operador lee si el servicio no puede decir si el backend está listo. Fail-closed: sin veredicto no
#: se pregunta ni se lanza (H-6/B-3).
MOTIVO_SIN_PREFLIGHT = "el servicio de la etapa 9 no puede decir si el backend está listo"

#: Lo que el modelo lee si aprueba y la app se está cerrando en ese mismo momento (SEC-01, revisión).
#: Falla cerrado: la corrida muta el perfil contra recursos que el apagado está desarmando.
MOTIVO_APP_CERRANDOSE = (
    "La etapa 9 (TexGen/DynDOLOD) no se lanzó: la app se está cerrando y la corrida escribiría en el perfil "
    "mientras se cierran los recursos. Volvé a pedirla con la app abierta."
)

#: Lo que el operador lee cuando la etapa 9 no tiene servicio en esta sesión.
MOTIVO_SIN_SERVICIO = (
    "La etapa 9 (TexGen/DynDOLOD) no está disponible en esta sesión: necesita la app de escritorio "
    "de Sky-Claw (modo GUI) abierta en la PC, que es la que arma el pipeline con su lock y su "
    "workspace. En --mode telegram no hay supervisor de etapa 9."
)


@dataclass
class TrabajoDeLods:
    """Un trabajo de etapa 9 lanzado desde la superficie remota."""

    id: str
    parametros: dict[str, Any]
    iniciado_en: float
    estado: EstadoDeTrabajo = "iniciado"
    terminado_en: float | None = None
    resultado: dict[str, Any] | None = None
    etapas_faltantes: tuple[str, ...] = ()
    #: La evidencia TIPADA de la que salen ``etapas_faltantes`` (P1-C): el estado de cada dependencia se
    #: publica desde sus motivos, nunca reconstruido del texto. ``None`` sólo en un trabajo sin faltantes.
    evidencia_etapas_previas: EvidenciaDeEtapasPrevias | None = field(default=None, repr=False)
    #: ``True`` sólo después de que el operador APROBÓ por el canal remoto seguir sin las etapas previas:
    #: es lo único que habilita ``SKIPPED_EXPLICIT`` en el mapa publicado.
    override_hitl_aprobado: bool = False
    tarea: asyncio.Task[None] | None = field(default=None, repr=False)

    def resumen(self) -> dict[str, Any]:
        """Estado serializable (sin la task ni el dict crudo entero del servicio)."""
        datos: dict[str, Any] = {
            "trabajo_id": self.id,
            "estado": self.estado,
            "parametros": dict(self.parametros),
            "iniciado_en": self.iniciado_en,
            "duracion_segundos": round((self.terminado_en or time.time()) - self.iniciado_en, 1),
        }
        if self.etapas_faltantes:
            datos["etapas_faltantes"] = list(self.etapas_faltantes)
            datos["estados_etapas_previas"] = self.estados_etapas_previas()
        if self.resultado is not None:
            datos["resultado"] = {
                clave: self.resultado.get(clave)
                for clave in (
                    "success",
                    "message",
                    # H-3: la corrida terminó bien pero el historial no la registró.
                    "aviso_historial",
                    "interaction_mode",
                    "unattended_error_codes",
                    "texgen_mod_path",
                    "dyndolod_mod_path",
                    "rolled_back",
                    "needs_deployment",
                    "handoff_action",
                    # #997: el criollo y la lista que ve el operador; ``preflight`` se perdía igual que se perdería
                    # la guía si no viajara acá.
                    "guia",
                    "checklist",
                    "preflight",
                )
                if clave in self.resultado
            }
        return datos

    def estados_etapas_previas(self) -> dict[str, str]:
        """El mapa tipado del trabajo con el MISMO publicador que la GUI (P1-C): corrida parcial ⇒ TexGen
        ``NOT_APPLICABLE``; ``SKIPPED_EXPLICIT`` sólo tras el override remoto aprobado."""
        evidencia = self.evidencia_etapas_previas or EvidenciaDeEtapasPrevias(faltantes=self.etapas_faltantes)
        return estados_para_publicar(
            evidencia,
            run_texgen=bool(self.parametros.get("run_texgen", True)),
            override_hitl=self.override_hitl_aprobado,
            interaction_mode="remoto",
        )


def resumen_para_el_operador(trabajo: TrabajoDeLods) -> str:
    """El aviso de fin de trabajo que llega por Telegram. Una línea de veredicto + detalle."""
    resultado = trabajo.resultado or {}
    duracion = round(((trabajo.terminado_en or time.time()) - trabajo.iniciado_en) / 60, 1)
    modo = resultado.get("interaction_mode") or trabajo.parametros.get("interaction_mode")
    if trabajo.estado == "exitoso":
        aviso = aviso_de_historial(resultado)
        return (
            f"✅ Etapa 9 ({modo}) terminada en {duracion} min: LODs generados y empaquetados "
            f"(TexGen: {resultado.get('texgen_mod_path') or '-'}; DynDOLOD: {resultado.get('dyndolod_mod_path') or '-'})."
            + (f"\n⚠️ {aviso}" if aviso is not None else "")
        )
    if trabajo.estado == "cancelado":
        return f"⏹️ Etapa 9 ({modo}) cancelada tras {duracion} min."
    codigos = resultado.get("unattended_error_codes") or []
    detalle = str(resultado.get("message") or "error sin detalle")
    prefijo = f"[{', '.join(codigos)}] " if codigos else ""
    accion = ""
    if resultado.get("needs_deployment"):
        accion = f" Acción pendiente: {resultado.get('handoff_action') or 'despliegue del TexGen Output'}."
    # #997: el operador lee primero qué pasó y qué hacer, en criollo; el técnico queda después, como detalle.
    explicada = resultado.get("guia")
    criollo = ""
    if isinstance(explicada, dict) and explicada.get("titulo"):
        criollo = f"{explicada['titulo']} {explicada.get('arreglo') or ''}".strip() + " — detalle: "
    return f"❌ Etapa 9 ({modo}) falló tras {duracion} min: {criollo}{prefijo}{detalle[:900]}{accion}"


def _rechazo_por_cierre() -> dict[str, Any]:
    """El corte de un lanzamiento que llega cuando el apagado ya empezó (SEC-01, revisión).

    No es un rechazo del operador: su aprobación puede haber llegado bien. Se distingue con ``status`` propio
    para que el modelo no le cuente al operador que le dijo que no.
    """
    return {"success": False, "status": "app_cerrandose", "message": MOTIVO_APP_CERRANDOSE}


def _resultado_por_backend_no_listo(motivo: str, trabajo: TrabajoDeLods) -> dict[str, Any]:
    """Resultado del trabajo cuando el backend no puede servir la corrida y por eso NO se le preguntó al operador."""
    mensaje = (
        f"{CodigoDesatendido.BACKEND_NOT_READY.value}: la etapa 9 no se lanzó y no se te preguntó nada al "
        f"operador porque el backend no está listo: {motivo}"
    )
    return {
        "success": False,
        "message": mensaje,
        "errors": [mensaje],
        "etapas_faltantes": list(trabajo.etapas_faltantes),
        "estados_etapas_previas": trabajo.estados_etapas_previas(),
        "backend_no_listo": motivo,
    }


class GestorDeTrabajosDeLods:
    """Un trabajo de etapa 9 a la vez, en segundo plano, con aviso al terminar.

    ``proveedor_de_servicio`` se resuelve en CADA lanzamiento (el servicio se
    publica después de construir el registro de tools). ``notificar`` es la
    superficie de avisos del guard: best-effort, nunca decide el resultado.
    ``aprobar_sin_etapas_previas`` es el override humano del guard de etapas
    previas; ``None`` significa que no hay a quién preguntar y se corta.
    ``consultar_cuarentena`` devuelve el estado de la cuarentena del broker VFS (o ``None``) para que
    ``lods_status`` lo informe: el gestor no conoce al broker.
    """

    def __init__(
        self,
        *,
        proveedor_de_servicio: Callable[[], Any | None],
        notificar: Callable[[str], Awaitable[None]] | None = None,
        aprobar_sin_etapas_previas: AprobadorDeEtapasPrevias | None = None,
        consultar_cuarentena: Callable[[], dict[str, Any] | None] | None = None,
    ) -> None:
        self._proveedor = proveedor_de_servicio
        self._consultar_cuarentena = consultar_cuarentena
        self._notificar = notificar
        self._aprobar_sin_etapas_previas = aprobar_sin_etapas_previas
        self._actual: TrabajoDeLods | None = None
        # La verificación de etapas corre en un hilo: sin este lock, dos
        # lanzamientos concurrentes pasarían los dos el "ya hay uno en curso"
        # antes de que cualquiera ocupe el lugar.
        self._lanzamiento = asyncio.Lock()
        # SEC-01 (revisión): bandera del apagado. La pone ``cerrar`` ANTES de leer ``_actual`` y sin ``await``
        # en el medio, para que un lanzamiento que está esperando la aprobación no cree la tarea después.
        self._cerrado = False
        # SEC-01 (revisión): trabajo cuya aprobación de corrida se está esperando fuera de ``_lanzamiento``.
        # Así un segundo ``iniciar`` falla rápido en vez de bloquear 60 s, y ``lods_status``/``en_curso`` ven
        # la espera sin ocupar ``_actual`` (que sigue en ``None`` si el operador rechaza o vence el plazo).
        self._aprobacion_en_curso: TrabajoDeLods | None = None

    @property
    def actual(self) -> TrabajoDeLods | None:
        return self._actual

    def en_curso(self) -> bool:
        return self._aprobacion_en_curso is not None or (
            self._actual is not None and self._actual.estado in _ESTADOS_VIVOS
        )

    async def iniciar(
        self,
        *,
        preset: str,
        run_texgen: bool,
        create_snapshot: bool,
        interaction_mode: str,
        aprobar: AprobadorDeLaCorrida | None = None,
    ) -> dict[str, Any]:
        """Lanza el trabajo de etapa 9.

        En modo ``desatendido`` lanza enseguida y la aprobación ocurre en el pipeline. En modo
        ``asistido`` verifica el preflight del backend y espera la aprobación de la corrida (hasta
        ``PLAZO_APROBACION_EN_ROUND_S``) dentro del round, sin retener ``_lanzamiento``, antes de
        ocupar ``_actual`` y crear la tarea en segundo plano.
        """
        if self._cerrado:
            logger.warning("la etapa 9 remota no se lanza: %s", MOTIVO_APP_CERRANDOSE, extra=_EXTRA_DE_LA_ETAPA)
            return _rechazo_por_cierre()
        try:
            interaction_mode = modo_de_interaccion_desde(interaction_mode).value
        except ValueError as exc:
            mensaje = str(exc)
            logger.warning("la etapa 9 remota no se lanza: %s", mensaje, extra=_EXTRA_DE_LA_ETAPA)
            return {"success": False, "message": mensaje}

        async with self._lanzamiento:
            if self._cerrado:
                logger.warning("la etapa 9 remota no se lanza: %s", MOTIVO_APP_CERRANDOSE, extra=_EXTRA_DE_LA_ETAPA)
                return _rechazo_por_cierre()
            if self._aprobacion_en_curso is not None:
                mensaje = (
                    f"ya hay una etapa 9 esperando aprobación (trabajo {self._aprobacion_en_curso.id}); "
                    "consultá lods_status"
                )
                logger.warning("%s", mensaje, extra=_EXTRA_DE_LA_ETAPA)
                return {
                    "success": False,
                    "message": mensaje,
                    "trabajo_id": self._aprobacion_en_curso.id,
                }
            if self.en_curso() and self._actual is not None:
                mensaje = f"ya hay una etapa 9 en curso (trabajo {self._actual.id}); consultá lods_status"
                logger.warning("%s", mensaje, extra=_EXTRA_DE_LA_ETAPA)
                return {"success": False, "message": mensaje, "trabajo_id": self._actual.id}
            servicio = self._proveedor()
            if servicio is None:
                logger.warning("la etapa 9 remota no se lanza: %s", MOTIVO_SIN_SERVICIO, extra=_EXTRA_DE_LA_ETAPA)
                return {"success": False, "message": MOTIVO_SIN_SERVICIO}
            # Una etapa 9 a la vez para TODAS las superficies: ``_actual`` solo ve los trabajos de este gestor, no una
            # corrida lanzada desde la GUI. El turno es del servicio (que igual lo hace cumplir en ``execute``).
            en_curso = rechazo_temprano_por_corrida_en_curso(servicio, interaction_mode=interaction_mode)
            if en_curso is not None:
                logger.warning("la etapa 9 remota no se lanza: %s", en_curso["message"], extra=_EXTRA_DE_LA_ETAPA)
                return en_curso
            # #997: el MISMO checklist que ve la GUI, antes de preguntar por las etapas previas y de ocupar el lugar
            # del trabajo: con un ❌ la corrida va a cortar igual en el servicio. Un ⚠️ no frena y se cuenta abajo.
            checklist = await checklist_temprano(servicio, run_texgen=run_texgen)
            if checklist is not None and not checklist.listo:
                mensaje = checklist.mensaje_tecnico()
                logger.warning("la etapa 9 remota no se lanza: %s", mensaje, extra=_EXTRA_DE_LA_ETAPA)
                return {
                    "success": False,
                    "message": mensaje,
                    "checklist": checklist.to_dict(),
                    "guia": checklist.guia(),
                }
            evidencia = await self._evidencia_de_etapas_previas(servicio)
            faltantes = evidencia.faltantes
            if faltantes and self._aprobar_sin_etapas_previas is None:
                mensaje = "la etapa 9 no se lanza: faltan etapas previas (SOP §5.2): " + "; ".join(faltantes)
                logger.warning("%s", mensaje, extra=_EXTRA_DE_LA_ETAPA)
                return {
                    "success": False,
                    "message": mensaje,
                    "etapas_faltantes": list(faltantes),
                    # P1-C: el mismo esquema y la misma corrida parcial que la GUI; sin canal no hay override.
                    "estados_etapas_previas": estados_para_publicar(
                        evidencia, run_texgen=run_texgen, interaction_mode="remoto"
                    ),
                }
            # El trabajo se arma ANTES de la compuerta —pero no ocupa ``_actual`` ni lanza nada— porque el corte
            # por backend no listo tiene que devolver el MISMO payload que devolvía el trabajo al fallar, y
            # ``_aprobacion_en_curso`` evita que un segundo ``iniciar`` espere 60 s en ``_lanzamiento``.
            parametros = {
                "preset": preset,
                "run_texgen": run_texgen,
                "create_snapshot": create_snapshot,
                "interaction_mode": interaction_mode,
            }
            trabajo = TrabajoDeLods(
                id=nuevo_id_de_trabajo("lods"),
                parametros=parametros,
                iniciado_en=time.time(),
                estado="esperando_aprobacion" if faltantes else "iniciado",
                etapas_faltantes=faltantes,
                evidencia_etapas_previas=evidencia,
            )
            self._aprobacion_en_curso = trabajo

        try:
            # SEC-01: el preflight del backend y la autorización de ESTA corrida, fuera de ``_lanzamiento``,
            # después de las precondiciones (no se le pide al operador aprobar algo que va a cortar igual) y
            # ANTES de ocupar el lugar del trabajo y de que el servicio abra su transacción.
            rechazo = await self._rechazo_antes_de_lanzar(
                interaction_mode=interaction_mode, aprobar=aprobar, servicio=servicio, trabajo=trabajo
            )
            if rechazo is not None:
                logger.warning(
                    "la etapa 9 remota no se lanza: %s", rechazo.get("message", ""), extra=_EXTRA_DE_LA_ETAPA
                )
                return rechazo
            async with self._lanzamiento:
                if self._cerrado:
                    logger.warning("la etapa 9 remota no se lanza: %s", MOTIVO_APP_CERRANDOSE, extra=_EXTRA_DE_LA_ETAPA)
                    return _rechazo_por_cierre()
                # Re-chequeo tras la espera de hasta 60 s: la GUI pudo lanzar una etapa 9 mientras tanto.
                en_curso = rechazo_temprano_por_corrida_en_curso(servicio, interaction_mode=interaction_mode)
                if en_curso is not None:
                    logger.warning("la etapa 9 remota no se lanza: %s", en_curso["message"], extra=_EXTRA_DE_LA_ETAPA)
                    return en_curso
                trabajo.tarea = asyncio.create_task(self._correr(trabajo, servicio), name=f"etapa9-{trabajo.id}")
                self._actual = trabajo
        finally:
            self._aprobacion_en_curso = None
        instruccion = (
            "Te llega por este canal la aprobación de la configuración; después Sky-Claw opera "
            "TexGen/DynDOLOD solo y te avisa al terminar."
            if interaction_mode == "desatendido"
            else "Modo asistido: alguien tiene que operar la ventana de TexGen/DynDOLOD en la PC."
        )
        respuesta: dict[str, Any] = {
            "success": True,
            "message": "",
            "estado": trabajo.estado,
            "trabajo_id": trabajo.id,
            "instrucciones": instruccion,
        }
        if faltantes:
            respuesta["etapas_faltantes"] = list(faltantes)
            respuesta["estados_etapas_previas"] = trabajo.estados_etapas_previas()
            respuesta["instrucciones"] = (
                "Faltan etapas previas: primero te llega por este canal la pregunta de si seguir igual; "
                "sin tu aprobación la etapa 9 no arranca. " + instruccion
            )
        if checklist is not None and checklist.avisos():
            respuesta["avisos"] = [f"{aviso.titulo} {aviso.arreglo}" for aviso in checklist.avisos()]
        return respuesta

    async def _rechazo_antes_de_lanzar(
        self,
        *,
        interaction_mode: str,
        aprobar: AprobadorDeLaCorrida | None,
        servicio: Any,
        trabajo: TrabajoDeLods,
    ) -> dict[str, Any] | None:
        """Todo lo que tiene que pasar ANTES de lanzar: el backend, la autorización y el apagado.

        Devuelve el JSON del corte o ``None`` si la corrida va.

        **El backend primero (H-6/B-3).** Preguntar es anterior al ``spawn``: no se le pide al operador
        autorizar una corrida que el backend no puede servir, porque aprobar nada y esperar el plazo
        entero es peor que no preguntar (``sky_claw/local/mo2/AGENTS.md``, y el mismo orden que el
        ``prepare_for_approval`` de la GUI). Corre antes de la pregunta de ESTA capa, que es la del
        modo ``asistido``; en ``desatendido`` el preflight es el del pipeline que pregunta.

        **Desatendido no pregunta acá.** Ese modo ya pide la configuración EXACTA en el pipeline
        (``dyndolod_desatendido``, categoría no auto-aprobable): preguntar dos veces lo mismo entrena
        al operador a aprobar sin leer. La condición vive en el gestor —dueño del recurso— y no en el
        cableado, para que un segundo caller de :meth:`iniciar` tampoco la saltee.

        **Asistido sí, y falla cerrado.** Es el modo en el que nadie aprueba nada aguas abajo: la
        corrida mueve los mods de salida, snapshotea el perfil y publica. Sin canal humano no arranca.

        **El cierre manda sobre la aprobación.** Si la app empieza a cerrarse mientras el operador
        decide, su «sí» no alcanza: la corrida escribiría en el perfil contra recursos que el apagado
        está desarmando y nadie la esperaría.

        Si además faltan etapas previas, esta pregunta va primero y la del override llega después,
        dentro del trabajo: por eso esa segunda puede esperar el plazo largo del guard y esta no.
        """
        if self._cerrado:
            return _rechazo_por_cierre()
        if interaction_mode == ModoDeInteraccion.DESATENDIDO.value:
            # En desatendido el que pregunta es el pipeline, y lo hace después de su propio preflight
            # (``preparar_interaccion_desatendida``): repetirlo acá sólo adelantaría un corte que ya existe.
            return None
        try:
            backend = await servicio.verificar_backend_listo()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- no poder verificar es «no listo»: nunca autoriza
            backend = PreflightDeBackend.bloqueado(f"{MOTIVO_SIN_PREFLIGHT} ({exc})")
        if not backend.listo:
            return _resultado_por_backend_no_listo(backend.motivo, trabajo)
        if aprobar is None:
            logger.warning("la etapa 9 remota no se lanza: %s", MOTIVO_SIN_APROBACION, extra=_EXTRA_DE_LA_ETAPA)
            return {"success": False, "status": "denied", "message": MOTIVO_SIN_APROBACION}
        crudo = await aprobar()
        if self._cerrado:
            return _rechazo_por_cierre()
        if crudo is None:
            return None
        return _dict_de_rechazo(crudo)

    async def _evidencia_de_etapas_previas(self, servicio: Any) -> EvidenciaDeEtapasPrevias:
        """Evidencia TIPADA de las etapas 6–8 del servicio. Fail-closed: no poder verificar es ``STALE``."""
        return await evidencia_de_etapas_previas(servicio.verificar_etapas_previas)

    async def _correr(self, trabajo: TrabajoDeLods, servicio: Any) -> None:
        try:
            if trabajo.etapas_faltantes:
                # B-3 (H-6): antes de preguntarle al operador remoto si sigue sin las etapas previas, el backend
                # tiene que poder servir la corrida: aprobar una que va a morir en el spawn es aprobar nada.
                backend = await servicio.verificar_backend_listo()
                if not backend.listo:
                    bloqueo = _resultado_por_backend_no_listo(backend.motivo, trabajo)
                    logger.warning("%s", bloqueo["message"], extra=_EXTRA_DE_LA_ETAPA)
                    await self._terminar(trabajo, bloqueo)
                    return
                if not await self._operador_aprueba_seguir(trabajo):
                    await self._terminar(trabajo, trabajo.resultado or {"success": False, "message": ""})
                    return
            trabajo.estado = "en_curso"
            resultado = await servicio.execute(**trabajo.parametros)
        except asyncio.CancelledError:
            await self._registrar_cancelacion(trabajo)
            raise
        except Exception as exc:  # noqa: BLE001 -- boundary del trabajo: el servicio no debería lanzar
            logger.exception("la etapa 9 remota (%s) lanzó en vez de devolver su resultado", trabajo.id)
            resultado = {"success": False, "message": f"error inesperado del pipeline: {exc}"}
        await self._terminar(
            trabajo, resultado if isinstance(resultado, dict) else {"success": False, "message": str(resultado)}
        )

    async def _operador_aprueba_seguir(self, trabajo: TrabajoDeLods) -> bool:
        """Override humano del guard. Cualquier cosa que no sea APROBADA deja el resultado y corta."""
        aprobar = self._aprobar_sin_etapas_previas
        falla_del_canal: Exception | None = None
        try:
            decision = (
                ResultadoConfirmacion.CANAL_NO_DISPONIBLE
                if aprobar is None
                else await aprobar(trabajo.etapas_faltantes)
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- un canal roto no puede autorizar el override
            decision = ResultadoConfirmacion.CANAL_NO_DISPONIBLE
            falla_del_canal = exc
        if decision is ResultadoConfirmacion.APROBADA:
            # P0-C: el override APROBADO en el canal REMOTO declara
            # SKIPPED_EXPLICIT en el mapa tipado (jamás en desatendido).
            trabajo.override_hitl_aprobado = True
            estados = trabajo.estados_etapas_previas()
            logger.warning(
                "etapa 9 remota (%s) lanzada SIN etapas previas por aprobación del operador [SKIPPED_EXPLICIT: %s]: %s",
                trabajo.id,
                ", ".join(sorted(dep for dep, estado in estados.items() if estado == _SKIPPED_EXPLICIT)),
                "; ".join(trabajo.etapas_faltantes),
                extra=_EXTRA_DE_LA_ETAPA,
            )
            return True
        mensaje = (
            f"la etapa 9 no se lanzó: faltan etapas previas (SOP §5.2) y la aprobación para seguir "
            f"igual quedó en {decision.value}: " + "; ".join(trabajo.etapas_faltantes)
        )
        logger.warning("%s", mensaje, exc_info=falla_del_canal, extra=_EXTRA_DE_LA_ETAPA)
        trabajo.resultado = {"success": False, "message": mensaje}
        return False

    async def _registrar_cancelacion(self, trabajo: TrabajoDeLods) -> None:
        """Cierra el trabajo como ``cancelado`` y avisa al operador, UNA vez.

        Quien lanzó la etapa 9 desde Telegram no está en la PC: sin este aviso, un
        apagado de la app lo deja esperando un veredicto que no llega. Lo llaman
        los DOS caminos de cancelación: el handler de ``_correr`` y ``cerrar``
        (para una task cancelada antes de entrar a ``_correr``); el estado
        terminal hace que el segundo no repita el aviso. Acotado y best-effort.
        """
        if trabajo.estado not in _ESTADOS_VIVOS:
            return
        trabajo.estado = "cancelado"
        trabajo.terminado_en = time.time()
        with contextlib.suppress(asyncio.CancelledError, TimeoutError):
            await asyncio.wait_for(
                self._avisar(resumen_para_el_operador(trabajo)),
                timeout=PLAZO_DEL_AVISO_DE_CANCELACION_S,
            )

    async def _terminar(self, trabajo: TrabajoDeLods, resultado: dict[str, Any]) -> None:
        trabajo.resultado = resultado
        trabajo.estado = "exitoso" if resultado.get("success") is True else "fallido"
        trabajo.terminado_en = time.time()
        await self._avisar(resumen_para_el_operador(trabajo))

    async def _avisar(self, mensaje: str) -> None:
        if self._notificar is None:
            logger.info("etapa 9 remota: %s", mensaje)
            return
        try:
            await self._notificar(mensaje)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- aviso best-effort
            logger.warning("no se pudo avisar al operador del fin de la etapa 9", exc_info=True)

    def estado(self) -> dict[str, Any]:
        if self._aprobacion_en_curso is not None:
            respuesta: dict[str, Any] = {
                "success": True,
                "message": "",
                **self._aprobacion_en_curso.resumen(),
                "estado": "esperando_aprobacion",
            }
        elif self._actual is None:
            respuesta = {"success": True, "message": "", "estado": "sin_trabajos"}
        else:
            respuesta = {"success": True, "message": "", **self._actual.resumen()}
            # H-11: solo mientras la corrida DE ESTE trabajo está en curso. Antes de lanzarla (``iniciado``,
            # ``esperando_aprobacion``) el snapshot del servicio sería el de otra corrida (p. ej. una directa desde la GUI) y
            # se le atribuiría al trabajo; después de terminar, es el rastro de algo que ya acabó. Límite conocido: el
            # snapshot no lleva la identidad de la corrida, así que una corrida directa que se superponga con una
            # ``en_curso`` de este trabajo no se distingue (el lock transaccional de la instancia impide que dos corridas
            # avancen a la vez).
            if self._actual.estado == "en_curso":
                progreso = self._progreso_del_servicio()
                if progreso is not None:
                    respuesta["progreso"] = progreso
                # #997: qué espera Sky-Claw ahora (el MISMO texto que la GUI), con el mismo criterio de atribución.
                fase = self._fase_del_servicio()
                if fase is not None:
                    respuesta["fase"] = fase
        # Aditivo: sin cuarentena el contrato no cambia. Best-effort: una consulta rota nunca tumba ``lods_status``.
        # Va FUERA de la rama del trabajo: una instancia en cuarentena se informa también cuando no hay ningún trabajo.
        cuarentena = self._cuarentena_del_vfs()
        if cuarentena is not None:
            respuesta["cuarentena_vfs"] = cuarentena
        return respuesta

    def _progreso_del_servicio(self) -> dict[str, Any] | None:
        """Última muestra del latido de la herramienta, en HECHOS; ``None`` si no hay o no se puede leer.

        Best-effort: ``lods_status`` es la consulta con la que el operador averigua si la etapa 9 sigue viva, así
        que ninguna falla acá puede romperla. No hay un veredicto «colgado»: el operador (o el LLM) juzga con
        ``log_sin_cambios_segundos`` y con ``muestra_hace_segundos`` —la edad de la muestra— a la vista; un latido
        que dejó de llegar también es información.
        """
        try:
            servicio = self._proveedor()
            muestra = None if servicio is None else getattr(servicio, "progreso_actual", None)
            if muestra is None:
                return None
            return progreso_en_hechos(muestra, ahora=time.time())
        except Exception:  # noqa: BLE001 -- la consulta de estado nunca se rompe por el progreso
            logger.warning("no se pudo leer el progreso de la etapa 9 para lods_status", exc_info=True)
            return None

    def _fase_del_servicio(self) -> dict[str, Any] | None:
        """La fase vigente del asistido en HECHOS (#997); ``None`` si no hay o no se puede leer. Best-effort."""
        try:
            servicio = self._proveedor()
            fase = None if servicio is None else getattr(servicio, "fase_actual", None)
            if not isinstance(fase, FaseEnCurso):
                return None
            return fase.hechos(ahora=time.time())
        except Exception:  # noqa: BLE001 -- la consulta de estado nunca se rompe por la fase
            logger.warning("no se pudo leer la fase de la etapa 9 para lods_status", exc_info=True)
            return None

    def _cuarentena_del_vfs(self) -> dict[str, Any] | None:
        if self._consultar_cuarentena is None:
            return None
        try:
            return self._consultar_cuarentena()
        except Exception:  # noqa: BLE001 -- consulta best-effort
            logger.warning("no se pudo consultar la cuarentena del broker VFS", exc_info=True)
            return None

    async def cerrar(self) -> None:
        """Shutdown: cancela el trabajo vivo y espera a que el pipeline limpie.

        La bandera se marca ANTES de leer ``_actual`` y sin ``await`` en el medio (SEC-01, revisión):
        un ``iniciar`` que está esperando la aprobación no puede crear la tarea después de esta línea
        —la ve al volver de la espera, antes de ``create_task``— y una tarea ya creada ya está en
        ``_actual`` cuando se lee. Sin eso, aprobar durante el apagado lanzaba una corrida contra los
        recursos que se estaban cerrando, y ni ``_background_tasks`` ni este método la veían.
        """
        self._cerrado = True
        trabajo = self._actual
        if trabajo is None or trabajo.tarea is None or trabajo.tarea.done():
            return
        trabajo.tarea.cancel()
        try:
            await trabajo.tarea
        except asyncio.CancelledError:
            # Se absorbe sólo la cancelación que `cerrar` le pidió al trabajo. Si
            # cancelaron a quien cierra (p. ej. `stop()` venció su plazo), es suya
            # y se propaga.
            actual = asyncio.current_task()
            if actual is not None and actual.cancelling():
                raise
        except Exception:  # noqa: BLE001 -- shutdown best-effort
            logger.warning("el trabajo de etapa 9 terminó con error durante el cierre", exc_info=True)
        # Una task cancelada ANTES de entrar a `_correr` nunca ejecuta su handler:
        # el trabajo seguiría "vivo" y el operador sin aviso. No-op si ya cerró.
        await self._registrar_cancelacion(trabajo)


async def generate_lods(
    gestor: GestorDeTrabajosDeLods | None,
    *,
    preset: str,
    run_texgen: bool,
    create_snapshot: bool,
    interaction_mode: str,
    aprobar: AprobadorDeLaCorrida | None = None,
) -> str:
    """Handler de la tool ``generate_lods`` del agente (JSON con ``success``/``message``)."""
    if gestor is None:
        logger.warning("la etapa 9 remota no se lanza: %s", MOTIVO_SIN_SERVICIO, extra=_EXTRA_DE_LA_ETAPA)
        return json.dumps({"success": False, "message": MOTIVO_SIN_SERVICIO}, ensure_ascii=False)
    return json.dumps(
        await gestor.iniciar(
            preset=preset,
            run_texgen=run_texgen,
            create_snapshot=create_snapshot,
            interaction_mode=interaction_mode,
            aprobar=aprobar,
        ),
        ensure_ascii=False,
        default=str,
    )


async def lods_status(gestor: GestorDeTrabajosDeLods | None) -> str:
    """Handler de la tool ``lods_status`` del agente."""
    if gestor is None:
        return json.dumps({"success": False, "message": MOTIVO_SIN_SERVICIO}, ensure_ascii=False)
    return json.dumps(gestor.estado(), ensure_ascii=False, default=str)
