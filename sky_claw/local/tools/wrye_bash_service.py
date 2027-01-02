"""Etapa 6 asistida por defecto; selección experimental explícita de RC5.

RC5 permite un backend separado, ligado por el composition root al sandbox VM.
La configuración del operador se copia y valida antes de aceptar una solicitud;
el agente necesita además consentimiento para su origen. Un build verificado
e inactivo queda pendiente de activación independiente. El backend ausente se
rechaza sin degradación. La historia siguiente describe el camino ASISTIDO.

El servicio nació como el ritual mutante serializado de Wrye Bash: tomaba los locks
``bashed-patch`` + ``load-order``, emitía el ``ActionManifest``, abría una TX y corría
``bash.py`` para construir el Bashed Patch. Ese camino **no puede construir nada** —Wrye
Bash no expone build headless: ``-b/--backup`` es el backup de settings y ningún flag
reconstruye el parche—, así que cada invocación tomaba los locks y la TX para fallar
cerrado. El ADR 0016 lo reemplazó por una etapa **asistida de dos fases**, y el PR C
retiró el camino headless entero (``execute_pipeline`` y sus helpers de caja negra):
después del PR B no quedaba **ningún** caller de producción.

Lo que queda es lo que el servicio hace hoy, y **no muta el artefacto, el perfil ni el
load order**: no toma locks, no abre TX ni emite caja negra. El guard Stage 5→6 **lee**
el journal (solo consultas; abrir la base canónica puede ejecutar el mantenimiento
benigno de ``OperationJournal.open`` —schema/WAL/sweep—) y exige que LOOT haya
commiteado un sort antes de preparar/verificar, porque el merge consume el load order
estabilizado (SOP §1).
Ojo con leer eso como "no escribe un solo byte": hay exactamente **dos** escrituras
propias, ninguna sobre el parche ni sobre el perfil:

- el sensor de **permisos** del preflight es un write-probe real —crea
  ``.skyclaw_probe_<uuid>.tmp`` en el destino (``overwrite`` en USVFS) y lo borra—, y si
  el borrado falla reporta ``probe_residue`` en amarillo;
- cuando se inyecta ``testigo_store`` (PR D de ADR 0016 §7), la fase 1 persiste el
  registro del testigo previo (ausencia probada ``existia=False, sha256=None`` o presencia
  con SHA-256 cuando el artefacto era regular y legible; sin entrada si la observación fue
  indeterminada) en ``SystemPaths.runtime_state_dir() / "etapa6_testigos.json"`` (estado por
  usuario de Sky-Claw) y la fase 2 lo consume condicionalmente al demostrar frescura con su
  propia época ``generacion``.

1. ``preparar_etapa_asistida`` — instrucciones para el operador, huella previa del
   artefacto (persistida cuando hay ``testigo_store``, conservando la anterior si el
   operador ya construyó entre dos preparaciones) y estado del parche en el
   ``plugins.txt`` del perfil. Declara ``success=False`` con ``pendiente=True`` porque
   preparar no construye nada.
2. ``verificar_etapa_asistida`` — veredicto por evidencia en disco (existencia, regular,
   no vacío, habilitado en el perfil) y frescura comparando contra el testigo del payload
   o, si el llamador no trajo uno (GUI cerrada o agente LLM), contra el testigo durable.
   No se deriva de ningún exit code: no hay subproceso que consultar.
3. ``ejecutar_fase_asistida`` — el punto ÚNICO de enrutado que eligen las tres
   superficies de producción (dispatcher de la GUI, ``SupervisorAgent`` y la tool del
   agente LLM).

El preflight se construye **por dominio de visibilidad**: ``usvfs`` para el operador que
abre Wrye Bash desde MO2 —el único ejecutor que queda— y ``physical`` para lo que leía el
runner retirado, que sigue siendo un dominio válido del caché porque el namespace es una
decisión explícita del llamador. Un sensor del namespace equivocado no es conservador, es
un rojo falso que bloquea sin causa. El guard M-04 (límite de plugins) se **inyecta** desde
el supervisor en vez de vivir acá.
"""

from __future__ import annotations

import asyncio
import dataclasses
import enum
import logging
import pathlib
import threading
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any, Protocol

from sky_claw.app.db.journal import OperationJournal
from sky_claw.app.security.path_validator import PathViolationError, assert_safe_component
from sky_claw.config import SystemPaths
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, read_enabled_mods
from sky_claw.local.tools.etapa6_testigos import AlmacenDeTestigos, ClaveDeTestigo, TestigoDurable, clave_de_testigo
from sky_claw.local.tools.output_targets import ArtefactoEnOverlay, bashed_patch_en_overlay, bashed_patch_target
from sky_claw.local.tools.stage_guard_messages import ACCION_POR_ETAPA, registrar_denegacion
from sky_claw.local.tools.stage_readiness import StageReadinessState, VeredictoEtapa5, evaluar_guard_etapa5
from sky_claw.local.tools.wrye_bash_asistida import (
    FASE_PREPARAR,
    FASE_VERIFICAR,
    FASES_ASISTIDAS,
    NOMBRE_MODLIST,
    OrigenDelTestigo,
    PreparacionAsistida,
    TestigoDePayload,
    TestigoPrevio,
    VeredictoAsistido,
    huella_de_contexto,
    parsear_testigo_de_payload,
    preparacion_como_resultado,
    preparar_etapa_asistida,
    veredicto_como_resultado,
    veredicto_etapa_asistida,
)

if TYPE_CHECKING:
    from sky_claw.app.core.path_resolver import PathResolutionService
    from sky_claw.local.validators.preflight import PreflightReport, PreflightService

logger = logging.getLogger(__name__)


class Stage6Mode(enum.StrEnum):
    ASSISTED = "assisted"
    HEADLESS_EXPERIMENTAL = "headless_experimental"


@dataclasses.dataclass(frozen=True, slots=True)
class Stage6Options:
    mode: Stage6Mode = Stage6Mode.ASSISTED
    operator_opt_in: bool = False
    profile: str = ""
    agent_opt_in: bool = False


class Stage6HeadlessBackend(Protocol):
    async def __call__(self, *, profile: str, fase: str) -> dict[str, Any]: ...


#: Pide permiso para construir el parche del perfil que recibe. ``None`` = aprobado; si no, el motivo del rechazo.
AprobarConstruccion = Callable[[str], Awaitable[str | None]]


def _stage6_options(raw: Mapping[str, object] | None) -> Stage6Options:
    if raw is None:
        return Stage6Options()
    if not isinstance(raw, Mapping) or set(raw) - {"mode", "operator_opt_in", "profile", "agent_opt_in"}:
        raise ValueError("configuración stage6 inválida")
    mode, profile = raw.get("mode", "assisted"), raw.get("profile", "")
    operator, agent = raw.get("operator_opt_in", False), raw.get("agent_opt_in", False)
    if (
        not isinstance(mode, str)
        or not isinstance(profile, str)
        or type(operator) is not bool
        or type(agent) is not bool
    ):
        raise ValueError("tipos de configuración stage6 inválidos")
    selected = Stage6Mode(mode)
    if profile:
        assert_safe_component(profile, field="stage6.profile")
    if selected is Stage6Mode.HEADLESS_EXPERIMENTAL and (operator is not True or not profile):
        raise ValueError("headless requiere opt-in y perfil explícitos")
    return Stage6Options(selected, operator, profile, agent)


# Campos de auditoría de la etapa 6 asistida (#880 H-5). Lista BLANCA y de escalares: el
# resultado completo trae rutas (``artefacto``, ``plugins_txt``) y un ``message`` libre
# que puede citarlas, y el log no debe llevar rutas sin sanear.
_CAMPOS_AUDITORIA_ASISTIDA: tuple[str, ...] = (
    "success",
    "reason",
    "motivo",
    "frescura_probada",
    "testigo_origen",
    "testigo_contexto",
    "testigo_durable",
    "estado_en_plugins",
    # Vía headless: qué se construyó y si es seguro volver atrás.
    "stage6_mode",
    "build_success",
    "terminal_state",
    "rollback_forbidden",
)


@dataclasses.dataclass(frozen=True, slots=True)
class _RechazoPreparacion:
    """Diagnóstico de la solicitud, separado del contrato público del backend."""

    resultado: dict[str, Any]
    fallo: tuple[int, str]


def _registrar_resultado_asistido(fase: str, resultado: object, fallo: tuple[int, str] | None) -> None:
    """Deja en el log el veredicto estructurado de una fase, sin rutas ni texto libre.

    La GUI no persistía el JSON de ``verificar`` (la superficie del agente sí lo devuelve),
    así que una validación real por GUI no dejaba evidencia. Se llama desde el punto ÚNICO
    de enrutado, por lo que cubre las tres superficies a la vez.
    """
    if not isinstance(resultado, dict):
        return
    campos = {k: resultado[k] for k in _CAMPOS_AUDITORIA_ASISTIDA if k in resultado}
    tx_id = None
    if fallo is not None and campos.get("reason") == "Stage6PreparacionFallida":
        tx_id, campos["causa"] = fallo
    logger.info(
        "Etapa 6 asistida fase=%s resultado=%s",
        fase,
        campos,
        extra={
            "pipeline_stage": _ETAPA_WRYE_BASH,
            "fase_asistida": fase,
            "tx_id": tx_id,
            # Campo estructurado: el log JSON lo emite como objeto, no solo como texto del mensaje.
            "resultado_asistido": campos,
        },
    )


#: Número canónico de la etapa de Wrye Bash en el pipeline (AGENTS.md §5.5).
_ETAPA_WRYE_BASH = 6

#: Dominios de visibilidad de datos (ADR 0016). El ejecutor que queda es el OPERADOR,
#: que abre Wrye Bash desde MO2 y por lo tanto lee el OVERLAY del perfil bajo la USVFS;
#: ``DOMINIO_FISICO`` sobrevive porque el namespace es una decisión explícita del
#: llamador (y era el del runner spawneado que el PR C retiró). El preflight se
#: construye por dominio porque un sensor del namespace equivocado no es conservador:
#: es un rojo falso que bloquea al operador sin causa.
DOMINIO_FISICO = "physical"
DOMINIO_USVFS = "usvfs"


class EstadoDelTestigoDurable(enum.StrEnum):
    """Partición total de qué hizo la fase 1 con el testigo durable (``testigo_durable``).

    - ``guardado``: se persistió la observación de esta corrida.
    - ``conservado_por_build``: el artefacto apareció o cambió de contenido respecto del
      testigo durable; se conserva y devuelve el testigo de ANTES para no comparar el
      parche contra sí mismo en la fase 2.
    - ``conservado_sin_observacion``: esta corrida no pudo identificar el artefacto
      (enlace, directorio, lectura fallida) y se conserva el testigo durable previo.
    - ``sin_observacion``: almacén disponible sin testigo previo, y esta corrida tampoco
      pudo identificar el artefacto — no hay observación honesta que guardar.
    - ``no_disponible``: no se inyectó almacén; comportamiento previo al PR D.
    - ``error_de_almacen``: leer o guardar en el almacén falló. La fase 1 sigue y el
      testigo en memoria viaja igual en el payload; se pierde la durabilidad y se declara.
    """

    GUARDADO = "guardado"
    CONSERVADO_POR_BUILD = "conservado_por_build"
    CONSERVADO_SIN_OBSERVACION = "conservado_sin_observacion"
    SIN_OBSERVACION = "sin_observacion"
    NO_DISPONIBLE = "no_disponible"
    ERROR_DE_ALMACEN = "error_de_almacen"


class EstadoDelContexto(enum.StrEnum):
    """Qué dijo la vigencia contextual (#866, H-1) en la fase 2 (``testigo_contexto``).

    - ``coincide``: el contexto de entrada del perfil (``plugins.txt`` sin la entrada del
      Bashed Patch + ``modlist.txt``) es el mismo con el que se guardó el testigo.
    - ``cambio``: cambió desde la preparación (LOOT reordenó, se agregó un mod…). El
      testigo no se usa y la frescura queda sin probar; hay que volver a preparar.
    - ``no_verificable``: no hay base para validar el contexto: el registro durable no trae
      huella (lo escribió PR D), el contexto actual no se pudo leer, o el payload declara una
      ``generacion`` cuyo registro ya no se puede resolver (reemplazado por otra preparación,
      ya consumido o almacén ilegible). Misma consecuencia que ``cambio``.
    - ``no_aplica``: no hay registro durable que gobierne por construcción (sin almacén, o
      payload sin ``generacion``, que jamás provino de un registro persistido).
    """

    COINCIDE = "coincide"
    CAMBIO = "cambio"
    NO_VERIFICABLE = "no_verificable"
    NO_APLICA = "no_aplica"


#: Separadores de ruta que no pueden aparecer en un nombre de perfil: ``_plugins_txt_path`` une
#: ``profiles/<perfil>/plugins.txt``, así que un separador o un componente ``.`` / ``..`` saldría del
#: árbol de la instancia (ADR 0016, fase 2).
_SEPARADORES_DE_PERFIL = ("/", "\\", ":")


def _testigo_desde_resultado(testigo_previo: dict[str, object] | None) -> TestigoDePayload | None:
    """Reconstruye el :class:`TestigoDePayload` que viajó por el tool-result, o ``None``.

    Falla cerrado delegando en :func:`parsear_testigo_de_payload` (la misma definición que
    consume ``ritual_runner._testigo_utilizable``): una clave faltante, extra o un tipo
    inválido devuelve ``None`` y declara frescura no probada sin caer en silencio al estado
    de disco.
    """
    parseado = parsear_testigo_de_payload(testigo_previo)
    if parseado is None and testigo_previo is not None:
        logger.warning(
            "[FASE-6-asistida] testigo_previo inconsistente descartado: %r",
            testigo_previo,
            extra={"pipeline_stage": _ETAPA_WRYE_BASH, "tx_id": None},
        )
    return parseado


def _normalizar_dominio(dominio: str | None, *, default: str = DOMINIO_FISICO) -> str:
    """Normaliza el alias 'virtual_usvfs' al canónico DOMINIO_USVFS."""
    dom = default if dominio is None else dominio
    if dom == "virtual_usvfs":
        return DOMINIO_USVFS
    return dom


def _perfil_es_usable(profile: str) -> bool:
    """True si *profile* puede unirse a ``profiles/<perfil>/`` sin escapar del árbol."""
    return bool(profile) and profile not in (".", "..") and not any(sep in profile for sep in _SEPARADORES_DE_PERFIL)


def _attach_preflight(result: dict[str, Any], report: PreflightReport | None) -> dict[str, Any]:
    """Adjunta el reporte de preflight al ``result`` cuando no está verde.

    Mismo criterio que ``loot_service``/``xedit_service``/``dyndolod_service``/
    ``pandora_service`` (T-16b/T-16c): un semáforo verde no ensucia el dict;
    amarillo/rojo viajan como ``result["preflight"]`` para que el panel lo renderice.
    """
    if report is not None and report.status.value != "green":
        result["preflight"] = report.to_dict()
    return result


def _preparar_con_almacen(
    *,
    artefacto: pathlib.Path,
    plugins_txt: pathlib.Path,
    destino_data: pathlib.Path | None,
    almacen: AlmacenDeTestigos | None,
) -> tuple[PreparacionAsistida, EstadoDelTestigoDurable, bool]:
    """Ejecuta la observación de fase 1 y la sincroniza atómicamente con el almacén durable."""
    if almacen is None or destino_data is None:
        return (
            preparar_etapa_asistida(artefacto=artefacto, plugins_txt=plugins_txt),
            EstadoDelTestigoDurable.NO_DISPONIBLE,
            False,
        )

    clave = clave_de_testigo(plugins_txt=plugins_txt, destino_data=destino_data)
    observadas: list[PreparacionAsistida] = []

    def _observar_en_transaccion() -> TestigoPrevio | None:
        prep = preparar_etapa_asistida(artefacto=artefacto, plugins_txt=plugins_txt)
        observadas.append(prep)
        return prep.testigo_previo

    try:
        sincronizado = almacen.sincronizar_preparacion(
            clave,
            _observar_en_transaccion,
            # La huella se observa DENTRO del lock del almacén, junto con el artefacto: el
            # contexto y el testigo describen el mismo instante (#866, H-1).
            contexto=lambda: huella_de_contexto(plugins_txt),
        )
    except OSError as exc:
        logger.warning(
            "[FASE-6-asistida] No se pudo sincronizar el almacén de testigos (%s): se continúa con el testigo en memoria.",
            exc,
            extra={"pipeline_stage": _ETAPA_WRYE_BASH, "tx_id": None},
        )
        en_memoria = (
            observadas[-1] if observadas else preparar_etapa_asistida(artefacto=artefacto, plugins_txt=plugins_txt)
        )
        return en_memoria, EstadoDelTestigoDurable.ERROR_DE_ALMACEN, False

    preparacion = observadas[-1]
    decision = sincronizado.decision
    durable = sincronizado.durable
    generacion = None if durable is None else durable.generacion
    if decision.testigo != preparacion.testigo_previo or generacion is not None:
        preparacion = dataclasses.replace(
            preparacion,
            testigo_previo=decision.testigo,
            generacion=generacion if decision.testigo is not None else None,
        )

    if decision.persistir and decision.testigo is not None:
        return preparacion, EstadoDelTestigoDurable.GUARDADO, False
    if decision.construido_despues:
        return preparacion, EstadoDelTestigoDurable.CONSERVADO_POR_BUILD, True
    if decision.origen is OrigenDelTestigo.DURABLE:
        return preparacion, EstadoDelTestigoDurable.CONSERVADO_SIN_OBSERVACION, False
    return preparacion, EstadoDelTestigoDurable.SIN_OBSERVACION, False


def _verificar_con_almacen(
    *,
    artefacto: pathlib.Path,
    plugins_txt: pathlib.Path,
    destino_data: pathlib.Path | None,
    testigo_previo: dict[str, object] | None,
    almacen: AlmacenDeTestigos | None,
) -> tuple[VeredictoAsistido, OrigenDelTestigo, EstadoDelContexto]:
    """Ejecuta el veredicto de fase 2 con precedencia payload > durable y consumo CAS.

    **Vigencia contextual (#866, H-1).** El registro durable de la época del testigo (el
    leído, o el que el payload identifica por su ``generacion``) lleva la huella del
    contexto de entrada del perfil. Si el contexto actual no coincide —o no se puede
    afirmar—, el testigo no se usa: el veredicto se emite SIN testigo
    (``frescura_probada=False``) y el registro no se consume. Un payload sin ``generacion``
    o sin almacén no tiene registro que lo gobierne por construcción (``no_aplica``): su límite
    es el de PR D. Un payload CON ``generacion`` y almacén disponible cuyo registro no se puede
    resolver falla cerrado (``no_verificable``): no hay huella con qué validar el contexto.
    """
    clave = (
        clave_de_testigo(plugins_txt=plugins_txt, destino_data=destino_data)
        if almacen is not None and destino_data is not None
        else None
    )
    generacion_para_consumir: str | None = None
    registro_gobernante: TestigoDurable | None = None
    epoca_del_payload_sin_registro = False
    if testigo_previo is not None:
        del_payload = _testigo_desde_resultado(testigo_previo)
        if del_payload is not None:
            testigo: TestigoPrevio | None = del_payload.testigo
            generacion_para_consumir = del_payload.generacion
            origen = OrigenDelTestigo.PAYLOAD
            if del_payload.generacion is not None and almacen is not None and clave is not None:
                registro_gobernante = _leer_registro_de_la_epoca(almacen, clave, del_payload.generacion)
                # Un payload que declara una época y un almacén disponible: si el registro de ESA
                # época no se puede resolver (reemplazado por otra preparación, ya consumido o
                # almacén ilegible) no hay huella con qué validar el contexto. Se falla CERRADO.
                epoca_del_payload_sin_registro = registro_gobernante is None
        else:
            # Un payload explícito malformado no se sustituye en silencio por estado de disco.
            testigo = None
            origen = OrigenDelTestigo.NINGUNO
    elif almacen is not None and clave is not None:
        try:
            durable = almacen.leer(clave)
        except OSError as exc:
            logger.warning(
                "[FASE-6-asistida] No se pudo leer el almacén de testigos al verificar (%s): frescura no probada.",
                exc,
                extra={"pipeline_stage": _ETAPA_WRYE_BASH, "tx_id": None},
            )
            durable = None
        if durable is not None:
            testigo = durable.como_testigo_previo()
            generacion_para_consumir = durable.generacion
            registro_gobernante = durable
            origen = OrigenDelTestigo.DURABLE
        else:
            testigo = None
            origen = OrigenDelTestigo.NINGUNO
    else:
        testigo = None
        origen = OrigenDelTestigo.NINGUNO

    contexto = EstadoDelContexto.NO_APLICA
    if registro_gobernante is not None:
        contexto = _evaluar_contexto(registro_gobernante, plugins_txt)
    elif epoca_del_payload_sin_registro:
        contexto = EstadoDelContexto.NO_VERIFICABLE
    if contexto in (EstadoDelContexto.CAMBIO, EstadoDelContexto.NO_VERIFICABLE):
        logger.warning(
            "[FASE-6-asistida] El contexto de entrada del perfil no se puede validar contra el de la preparación "
            "(%s): no se usa el testigo; la frescura queda sin probar.",
            contexto.value,
            extra={"pipeline_stage": _ETAPA_WRYE_BASH, "tx_id": None},
        )
        testigo = None

    veredicto = veredicto_etapa_asistida(
        artefacto=artefacto,
        plugins_txt=plugins_txt,
        testigo=testigo,
    )
    # Consumo condicional (CAS): sólo se borra el registro durable cuando hay una época
    # ``generacion`` explícita (proveniente de ``durable`` o de un payload que sí fue
    # emitido desde una preparación durable) y coincide con ``(testigo, generacion)``. Un
    # payload sin ``generacion`` (``NO_DISPONIBLE``, ``ERROR_DE_ALMACEN`` o legado de 2
    # claves) jamás provino de un registro persistido y por tanto nunca toca el almacén,
    # evitando colisiones entre observaciones idénticas (p. ej. ``existia=False``). Si el
    # veredicto falló (p. ej. ``NO_HABILITADO``), tampoco se consume para permitir reintentar.
    if (
        veredicto.frescura_probada
        and testigo is not None
        and generacion_para_consumir is not None
        and almacen is not None
        and clave is not None
        and veredicto.estado_plugins.value == "HABILITADO"
        and veredicto.huella.sha256 is not None
        and registro_gobernante is not None
        and registro_gobernante.huella_contexto is not None
    ):
        try:
            from sky_claw.local.tools.stage_readiness import capturar_perfil, huella_de_captura

            captura = capturar_perfil(plugins_txt.parent)
            if huella_de_captura(captura, outputs_plugins=()) != registro_gobernante.huella_contexto:
                raise ValueError("el contexto del perfil cambió antes de emitir el recibo")
            emitido = almacen.consumir_y_emitir_recibo(
                clave,
                testigo=testigo,
                generacion=generacion_para_consumir,
                huella_contexto=registro_gobernante.huella_contexto,
                sha256_salida=veredicto.huella.sha256,
                captura=captura,
            )
            if not emitido:
                logger.warning(
                    "[FASE-6-asistida] Veredicto fresco, pero el recibo durable no se emitió (CAS perdido).",
                    extra={"pipeline_stage": _ETAPA_WRYE_BASH, "tx_id": None},
                )
        except (OSError, ValueError) as exc:
            logger.warning(
                "[FASE-6-asistida] El parche es válido y fresco, pero no se pudo limpiar el testigo durable ni emitir el recibo durable (%s).",
                exc,
                extra={"pipeline_stage": _ETAPA_WRYE_BASH, "tx_id": None},
            )
    return veredicto, origen, contexto


def _leer_registro_de_la_epoca(
    almacen: AlmacenDeTestigos, clave: ClaveDeTestigo, generacion: str
) -> TestigoDurable | None:
    """El registro durable vigente SÓLO si es de la época ``generacion`` (la del payload)."""
    try:
        durable = almacen.leer(clave)
    except OSError as exc:
        logger.warning(
            "[FASE-6-asistida] No se pudo leer el almacén para validar el contexto del payload (%s).",
            exc,
            extra={"pipeline_stage": _ETAPA_WRYE_BASH, "tx_id": None},
        )
        return None
    return durable if durable is not None and durable.generacion == generacion else None


def _evaluar_contexto(registro: TestigoDurable, plugins_txt: pathlib.Path) -> EstadoDelContexto:
    """Compara la huella del registro con la del contexto actual del perfil."""
    if registro.huella_contexto is None:
        return EstadoDelContexto.NO_VERIFICABLE
    actual = huella_de_contexto(plugins_txt)
    if actual is None:
        return EstadoDelContexto.NO_VERIFICABLE
    return EstadoDelContexto.COINCIDE if actual == registro.huella_contexto else EstadoDelContexto.CAMBIO


class WryeBashPipelineService:
    """Las dos fases asistidas de la etapa 6 (ADR 0016): preparar y verificar.

    Dependencias inyectadas (DI): ``path_resolver`` para ubicar el artefacto, el perfil y
    el ``plugins.txt``; ``preflight`` para los sensores (inyectado = el llamador ya eligió
    el dominio); ``plugin_limit_guard`` (guard M-04 compartido) opcional;
    ``testigo_store`` (PR D de ADR 0016 §7) para que el testigo de la fase 1 sobreviva al
    cierre de la GUI y a las llamadas sin estado del agente LLM; y ``journal`` para
    comprobar la arista LOOT (etapa 5) → Wrye Bash (etapa 6).

    **Sin locks ni snapshot manager, a propósito.** Las dos fases ASISTIDAS no mutan el artefacto
    ni el estado del juego, así que no hay nada que serializar ni transacción que abrir;
    el PR C retiró esas dependencias junto con ``execute_pipeline``. El build headless experimental SÍ muta: toma
    sus locks y abre su TX en ``headless_backend``, y exige aprobación humana. El journal se lee
    únicamente para el guard fail-closed, sin abrir una TX. Las escrituras siguen siendo
    ajenas al parche (write-probe y registro JSON del testigo durable): ver el docstring
    del módulo.
    """

    def __init__(
        self,
        *,
        path_resolver: PathResolutionService | None = None,
        plugin_limit_guard: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        preflight: PreflightService | None = None,
        default_domain: str = DOMINIO_FISICO,
        testigo_store: AlmacenDeTestigos | None = None,
        stage6_options: Mapping[str, object] | None = None,
        headless_backend: Stage6HeadlessBackend | None = None,
        journal: Any | None = None,
    ) -> None:
        self._path_resolver = path_resolver
        self._plugin_limit_guard = plugin_limit_guard
        # Preflight inyectable (tests) o construido perezosamente en el primer uso.
        # Inyectado = el llamador ya eligió los sensores: vale para AMBOS dominios. Se
        # guarda aparte para no confundirlo con el caché, que este servicio sí distingue.
        self._preflight_inyectado = preflight
        # ``_preflight`` es el caché del dominio FÍSICO (el runner ya no existe; se
        # conserva el dominio porque ``_ensure_preflight`` distingue los dos namespaces).
        self._preflight = preflight
        # Preflight del dominio USVFS (etapa asistida): mismo set MENOS el sensor de
        # visibilidad, que mide el Data físico y ahí sería un rojo falso (ver
        # ``_ensure_preflight`` y el docstring de ``build_vfs_visibility_sensor``).
        self._preflight_usvfs: PreflightService | None = None
        self._preflight_cache: dict[tuple[str, str | None], PreflightService] = {}
        self._preflight_lock = threading.Lock()
        self._default_domain = default_domain
        # Almacén del testigo previo entre fases (PR D de ADR 0016 §7). ``None`` es un
        # estado DECLARADO, no un default silencioso: sin almacén la fase 1 responde
        # ``testigo_durable="no_disponible"`` y todo se comporta como antes del PR D.
        # NO es una dependencia del camino headless: no toma locks, no snapshotea y no
        # abre TX — persiste la observación previa (ausencia o SHA-256) en un archivo propio.
        self._testigo_store = testigo_store
        self._stage6_invalid = False
        try:
            self._stage6_options = _stage6_options(stage6_options)
        except (ValueError, PathViolationError):
            self._stage6_options = Stage6Options()
            self._stage6_invalid = True
        self._headless_backend = headless_backend
        # Solo lectura para el guard Stage 5→6 (#1169); nunca abre TX.
        self._journal = journal

    def _ensure_preflight(self, *, dominio: str | None = None, profile: str | None = None) -> PreflightService | None:
        """Construye perezosamente el preflight de Wrye Bash (T-16c, PR B, FASE 6).

        Wrye Bash arma el Bashed Patch leyendo TODO el load order activo. Sensores
        relevantes — el mismo set que DynDOLOD/Synthesis, porque es un ritual
        plugin-based: **permisos de escritura** sobre el destino del Bashed Patch,
        **símbolos/junctions** en las rutas crudas, **masters faltantes** y
        **límites full/light** del perfil MO2 activo, y **overwrite sucio** (uno
        sucio hace el diff inatribuible aunque el patch no aterrice ahí).
        NO cablea la versión de LOOT (irrelevante). Reusa las primitivas compartidas
        (T-16d). Sensores no resolubles → ``None`` (omitidos con ``omit_unconfigured``).
        Sin game/MO2 resoluble → ``None`` (sin gate, mismo criterio que sus hermanos).

        **``dominio`` elige QUÉ namespace de datos se mide, y no es un detalle de
        estilo.** Después del PR C la etapa 6 tiene UN solo ejecutor —el humano, que abre
        Wrye Bash desde MO2— y ese proceso SÍ hereda la USVFS:

        * ``preparar_etapa_asistida`` / ``verificar_etapa_asistida`` **no spawnean
          nada**: el humano abre Wrye Bash desde MO2 y ese proceso SÍ hereda la USVFS.
          Medir el ``Data`` físico ahí da rojo sobre un perfil sano —un perfil que vive
          entero en ``mods/`` no tiene ninguno de sus plugins en ``Data``— y la
          preparación se bloqueaba con ``PreflightBlocked`` sin que hubiera nada que
          arreglar. El propio contrato del sensor lo dice: *"sólo cablearlo cuando el
          backend que ejecutará la corrida consume ese namespace (dominio
          ``physical``); los backends brokered MO2/USVFS leen el overlay del perfil y
          medir el Data físico ahí es un rojo falso"* (PR-586F).

        Por eso el dominio USVFS omite ESE sensor nomás: los demás (permisos,
        junctions, masters, límites, overwrite) miden hechos del disco que valen igual
        bajo la VFS. La visibilidad real del overlay en ese dominio no se declara
        verde: la aporta :meth:`_artefacto_asistido`, que busca el patch en las capas
        del perfil y lo encuentra —o no— con evidencia.
        """
        dom = _normalizar_dominio(dominio, default=self._default_domain)
        if dom not in (DOMINIO_FISICO, DOMINIO_USVFS):
            raise ValueError(f"dominio de datos desconocido: {dom!r}")
        with self._preflight_lock:
            if self._preflight_inyectado is not None:
                return self._preflight_inyectado
            if dom == DOMINIO_USVFS and profile is None and self._preflight_usvfs is not None:
                return self._preflight_usvfs
            if dom == DOMINIO_FISICO and profile is None and self._preflight is not None:
                return self._preflight
            cache_key = (dom, profile)
            if cache_key in self._preflight_cache:
                return self._preflight_cache[cache_key]
            if self._path_resolver is None:
                return None

            game = self._path_resolver.get_skyrim_path()
            # Raíz de DATOS (no instalación): overwrite, perfil y fuentes cuelgan
            # de la instancia. El raw usa el mismo árbol (no existe representación
            # cruda sin resolver de la metadata; ver get_mo2_instance_data_root).
            mo2 = self._path_resolver.get_mo2_instance_data_root()
            if not isinstance(game, pathlib.Path) or not isinstance(mo2, pathlib.Path):
                return None

            # Imports perezosos (anti-ciclo: validators.preflight llega a tools._process).
            from sky_claw.local.validators.preflight import PreflightService
            from sky_claw.local.validators.preflight_sensors import (
                build_master_order_sensor,
                build_mo2_profile_sources_resolver,
                build_modlist_sensors,
                build_overwrite_sensor,
                build_vfs_sensor,
                build_vfs_visibility_sensor,
            )
            from sky_claw.local.validators.write_permissions import WritePermissionsChecker

            # vfs sobre el árbol de DATOS (el que los sensores leen).
            # scan_mods_dir: la raíz MO2 de acá ya está VALIDADA (el guard de arriba
            # exige un Path de datos), así que enumerar mods/ es seguro
            # — el False hardcodeado dejaba ciego el scan de symlinks (U-01).
            # mods_dir: el MODS_DIR DECLARADO (``mod_directory`` puede vivir fuera
            # de <datos>/mods; reconstruirlo a mano sería un scan ciego).
            mods_dir = self._path_resolver.get_mo2_mods_path_best_effort()
            vfs_checker = build_vfs_sensor(
                raw_game=self._path_resolver.get_skyrim_path_raw(),
                raw_mo2=mo2,
                scan_mods_dir=True,
                mods_dir=mods_dir,
            )

            # Permisos: targets recalculados POR CORRIDA dentro del closure (freshness,
            # patrón #252/#311) — un destino creado read-only entre corridas debe verse.
            def _permissions() -> Any:
                return WritePermissionsChecker(targets=self._permission_targets(dominio=dom)).check()

            overwrite_check = build_overwrite_sensor(mo2 / "overwrite")

            resolver = build_mo2_profile_sources_resolver(
                game=game,
                mo2=mo2,
                profile=profile or self._path_resolver.get_active_profile(),
                mods_dir=mods_dir,
            )
            masters_check, limits_check = build_modlist_sensors(resolver) if resolver is not None else (None, None)
            # El merge de Leveled Lists consume el load order ya estabilizado por
            # LOOT (stage 5): un master que carga después de su dependiente es CTD.
            order_check = build_master_order_sensor(resolver) if resolver is not None else None

            # U-01 SOLO en el dominio físico: el Bashed Patch spawneado se arma leyendo
            # TODO el load order activo sobre el Data físico; sin la USVFS heredada
            # saldría un patch del juego base, silenciosamente vacío. Bajo la USVFS del
            # operador ese mismo sensor mide un Data que nadie va a leer (rojo falso).
            visibility_check = (
                build_vfs_visibility_sensor(game=game, sources_resolver=resolver) if dom == DOMINIO_FISICO else None
            )

            preflight = PreflightService(
                vfs_checker=vfs_checker,
                permissions_check=_permissions,
                overwrite_check=overwrite_check,
                masters_check=masters_check,
                limits_check=limits_check,
                order_check=order_check,
                visibility_check=visibility_check,
                omit_unconfigured=True,
            )
            self._preflight_cache[cache_key] = preflight
            if profile is None:
                if dom == DOMINIO_USVFS and self._preflight_usvfs is None:
                    self._preflight_usvfs = preflight
                elif dom == DOMINIO_FISICO and self._preflight is None:
                    self._preflight = preflight
            return preflight

    def _permission_targets(self, *, dominio: str = DOMINIO_FISICO) -> list[pathlib.Path]:
        """Directorio donde el ejecutor de *dominio* escribe el artefacto de la etapa 6.

        **El dominio físico escribe en el ``Data`` del juego y solo ahí**: ``bash.py``
        corre con ``cwd=game_path`` y sin ruta de salida en el comando, y el subproceso
        se spawnea directo (no hereda la USVFS), así que la redirección al
        ``overwrite`` de MO2 —que este método sondeaba— **no puede ocurrir**. El
        invariante y su porqué viven en ``tools.output_targets`` (U-01 parte 2).

        **El dominio USVFS escribe en el ``overwrite`` del perfil.** La VFS *redirige*
        la escritura: no hereda los permisos del ``Data``. En una instalación de Steam
        ese ``Data`` suele estar bajo ``Program Files`` y ser de sólo lectura —que es
        justamente el escenario para el que existe MO2—, así que sondearlo acá da un
        rojo crítico y ``preparar_etapa_asistida`` bloquea un perfil sano. Es el mismo
        error que el sensor de visibilidad, en otro sensor: medir el namespace
        equivocado no es conservador, es un falso negativo del operador.

        El ``WritePermissionsChecker`` se salta los inexistentes y se resuelve por
        corrida (freshness), así que devolver una ruta aún ausente es seguro.
        """
        dom = _normalizar_dominio(dominio, default=DOMINIO_FISICO)
        if dom == DOMINIO_USVFS:
            if self._path_resolver is None:
                return []
            mo2 = self._path_resolver.get_mo2_instance_data_root()
            # ``overwrite`` es el destino canónico de la redirección USVFS para un
            # archivo nuevo: ningún mod lo provee, así que la VFS lo deja ahí.
            return [mo2 / "overwrite"] if isinstance(mo2, pathlib.Path) else []
        destino = self._bashed_patch_path()
        return [destino.parent] if destino is not None else []

    def _bashed_patch_path(self) -> pathlib.Path | None:
        """Ruta del Bashed Patch desde el resolver, o ``None`` si no resuelve."""
        game = self._path_resolver.get_skyrim_path() if self._path_resolver is not None else None
        return bashed_patch_target(game if isinstance(game, pathlib.Path) else None)

    def _mods_habilitados(self, profile: str) -> tuple[str, ...] | None:
        """Mods del perfil en prioridad CRECIENTE, o ``None`` si no se pudieron enumerar.

        Tres respuestas distintas, y la diferencia es el punto: la tupla vacía es una
        observación (el perfil no habilita ningún mod, así que ``overwrite`` + ``Data``
        son el overlay completo); ``None`` es un fracaso de lectura y **degrada la
        cobertura** del veredicto, que entonces no puede afirmar ausencia.

        Se lee con la primitiva canónica del repo (``read_enabled_mods``), no con un
        parser propio: la prioridad del overlay ya está resuelta ahí, con su formato y
        su normalización, y una segunda lectura sería la clase de divergencia que este
        repo ya pagó (``modlist.txt`` es el único contrato de prioridad de MO2).
        """
        plugins_txt = self._plugins_txt_path(profile)
        if plugins_txt is None:
            return None
        modlist = plugins_txt.parent / NOMBRE_MODLIST
        # ``is_file()`` NO sirve para esta pregunta: devuelve ``False`` también cuando la
        # ruta es un directorio o cuando ``stat`` falla (traga el ``OSError``), y las dos
        # cosas significan lo contrario de "no hay mods". Sólo ``FileNotFoundError``
        # prueba la ausencia —MO2 escribe el modlist al tocar la lista—; cualquier otro
        # resultado lo decide el lector canónico, que falla cerrado.
        try:
            modlist.lstat()
        except FileNotFoundError:
            return ()
        except OSError as exc:
            logger.warning("[FASE-6-asistida] modlist inaccesible para %r: %s", profile, exc)
            return None
        try:
            return read_enabled_mods(modlist)
        except VfsAttestationError as exc:
            logger.warning("[FASE-6-asistida] modlist ilegible para %r: %s", profile, exc)
            return None

    def _artefacto_asistido(self, profile: str) -> ArtefactoEnOverlay | None:
        """Dónde buscar el ``Bashed Patch`` en la etapa ASISTIDA: la capa que gana en el overlay.

        La verificación asistida mira un artefacto que construyó **el operador dentro de
        MO2**, con la USVFS viva: el patch puede estar en ``overwrite/`` o en un mod de
        salida habilitado. ``_bashed_patch_path`` (y ``output_targets.bashed_patch_target``)
        modelan la corrida SPAWNEADA, que escribe físicamente en ``Data``; usarlos acá
        producía ``ARTEFACTO_AUSENTE`` sobre un artefacto que el juego sí carga.

        Los dos resolvers se quedan, porque describen dos ejecutores distintos (ver el
        docstring de ``tools.output_targets``). Este usa el que corresponde al operador.
        """
        if self._path_resolver is None:
            return None
        game = self._path_resolver.get_skyrim_path()
        mo2 = self._path_resolver.get_mo2_instance_data_root()
        mods_dir = self._path_resolver.get_mo2_mods_path_best_effort()
        mods_habilitados = self._mods_habilitados(profile)
        encontrado = bashed_patch_en_overlay(
            game=game if isinstance(game, pathlib.Path) else None,
            mo2=mo2 if isinstance(mo2, pathlib.Path) else None,
            mods_dir=mods_dir if isinstance(mods_dir, pathlib.Path) else None,
            mods_habilitados=mods_habilitados,
        )
        if encontrado is not None and not encontrado.cobertura_completa:
            # Degradación con nombre: no se pudo enumerar alguna capa que podría estar
            # tapando al ganador, así que el llamador decide con eso a la vista en vez
            # de heredar un verde que nadie verificó (lección #250).
            logger.warning(
                "[FASE-6-asistida] cobertura parcial del overlay (mods=%s, mods_dir=%s): "
                "no se puede afirmar dónde está el artefacto",
                "ilegible" if mods_habilitados is None else len(mods_habilitados),
                mods_dir,
            )
        return encontrado

    def _plugins_txt_path(self, profile: str) -> pathlib.Path | None:
        """``<instancia MO2>/profiles/<perfil>/plugins.txt``, o ``None`` si no resuelve.

        El perfil COMPONE una ruta, así que la validación ocurre ANTES de unirla
        (:func:`_perfil_es_usable`): un separador o ``..`` la sacaría del árbol de la
        instancia y la verificación leería el ``plugins.txt`` de otro perfil. Acá solo
        queda la resolución; ``None`` significa "la instancia no resuelve", que es una
        causa DISTINTA de "el nombre del perfil es inválido" y por eso no se confunden
        en el ``reason`` que ve el operador.
        """
        if self._path_resolver is None:
            return None
        mo2 = self._path_resolver.get_mo2_instance_data_root()
        if not isinstance(mo2, pathlib.Path):
            return None
        return mo2 / "profiles" / profile / "plugins.txt"

    # ------------------------------------------------------------------
    # Etapa 6 ASISTIDA (ADR 0016) — preparar y verificar, sin spawnear
    # ------------------------------------------------------------------

    async def ejecutar_fase_asistida(
        self,
        *,
        profile: str,
        fase: str = FASE_PREPARAR,
        validate_limit: bool = True,
        testigo_previo: dict[str, object] | None = None,
        from_agent: bool = False,
        aprobar_construccion: AprobarConstruccion | None = None,
    ) -> dict[str, Any]:
        """Punto ÚNICO de enrutado de la etapa 6 asistida: elige fase y delega.

        Existe porque la etapa tiene **tres superficies de producción** —el dispatcher de
        la GUI (`build_wrye_bash_pipeline`), el `SupervisorAgent` y la tool del agente LLM
        (`system_tools.generate_bashed_patch`)— y el defecto dominante de este repo es
        justamente cablear una y dejar las gemelas. Si cada superficie eligiera entre
        `preparar` y `verificar` por su cuenta, la tercera vez que alguien tocara una
        regla las otras dos quedarían atrás. Acá la decisión es una sola y las tres
        llaman al mismo método (anclado en `tests/test_wrye_bash_cableado_asistido.py`).

        ``fase`` falla cerrado: un valor fuera de :data:`FASES_ASISTIDAS` devuelve un
        dict de error en vez de caer en un default silencioso. La validación ocurre
        ANTES de tocar el perfil o de correr el preflight, así que una llamada mal
        formada no cuesta I/O ni bloquea al operador con un semáforo que no aplica.

        ``aprobar_construccion`` es el canal por el que la superficie le pide permiso al
        operador. Sólo se usa con ``headless_experimental`` + ``preparar``, la única
        combinación que muta (construye el parche y lanza MO2): sin canal, falla cerrado.
        """
        respuesta = await self._rechazo_o_construccion_headless(
            profile=profile, fase=fase, from_agent=from_agent, aprobar_construccion=aprobar_construccion
        )
        resultado: dict[str, Any] | None
        fallo = None
        if isinstance(respuesta, _RechazoPreparacion):
            resultado, fallo = respuesta.resultado, respuesta.fallo
        else:
            resultado = respuesta
        if resultado is None:
            if fase == FASE_VERIFICAR:
                resultado = await self.verificar_etapa_asistida(profile=profile, testigo_previo=testigo_previo)
            else:
                resultado = await self.preparar_etapa_asistida(profile=profile, validate_limit=validate_limit)
        # ÚNICA salida: rechazos, build headless y vía asistida dejan su registro acá. Un ``return`` antes de
        # esta línea es un resultado que no queda en el log.
        _registrar_resultado_asistido(fase if isinstance(fase, str) else repr(fase), resultado, fallo)
        return resultado

    async def _rechazo_o_construccion_headless(
        self,
        *,
        profile: str,
        fase: str,
        from_agent: bool,
        aprobar_construccion: AprobarConstruccion | None,
    ) -> dict[str, Any] | _RechazoPreparacion | None:
        """El rechazo o el resultado headless de la fase; ``None`` si le toca a la vía asistida."""
        # `isinstance` primero: `[] in frozenset` lanza TypeError (no hashable) en vez de caer acá.
        if not isinstance(fase, str) or fase not in FASES_ASISTIDAS:
            return {
                "success": False,
                "reason": "FaseInvalida",
                "message": (f"Fase asistida desconocida: {fase!r}. Las fases válidas son {sorted(FASES_ASISTIDAS)}."),
            }
        if self._stage6_invalid:
            return {
                "success": False,
                "reason": "Stage6ConfigInvalida",
                "message": "Configuración de etapa 6 inválida; ejecución bloqueada.",
            }
        if not _perfil_es_usable(profile):
            return {
                "success": False,
                "reason": "PerfilInvalido",
                "message": (
                    f"Nombre de perfil no usable para ubicar plugins.txt: {profile!r}. "
                    "No puede estar vacío ni contener separadores de ruta."
                ),
            }
        # Stage 5→6. Una lectura común antes de delegar en cualquiera de las
        # tres superficies. ADR 0016 no adquiere el lock ni abre una transacción.
        # Sólo el backend experimental vuelve a validar bajo el lock de load-order.
        guard = await self._stage_guard(profile=profile)
        if guard is not None:
            return {
                "success": False,
                "reason": "EtapaPreviaFaltante",
                "message": guard,
                "etapa": _ETAPA_WRYE_BASH,
            }
        options = self._stage6_options
        if options.mode is Stage6Mode.HEADLESS_EXPERIMENTAL:
            if from_agent and options.agent_opt_in is not True:
                return {
                    "success": False,
                    "reason": "Stage6AgenteNoAutorizado",
                    "message": "El operador no autorizó headless desde el agente.",
                }
            if profile != options.profile:
                return {
                    "success": False,
                    "reason": "Stage6PerfilNoAutorizado",
                    "message": "El perfil solicitado no coincide con el autorizado.",
                }
            if self._headless_backend is None:
                return {
                    "success": False,
                    "reason": "Stage6HandlerNoDisponible",
                    "message": "El backend experimental no está disponible para esta sesión.",
                }
            backend = self._headless_backend
            solicitud = None
            if fase == FASE_PREPARAR:
                # El backend de perfiles vincula los datos antes de pedir permiso y los
                # contrasta bajo la reserva de LOOT. Los backends anteriores conservan su contrato.
                preparar = getattr(type(backend), "para_aprobacion", None)
                if preparar is not None and aprobar_construccion is not None:
                    try:
                        backend = await preparar(backend, profile)
                        if not callable(backend):
                            raise ValueError("falta el backend de la selección")
                    except (ValueError, OSError, RuntimeError, TypeError) as exc:
                        logger.warning("No se pudo validar el perfil de WB315 (%s)", type(exc).__name__)
                        return {
                            "success": False,
                            "reason": "Stage6PerfilNoPreparado",
                            "message": (
                                "No se inició la construcción. Revisá el perfil elegido en MO2, "
                                "el orden de LOOT y la versión del auxiliar de WB315."
                            ),
                            "terminal_state": "not_started",
                            "confirmed_terminal": False,
                            "terminality_unknown": False,
                            "rollback_forbidden": True,
                        }
                # Construir muta: escribe el parche y lanza MO2. Se pregunta después de las precondiciones (no se
                # aprueba lo que se va a rechazar) y sin canal no se construye. Verificar sólo lee.
                rechazo: str | None
                if aprobar_construccion is None:
                    rechazo = "no hay canal de aprobación configurado"
                else:
                    from sky_claw.local.mo2.wb315_calculo_lectura import Pregunta

                    pregunta = getattr(backend, "pregunta", None)
                    # Sólo la solicitud interna de lectura envuelve el canal. Un método
                    # homónimo de otro backend no puede responder por el operador.
                    if type(pregunta) is Pregunta:
                        solicitud = pregunta
                        rechazo = await solicitud.pedir(profile, aprobar_construccion)
                    else:
                        rechazo = await aprobar_construccion(profile)
                if rechazo is not None:
                    return {
                        "success": False,
                        "status": "denied",
                        "reason": "HITLApprovalDenied",
                        "message": f"No se construyó el Bashed Patch: {rechazo}",
                    }
            failure = {
                "success": False,
                "rollback_forbidden": True,
                "terminal_state": "unknown",
                "confirmed_terminal": False,
                "terminality_unknown": True,
            }
            try:
                result = await backend(profile=profile, fase=fase)
            except Exception:
                # T11: el fallo conserva un resultado serializable; CancelledError
                # atraviesa este límite y la supervisión sigue siendo del backend.
                logger.exception("Falló el backend experimental de etapa 6", extra={"pipeline_stage": 6, "tx_id": None})
                return {
                    **failure,
                    "reason": "Stage6BackendError",
                    "message": "La ejecución experimental falló; no se acredita el parche.",
                }
            if (
                not isinstance(result, dict)
                or type(result.get("success")) is not bool
                or not isinstance(result.get("message"), str)
            ):
                return {
                    **failure,
                    "reason": "Stage6ResultadoInvalido",
                    "message": "El backend no devolvió evidencia válida.",
                }
            terminal_keys = {"rollback_forbidden", "terminal_state", "confirmed_terminal", "terminality_unknown"}
            allowed = {
                "success",
                "message",
                "reason",
                "artifact_verified",
                "patch_inactive",
                "artefacto",
                "run_id",
            } | terminal_keys
            if (
                set(result) - allowed
                or any(type(result[k]) is not bool for k in ("artifact_verified", "patch_inactive") if k in result)
                or any(not isinstance(result[k], str) for k in ("reason", "artefacto", "run_id") if k in result)
            ):
                return {
                    **failure,
                    "reason": "Stage6ResultadoInvalido",
                    "message": "Contrato del backend inválido.",
                }
            if result["success"] or terminal_keys.intersection(result):
                tuples = {"confirmed": (True, False), "unknown": (False, True), "not_started": (False, False)}
                actual = (result.get("confirmed_terminal"), result.get("terminality_unknown"))
                if (
                    terminal_keys - result.keys()
                    or type(result.get("rollback_forbidden")) is not bool
                    or any(type(v) is not bool for v in actual)
                    or not isinstance(result.get("terminal_state"), str)
                    or tuples.get(result["terminal_state"]) != actual
                    or (result["terminal_state"] == "unknown" and result["rollback_forbidden"] is not True)
                    or (result["success"] and (result["terminal_state"] != "confirmed" or result["rollback_forbidden"]))
                ):
                    return {
                        **failure,
                        "reason": "Stage6ResultadoInvalido",
                        "message": "Terminalidad del backend inválida.",
                    }
            result = {**result, "stage6_mode": options.mode.value, "experimental": True, "profile": profile}
            if result["success"]:
                if result.get("artifact_verified") is not True or result.get("patch_inactive") is not True:
                    return {
                        **failure,
                        "reason": "Stage6ResultadoInvalido",
                        "message": "Falta prueba del artefacto verificado e inactivo.",
                    }
                result.update(
                    success=False,
                    build_success=True,
                    pendiente=True,
                    reason="Stage6ActivacionPendiente",
                    message="Parche construido y verificado; permanece inactivo. La activación requiere una operación autorizada independiente.",
                )
            if solicitud is not None and solicitud.fallo_preparacion is not None:
                return _RechazoPreparacion(result, solicitud.fallo_preparacion)
            return result
        return None

    async def _stage_guard(self, *, profile: str) -> str | None:
        """Guard Stage 5→6: exige FlightReport de LOOT commiteado para este perfil.

        Cuando no se inyectó un journal (tests/callers ad-hoc), consulta la base
        canónica del runtime. La ruta se resuelve en cada llamada porque
        ``runtime_state_dir`` puede ser redirigido por fixtures. Si el archivo
        SQLite no existe, se falla sin construir ni abrir ``OperationJournal``:
        ``OperationJournal.open()`` inicializa schema y crearía archivos.
        """
        if self._path_resolver is None:
            return "Guard Stage 5→6: no se pudo resolver el perfil activo de MO2 para comprobar el sort de LOOT."
        try:
            data_root = self._path_resolver.get_mo2_instance_data_root()
        except Exception as exc:  # noqa: BLE001 — fail-closed ante error del resolver
            logger.warning("No se pudo resolver la raíz MO2 para el guard Stage 5→6: %s", exc)
            data_root = None
        if not isinstance(data_root, pathlib.Path):
            return "Guard Stage 5→6: no se pudo resolver la raíz de datos de MO2 para comprobar el perfil activo."

        journal = self._journal
        journal_abierto_aqui = False
        if journal is None:
            try:
                # Mismo archivo que crea AppContext mediante SystemPaths.lock_state_dir().
                db_path = SystemPaths.runtime_state_dir() / "locks" / "journal.db"
                if not db_path.is_file():
                    return "Guard Stage 5→6: no existe el journal canónico; LOOT no consta como completado para este perfil."
                journal = OperationJournal(db_path)
                await journal.open()
                journal_abierto_aqui = True
            except Exception as exc:  # noqa: BLE001 — resolver/abrir no puede liberar la etapa
                logger.warning("No se pudo abrir el journal canónico para Stage 5→6: %s", exc)
                return "Guard Stage 5→6: no se pudo consultar el journal canónico; no hay evidencia de LOOT para este perfil."

        try:
            # Resolver igual que LOOT brokered (``mutation_targets`` journaliza resueltos):
            # si la instancia vive bajo un junction/symlink, comparar la grafía lógica
            # contra la física rechazaría un sort válido (falso rojo persistente).
            # Dentro del try: si el resolve falla, el journal canónico igual se
            # cierra y la etapa falla cerrada (la excepción no se propaga).
            perfil = (data_root / "profiles" / profile).resolve()
            # P0-C: capa compartida (gemelo 5→8 y etapa 9). Exige el informe
            # COMMITTED de la MISMA TX que el último manifiesto (#1177) Y la
            # frescura vigente del perfil. El backend que construye repite
            # la comprobación tras el preflight y la adquisición del lock.
            # El panel de lectura también admite una instancia sin resolver de mods.
            # En ese caso se lee su metadata. Una raíz declarada pero inaccesible
            # conserva su centinela y nunca habilita la carpeta portable.
            resolver_mods = getattr(self._path_resolver, "get_mo2_mods_path_best_effort", None)
            veredicto = await evaluar_guard_etapa5(
                journal=journal,
                agent_id="loot-sorting-service",
                raiz=perfil,
                perfil=perfil,
                mods_dir=resolver_mods() if resolver_mods is not None else None,
            )
        except Exception as exc:  # noqa: BLE001 — fallo de journal nunca libera la etapa
            logger.warning("No se pudo consultar el journal para el guard Stage 5→6: %s", exc)
            veredicto = VeredictoEtapa5(StageReadinessState.MISSING, "no se pudo consultar el journal de LOOT")
        finally:
            if journal_abierto_aqui:
                try:
                    await journal.close()
                except Exception:  # noqa: BLE001 — cierre de recurso best-effort, decisión sigue fail-closed
                    logger.warning("No se pudo cerrar el journal canónico después del guard Stage 5→6", exc_info=True)

        if veredicto.estado is StageReadinessState.COMMITTED_FRESH:
            return None
        return registrar_denegacion(
            logger,
            codigo="Guard Stage 5→6",
            estado=veredicto.estado,
            detalle=f"{veredicto.detalle} (perfil {profile!r})",
            accion=ACCION_POR_ETAPA[5],
            pipeline_stage=6,
            tx_id=veredicto.tx_id,
        )

    async def preparar_etapa_asistida(self, *, profile: str, validate_limit: bool = True) -> dict[str, Any]:
        """Fase 1 de la etapa 6: instrucciones para el operador + testigo previo.

        **No muta el artefacto, el perfil ni el load order**: no toma locks, no snapshotea
        y no abre TX. Ese es el punto de ADR 0016 — la caja negra se emite cuando algo
        puede mutar, y acá lo único que se hace es leer y decirle al operador qué hacer.
        Una invocación que no puede construir el parche no debe dejar una TX ``rolled_back``
        por ritual.

        **Ninguna escritura toca el parche ni el perfil**: el sensor de permisos crea y
        borra ``.skyclaw_probe_<uuid>.tmp`` en el destino (``overwrite`` en USVFS,
        reportando ``probe_residue`` en amarillo si el borrado falla), y cuando hay
        ``testigo_store`` se registra la observación previa en el estado por usuario de
        Sky-Claw (conservando la anterior si el operador ya construyó entre dos llamadas).

        El preflight SÍ corre y **bloquea** en rojo: mandar al operador a un paso manual
        que ya sabemos que va a fallar (``Data`` sin permisos, master faltante, límite de
        plugins excedido) es gastar su tiempo y dejar un parche a medias.

        Siempre devuelve un ``dict`` serializable (contrato T11).
        """
        # Se inicializa ANTES del ``try``: el camino de excepción adjunta el reporte, y
        # una excepción anterior a ``preflight.run()`` tiene que poder pasar ``None``.
        preflight_report: PreflightReport | None = None
        try:
            if not _perfil_es_usable(profile):
                return {
                    "success": False,
                    "reason": "PerfilInvalido",
                    "message": (
                        f"Nombre de perfil no usable para ubicar plugins.txt: {profile!r}. "
                        "No puede estar vacío ni contener separadores de ruta."
                    ),
                }

            # Dominio USVFS: el ejecutor de esta etapa es el OPERADOR dentro de MO2, no
            # el runner spawneado. Medir el Data físico acá bloqueaba perfiles sanos
            # (ver `_ensure_preflight`).
            preflight = await asyncio.to_thread(
                self._ensure_preflight,
                dominio=DOMINIO_USVFS,
                profile=profile,
            )
            if preflight is not None:
                preflight_report = await preflight.run()
                if preflight_report.blocks_mutations:
                    red = "; ".join(c.summary for c in preflight_report.checks if c.status.value == "red")
                    logger.warning(
                        "Etapa 6 asistida no se ofrece: preflight en rojo (%s)",
                        red,
                        extra={"pipeline_stage": _ETAPA_WRYE_BASH, "tx_id": None},
                    )
                    return _attach_preflight(
                        {
                            "success": False,
                            "reason": "PreflightBlocked",
                            "error": red,
                            "message": f"Preflight en rojo: no se prepara la etapa 6 asistida. {red}",
                        },
                        preflight_report,
                    )

            if validate_limit and self._plugin_limit_guard is not None:
                guard_result = await self._plugin_limit_guard(profile)
                if not guard_result.get("valid", True):
                    detalle = guard_result.get("error") or ""
                    logger.error(
                        "[FASE-6-asistida] Abortando preparación: M-04 falló. %s",
                        detalle,
                        extra={"pipeline_stage": _ETAPA_WRYE_BASH, "tx_id": None},
                    )
                    return _attach_preflight(
                        {
                            "success": False,
                            "aborted_by": "plugin_limit_guard",
                            "plugin_count": guard_result.get("plugin_count"),
                            "error": detalle,
                            "message": detalle,
                        },
                        preflight_report,
                    )

            plugins_txt = self._plugins_txt_path(profile)
            # El artefacto de la etapa asistida vive en la superposición del perfil
            # (overwrite / mod de salida), no necesariamente en el Data físico: el
            # ejecutor es el operador dentro de MO2, bajo la USVFS.
            artefacto = await asyncio.to_thread(self._artefacto_asistido, profile)
            if plugins_txt is None or artefacto is None:
                return _attach_preflight(
                    {
                        "success": False,
                        "reason": "SinRutasResolubles",
                        "message": (
                            "No se pudo resolver la ruta del artefacto en el Data del juego ni en el "
                            "overlay del perfil: sin esa ruta no hay preparación ni verificación posible."
                        ),
                    },
                    preflight_report,
                )
            if not artefacto.cobertura_completa:
                return _attach_preflight(
                    {
                        "success": False,
                        "reason": "CoberturaDeOverlayIncompleta",
                        "message": (
                            "No se pudo inspeccionar alguna capa del perfil (overwrite o mods): "
                            "no se puede afirmar dónde está el artefacto."
                        ),
                    },
                    preflight_report,
                )

            destino_data = self._bashed_patch_path()
            preparacion, estado_durable, construido_despues = await asyncio.to_thread(
                _preparar_con_almacen,
                artefacto=artefacto.ruta,
                plugins_txt=plugins_txt,
                destino_data=destino_data,
                almacen=self._testigo_store,
            )
            resultado = preparacion_como_resultado(preparacion)
            resultado["testigo_durable"] = estado_durable.value
            resultado["construido_despues_de_la_preparacion"] = construido_despues
            return _attach_preflight(resultado, preflight_report)
        except Exception as exc:  # noqa: BLE001 — T11: SIEMPRE devolver dict serializable
            logger.error(
                "[FASE-6-asistida] Error inesperado preparando la etapa: %s",
                exc,
                exc_info=True,
                extra={"pipeline_stage": _ETAPA_WRYE_BASH, "tx_id": None},
            )
            # Este camino también adjunta el preflight. Era el ÚNICO retorno de la fase 1
            # sin ``_attach_preflight``: ante una excepción inesperada el panel perdía el
            # semáforo justo cuando algo se había roto.
            return _attach_preflight(
                {"success": False, "reason": "ErrorInesperado", "error": str(exc), "message": str(exc)},
                preflight_report,
            )

    async def verificar_etapa_asistida(
        self,
        *,
        profile: str,
        testigo_previo: dict[str, object] | None = None,
    ) -> dict[str, Any]:
        """Fase 2: veredicto por evidencia en disco, sin spawnear y sin timeout.

        La lectura del artefacto (huella completa por chunks) va a un hilo: un Bashed
        Patch de decenas de MB no puede bloquear el event loop del daemon.

        ``testigo_previo`` es el campo homónimo que devolvió :meth:`preparar_etapa_asistida`.
        Cuando es ``None`` (GUI cerrada entre fases o llamada del agente LLM), se consulta
        ``testigo_store``; el origen efectivo viaja en ``testigo_origen`` (``payload``,
        ``durable`` o ``ninguno``). Si el veredicto demuestra frescura se consume el
        testigo durable para que una preparación futura no lo reutilice.

        Un diccionario explícito malformado se descarta (``None``, ``testigo_origen="ninguno"``)
        sin caer al almacén ni consumirlo: peor que no probar frescura es disfrazar un
        payload corrupto.
        """
        try:
            if not _perfil_es_usable(profile):
                return {
                    "success": False,
                    "reason": "PerfilInvalido",
                    "message": (
                        f"Nombre de perfil no usable para ubicar plugins.txt: {profile!r}. "
                        "No puede estar vacío ni contener separadores de ruta."
                    ),
                }

            plugins_txt = self._plugins_txt_path(profile)
            # Mismo resolver que la fase 1: si las dos fases buscaran en lugares
            # distintos, una ausencia previa y una aparición serían incomparables.
            artefacto = await asyncio.to_thread(self._artefacto_asistido, profile)
            if plugins_txt is None or artefacto is None:
                return {
                    "success": False,
                    "reason": "SinRutasResolubles",
                    "message": (
                        "No se pudo resolver la ruta del artefacto en el Data del juego ni en el "
                        "overlay del perfil: sin esa ruta no hay verificación posible."
                    ),
                }
            if not artefacto.cobertura_completa:
                return {
                    "success": False,
                    "reason": "CoberturaDeOverlayIncompleta",
                    "message": (
                        "No se pudo inspeccionar alguna capa del perfil (overwrite o mods): "
                        "no se puede afirmar dónde está el artefacto."
                    ),
                }

            destino_data = self._bashed_patch_path()
            veredicto, origen, contexto = await asyncio.to_thread(
                _verificar_con_almacen,
                artefacto=artefacto.ruta,
                plugins_txt=plugins_txt,
                destino_data=destino_data,
                testigo_previo=testigo_previo,
                almacen=self._testigo_store,
            )
            resultado = veredicto_como_resultado(veredicto)
            resultado["testigo_origen"] = origen.value
            resultado["testigo_contexto"] = contexto.value
            return resultado
        except Exception as exc:  # noqa: BLE001 — T11: SIEMPRE devolver dict serializable
            logger.error(
                "[FASE-6-asistida] Error inesperado verificando la etapa: %s",
                exc,
                exc_info=True,
                extra={"pipeline_stage": _ETAPA_WRYE_BASH, "tx_id": None},
            )
            return {"success": False, "reason": "ErrorInesperado", "error": str(exc), "message": str(exc)}

    # ------------------------------------------------------------------
    # Caja negra de vuelo (T-26/T-28, ADR 0002) — espejo de loot_service
    # ------------------------------------------------------------------
