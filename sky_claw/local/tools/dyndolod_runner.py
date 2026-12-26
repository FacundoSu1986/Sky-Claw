"""
Runner para DynDOLOD y TexGen - Pipeline de generación de LODs.

Este módulo proporciona la integración con DynDOLOD y TexGen para generar
LODs de forma automatizada con empaquetado para Mod Organizer 2.

Reference:
    - Patrón subprocess: synthesis_runner.py:303-348
    - DynDOLOD CLI: https://dyndolod.info/Help/Command-Line-Argument
"""

from __future__ import annotations

import asyncio
import configparser
import contextlib
import contextvars
import enum
import hashlib
import logging
import ntpath
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal, NamedTuple, Protocol, TypeVar

from sky_claw.app.security.links import (
    exigir_arbol_copiable_sin_reparse,
    exigir_contencion_fisica,
    iter_archivos_propios,
    link_kind_or_raise_with_retry,
)
from sky_claw.local.tools._dir_rollback import (
    DirectoryRollback,
    descartar_si_es_carpeta_vacia,
    mutar_hasta_terminal,
)
from sky_claw.local.tools._process import assign_kill_on_close_job, close_job, kill_and_reap
from sky_claw.local.tools.artifact_digest import TreeDigest, digest_arbol
from sky_claw.local.tools.dyndolod_guia import AvisoDeFase, CambioDeFase, Corte, FaseAsistida
from sky_claw.local.tools.dyndolod_presets import (
    GuardaDePresets,
    PresetCambiadoError,
    PresetError,
    RegistroDePreset,
    leer_estado_de_preset,
)
from sky_claw.local.tools.dyndolod_uia_contrato import (
    CodigoDesatendido,
    ContratoDeUIHerramienta,
    ModoDeInteraccion,
    resolver_contrato,
)
from sky_claw.local.tools.dyndolod_uia_driver import (
    CapacidadDesatendidaUIA,
    ConductorDesatendido,
    ContextoDeConduccion,
    DesatendidoError,
    LedgerDeAcciones,
    ResumenDeHerramienta,
    SolicitudAprobacionDesatendida,
    consultar_aprobador,
    informar_sin_gatear,
)
from sky_claw.local.tools.dyndolod_uia_gate import (
    CapacidadDeReadinessUIA,
    OperatorConfigurationReadyRequest,
    PoliticaDeReintento,
    ResolucionProtocoloReadiness,
    ResultadoConfirmacion,
    VeredictoInitial,
    clasificar_initial,
    resultado_proceso_muerto,
)
from sky_claw.local.tools.dyndolod_uia_preflight import (
    EstadoPreflight,
    ResultadoPreflightUIA,
    SolicitudPreflightUIA,
    selector_de_output,
)
from sky_claw.local.tools.output_targets import (
    DynDOLODOutputLayout,
    HerramientaDynDOLOD,
    derivar_layout_de_dyndolod,
)
from sky_claw.local.tools.texgen_handoff import (
    HandoffDriftError,
    HandoffPendingAction,
    TexGenHandoffApproval,
    TexGenHandoffRequest,
    TexGenHandoffResult,
)

# Import directo del MÓDULO y no del paquete `validators`: el gate sólo depende de
# `app.security.links`, así que no reintroduce el ciclo que obliga a
# `dyndolod_service` a importar `validators.preflight` de forma perezosa.
from sky_claw.local.validators.texgen_visibility import (
    TexGenVisibilityError,
    verificar_visibilidad_de_texgen,
)
from sky_claw.logging_config import pipeline_tx_id_var, subprocess_error_extra

logger = logging.getLogger(__name__)

#: Índice de etapa de DynDOLOD en el DAG de ``sky_claw/local/AGENTS.md`` §1
#: (SOP §5 regla 5). Se define UNA vez y todos los registros de fallo la
#: referencian por nombre: duplicar el literal en cada uno garantiza que un
#: reordenamiento del DAG deje la mitad desactualizada.
#:
#: Es el MISMO 9 que declara ``dyndolod_service.py``, escrito dos veces porque el
#: runner no puede importar la constante del servicio sin cerrar un ciclo (el
#: servicio importa al runner). Nada en el lenguaje acopla las dos: lo hace
#: ``test_la_etapa_del_runner_es_una_constante_y_coincide_con_la_del_servicio``,
#: que exige igualdad — mismo instrumento que ``_LETRAS_ADMINISTRADAS`` usa para
#: la otra lista de este archivo que también está escrita dos veces.
_ETAPA_DYNDOLOD = 9


def _tx_id() -> int | None:
    """Transacción del journal en curso, o ``None`` si el runner corre sin servicio.

    La setea ``DynDOLODPipelineService.execute`` con
    ``correlacion_de_transaccion(tx_id)`` alrededor de su bloque con el runner
    (``sky_claw/logging_config.py``). Acá se LEE, nunca se escribe: el runner no
    conoce el journal ni abre transacciones.

    Por qué existe (SOP §5 regla 5): este runner y su servicio describen el mismo
    incidente desde dos alturas —el servicio sabe la transacción, el runner sabe
    el exit code y la causa técnica que el handler del servicio nunca
    reconstruye—, así que con los dos emitiendo ``pipeline_stage`` un ``COUNT(*)``
    cuenta filas y no incidentes. La métrica correcta es
    ``COUNT(DISTINCT tx_id) WHERE pipeline_stage=9``, y solo existe si el runner
    puede nombrar una transacción de la que no sabe nada.

    ``None`` es un valor honesto y frecuente (uso directo, tests): significa "no
    hay transacción acá", no una clave faltante. Por eso los registros lo emiten
    igual en vez de omitir la clave — misma decisión que tomó el servicio al
    declarar su ``tx_id`` antes del preflight.
    """
    return pipeline_tx_id_var.get()


# S-4: gracia máxima para drenar los buffers residuales tras la salida normal del
# proceso. Si un nieto (p.ej. TexGen lanzado por DynDOLOD) heredó el pipe y
# sobrevive al padre, el write-end nunca cierra y `_drain` no vería EOF jamás; sin
# esta cota, el `gather` del path de éxito colgaría `_execute_process` para siempre.
_DRAIN_GRACE_SECONDS = 10.0

#: Switches de ruta cuyo dueño es ``DynDOLODConfig``: ``extra_args`` no puede
#: redefinirlos (ver ``DynDOLODRunner._extra_args_admisibles``).
#:
#: Es la MISMA lista que la tupla ``switches`` de ``_build_xedit_args``, escrita
#: dos veces: nada en el lenguaje las acopla. El acoplamiento lo impone un test —
#: ``test_letras_administradas_cubre_los_switches_que_emite_el_runner`` lee la
#: tupla por AST y exige igualdad literal contra estas letras. Sin ese ancla,
#: agregar un sexto switch administrado lo dejaba fuera del rechazo y la suite
#: quedaba verde: medido por mutación en la review de #462 (los tests de vector
#: solo se quejaban del ``len`` del argv, y actualizar ese ``len`` —lo que haría
#: cualquiera al agregar un switch— restauraba el verde con el hueco abierto).
_LETRAS_ADMINISTRADAS = "odmpt"

#: El prefijo admite ``/`` además de ``-``, y tolera whitespace líder. La RTL de
#: Delphi reconoce ``/switch`` en ``FindCmdLineSwitch`` y NO está verificado cuál
#: de las dos formas mira el parser de xEdit. La asimetría decide: rechazar un
#: ``/o:`` que el binario quizá ignore no le cuesta nada a ningún caller legítimo
#: —la doc usa ``-`` y nadie emite la otra forma—, mientras que dejar pasar uno
#: que sí honre pisa la raíz administrada, que es exactamente lo que esta regla
#: existe para impedir. Fail-closed sobre la duda, como el resto de
#: ``_extra_args_admisibles``.
#:
#: **La forma PELADA (``-o``, ``/D``, sin ``:``) también se rechaza.** La primera
#: versión exigía los dos puntos, así que un ``-o`` suelto —o ``-o C:\\otra`` en
#: UN solo elemento— pasaba derecho al argv. Que xEdit no la documente como
#: correcta no alcanza para dejarla pasar: si el parser la honra, es una SEGUNDA
#: fuente para la misma ruta (mismas premisas de staging/post-check/rollback que
#: la forma con ``:``), y si no la honra, rechazarla no le cuesta nada a ningún
#: caller legítimo. El delimitador es ``:``, whitespace o fin del elemento —
#: **no cualquier carácter**, para no bloquear switches ajenos que comparten la
#: primera letra: ``-debug`` y ``-other`` siguen permitidos (su segunda letra no
#: es delimitador), y por eso el ancla los enumera como casos que DEBEN pasar.
_SWITCH_ADMINISTRADO = re.compile(rf"^\s*[-/][{_LETRAS_ADMINISTRADAS}](?::|\s|$)", re.IGNORECASE)

#: Game modes de xEdit, sin el prefijo. También los administra ``DynDOLODConfig``
#: (campo tipado ``game_mode``, decisión única en ``__post_init__``), así que
#: ``extra_args`` tampoco puede introducir un segundo game mode.
#:
#: Por qué importa más que los switches de ruta: el game mode es un switch SUELTO,
#: sin ``:``, así que la regla de ``_SWITCH_ADMINISTRADO`` no lo veía. Y un segundo
#: game mode no desvía una ruta — cambia el juego entero: `-tes5` manda a DynDOLOD
#: a buscar la clave de registro de Skyrim LE y morir con
#: ``Fatal: Could not determine ... installation path`` (el error del rig del
#: 2026-08-05), y `-tes5vr` contra un rig SSE ejecuta con las definiciones
#: equivocadas. El parser de xEdit no documenta cuál gana si aparecen dos.
#:
#: Procedencia, sin sobre-declarar: los DOS que Sky-Claw puede emitir (``sse``,
#: ``tes5vr``) NO están escritos acá — los deriva por AST
#: ``test_game_modes_administrados_cubre_los_que_emite_el_runner``, que exige que
#: estén contenidos en este conjunto. El resto son los game modes que documenta
#: xEdit; la lista puede quedar incompleta si xEdit agrega uno, y eso no la
#: invalida: es fail-closed sobre los conocidos, no una prueba de exhaustividad.
_GAME_MODES_ADMINISTRADOS = frozenset(
    {
        "sse",
        "tes5vr",
        "tes5",
        "tes4",
        "fo3",
        "fnv",
        "fo4",
        "fo4vr",
        "fo76",
        "enderal",
        "enderalse",
    }
)

#: Mismo prefijo tolerante que ``_SWITCH_ADMINISTRADO`` (``-``/``/``, whitespace
#: líder) y sin ``:``: el game mode es un switch suelto.
_GAME_MODE_SUELTO = re.compile(r"^\s*[-/]([A-Za-z0-9]+)\s*$")

#: INI primaria que el binario BUSCA dentro de la carpeta declarada en ``-m:``,
#: por game mode efectivo.
#:
#: ``-m:`` no es "una carpeta de INIs cualquiera": es la BASE sobre la que el core
#: heredado de xEdit compone el archivo que va a leer
#: (``wbTheGameIniFileName := wbMyGamesTheGamePath + wbGameName + '.ini'``,
#: ``xEdit/xeInit.pas``). El nombre del archivo NO sale del nombre de la carpeta
#: ni del game mode que muestra la GUI: sale de ``wbGameName``, que para
#: ``isMode('SSE')`` (gmSSE) y ``isMode('TES5VR')`` (gmTES5VR) es el MISMO literal
#: ``'Skyrim'``. ``wbGameName2`` ('Skyrim Special Edition' / 'Skyrim VR') sólo
#: nombra la carpeta ``Documents\My Games\<...>`` y no entra en el nombre del
#: archivo. La tabla es explícita y por modo aunque hoy los dos valores coincidan:
#: el día que un modo (o un core) requiera otro archivo, la decisión se toma acá y
#: no en un ``if`` escondido, y el modo desconocido falla cerrado en vez de
#: heredar el de otro.
#:
#: Fuentes de la verificación (FASE 1 de #601):
#:
#: * **Fuente**: ``xEdit/xeInit.pas``, repo oficial ``TES5Edit/TES5Edit``
#:   (rama ``dev-4.1.6``, el core que DynDOLOD/TexGen heredan) —
#:   ``wbTheGameIniFileName := wbMyGamesTheGamePath + wbGameName + '.ini'``;
#:   ``wbGameName := 'Skyrim'`` en los casos ``TES5VR`` y ``SSE``; y el fallback
#:   explícito de los modos VR (*"VR games don't create ini file in My Games by
#:   default, use the one in the game folder"*) que reemplaza la carpeta declarada
#:   por el directorio del juego cuando ese archivo no existe. La doc oficial
#:   (``dyndolod.info/Help/Command-Line-Argument``) describe ``-m:`` como *"path to
#:   INI folder"* sin nombrar archivo, y la página de Skyrim VR declara que TES5VR
#:   usa los configs con el identificador **SSE**.
#: * **Comportamiento verificado** (DynDOLOD 3.0 Alpha-209 x64, rig local,
#:   2026-09-20, con ``-m:`` y ``-d:`` sintéticos): SSE + carpeta con
#:   ``Skyrim.ini`` → ``Using ini: ...\Skyrim.ini``; TES5VR + la MISMA carpeta →
#:   ``Using ini: ...\Skyrim.ini``; TES5VR + carpeta con sólo ``SkyrimVR.ini`` →
#:   NO la usa: busca ``Skyrim.ini``, cae al fallback del directorio del juego y
#:   muere con ``Fatal: Could not find ini`` / ``Skyrim.ini can not be found …
#:   Current game mode: Skyrim VR (TES5VR)``. ``SkyrimPrefs.ini`` NO es requisito
#:   de arranque (una carpeta con SOLO ``Skyrim.ini`` arranca el background loader
#:   igual), así que no entra en la tabla.
#:
#: Congelada por igualdad literal en
#: ``tests/test_dyndolod_ini_primaria_por_modo.py``: agregar un modo al contrato de
#: ``DynDOLODConfig`` sin decidir su INI primaria rompe el ancla.
_INI_PRIMARIA_POR_GAME_MODE: Mapping[str, str] = MappingProxyType(
    {
        "sse": "Skyrim.ini",
        "tes5vr": "Skyrim.ini",
    }
)


def _nombre_ini_primaria(game_mode: str | None) -> str | None:
    """Archivo que el binario abre dentro de la carpeta de ``-m:``, o ``None``.

    Único punto de lectura de :data:`_INI_PRIMARIA_POR_GAME_MODE`: lo consumen la
    validación de :meth:`DynDOLODConfig.__post_init__` (al construir) y
    :attr:`DynDOLODConfig.ini_primaria_requerida` (la vista con la que el servicio
    revalida antes de cada corrida). Un modo sin entrada devuelve ``None`` —
    fail-closed, nunca el archivo de otro modo.
    """
    return _INI_PRIMARIA_POR_GAME_MODE.get(game_mode or "")


#: Herramienta dueña de cada spawn del runner. El nombre de la herramienta es la
#: identidad con la que ``run_texgen``/``run_dyndolod`` invocan
#: ``_execute_process``; mapearlo acá UNA vez evita que el guard de contención
#: física del ``-o:`` dependa de una lista de call sites.
_HERRAMIENTA_POR_TOOL: dict[str, HerramientaDynDOLOD] = {
    "TexGen": HerramientaDynDOLOD.TEXGEN,
    "DynDOLOD": HerramientaDynDOLOD.DYNDOLOD,
}

#: El artefacto que gatea la salida de DynDOLOD (U-06). Constante porque el
#: veredicto (:meth:`DynDOLODRunner._validar_salida_dyndolod`) y el diagnóstico
#: de artefacto ausente (Finding 4 de #592) nombran el MISMO archivo: escrito dos
#: veces, un cambio en el gate dejaría al diagnóstico mintiendo sobre qué falta.
_ARTEFACTO_DYNDOLOD = "DynDOLOD.esp"

# Firma de un log AUSENTE. Distinto de ``None`` (= no se pudo sondear) a
# propósito: colapsar los dos casos hace fail-open la atribución del log, porque
# "no lo pude mirar antes" pasa a leerse como "no había nada" y una firma previa
# indeterminada habilitaría a tratar todo el archivo como de esta corrida.
# Tupla vacía: ninguna firma real lo es.
_SIN_LOG: tuple[float | int, ...] = ()

#: Cuánto se lee por vuelta al firmar el log. El log de DynDOLOD llega a decenas
#: de MB: se firma por chunks para no traerlo entero a memoria sólo para hashearlo.
_CHUNK_DEL_DIGEST = 1024 * 1024


#: Digest del CONTENIDO del log, no de su metadata: lo único que tiene que hacer
#: es distinguir dos contenidos distintos del mismo tamaño, que es exactamente lo
#: que `mtime + tamaño` no puede. `sha256` es de stdlib y criptográfico; se lo
#: eligió MIDIENDO, no por costumbre: sobre un log sintético de 100 MiB da
#: ~1100 MB/s contra ~570 MB/s de `blake2b`, porque las CPU con extensiones SHA
#: lo aceleran por hardware. Coste real por corrida: dos pasadas —la firma previa
#: y la re-firma del prefijo—, ~190 ms sobre 100 MiB, contra una corrida de
#: DynDOLOD que dura horas.
def _digest_de_stream(fh: Any, limite: int | None = None) -> tuple[int, str]:
    """Firma por chunks lo que salga de ``fh``, hasta ``limite`` bytes si se pide.

    Devuelve ``(bytes_leídos, digest)``. Los bytes leídos se cuentan acá y no con
    un ``stat`` aparte a propósito: el tamaño que devuelve es el del contenido que
    REALMENTE se firmó, así que la firma no puede quedar descalzada de su tamaño
    si el archivo cambia entre una llamada y la otra.
    """
    acumulador = hashlib.sha256()
    leidos = 0
    while limite is None or leidos < limite:
        pedido = _CHUNK_DEL_DIGEST if limite is None else min(_CHUNK_DEL_DIGEST, limite - leidos)
        chunk = fh.read(pedido)
        if not chunk:
            break
        leidos += len(chunk)
        acumulador.update(chunk)
    return leidos, acumulador.hexdigest()


def _bytes_del_arbol(raiz: pathlib.Path) -> int:
    """Bytes de los archivos REALES bajo ``raiz``, sin atravesar enlaces.

    Usa ``iter_archivos_propios`` (no ``rglob``): un junction de Windows no
    frena a ``rglob`` y contaría bytes de un árbol ajeno como presupuesto de
    copia. La misma política con la que después se borra/copia.
    """
    return sum(identidad.st_size for _, identidad in iter_archivos_propios(raiz))


def _espacio_libre_en(destino: pathlib.Path) -> int:
    """Espacio libre del volumen que contiene ``destino``, que puede no existir.

    ``shutil.disk_usage`` exige una ruta existente; el ancestro existente más
    cercano pertenece al mismo volumen que el destino que se va a crear.
    """
    probe = destino
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free


#: Etiquetas de observabilidad del terminal handoff. R1 (packaging) y R3
#: (limpieza del proceso) son DOS call sites del MISMO mecanismo, así que el
#: núcleo es uno solo y cada familia aporta su `operation_type` — el
#: `pipeline_stage`/`tx_id` los pone el núcleo, porque son los mismos.
_OPERACION_HANDOFF_PACKAGING = "dyndolod_packaging_cancel_handoff"
_OPERACION_TERMINAL_PACKAGING = "dyndolod_packaging_cancel_terminal"
_OPERACION_FALLA_PACKAGING = "dyndolod_packaging_worker_falla_en_handoff"

_OPERACION_LIMPIEZA_HANDOFF = "dyndolod_cleanup_cancel_handoff"
_OPERACION_LIMPIEZA_TERMINAL = "dyndolod_cleanup_terminal"
_OPERACION_LIMPIEZA_FALLA = "dyndolod_cleanup_falla"

#: Re-conducciones máximas de una etapa cuya Task fue cancelada por un tercero.
#: Un `done()` producido por cancelación NO es evidencia de trabajo completado
#: (el proceso puede haber quedado sin reapear), así que la etapa lógica se
#: re-conduce. El tope evita un loop infinito si alguien cancelara la etapa en
#: bucle: agotado, la limpieza lo REPORTA como falla en vez de declararse
#: exitosa.
_MAX_RECONDUCCIONES_DE_ETAPA = 3


def _encadenar_falla_de_limpieza(
    veredicto: BaseException,
    falla_limpieza: BaseException | None,
) -> BaseException:
    """Cuelga la falla de limpieza al FINAL de la cadena de ``__cause__``.

    Se recorre hasta el último eslabón en vez de pisar ``__cause__``: si el
    veredicto ya trae su propio diagnóstico (el ``Exception`` original del camino
    genérico), la falla de limpieza se agrega DESPUÉS y ninguno de los dos
    desaparece. Sin falla, el veredicto queda intacto.

    El corte por ``id`` repetido evita un ciclo si alguien armara la cadena
    circular: sin él este recorrido no terminaría.
    """
    if falla_limpieza is None:
        return veredicto
    ultimo = veredicto
    visto = {id(ultimo)}
    while ultimo.__cause__ is not None and id(ultimo.__cause__) not in visto:
        ultimo = ultimo.__cause__
        visto.add(id(ultimo))
    ultimo.__cause__ = falla_limpieza
    return veredicto


async def _handoff_terminal(
    task: asyncio.Task[Any],
    *,
    operacion: str,
    mensaje: str,
) -> tuple[asyncio.CancelledError | None, BaseException | None]:
    """Núcleo del *terminal handoff*: retiene al caller hasta que `task` sea terminal.

    Propiedad del mecanismo — vale para los dos call sites (R1 packaging, R3
    limpieza de proceso): `task` es privada del llamador, así que ninguna
    cancelación externa debe transferírsele. Si se transfiriera, `done()` sería
    un handle MENTIROSO: una Task cancelada queda ``done`` con el trabajo
    todavía corriendo (un hilo de ``to_thread`` no se interrumpe; un cleanup de
    proceso dejaría el job abierto). Por eso cada vuelta espera
    ``asyncio.shield(task)`` y el loop absorbe cancelaciones REPETIDAS
    registrando la primera como intención: ninguna libera al caller antes de la
    terminalidad real.

    ``shield`` por sí sólo no alcanza: el await externo sigue recibiendo
    ``CancelledError``; este loop es la fase explícita de *terminal handoff*.

    NO cancela `task` y NO decide el desenlace: devuelve ``(intencion, falla)``
    —la primera ``CancelledError`` absorbida (o ``None``) y la excepción con que
    terminó `task` (o ``None``)— para que cada llamador aplique su propia
    precedencia. Ese es el punto donde R1 y R3 difieren: R1 corre en camino
    normal (sin cancelación el desenlace de `task` se propaga tal cual), R3
    corre dentro de un handler de cancelación (el resultado externo es siempre
    ``CancelledError``).
    """
    intencion: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            if task.cancelled():
                # `task` misma fue cancelada por un tercero — el código
                # productivo jamás lo hace (la Task es privada de este helper).
                # Su desenlace se mira abajo; ya no hay espera posible.
                break
            if intencion is None:
                intencion = exc
            logger.warning(
                mensaje,
                extra={
                    "operation_type": operacion,
                    "pipeline_stage": _ETAPA_DYNDOLOD,
                    "tx_id": _tx_id(),
                },
            )
        except Exception:  # noqa: BLE001 — el desenlace exacto se recupera abajo vía task.exception()
            # `task` ya es terminal (done con excepción): la espera terminó.
            # No se propaga acá para aplicar abajo la precedencia cancel vs falla.
            break

    if task.cancelled():
        # Rama defensiva: `task` es privada del llamador. Si igual la canceló un
        # tercero, el handle dejó de representar al trabajo y sólo queda
        # propagar su desenlace (su propio CancelledError).
        if intencion is None:
            try:
                task.result()
            except asyncio.CancelledError as exc:  # pragma: no cover — defensivo
                intencion = exc
        return intencion, None

    return intencion, task.exception()


#: Mods de salida que el servicio de ESTA corrida recreó vacíos tras su move-aside
#: (R0 brokered 1). El empaquetado descarta su carpeta antes de su propio
#: move-aside SÓLO si figura acá: una carpeta vacía que ya existía antes de la
#: corrida (``create_snapshot=False``) no es de esta corrida y la protege
#: ``DirectoryRollback`` como siempre (review CodeRabbit, PR #993). Se fija con
#: :func:`mods_recreados_vacios_en_la_corrida`; el default vacío hace que un
#: runner usado sin el servicio no descarte nada.
_MODS_RECREADOS_VACIOS: contextvars.ContextVar[frozenset[pathlib.Path]] = contextvars.ContextVar(
    "mods_recreados_vacios", default=frozenset()
)


@contextlib.contextmanager
def mods_recreados_vacios_en_la_corrida(mods: Iterable[pathlib.Path]) -> Iterator[None]:
    """Declara, mientras dura el bloque, qué mods de salida recreó vacíos el servicio."""
    token = _MODS_RECREADOS_VACIOS.set(frozenset(mods))
    try:
        yield
    finally:
        _MODS_RECREADOS_VACIOS.reset(token)


async def _esperar_terminalidad_del_worker(worker: asyncio.Task[Any]) -> None:
    """Retiene al caller hasta que un worker ``to_thread`` de packaging es terminal.

    R1/R2 — ``RUNNER_P1_PACKAGING_CANCEL`` / ``RUNNER_P1_REPARSE_COPY``. Un hilo
    ya despachado por ``asyncio.to_thread`` no se puede interrumpir de forma
    segura: cancelar el ``await`` suelta al caller mientras el thread sigue
    observando el árbol fuente (pre-scan) o mutando disco (borra el mod previo,
    copia el árbol, escribe ``meta.ini``). El caller podría empezar
    rollback/cleanup o liberar la lease mientras ese worker todavía usa el
    workspace. Este helper NO cancela el thread — espera su terminalidad y
    recién entonces deja propagar la cancelación. Invariante::

        worker_terminal < rollback_started < lease_released

    El mecanismo vive en :func:`_handoff_terminal`, el núcleo común que también
    usa la limpieza de proceso (R3). Acá sólo se aplica la PRECEDENCIA del
    packaging.

    Precedencia de desenlaces (verificada en 3.11 y 3.12): sin cancelación, el
    éxito y las excepciones del worker se propagan tal cual — el camino normal
    de packaging no cambia. Con cancelación pendiente, el resultado externo es
    ``CancelledError`` (manda la semántica de cancelación del caller) y una
    excepción del worker se registra con ``exc_info`` y se encadena como
    ``__cause__``: nunca se pierde silenciosamente ni deja
    ``Task exception was never retrieved``.
    """
    intencion, falla = await _handoff_terminal(
        worker,
        operacion=_OPERACION_HANDOFF_PACKAGING,
        mensaje=(
            "cancelación durante el packaging: el caller queda retenido hasta que "
            "el worker bloqueante llegue a terminal; ninguna cancelación lo libera antes"
        ),
    )

    if intencion is None:
        # Camino normal intacto: éxito retorna; la excepción del worker se
        # propaga tal cual para que `_package_output_as_mod` la traduzca.
        if falla is not None:
            raise falla
        return

    if falla is not None:
        logger.error(
            "el worker de packaging terminó con excepción mientras el caller estaba "
            "cancelado: la cancelación gana como resultado externo y la falla queda "
            "registrada y encadenada",
            exc_info=(type(falla), falla, falla.__traceback__),
            extra={
                "operation_type": _OPERACION_FALLA_PACKAGING,
                "pipeline_stage": _ETAPA_DYNDOLOD,
                "tx_id": _tx_id(),
            },
        )
    logger.info(
        "worker de packaging terminal; se libera al caller cancelado",
        extra={
            "operation_type": _OPERACION_TERMINAL_PACKAGING,
            "pipeline_stage": _ETAPA_DYNDOLOD,
            "tx_id": _tx_id(),
        },
    )
    if falla is not None:
        raise intencion from falla
    raise intencion


async def _limpiar_recursos_del_proceso(
    proc: DynDOLODProcess,
    heartbeat: asyncio.Task[Any],
    drain_out: asyncio.Task[Any],
    drain_err: asyncio.Task[Any],
) -> BaseException | None:
    """Unidad de limpieza del proceso (R3): TODAS las etapas, en orden causal.

    R3 — ``RUNNER_P2_DOUBLE_CANCEL``. Orden congelado por tests, nunca inferido
    por sleeps::

        proc_reaped < helpers_cancelled < helpers_terminal

    ``close_job`` NO vive acá: lo ejecuta el ``finally`` de ``_execute_process``,
    que es lo que garantiza "en TODA salida, exactamente una vez" — incluida la
    cancelación del propio cleanup y el camino de salida normal, que no pasa por
    esta función.

    Una falla de etapa NO aborta las siguientes: abandonar la limpieza a medias
    es exactamente el defecto que R3 cierra. La primera falla se RE-LANZA al
    terminar todas las etapas — así la Task de limpieza la expone por
    ``exception()`` y el handoff la entrega al llamador, que la encadena como
    ``__cause__`` del veredicto. Cada falla se registra UNA vez, donde se
    descubre (``_registrar``); nadie más la vuelve a registrar.
    """
    fallas: list[BaseException] = []

    def _registrar(nombre: str, exc: BaseException) -> None:
        """Registra el hecho de falla — UNA vez, en el punto donde se descubre."""
        fallas.append(exc)
        logger.error(
            "la etapa %s de la limpieza del proceso falló: se registra y se continúa con las siguientes",
            nombre,
            exc_info=(type(exc), exc, exc.__traceback__),
            extra={
                "operation_type": _OPERACION_LIMPIEZA_FALLA,
                "pipeline_stage": _ETAPA_DYNDOLOD,
                "tx_id": _tx_id(),
            },
        )

    async def _etapa(nombre: str, fabrica: Callable[[], Awaitable[Any]]) -> Any:
        """Lleva UNA etapa a terminalidad REAL y devuelve su resultado (o ``None``).

        La etapa corre en su PROPIA Task y se espera por :func:`_handoff_terminal`.
        Eso es lo que la vuelve inmune a DOS cancelaciones distintas:

        * la del **caller** (nunca llega: la Task de limpieza es privada y está
          shielded por el handoff externo), y
        * la de la **propia Task de limpieza** — ``await trabajo`` pelado dejaba
          el ``kill_and_reap`` abortado a mitad de camino, y como la limpieza
          seguía con los helpers, ``close_job`` corría con el proceso SIN reapear
          y el cleanup parecía exitoso. Con la Task de etapa separada, esa
          cancelación la absorbe el handoff y el trabajo llega a terminal.

        Si un tercero cancela la Task de ETAPA, su ``done()`` no prueba nada: se
        re-conduce la etapa lógica (``_MAX_RECONDUCCIONES_DE_ETAPA`` intentos) y
        si se agota se reporta como falla, nunca como éxito.
        """
        for intento in range(1, _MAX_RECONDUCCIONES_DE_ETAPA + 1):
            etapa = asyncio.create_task(fabrica())
            _intencion, falla = await _handoff_terminal(
                etapa,
                operacion=_OPERACION_LIMPIEZA_HANDOFF,
                mensaje=(
                    "cancelación durante la etapa de limpieza: se absorbe y la etapa se lleva igual a terminalidad real"
                ),
            )
            if not etapa.cancelled():
                if falla is not None:
                    _registrar(nombre, falla)
                    return None
                return etapa.result()
            logger.warning(
                "la Task de la etapa %s de la limpieza fue cancelada (intento %d/%d): "
                "su `done()` no prueba trabajo completado, se re-conduce",
                nombre,
                intento,
                _MAX_RECONDUCCIONES_DE_ETAPA,
                extra={
                    "operation_type": _OPERACION_LIMPIEZA_HANDOFF,
                    "pipeline_stage": _ETAPA_DYNDOLOD,
                    "tx_id": _tx_id(),
                },
            )

        _registrar(
            nombre,
            RuntimeError(
                f"la etapa {nombre} de la limpieza fue cancelada {_MAX_RECONDUCCIONES_DE_ETAPA} veces "
                "seguidas: no se puede demostrar que la operación se completara"
            ),
        )
        return None

    await _etapa("reap", lambda: kill_and_reap(proc))

    heartbeat.cancel()
    drain_out.cancel()
    drain_err.cancel()

    async def _esperar_helpers() -> list[Any]:
        """`gather` (no `wait`) es lo que convierte "cancelación solicitada" en
        terminalidad OBSERVADA: vuelve cuando las tres Tasks están done.

        `return_exceptions=True` es necesario para observar a las TRES, pero
        convierte las excepciones en VALORES: por eso se inspeccionan después.

        Va envuelto en una corrutina propia porque `asyncio.gather` devuelve un
        `_GatheringFuture` y `create_task` exige una corrutina.
        """
        return await asyncio.gather(heartbeat, drain_out, drain_err, return_exceptions=True)

    resultados = await _etapa("helpers", _esperar_helpers)
    if resultados is not None:
        for resultado in resultados:
            if isinstance(resultado, BaseException) and not isinstance(resultado, asyncio.CancelledError):
                # El `CancelledError` es el esperado por el `task.cancel()` de
                # arriba: no es falla de limpieza. Cualquier otra excepción sí lo
                # es, y se registra como su PROPIO hecho de falla.
                _registrar("helpers", resultado)

    if fallas:
        # Re-lanzar (y no devolver) es lo que hace que la Task de limpieza sea
        # terminal CON falla: `exception()` la expone y el handoff la entrega.
        raise fallas[0]
    return None


async def _cerrar_recursos_del_proceso(
    proc: DynDOLODProcess,
    heartbeat: asyncio.Task[Any],
    drain_out: asyncio.Task[Any],
    drain_err: asyncio.Task[Any],
) -> tuple[asyncio.CancelledError | None, BaseException | None]:
    """Cierra los recursos del proceso como UNA operación resistente a cancelación (R3).

    La limpieza corre en su PROPIA Task y se espera por :func:`_handoff_terminal`:
    como la Task es privada, `shield` impide que la cancelación del caller se
    transfiera, y el loop del handoff absorbe las cancelaciones REPETIDAS. El
    caller no recupera el control hasta que el proceso está reapeado y los
    helpers TERMINALES; ``close_job`` corre después, en el ``finally`` del
    llamador, y la cancelación se propaga recién ahí.

    Devuelve ``(intencion_de_cancelacion, falla_de_limpieza)`` — NUNCA vuelve a
    tirar la intención. Ese es el punto de F1: la cancelación pedida durante la
    limpieza se ABSORBE (la limpieza tiene que terminar igual), pero no se
    DESCARTA: cada llamador decide con ella su precedencia. Antes esta función
    devolvía sólo la falla, así que una cancelación pedida durante el cleanup de
    las ramas de error/timeout/genérica se perdía y salía un veredicto ordinario.

    NO registra la falla de limpieza: ya quedó registrada —una vez— donde se
    descubrió (``_registrar`` dentro de la unidad). Duplicarla acá violaba
    *log once*: un hecho de falla, un registro técnico.
    """
    limpieza = asyncio.create_task(_limpiar_recursos_del_proceso(proc, heartbeat, drain_out, drain_err))
    intencion, falla = await _handoff_terminal(
        limpieza,
        operacion=_OPERACION_LIMPIEZA_HANDOFF,
        mensaje=(
            "cancelación durante la limpieza del proceso: el caller queda retenido hasta que "
            "el proceso esté reapeado y los helpers terminales; ninguna cancelación lo libera antes"
        ),
    )

    if limpieza.cancelled() and falla is None:
        # La Task de limpieza terminó CANCELADA. Su `done()` no prueba que las
        # etapas se completaran — el caso patológico es exactamente el de R3: el
        # proceso podría haber quedado sin reapear. No se declara exitosa: se
        # reporta como falla real para que el veredicto la encadene.
        falla = RuntimeError(
            "la limpieza del proceso terminó cancelada sin completar sus etapas: "
            "no se puede demostrar que el proceso quedara reapeado y los helpers terminales"
        )
        logger.error(
            "la limpieza del proceso quedó abandonada por cancelación; se reporta como falla",
            extra={
                "operation_type": _OPERACION_LIMPIEZA_FALLA,
                "pipeline_stage": _ETAPA_DYNDOLOD,
                "tx_id": _tx_id(),
            },
        )

    logger.info(
        "limpieza del proceso terminal; se libera al caller",
        extra={
            "operation_type": _OPERACION_LIMPIEZA_TERMINAL,
            "pipeline_stage": _ETAPA_DYNDOLOD,
            "tx_id": _tx_id(),
        },
    )
    return intencion, falla


_T = TypeVar("_T")


async def _esperar_con_plazo(aw: Awaitable[_T], timeout: float | None) -> _T:
    """``asyncio.wait_for`` sin su defecto de 3.11: la cancelación externa NUNCA se pierde.

    En 3.11 ``wait_for`` envuelve el awaitable en una tarea interna. Si la cancelación de quien espera llega desde que el
    interno quedó liberado hasta que el plazo resume, ``wait_for`` devuelve el resultado y la cancelación se pierde. En el
    latido del runner eso dejaba a la tarea viva y a la limpieza esperándola para siempre (``gather(heartbeat)`` no tiene
    plazo): ``cancelling() == 1`` y detenida en su ``sleep``, 48 cuelgues en 480 corridas bajo carga.
    ``asyncio.timeout`` espera EN LÍNEA, en la misma tarea (sin tarea interna no hay ventana), y es lo que usa ``wait_for``
    desde 3.12.

    Misma forma de llamada y mismo contrato que ``wait_for``: ``TimeoutError`` al vencer (el awaitable queda cancelado) y
    ``timeout=None`` espera sin cota. Es la ÚNICA pieza de este módulo que sabe envolver un plazo: ``wait_for`` está
    prohibido acá (``tests/test_dyndolod_plazos_y_cancelacion.py``), porque cada sitio que lo use es un sitio donde el
    shutdown externo puede perderse.
    """
    async with asyncio.timeout(timeout):
        return await aw


async def _limpiar_helpers_en_salida_normal(
    tool_name: str,
    heartbeat: asyncio.Task[Any],
    drain_out: asyncio.Task[Any],
    drain_err: asyncio.Task[Any],
) -> None:
    """Limpia los helpers auxiliares en la salida normal del proceso (R3).

    Divergencia deliberada vs `_limpiar_recursos_del_proceso`:
    En salida normal, el proceso ya concluyó por sí mismo (`proc.wait()` retornó
    código de salida exitoso/reapeado) y no debe re-matarse (`kill_and_reap` no
    aplica e introduciría riesgo de matar PIDs reciclados en Windows). Solo
    resta limpiar los helpers auxiliares (`heartbeat`, `drain_out`, `drain_err`).
    Ambos caminos comparten la primitiva unificada `_handoff_terminal` para
    garantizar terminalidad bajo cancelaciones repetidas.

    Garantiza dos propiedades esenciales del mecanismo:
    1. La cancelación del caller no se suprime durante la espera de terminación
       del heartbeat (reemplaza `contextlib.suppress` por `asyncio.gather(..., return_exceptions=True)`).
    2. Si el caller pide cancelación durante la espera de heartbeat o durante el
       drenaje residual (`drain-grace`), los drains se cancelan y se llevan a
       terminalidad real (mediante `_handoff_terminal`, resistente a cancelaciones
       repetidas) ANTES de propagar la cancelación hacia `finally: close_job`.
    """
    heartbeat.cancel()
    results: list[Any] = []
    try:
        # gather(return_exceptions=True) absorbe el CancelledError propio del
        # heartbeat sin relanzarlo; si el caller fue cancelado externamente,
        # gather propaga CancelledError al llamador.
        await asyncio.gather(heartbeat, return_exceptions=True)

        # S-4: el proceso ya terminó; drenamos los buffers residuales pero con
        # una cota. Si un nieto heredó el pipe y sigue vivo, el EOF nunca llega
        # y sin timeout este gather colgaría para siempre (igual que el path de
        # timeout, que sí cancela los drains). Agotada la gracia, cancelamos los
        # drains y seguimos con el output parcial (el proceso ya reportó éxito).
        try:
            # ``shield``: los drains son helpers de ESTA limpieza y las cancelaciones REPETIDAS del caller no pueden
            # reenviárseles a mitad de su propio cleanup (R3: terminales ANTES de ``close_job``). Esperar el ``gather`` en
            # línea reenvía cada ``cancel()`` a sus hijos, y ``wait_for`` lo evitaba sin que nadie lo hubiera escrito: su
            # propio waiter absorbía la segunda cancelación. Ancla:
            # ``test_r3_salida_normal_cancelacion_durante_drain_grace_espera_helpers_antes_de_close_job``.
            results = await _esperar_con_plazo(
                asyncio.shield(asyncio.gather(drain_out, drain_err, return_exceptions=True)),
                timeout=_DRAIN_GRACE_SECONDS,
            )
        except TimeoutError:
            # SIN `pipeline_stage`: el proceso ya salió y su código de salida
            # ya está decidido; esto reporta que la CAPTURA quedó parcial y el
            # propio mensaje dice que se continúa. Etiquetarlo sumaría un
            # fallo de etapa 9 por cada corrida que salió con 0 y artefacto
            # presente pero dejó un nieto con el pipe heredado.
            logger.warning(
                "%s: los drains no cerraron en %.1fs tras la salida del proceso "
                "(posible nieto con pipe heredado); se continúa con output parcial.",
                tool_name,
                _DRAIN_GRACE_SECONDS,
                extra={"operation_type": "dyndolod_drenaje_incompleto", "tx_id": _tx_id()},
            )
            drain_out.cancel()
            drain_err.cancel()
            # gather(return_exceptions=True) sobre tasks ya canceladas captura
            # sus CancelledError como resultados (no relanza); sin `suppress`
            # una cancelación externa del caller propaga como corresponde.
            results = await asyncio.gather(drain_out, drain_err, return_exceptions=True)
    except asyncio.CancelledError as exc:
        heartbeat.cancel()
        drain_out.cancel()
        drain_err.cancel()

        async def _esperar_helpers_terminales() -> list[Any]:
            return await asyncio.gather(heartbeat, drain_out, drain_err, return_exceptions=True)

        etapa = asyncio.create_task(_esperar_helpers_terminales())
        intencion, _falla = await _handoff_terminal(
            etapa,
            operacion=_OPERACION_LIMPIEZA_HANDOFF,
            mensaje=(
                "cancelación durante la limpieza de salida normal: el caller queda retenido hasta que "
                "los helpers sean terminales; ninguna cancelación lo libera antes"
            ),
        )
        if not etapa.cancelled():
            results = etapa.result()
        falla_helper = next(
            (r for r in results if isinstance(r, BaseException) and not isinstance(r, asyncio.CancelledError)),
            None,
        )
        causa = _falla or falla_helper
        if causa is not None:
            raise (intencion or exc) from causa
        raise (intencion or exc) from None
    finally:
        for r in results:
            if isinstance(r, BaseException) and not isinstance(r, asyncio.CancelledError):
                # Exento por el mismo motivo que el drain-timeout de arriba:
                # es diagnóstico del andamiaje de captura, no el veredicto —
                # que lo dan el exit code, el artefacto y el log.
                logger.warning(
                    "%s drain task falló inesperadamente: %r",
                    tool_name,
                    r,
                    extra={"operation_type": "dyndolod_drenaje_fallido", "tx_id": _tx_id()},
                )


# =============================================================================
# TAXONOMÍA DEL LOG (etapa 9)
# =============================================================================
#
# Los binarios son apps GUI sin stdout: la evidencia de una corrida vive en su
# log. El gate anterior era `not errors` sobre un patrón que matchea `Error:`,
# y el rig 2026-08-10 midió **121 líneas `Error:` en una corrida EXITOSA** de
# DynDOLOD — o sea que rechazaba todo éxito real. Informe fuera del repo.
#
# La taxonomía tiene TRES cajas, no dos, y esa es la corrección de fondo:
# completitud, no-fatal de dominio, y terminal. Ante duda, TERMINAL: un
# no-fatal mal clasificado como terminal da un rojo revisable; al revés da un
# verde falso, que es el defecto que esta etapa arrastró desde #440.

#: Qué línea prueba que la herramienta TERMINÓ su trabajo, por herramienta.
#: Son DISTINTOS por binario y ese es justo el riesgo de hermano: cablear el de
#: DynDOLOD y dejar TexGen sin el suyo deja media etapa sin gate de completitud.
#: Congelado por igualdad literal en `tests/test_dyndolod_taxonomia_log.py`.
#: Se evalúan con `any()`, así que CADA entrada tiene que bastar por sí sola para
#: afirmar "la herramienta terminó". Dos consecuencias que costaron un hallazgo:
#:
#: 1. Ninguna puede ser un HITO INTERMEDIO. `LODGenx64Win6.exe generated object LOD
#:    for <ws> successfully` —que el informe lista junto a las otras— se probó y se
#:    descartó: una corrida que llega a LODGen y muere antes de generar los plugins
#:    es incompleta, y con esa entrada daba `completo=True`. Falso verde.
#: 2. Ninguna puede perder el `successfully`. Truncarla en el `<ws>` para tolerar el
#:    worldspace variable dejaba `"generated object LOD for"`, que matchea también
#:    `Error: failed, never generated object LOD for Tamriel`.
#:
#: Las dos que quedan son afirmaciones de fin de trabajo, completas y sin comodín.
MARCADORES_DE_COMPLETITUD: dict[str, tuple[str, ...]] = {
    "TexGen": ("TexGen completed successfully",),
    "DynDOLOD": (
        "DynDOLOD plugins generated successfully",
        "Occlusion.esp completed successfully",
    ),
}

#: Ruido de dominio que el binario emite en corridas buenas. Van a `warnings`:
#: son información para el operador, no fallo. Medidos en rig (§11.4).
#:
#: Cada entrada es una tupla de substrings que tienen que aparecer **TODOS** en la
#: línea. No es ceremonia: la categoría del DLL es `DynDOLOD.DLL … not found`, y
#: exentar por el substring suelto `"DynDOLOD.DLL"` declaraba no-fatal a
#: `Critical: DynDOLOD.DLL is corrupt` — un terminal disfrazado de ruido, que con
#: artefacto presente y marcador daba verde. Exentar de más es la dirección que
#: produce falsos VERDES, así que cada exención dice su categoría completa.
#: Plazo para entregar UNA muestra de progreso al observador (H-11). Entregar es publicar un snapshot y un evento
#: en memoria: tarda milisegundos. Si no vuelve en este plazo, se abandona esa muestra y el latido sigue.
_PLAZO_DEL_AVISO_DE_PROGRESO_S = 5.0


class _MedicionUnicaEnVuelo:
    """Corre UNA medición bloqueante en un hilo daemon, con a lo sumo una en vuelo (H-11).

    Al vencer el plazo de ``_reportar_progreso`` se cancela el ``await`` pero NO el hilo que ya estaba corriendo. Con
    ``asyncio.to_thread`` un ``stat`` colgado (disco de red caído) sumaba un hilo del executor POR DEFECTO por latido (uno por
    minuto, durante horas) y, al agotarse, todo otro ``to_thread`` de la app quedaba esperando detrás (review CodeRabbit
    #905). Acá, mientras una medición no vuelve, las siguientes se OMITEN (``None``): lo peor que hace un ``stat`` colgado
    es ocupar un solo hilo, y las muestras se reanudan solas cuando vuelve (la edad de la última muestra, a la vista en
    ``lods_status``, ya cuenta que dejaron de llegar).

    La bandera se limpia en el propio hilo, que SIEMPRE arranca (no hay cola): ninguna cancelación previa al arranque puede
    dejarla pegada. Es un hilo daemon y sin pool: no hay ciclo de vida que cerrar y un ``stat`` colgado no bloquea el cierre
    del proceso.
    """

    def __init__(self) -> None:
        self._candado = threading.Lock()
        self._en_vuelo = False

    async def medir(self, funcion: Callable[..., Any], *args: Any) -> Any | None:
        """Resultado de ``funcion(*args)``, o ``None`` si hay otra medición todavía en vuelo (se omite esta)."""
        with self._candado:
            if self._en_vuelo:
                logger.debug("medición de progreso omitida: la anterior sigue en vuelo")
                return None
            self._en_vuelo = True
        bucle = asyncio.get_running_loop()
        futuro: asyncio.Future[Any] = bucle.create_future()

        def _entregar(resultado: Any, error: BaseException | None) -> None:
            if futuro.done():  # el await ya se canceló (venció el plazo): nadie espera este resultado
                return
            if error is not None:
                futuro.set_exception(error)
            else:
                futuro.set_result(resultado)

        def _trabajo() -> None:
            resultado: Any = None
            error: BaseException | None = None
            try:
                resultado = funcion(*args)
            except BaseException as exc:  # noqa: BLE001 -- el hilo no propaga: se lo entrega a quien espera
                error = exc
            finally:
                with self._candado:
                    self._en_vuelo = False
            with contextlib.suppress(RuntimeError):  # el bucle ya cerró: nadie espera el resultado
                bucle.call_soon_threadsafe(_entregar, resultado, error)

        try:
            threading.Thread(target=_trabajo, name="skyclaw-progreso", daemon=True).start()
        except BaseException:
            # El hilo no llegó a existir (p. ej. «can't start new thread» sin recursos): nadie va a limpiar la bandera y
            # las mediciones siguientes se omitirían para siempre, aunque los recursos se recuperen (review CodeRabbit #905).
            with self._candado:
                self._en_vuelo = False
            raise
        return await futuro


NO_FATALES_DEL_DOMINIO: tuple[tuple[str, ...], ...] = (
    ("Deleted reference",),
    ("Unresolved FormID",),
    ("LOD billboard(s) not found",),
    ("No TexGen output detected",),
    ("DynDOLOD.DLL", "not found"),
    ("File not found", "SkyrimSE.exe"),
    # F1: el binario escribe la INSTRUCCIÓN de un modal de arranque CONOCIDO como
    # `Error:` en su propio log, aunque el operador haya autorizado continuar
    # (`texgen_stitched_lod_previo` en `CONTRATOS_DE_UI`, política
    # `APROBACION_DEL_OPERADOR`). El mecanismo está medido dos veces, no inferido:
    # el mismo binario hace lo mismo con `dyndolod_dll_ng_ausente`
    # (`docs/validation/2026-09-13_pr580_real_rig/dyndolod-log.txt:69`), y a ese
    # sí lo exentaba `("DynDOLOD.DLL", "not found")`. La taxonomía cubría a un
    # hermano y no al otro, y la corrida del rig 2026-10-19 —1.362 archivos,
    # `TexGen completed successfully`, exit 0— salía roja y se revertía
    # (`docs/validation/2026-10-19_pr661_unattended_windows_real_rig/
    # standalone/attempt1-texgen/tool-log-excerpt.txt:3`).
    #
    # La categoría es la instrucción COMPLETA y no un prefijo: `("Found stitched",)`
    # declararía no-fatal a `Error: Found stitched object LOD textures in the game
    # folder.` y a un fallo de escritura de las mismas texturas.
    #
    # Y lleva el `Error:` del ENCABEZADO, no sólo la instrucción: el match es por
    # substring, así que sin él una línea como `Error: Could not write textures;
    # Found stitched object LOD textures …` —texto de error AJENO delante de la
    # instrucción— se tragaba como ruido de dominio y, con artefacto, marcador y
    # `rc == 0`, el runner aceptaba la corrida (revisor CodeRabbit, PR #793). El
    # binario escribe el modal como `Error: <instrucción>` en los DOS rigs
    # medidos, así que exigir el encabezado no cuesta cobertura: si un build lo
    # emitiera sin `Error:` el veredicto sería rojo revisable, que es la dirección
    # correcta. Efecto lateral deseable: una variante `Warning: …` deja de ser
    # «no-fatal de dominio» y pasa a ignorarse, que es lo que corresponde a un
    # warning. Las seis categorías de arriba son de UNA parte por otra razón
    # —su texto es variable en el medio— y no se tocan acá.
    #
    # Tool-agnóstica, igual que las seis de arriba: la lista no distingue
    # herramienta. El ancla que impide el TERCER modal no vive acá sino en
    # `tests/test_dyndolod_taxonomia_log.py::
    # test_todo_modal_conocido_del_contrato_es_no_fatal_en_el_log_de_su_herramienta`,
    # que enumera `CONTRATOS_DE_UI`: agregar un modal al contrato sin exentarlo
    # rompe ese test, que es el único lugar donde el conocimiento ya está escrito.
    ("Error: Found stitched object LOD textures from earlier TexGen generation installed in game folder.",),
)

#: Lo que aborta la corrida. Se evalúa ANTES que los no-fatales para que un
#: `Fatal:` no se cuele por parecerse a uno de ellos.
#:
#: Se comparan en MINÚSCULAS: el parser anterior usaba `re.IGNORECASE`, y perderlo
#: dejaba pasar `exception:` en minúscula —que ningún patrón terminal ni
#: `_ERROR_SUELTO` capturaba— hacia un veredicto verde. Bajar el case es el fix
#: mínimo que conserva el fail-closed sin ensanchar la lista.
PATRONES_TERMINALES: tuple[str, ...] = (
    "Fatal:",
    "Can not create path",
    "Path not allowed",
    "core files are outdated",
    "madExcept",
    "Exception",
)

#: Orden determinista de decodificación del log, con `errors="replace"`
#: reservado al ÚLTIMO recurso. `utf-8` va primero porque es el único
#: autovalidante de los dos: `cp1252` acepta casi cualquier byte, así que
#: intentarlo primero convierte un log utf-8 legítimo en mojibake silencioso y
#: deja el fallback inalcanzable.
_CODECS_DEL_LOG: tuple[str, ...] = ("utf-8", "cp1252")

#: Severidades que declaran que la corrida SE ROMPIÓ, sin importar de QUÉ hable la
#: línea. Se evalúan en la MISMA caja que :data:`PATRONES_TERMINALES` —es decir,
#: ANTES que las categorías de dominio— porque la categoría dice de qué habla la
#: línea y la severidad dice si la corrida sigue viva. Sin esta precedencia,
#: `Critical: Deleted reference […] is corrupt` cae en la caja de ruido por
#: mencionar una categoría conocida, y una corrida que abortó sale verde.
#:
#: `ERROR` NO está acá y no puede estarlo: el rig 2026-08-10 midió 121 líneas
#: `Error:` en una corrida EXITOSA. Barrer todo `Error:` antes de las categorías
#: convertiría cada una de esas 121 en terminal y ninguna corrida buena volvería a
#: salir verde — el falso rojo que T2 vino a cerrar, reintroducido por el otro lado.
_SEVERIDAD_TERMINAL = re.compile(r"\b(?:FATAL|FAIL|Critical)\s*:", re.IGNORECASE)

#: `Error:` suelto, para la regla fail-closed de abajo: se aplica DESPUÉS de las
#: categorías, así que sólo alcanza a lo que ninguna categoría conocida explica.
_ERROR_SUELTO = re.compile(r"\bERROR\s*:", re.IGNORECASE)


def clasificar_log(texto: str, tool: str) -> tuple[list[str], list[str], bool]:
    """Reparte las líneas del log en terminal / no-fatal, y busca la completitud.

    Función de módulo y NO método del runner a propósito: es texto puro, sin
    disco. La familia del post-check enumera los métodos que sondean el
    filesystem para emitir el veredicto (`tests/test_dyndolod_service.py`,
    `test_la_familia_del_post_check_esta_congelada`); meter acá un clasificador
    sin I/O lo dejaría dentro de un ancla que no lo describe, o —peor— fuera de
    toda ancla si su nombre no matchea los prefijos que el detector busca.

    Args:
        texto: contenido del log de la herramienta.
        tool: ``"TexGen"`` o ``"DynDOLOD"``; elige los marcadores de completitud.

    Returns:
        ``(terminales, no_fatales, completo)``. `terminales` es lo que gatea el
        veredicto; `no_fatales` es diagnóstico para el operador; `completo` dice
        si la herramienta declaró haber terminado.
    """
    terminales: list[str] = []
    no_fatales: list[str] = []
    # Deduplicación por set aparte de la lista: el log real del rig son 121
    # líneas de error entre decenas de miles, y `x not in lista` sobre la lista
    # que se está construyendo es O(n²) sobre un archivo que puede pesar
    # decenas de MB. Las listas siguen siendo la salida porque el orden del log
    # es lo que hace legible el diagnóstico; el set solo decide si ya se vio.
    vistos_terminales: set[str] = set()
    vistos_no_fatales: set[str] = set()

    terminales_en_minusculas = tuple(patron.lower() for patron in PATRONES_TERMINALES)

    for linea in texto.splitlines():
        limpia = linea.strip()
        if not limpia:
            continue
        minuscula = limpia.lower()
        # La severidad se evalúa junto con los patrones terminales y ANTES que las
        # categorías: una línea puede mencionar una categoría conocida y aun así
        # declarar que la corrida abortó.
        if any(patron in minuscula for patron in terminales_en_minusculas) or _SEVERIDAD_TERMINAL.search(limpia):
            if limpia not in vistos_terminales:
                vistos_terminales.add(limpia)
                terminales.append(limpia)
            continue
        if any(all(parte in limpia for parte in categoria) for categoria in NO_FATALES_DEL_DOMINIO):
            if limpia not in vistos_no_fatales:
                vistos_no_fatales.add(limpia)
                no_fatales.append(limpia)
            continue
        # Fail-closed: un `Error:` que no está en la lista de no-fatales conocidos
        # se trata como terminal. La lista salió del §11.4 del informe, que enumera
        # CATEGORÍAS y no las 121 ocurrencias, así que una categoría no prevista
        # tiene que dar rojo revisable y no verde silencioso.
        if _ERROR_SUELTO.search(limpia) and limpia not in vistos_terminales:
            vistos_terminales.add(limpia)
            terminales.append(limpia)

    completo = any(marcador in texto for marcador in MARCADORES_DE_COMPLETITUD[tool])
    return terminales, no_fatales, completo


# =============================================================================
# EVIDENCIA DE RUTAS DECLARADAS POR EL BINARIO (Findings 4 y 5 de #592)
# =============================================================================
#
# Los dos binarios ecoan al arrancar las rutas que parsearon de su línea de
# comandos. Formatos medidos sobre TexGenx64/DynDOLODx64 Alpha-209 reales
# (``docs/validation/2026-09-13_pr580_real_rig/``: ``texgen-log.txt:8,11`` y
# ``dyndolod-log.txt:8,12``; también ``docs/validation/2026-09-10_t5v2_dyndolod_stage9.md``):
#
#     Using Output Path: <ruta>
#     Using Skyrim Special Edition Data Path: <ruta>
#
# **Qué prueba y qué NO prueba este eco.** Prueba que el binario PARSEÓ el
# ``-o:``/``-d:`` tal como Sky-Claw los construyó — es el cierre de la
# divergencia CRT↔Delphi de T5 (``_switch_de_ruta``): con rutas con espacios el
# argv lleva el backslash final duplicado y el eco lo devuelve normalizado. NO
# prueba dónde ESCRIBIÓ: el rig 2026-08-11 midió el eco igual al argv mientras
# las escrituras iban al ``OutputPath`` del preset que la GUI había precargado
# (``docs/pending_ooda_status.md``). Por eso el destino lo sigue decidiendo el
# artefacto físico en el subroot born-empty, y esta evidencia NO autoriza nada:
# sólo enriquece el diagnóstico cuando el artefacto falta y advierte cuando el
# binario declaró una ruta distinta de la configurada.
#
# **Alcance de los formatos.** Sólo los dos medidos. Un binario que no los emita
# no produce fallo: la ausencia es ``AUSENTE`` (UNKNOWN), nunca veredicto.

#: ``Using Output Path:`` — el ``-o:``. El prefijo de timestamp es opcional
#: (``[00:00:01] Using Output Path: …``) porque las fixtures sintéticas del repo
#: usan esa forma y el binario real no.
_PATRON_ECO_OUTPUT = re.compile(r"Using Output Path:\s*(?P<ruta>.+?)\s*$")

#: ``Using Skyrim Special Edition Data Path:`` — el ``-d:``. La forma sin
#: ``Skyrim Special Edition`` está en las fixtures del repo; el binario real de
#: SSE emite la larga. ``Using Skyrim VR Data Path:`` NO se matchea a propósito:
#: no hay rig que lo haya medido y adivinar un formato es lo que el issue #592
#: prohíbe (extrapolar a configuraciones no verificadas).
_PATRON_ECO_DATA = re.compile(r"Using (?:Skyrim Special Edition )?Data Path:\s*(?P<ruta>.+?)\s*$")


class VeredictoRuta(enum.Enum):
    """Qué se puede afirmar sobre una ruta declarada por el binario.

    Espeja el vocabulario de tres valores de ``dyndolod_uia_preflight``
    (``MATCH``/``MISMATCH``/``UNKNOWN``) en el dominio post-run: ``COINCIDE`` y
    ``DIFIERE`` son los dos veredictos concluyentes y todo lo demás es UNKNOWN.
    """

    #: El eco coincide con la ruta configurada, con semántica Windows.
    COINCIDE = "COINCIDE"
    #: El eco declara una ruta distinta de la configurada. Evidencia verificable.
    DIFIERE = "DIFIERE"
    #: La corrida no emitió la línea. Evidencia insuficiente: no hay veredicto.
    AUSENTE = "AUSENTE"
    #: Hay líneas pero no se puede adjudicar (valores en conflicto, o sin target
    #: configurado contra el cual contrastar).
    INDETERMINADO = "INDETERMINADO"


@dataclass(frozen=True, slots=True)
class EvidenciaDeRuta:
    """Veredicto sobre UNA clave (``output`` o ``data``) de la ventana de la corrida."""

    veredicto: VeredictoRuta
    #: El valor observado, sólo cuando hay exactamente uno (evidencia adjudicable).
    declarada: str | None = None
    #: El valor contra el cual se contrastó (``-o:`` o ``-d:`` de la config vigente).
    configurada: pathlib.Path | None = None


@dataclass(frozen=True, slots=True)
class EvidenciaDeRutas:
    """Las dos claves del contrato, juntas: la salida (``-o:``) y los datos (``-d:``)."""

    output: EvidenciaDeRuta
    data: EvidenciaDeRuta

    def discrepancias(self) -> tuple[str, ...]:
        """Claves con veredicto ``DIFIERE``, en orden estable. Para el diagnóstico."""
        return tuple(
            clave
            for clave, ev in (("output", self.output), ("data", self.data))
            if ev.veredicto is VeredictoRuta.DIFIERE
        )

    def salida_desviada(self) -> bool:
        """¿El eco del ``-o:`` difiere de la raíz administrada? Política: **advisory**.

        El eco mide el parse del argv, no el destino de escritura, y el artefacto
        presente en el subroot administrado ya prueba que hay salida donde debe:
        el desvío se advierte, no tumba la corrida.
        """
        return self.output.veredicto is VeredictoRuta.DIFIERE

    def datos_desviados(self) -> bool:
        """¿El eco del ``-d:`` difiere del ``Data`` configurado? Política: **fail-closed**.

        El artefacto prueba el destino y la FORMA de la salida, no la procedencia
        de los datos: un ``-d:`` distinto del configurado significa que los LODs
        podrían estar generados sobre otro árbol de datos. Es la única clave cuya
        contradicción afirmativa impide aceptar —y empaquetar— el resultado.
        """
        return self.data.veredicto is VeredictoRuta.DIFIERE


def extraer_rutas_declaradas(texto: str) -> dict[str, tuple[str, ...]]:
    """Las rutas que el binario declaró en ``texto``, por clave, en orden de aparición.

    Función de módulo y pura —igual que :func:`clasificar_log`—: el texto que
    recibe es SIEMPRE la ventana atribuible a la corrida
    (:meth:`DynDOLODRunner._validar_completitud_de_la_corrida`), nunca el archivo
    completo. Un eco heredado de una sesión anterior no puede entrar por acá.

    Los valores se devuelven CRUDOS (con su backslash final, duplicado o no): la
    normalización vive en :func:`rutas_equivalentes`, que es donde está la
    semántica de plataforma.

    Returns:
        ``{"output": (...), "data": (...)}``. Tuplas vacías cuando la corrida no
        emitió la línea.
    """
    declaradas: dict[str, list[str]] = {"output": [], "data": []}
    for linea in texto.splitlines():
        for clave, patron in (("output", _PATRON_ECO_OUTPUT), ("data", _PATRON_ECO_DATA)):
            coincidencia = patron.search(linea)
            if coincidencia is not None:
                declaradas[clave].append(coincidencia.group("ruta").strip())
    return {clave: tuple(valores) for clave, valores in declaradas.items()}


def rutas_equivalentes(declarada: str, configurada: pathlib.Path) -> bool:
    """¿El eco y la ruta configurada apuntan al mismo path?

    Comparación TEXTUAL normalizada, no contención física: ``normpath`` colapsa
    separadores duplicados y ``.``/``..``, y ``normcase`` además baja mayúsculas
    y unifica ``/`` con ``\\``. Es exactamente lo que hace falta para el vector
    medido en T5 —``…\\DynDOLOD\\\\`` (duplicado por ``list2cmdline``) contra el
    ``-o:`` configurado ``…\\DynDOLOD``— sin inventar equivalencias que el binario
    no declaró.

    **``ntpath`` y NO ``os.path``, y es la diferencia que hace correcta a la
    función.** El eco de estos binarios es SIEMPRE una ruta Windows —son
    ejecutables Windows leyendo su ``ParamStr``—, pero ``os.path`` es
    ``ntpath`` sólo en Windows: en POSIX es ``posixpath``, que no trata ``\\``
    como separador ni colapsa la barra final duplicada. Con ``os.path`` el vector
    del rig se clasificaba ``DIFIERE`` en cualquier host POSIX —una discrepancia
    FABRICADA por el host que corre los tests, que además disparaba la advertencia
    estructurada sobre una corrida correcta— mientras en Windows daba
    ``COINCIDE``. El contrato de estos logs es Windows: la semántica se declara,
    no se hereda del host.

    Lo que esta función NO hace: resolver junctions/symlinks ni afirmar
    contención. Eso es :func:`~sky_claw.app.security.links.exigir_contencion_fisica`,
    que sigue siendo el guard de la cadena física.
    """
    return _forma_canonica(declarada) == _forma_canonica(str(configurada))


def _forma_canonica(ruta: str) -> str:
    """La forma con la que dos rutas Windows se comparan (ver :func:`rutas_equivalentes`)."""
    return ntpath.normcase(ntpath.normpath(ruta))


def _veredicto_de_clave(declaradas: tuple[str, ...], configurada: pathlib.Path | None) -> EvidenciaDeRuta:
    """Veredicto de UNA clave. Sin líneas ⇒ ``AUSENTE``; sin target ⇒ ``INDETERMINADO``."""
    if not declaradas:
        return EvidenciaDeRuta(veredicto=VeredictoRuta.AUSENTE, configurada=configurada)
    # Se deduplica por la MISMA equivalencia que se usa contra lo configurado: dos
    # ecos que difieren sólo en la escritura (mayúsculas, separador final) son el
    # mismo path. Deduplicar por texto crudo los volvía un "conflicto" y un -d:
    # desviado escrito dos veces de forma distinta quedaba INDETERMINADO, que no
    # bloquea (revisión CodeRabbit, PR #739).
    por_forma: dict[str, str] = {}
    for declarada_cruda in declaradas:
        por_forma.setdefault(_forma_canonica(declarada_cruda), declarada_cruda)
    distintas = tuple(por_forma.values())
    if len(distintas) > 1:
        # El eco puede repetirse; si los valores difieren no hay con qué afirmar
        # cuál rigió. Se devuelve el primero SÓLO como dato descriptivo — el
        # veredicto no adjudica.
        return EvidenciaDeRuta(veredicto=VeredictoRuta.INDETERMINADO, declarada=distintas[0], configurada=configurada)
    declarada = distintas[0]
    if configurada is None:
        return EvidenciaDeRuta(veredicto=VeredictoRuta.INDETERMINADO, declarada=declarada, configurada=None)
    veredicto = VeredictoRuta.COINCIDE if rutas_equivalentes(declarada, configurada) else VeredictoRuta.DIFIERE
    return EvidenciaDeRuta(veredicto=veredicto, declarada=declarada, configurada=configurada)


def evaluar_evidencia_de_rutas(
    texto: str,
    *,
    raiz_de_salida: pathlib.Path | None,
    data_dir: pathlib.Path | None,
) -> EvidenciaDeRutas:
    """Veredicto de las dos claves sobre ``texto``, contrastado contra los roots vigentes.

    ``raiz_de_salida`` es el subroot EXCLUSIVO de la herramienta —el mismo path
    que :meth:`DynDOLODRunner._build_xedit_args` pasa como ``-o:``— y ``data_dir``
    el campo homónimo de la config (el ``-d:``). Nunca se hardcodea una ruta de
    rig: los targets salen de la config viva, y por eso la comparación sirve en
    cualquier workspace.
    """
    declaradas = extraer_rutas_declaradas(texto)
    return EvidenciaDeRutas(
        output=_veredicto_de_clave(declaradas["output"], raiz_de_salida),
        data=_veredicto_de_clave(declaradas["data"], data_dir),
    )


# =============================================================================
# EXCEPTIONS
# =============================================================================


class DynDOLODExecutionError(Exception):
    """Base exception for DynDOLOD execution errors."""

    def __init__(
        self,
        message: str,
        return_code: int | None = None,
        stderr: str | None = None,
    ) -> None:
        super().__init__(message)
        self.return_code = return_code
        self.stderr = stderr


class DynDOLODTimeoutError(DynDOLODExecutionError):
    """Raised when DynDOLOD/TexGen execution exceeds timeout."""

    def __init__(self, timeout_seconds: int, tool_name: str = "DynDOLOD") -> None:
        super().__init__(
            message=f"{tool_name} execution timed out after {timeout_seconds} seconds",
            return_code=None,
            stderr=None,
        )
        self.timeout_seconds = timeout_seconds
        self.tool_name = tool_name


class DynDOLODNotFoundError(DynDOLODExecutionError):
    """Raised when DynDOLOD/TexGen executable cannot be found."""

    def __init__(self, executable_path: pathlib.Path) -> None:
        super().__init__(
            message=f"Executable not found: {executable_path}",
            return_code=None,
            stderr=None,
        )
        self.executable_path = executable_path


class DynDOLODValidationError(DynDOLODExecutionError):
    """Raised when validation fails: output artifacts or caller-supplied argv."""

    def __init__(self, message: str, output_path: pathlib.Path | None = None) -> None:
        super().__init__(message=message, return_code=None, stderr=None)
        self.output_path = output_path


class DynDOLODPreflightUIAError(DynDOLODExecutionError):
    """El gate UIA de Output no llegó a MATCH: la corrida se corta ANTES de Start.

    Es ``DynDOLODExecutionError`` a propósito: los lanzadores ya re-lanzan esa
    familia sin envolverla (``except DynDOLODExecutionError: raise``), así que el
    veredicto llega tipado hasta el servicio y ``_post_check`` NUNCA corre como
    si la herramienta hubiera terminado. Lleva el ``ResultadoPreflightUIA``
    entero: el veredicto, la razón y la evidencia quedan diagnosticables sin
    volver al rig.
    """

    def __init__(self, resultado: ResultadoPreflightUIA) -> None:
        super().__init__(
            message=(
                f"preflight UIA de Output bloqueó a {resultado.tool}: "
                f"{resultado.estado.value} ({resultado.razon.value}) — {resultado.detalle} "
                f"[esperado={resultado.valor_esperado!r} observado={resultado.valor_observado!r} "
                f"pid={resultado.pid}]"
            ),
            return_code=None,
            stderr=None,
        )
        self.resultado = resultado


class DynDOLODReadinessProtocolError(DynDOLODExecutionError):
    """El protocolo de readiness cortó la corrida (deny, timeout, canal, muerte).

    Lleva la ``ResolucionProtocoloReadiness`` como enum, no como prosa: quien
    reporte el incidente puede distinguir "el operador dijo no" de "el canal no
    existía" sin parsear un mensaje.
    """

    def __init__(
        self,
        razon: ResolucionProtocoloReadiness,
        *,
        tool_name: str,
        pid: int,
        valor_esperado: str,
    ) -> None:
        super().__init__(
            message=(
                f"protocolo de readiness de {tool_name} cortó la corrida: {razon.value} "
                f"[pid={pid} esperado={valor_esperado!r}]"
            ),
            return_code=None,
            stderr=None,
        )
        self.razon = razon


class DynDOLODDesatendidoError(DynDOLODExecutionError):
    """Corte fail-closed de una corrida DESATENDIDA (#661), con su código estable.

    Subclase de :class:`DynDOLODExecutionError` a propósito: cada rama que ya
    limpia y reporta un fallo de herramienta (cleanup del proceso en
    ``_execute_process``, ``except`` de los lanzadores y de ``run_full_pipeline``)
    lo cubre sin una rama nueva que un hermano podría olvidar. El mensaje empieza
    por el código, así que viaja legible hasta el operador remoto.
    """

    def __init__(self, codigo: CodigoDesatendido, detalle: str, *, tool_name: str) -> None:
        self.codigo = codigo
        self.detalle = detalle
        self.tool_name = tool_name
        super().__init__(f"{tool_name}: {codigo.value}: {detalle}", return_code=None, stderr=detalle)


class DataVisibilityDomainError(RuntimeError):
    """La strategy de spawn no declara un dominio de visibilidad de Data válido.

    Fail-closed de configuración (PR-586F): sin saber en qué namespace se
    ejecuta la corrida, el gate físico U-01 no puede decidir si su medición
    significa algo. Lo indeterminado NO se resuelve asumiendo brokered (un
    default permisivo apagaría U-01) ni fingiendo un dominio: la corrida no
    procede hasta que la strategy declare la capability
    ``data_visibility_domain`` con un valor conocido.
    """


# =============================================================================
# DATA CLASSES
# =============================================================================


@dataclass(frozen=True, slots=True)
class DynDOLODConfig:
    """Configuration for DynDOLOD/TexGen execution.

    Attributes:
        game_path: Ruta al directorio del juego (Skyrim SE/AE).
        mo2_path: Ruta al directorio de Mod Organizer 2.
        mo2_mods_path: Ruta a la carpeta mods de MO2.
        dyndolod_exe: Ruta al ejecutable de DynDOLOD.
        texgen_exe: Ruta al ejecutable de TexGen (opcional).
        data_dir: Carpeta Data del juego (default: ``game_path/Data``).
        ini_dir: Carpeta de los INIs del juego (``My Games/Skyrim Special
            Edition``). Sin default derivado: la carpeta Documentos del rig está
            redirigida a OneDrive, así que derivarla a ciegas es frágil. Si es
            ``None`` el switch ``-m:`` no se emite y la herramienta resuelve su
            default por registro. La autoridad productiva es la declaración
            EXPLÍCITA del operador (``DYNDLOD_INI_DIR``, resuelta por
            ``PathResolutionService.get_dyndolod_ini_dir``): el doc oficial de
            DynDOLOD prohíbe apuntar a carpetas de perfiles de MO2 (*"Do not link
            to files or folders in mod manager profiles"*), así que la carpeta
            del perfil activo NO es una fuente admisible aunque exista.
        plugins_file: Ruta a ``plugins.txt``. Idem: sin default derivado. El
            camino productivo la cablea desde el **perfil MO2 activo**
            (``<raíz de datos>/profiles/<perfil>/plugins.txt``, la misma
            autoridad que usa el preflight); si no hay instancia MO2 resoluble
            queda ``None`` (modo standalone/direct) y si la instancia existe pero
            el archivo falta, la corrida falla cerrado antes del spawn.
        external_work_root: Raíz de trabajo EXTERNA admitida (P0 de ADR 0011) de
            la que se derivan los subroots exclusivos de cada herramienta. Es el
            ÚNICO origen del ``-o:`` productivo: sin él, DynDOLOD administrado
            queda NO CONFIGURADO y los lanzadores fallan cerrado antes de
            spawnear — no hay fallback a ``<game>/Sky-Claw/DynDOLOD``.
        output_layout: Derivación pura (``family_root``/``texgen_root``/
            ``dyndolod_root``) de ``external_work_root``. Campo derivado en
            ``__post_init__``, no un parámetro del constructor: la derivación
            existe una sola vez, en ``output_targets``.
        fence_ownership: Fence P2.2 que el runner consume justo ANTES de cada
            boundary que muta o spawnea: ``create_subprocess_exec`` (spawn de la
            herramienta) y la copia de ``_package_output_as_mod`` (packaging).
            Es un callable async sin argumentos — el servicio lo cablea a
            ``WorkspaceResuelto.assert_owned()``, que levanta fail-closed si la
            lease de ownership vivo se perdió durante la corrida. ``None``
            significa "runner directo": herramienta de test/rig que NO es el
            boundary productivo administrado (el pipeline de producción siempre
            lo recibe del servicio, que lo deriva del workspace).
        temp_dir: Carpeta temporal (default: ``tempfile.gettempdir()``).
        game_mode: Modo del juego (``"sse"``/``"tes5vr"``). Decisión ÚNICA y
            tipada; si es ``None`` se infiere una vez en ``__post_init__`` por el
            NOMBRE de la carpeta del juego (``Skyrim VR``/``SkyrimVR``). Los
            consumidores (argv y nombre del log) leen el campo, nunca la
            heurística — que vivía duplicada y, buscando ``"VR"`` como substring
            de la ruta entera, volcaba a ``-tes5vr`` cualquier SSE colgado de un
            directorio con esas letras (``CVR``, ``VRamDisk``). Un valor
            explícito fuera del contrato (``None | "sse" | "tes5vr"``) lanza
            ``DynDOLODValidationError`` en ``__post_init__``: la propiedad es
            "``DynDOLODConfig`` nunca existe con un ``game_mode`` inválido", así
            que el argv y la resolución del log comparten la misma autoridad.
        timeout_seconds: Timeout en segundos para la ejecución (default: 4 horas).
            En modo asistido el reloj del proceso cubre la ventana de interacción
            humana (el humano elige preset/worldspaces en la GUI); el default de
            4 h cubre ambos tiempos a propósito.
        heartbeat_interval: Segundos entre logs de heartbeat.
        preset: Nivel de calidad (Low, Medium, High) — metadato de la corrida
            (eventos, journal, preview). NO viaja en el argv: lo elige el humano
            en el asistente de la herramienta.
    """

    game_path: pathlib.Path
    mo2_path: pathlib.Path
    mo2_mods_path: pathlib.Path
    dyndolod_exe: pathlib.Path
    texgen_exe: pathlib.Path | None = None
    data_dir: pathlib.Path | None = None
    ini_dir: pathlib.Path | None = None
    plugins_file: pathlib.Path | None = None
    external_work_root: pathlib.Path | None = None
    output_layout: DynDOLODOutputLayout | None = field(default=None, init=False)
    fence_ownership: Callable[[], Awaitable[None]] | None = None
    temp_dir: pathlib.Path | None = None
    game_mode: Literal["sse", "tes5vr"] | None = None
    timeout_seconds: int = 14400  # 4 horas por defecto
    heartbeat_interval: int = 60  # Segundos entre logs de heartbeat
    preset: str = "Medium"  # Low, Medium, High

    def __post_init__(self) -> None:
        """Resuelve defaults derivables y valida que los paths requeridos existan.

        ``data_dir``/``temp_dir`` tienen default DERIVADO (no pueden ser
        ``default_factory``: dependen de ``game_path``). ``output_layout`` se
        deriva UNA vez de ``external_work_root`` con la función pura de
        ``output_targets`` — nunca del juego, nunca del TOML, nunca de env. Sin
        ``external_work_root`` queda ``None``: eso es "DynDOLOD administrado NO
        CONFIGURADO", no una licencia para inventar un destino legacy.
        ``ini_dir`` y ``plugins_file`` NO se derivan a ciegas: la auto-resolución
        de la herramienta es frágil — en el rig (Documentos redirigida a OneDrive)
        una corrida sin ``-m:`` explícito muere con ``Fatal: Could not find ini``
        (spike 2026-08-05 con TexGen 2.98). Se pasan explícitos cuando el
        operador los configura; si faltan, el switch se omite y el preflight del
        servicio lo advierte.
        """
        object.__setattr__(self, "data_dir", self.data_dir if self.data_dir is not None else self.game_path / "Data")
        object.__setattr__(
            self,
            "output_layout",
            derivar_layout_de_dyndolod(external_work_root=self.external_work_root)
            if self.external_work_root is not None
            else None,
        )
        object.__setattr__(
            self,
            "temp_dir",
            self.temp_dir if self.temp_dir is not None else pathlib.Path(tempfile.gettempdir()),
        )
        # Modo del juego: decisión ÚNICA y tipada. La heurística vivía duplicada
        # en _build_xedit_args y _modo — un fix en uno y no en el otro era el
        # defecto hermano en persona. Acá se resuelve UNA vez; el caller puede
        # pasarlo explícito (Literal, no substring).
        #
        # El default mira el NOMBRE de la carpeta del juego, no el string entero:
        # buscar "VR" como substring en toda la ruta volcaba a -tes5vr cualquier
        # instalación SSE colgada de un directorio con esas letras (C:\VRamDisk\…,
        # …\CVR\…). El modo equivocado no solo cambia el argv: _modo() pasa a
        # buscar el log en *_TES5VR_log.txt, así que el post-check se queda sin
        # su evidencia y degrada a artefacto-solo.
        #
        # Se compara por TOKENS, no por substring, y esta distinción se ganó en
        # tres iteraciones: el substring sobre la ruta entera volcaba a VR un SSE
        # bajo `C:\VRamDisk\`; exigir el nombre canónico `SkyrimVR` hacía lo
        # contrario (una instalación VR real en `Skyrim-VR` o `VR Skyrim` caía a
        # `sse` en silencio); y el substring sobre el NOMBRE seguía casando
        # `Skyrim CVR` o `Skyrim VRamDisk Edition` — el mismo error, más chico
        # (reviews adversariales #441). Partiendo por no-alfanuméricos, `vr` tiene
        # que ser un token ENTERO; `skyrimvr` cubre la forma sin separador. Ante un
        # nombre que no diga ninguna, el operador tiene el override `game_mode`.
        if self.game_mode is None:
            tokens = set(re.split(r"[^a-z0-9]+", self.game_path.name.casefold()))
            es_vr = bool(tokens & {"vr", "skyrimvr"})
            object.__setattr__(self, "game_mode", "tes5vr" if es_vr else "sse")
        elif self.game_mode not in ("sse", "tes5vr"):
            # Runtime, no ``Literal``: el valor entra desde payload/config y los
            # type hints no validan en runtime. Antes, CUALQUIER valor distinto de
            # ``"tes5vr"`` se leía como ``"sse"`` en los dos consumidores (argv y
            # ``_modo()``), así que ``game_mode="banana"`` producía una corrida
            # SSE plausible y silenciosa — ni excepción ni pista en el argv.
            #
            # La frontera es ``__post_init__`` y no ``_build_xedit_args`` porque
            # ``_modo()`` también consume el campo para elegir el log: validar en
            # el builder dejaba que la resolución del log siguiera creyendo un
            # modo que el argv ya no emitía. La propiedad que se sostiene es
            # "``DynDOLODConfig`` nunca existe con un ``game_mode`` inválido".
            #
            # NO se normaliza a propósito: aceptar ``"SSE"`` o ``"tes5vr "``
            # convierte el contrato (``None | "sse" | "tes5vr"``) en una familia
            # de grafías toleradas y el modo del argv deja de estar demostrado.
            raise DynDOLODValidationError(
                "game_mode inválido: el contrato runtime es None | 'sse' | 'tes5vr' "
                f"(sin normalizar case ni whitespace). Recibido: {self.game_mode!r}. "
                "Un valor fuera del contrato no puede degradar a -sse en silencio: el "
                "modo cambia el juego entero, no sólo una ruta."
            )
        if not self.game_path.exists():
            raise ValueError(f"Game path does not exist: {self.game_path}")
        if not self.dyndolod_exe.exists():
            raise DynDOLODNotFoundError(self.dyndolod_exe)
        # #601: la carpeta declarada para `-m:` tiene que contener la INI que el
        # binario REALMENTE va a abrir para el modo efectivo. `is_dir()` —lo único
        # que valida el resolver del path— no distingue una carpeta vacía (o de
        # otro juego) de la correcta: el binario busca `<carpeta>\<wbGameName>.ini`
        # y, si no está, en modo VR cae al directorio del juego —una INI DISTINTA
        # de la declarada— o muere con `Fatal: Could not find ini`.
        #
        # La decisión vive ACÁ y no en `PathResolutionService` a propósito: ese
        # servicio responde "¿este path es un directorio admisible?" y no conoce
        # nombres de INI. Ésta es la única frontera donde `ini_dir` (ya
        # canonicalizado por el resolver) y el `game_mode` EFECTIVO —inferido
        # arriba cuando vino `None`— convergen, y es la misma frontera que valida
        # el `game_mode` y la existencia de `game_path`/`dyndolod_exe`. La
        # propiedad que queda sostenida es la del resto de la clase: la config no
        # existe si lo declarado no es utilizable, así que el fallo es, por
        # construcción, ANTERIOR al runner y a cualquier spawn.
        #
        # `ini_dir is None` NO se toca: sin declaración no hay `-m:` en el argv y
        # la herramienta resuelve su default por registro (comportamiento vigente;
        # #601 valida una declaración explícita incompatible, no obliga a usar
        # `-m:`).
        if self.ini_dir is not None:
            # Un modo sin entrada en la tabla NO hereda el archivo de otro: la
            # búsqueda devuelve ``None`` y acá se falla cerrado.
            esperada = _nombre_ini_primaria(self.game_mode)
            if esperada is None:
                raise DynDOLODValidationError(
                    f"No hay INI primaria declarada para el game mode {self.game_mode!r}: la validación "
                    f"mode-aware de -m: ({self.ini_dir}) no puede inventar el archivo requerido."
                )
            candidata = self.ini_dir / esperada
            if not candidata.is_file():
                raise DynDOLODValidationError(
                    f"El directorio declarado para -m: ({self.ini_dir}) no contiene la INI primaria del "
                    f"game mode {self.game_mode!r}: se esperaba un archivo regular en {candidata}. "
                    f"Con la carpeta declarada, el binario busca ESA INI (o cae a otra ubicación) y la "
                    f"corrida muere con 'Fatal: Could not find ini'. Se falla cerrado antes del spawn: "
                    f"verificá la INI del juego o corregí DYNDLOD_INI_DIR."
                )

    @property
    def ini_primaria_requerida(self) -> pathlib.Path | None:
        """Archivo que el binario abre dentro de ``ini_dir``, o ``None`` sin ``-m:``.

        Vista de SOLO LECTURA de la tabla por modo, para los consumidores que
        revalidan la misma propiedad después de construir la config: el runner se
        cachea (``DynDOLODPipelineService._ensure_runner``) y la INI puede
        desaparecer entre dos corridas de la misma sesión. ``None`` significa "no
        hay ``-m:``": sin declaración no hay archivo que exigir. Un modo sin
        entrada en la tabla también da ``None`` — quien lo consuma debe fallar
        cerrado, no asumir "no requerido".
        """
        if self.ini_dir is None:
            return None
        nombre = _nombre_ini_primaria(self.game_mode)
        return None if nombre is None else self.ini_dir / nombre

    @property
    def texgen_root(self) -> pathlib.Path | None:
        """Subroot EXCLUSIVO de TexGen (``-o:`` de ``run_texgen``), o ``None``.

        Atajo tipado sobre ``output_layout``: evita que cada consumidor haga
        ``output_layout.texgen_root`` con un guard. Nunca es la raíz de familia.
        """
        return self.output_layout.texgen_root if self.output_layout is not None else None

    @property
    def dyndolod_root(self) -> pathlib.Path | None:
        """Subroot EXCLUSIVO de DynDOLOD (``-o:`` de ``run_dyndolod``), o ``None``.

        Hermano del anterior y mismo contrato: raíz de herramienta, jamás familia.
        """
        return self.output_layout.dyndolod_root if self.output_layout is not None else None


@dataclass(frozen=True, slots=True)
class _PostCheck:
    """Veredicto del post-check de una corrida asistida.

    Existe para que TODO el I/O del post-check —leer el log, parsearlo, resolver
    el staging y sondear el artefacto— cruce UNA sola frontera ``to_thread``, y
    para que el llamador async no tenga que tocar el disco para componer su
    resultado.
    """

    output_path: pathlib.Path | None
    artefacto: bool
    errors: list[str]
    warnings: list[str]
    #: ¿La herramienta declaró en su log que TERMINÓ? El gate de artefacto prueba
    #: que la salida requerida existe, no que la corrida haya llegado al final:
    #: una GUI cerrada a mitad deja el árbol tocado y el trabajo incompleto.
    completo: bool = False
    #: Lo que aborta la corrida, ya separado del ruido de dominio. Es ESTO lo que
    #: gatea el veredicto, no `errors` — que además lleva los diagnósticos que el
    #: post-check redacta para el operador (log ausente, staging no sondeable).
    terminales: list[str] = field(default_factory=list)
    #: Rutas que el binario declaró en la ventana de ESTA corrida (Findings 4 y 5
    #: de #592), o ``None`` cuando no hay ventana atribuible. Se expone para que
    #: el diagnóstico de artefacto ausente pueda nombrar una ruta observada sin
    #: volver a leer el log, para que los consumidores reciban las advertencias
    #: estructuradas y para que los tests puedan anclarla.
    #:
    #: NO es "evidencia sin consecuencia": el desvío de ``-d:`` es fail-closed y
    #: viaja por :attr:`procedencia_de_datos_es_confiable`. El desvío de ``-o:`` sí
    #: queda advisory —el artefacto físico sigue siendo la autoridad del destino—
    #: y sale por ``warnings``.
    evidencia_rutas: EvidenciaDeRutas | None = None

    @property
    def procedencia_de_datos_es_confiable(self) -> bool:
        """¿La evidencia de ESTA corrida autoriza aceptar el resultado por procedencia?

        ``False`` sólo ante una contradicción AFIRMATIVA: el binario declaró un
        ``-d:`` distinto del configurado (``DIFIERE``). ``None`` (sin ventana
        atribuible), ``AUSENTE`` (la corrida no emitió la línea) e
        ``INDETERMINADO`` (evidencia ambigua, o config sin ``data_dir``) NO
        bloquean: convertir UNKNOWN en fallo sería un falso rechazo sobre un
        binario que no emite el formato.

        Vive acá —y no dentro de cada lanzador— porque es UNA política compartida
        por las dos herramientas: escrita dos veces, el cambio en una dejaría a la
        otra aceptando un resultado con procedencia incorrecta. Es la frontera que
        los dos predicados de éxito consultan.
        """
        return self.evidencia_rutas is None or not self.evidencia_rutas.datos_desviados()


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    """Result of a single tool execution (TexGen or DynDOLOD).

    Attributes:
        success: True si la ejecución fue exitosa.
        tool_name: Nombre de la herramienta ejecutada.
        return_code: Código de retorno del proceso.
        stdout: Salida estándar capturada.
        stderr: Salida de error capturada.
        output_path: Path al directorio de salida generado.
        errors: Lista de errores detectados en la salida.
        warnings: Lista de warnings detectados en la salida.
        duration_seconds: Duración de la ejecución en segundos.
    """

    success: bool
    tool_name: str
    return_code: int
    stdout: str
    stderr: str
    output_path: pathlib.Path | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    duration_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class DynDOLODPipelineResult:
    """Complete result of TexGen + DynDOLOD pipeline.

    Attributes:
        success: True si todo el pipeline fue exitoso.
        texgen_result: Resultado de la ejecución de TexGen.
        dyndolod_result: Resultado de la ejecución de DynDOLOD.
        texgen_mod_path: Path al mod empaquetado de TexGen.
        dyndolod_mod_path: Path al mod empaquetado de DynDOLOD.
        errors: Lista de errores acumulados del pipeline.
        needs_deployment: el corte NO fue un fallo de herramienta — TexGen corrió,
            su mod se empaquetó y lo único que falta es una acción humana de
            HANDOFF que completa la entrega del artifact según el backend:
            materializarlo en el ``Data`` físico (standalone) o habilitar el mod
            en el perfil MO2 (brokered). Distingue "esto se rompió" de "esto
            está listo y espera al operador", que es la diferencia entre un rojo
            terminal y uno con continuación. El servicio la usa para decidir qué
            move-aside PRESERVA (review de #493, finding F1) y qué handoff
            durable certifica.
        handoff_action: CUÁL es la acción humana pendiente cuando
            ``needs_deployment`` es True. Es la semántica que el flag solo ya no
            alcanza a nombrar (physical_deployment vs profile_enablement); con
            ``None`` el flag conserva su significado histórico o no hay corte
            accionable.
        texgen_packaging_attempted: sube ANTES de invocar el empaquetado de
            TexGen — la única mutación del artifact FINAL. Es la evidencia que
            el servicio usa para la matriz de fallos del supersede (clases A/B/C).
    """

    success: bool
    texgen_result: ToolExecutionResult | None
    dyndolod_result: ToolExecutionResult | None
    texgen_mod_path: pathlib.Path | None = None
    dyndolod_mod_path: pathlib.Path | None = None
    errors: list[str] = field(default_factory=list)
    needs_deployment: bool = False
    handoff_action: HandoffPendingAction | None = None
    texgen_packaging_attempted: bool = False
    #: Cortes de la corrida DESATENDIDA (valores de ``CodigoDesatendido``), en el
    #: orden en que ocurrieron. Vacío en modo asistido.
    codigos_desatendido: tuple[str, ...] = ()


# =============================================================================
# POLICY DE SPAWN DE DYNDOLOD (PR #567 — Finding P1)
# =============================================================================
#
# Autoridad única y enumerable sobre los prerrequisitos que la etapa TexGen
# debe satisfacer para autorizar el spawn de DynDOLOD cuando run_texgen=True:
#   1. texgen_success: la corrida terminó con éxito contractual.
#   2. attributable_output: TexGen reportó output_path no nulo.
#   3. packaging_success: el empaquetado generó texgen_mod_path.
#   4. visibility_success: la salida está físicamente visible en Data.
#
# Cada regla devuelve None si se cumple, o la causa honesta de bloqueo si no.


class TexGenGateState(NamedTuple):
    """Estado observable de la etapa TexGen evaluado por la policy de spawn."""

    texgen_result: ToolExecutionResult | None
    texgen_mod_path: pathlib.Path | None
    handoff_verificado: bool
    data_dir: pathlib.Path | None
    texgen_mod_name: str
    #: Causa honesta del bloqueo de handoff según el backend que la midió
    #: (veredicto estructurado del gate). ``None`` conserva el mensaje genérico.
    motivo_handoff: str | None = None


def _check_texgen_success(state: TexGenGateState) -> str | None:
    if state.texgen_result is None or not state.texgen_result.success:
        return "TexGen no completó su corrida con éxito"
    return None


def _check_attributable_output(state: TexGenGateState) -> str | None:
    if state.texgen_result is None or state.texgen_result.output_path is None:
        return "TexGen reportó éxito pero no dejó una salida atribuible"
    return None


def _check_packaging_success(state: TexGenGateState) -> str | None:
    if state.texgen_mod_path is None:
        return f"el empaquetado de '{state.texgen_mod_name}' falló"
    return None


def _check_visibility_success(state: TexGenGateState) -> str | None:
    if not state.handoff_verificado:
        if state.motivo_handoff is not None:
            return state.motivo_handoff
        if state.data_dir is None:
            return "no hay Data configurado para verificar el handoff de TexGen"
        return f"la salida de TexGen no es visible en {state.data_dir}"
    return None


DYNDOLOD_TEXGEN_GATE_POLICY: dict[str, Callable[[TexGenGateState], str | None]] = {
    "texgen_success": _check_texgen_success,
    "attributable_output": _check_attributable_output,
    "packaging_success": _check_packaging_success,
    "visibility_success": _check_visibility_success,
}

#: Alias canónico de la policy de spawn para anclas e introspección.
DYNDOLOD_SPAWN_POLICY = DYNDOLOD_TEXGEN_GATE_POLICY


def evaluar_gate_texgen(state: TexGenGateState) -> str | None:
    """Evalúa la policy de prerrequisitos de TexGen para autorizar el spawn de DynDOLOD.

    Retorna la razón de bloqueo si algún prerrequisito no se cumple, o None si
    todos se satisfacen.
    """
    for check in DYNDOLOD_TEXGEN_GATE_POLICY.values():
        motivo = check(state)
        if motivo is not None:
            return motivo
    return None


# =============================================================================
# DYNDOLLOD RUNNER
# =============================================================================


class ReadinessMode(enum.Enum):
    """Elección EXPLÍCITA del modo de readiness; no hay default silencioso.

    ``GATE_UIA_HITL`` no es un valor de este enum: la capacidad cableada es un
    objeto (:class:`CapacidadDeReadinessUIA`), y el constructor exige uno de los
    dos — capacidad o este opt-out — para que ningún call site pueda quedar sin
    gate "porque no pasó nada".

    ``DISABLED_FOR_TEST`` es el opt-out para tests, rigs y el preview
    estrictamente plan-only. NO corre el protocolo, y el post-check de
    artefactos/log sigue siendo la autoridad de la corrida. Está prohibido en
    caminos productivos capaces de spawnear TexGen/DynDOLOD. El censo de wiring
    (``tests/test_dyndolod_t5v21_wiring.py``) ancla la excepción explícita del
    preview a ``execute(..., dry_run=True)``: un camino de spawn que lo pase
    rompe el test en vez de salir sin gate.
    """

    DISABLED_FOR_TEST = "disabled_for_test"


@dataclass(frozen=True)
class HerramientaAprobada:
    """Lo que el operador aprobó para UNA herramienta de una corrida desatendida."""

    contrato: ContratoDeUIHerramienta
    ruta_preset: pathlib.Path
    huella_preset: str


@dataclass
class InteraccionDeCorrida:
    """El modo de ESTA corrida y, si es desatendida, lo aprobado por herramienta.

    Viaja EXPLÍCITO de ``run_full_pipeline`` a los dos lanzadores y de ahí a
    ``_execute_process`` (ancla: ``test_todo_spawn_recibe_la_interaccion_de_la_corrida``).
    ``codigos`` acumula los cortes desatendidos de la corrida para el resultado:
    por eso NO es frozen (un frozen con una lista que se muta mentiría su contrato).
    """

    modo: ModoDeInteraccion
    aprobadas: Mapping[str, HerramientaAprobada] = field(default_factory=dict)
    codigos: list[CodigoDesatendido] = field(default_factory=list)


@dataclass(frozen=True)
class PreparacionDeSpawnDesatendido:
    """El contrato verificado y el snapshot durable del preset, tomados JUSTO antes del spawn."""

    interaccion: InteraccionDeCorrida
    aprobada: HerramientaAprobada
    registro: RegistroDePreset


def _sha256_de_archivo(ruta: pathlib.Path) -> str:
    """SHA-256 del ejecutable que se va a lanzar (la clave del contrato de build)."""
    digest = hashlib.sha256()
    with ruta.open("rb") as archivo:
        for bloque in iter(lambda: archivo.read(1024 * 1024), b""):
            digest.update(bloque)
    return digest.hexdigest()


#: Instrucciones al operador por modo: el evento ``pipeline.dyndolod.started`` y
#: el resultado del servicio las publican, y un consumidor no tiene que adivinar.
INSTRUCCIONES_POR_MODO: Mapping[ModoDeInteraccion, str] = MappingProxyType(
    {
        ModoDeInteraccion.ASISTIDO: (
            "La etapa 9 es asistida: seleccioná el preset y los worldspaces en la "
            "ventana de TexGen/DynDOLOD y completá el asistente; el pipeline espera."
        ),
        ModoDeInteraccion.DESATENDIDO: (
            "La etapa 9 es desatendida: Sky-Claw opera las ventanas de TexGen/DynDOLOD por "
            "UI Automation con la configuración de sus presets. No interactúes con ellas; "
            "las aprobaciones llegan por el canal remoto."
        ),
    }
)


class DynDOLODProcess(Protocol):
    """Proceso mínimo que consume el lifecycle de DynDOLOD.

    La identidad del proceso (PID/returncode) y el teardown son abstractos. El
    runner no distingue si el PID nació en ``create_subprocess_exec`` o dentro
    del worker USVFS; sólo ejecuta readiness, espera y deadline sobre este puerto.
    ``stdout``/``stderr`` son opcionales: el backend brokered ya capturó esos
    streams de forma bounded dentro del worker.
    """

    @property
    def pid(self) -> int: ...

    @property
    def returncode(self) -> int | None: ...

    @property
    def stdout(self) -> Any | None: ...

    @property
    def stderr(self) -> Any | None: ...

    def assign_job(self) -> int | None: ...

    def kill(self) -> None: ...

    async def wait(self) -> int: ...

    async def terminate(self) -> None: ...

    async def captured_output(self) -> tuple[str, str] | None: ...


#: Namespace de ``Data`` que el backend de spawn REALMENTE consumirá en la
#: corrida (PR-586F). La pregunta no es "¿hay un broker configurado?" sino
#: "¿el proceso que va a ejecutar ESTA corrida lee el ``Data`` físico?":
#:
#: * ``"physical"`` — standalone histórico: el tool abre ``<game>/Data`` del
#:   disco. Los gates que miden ``Data`` físico (U-01, handoff standalone)
#:   significan exactamente lo que dicen.
#: * ``"virtual_usvfs"`` — brokered MO2/USVFS: el tool lee el overlay del
#:   perfil. Medir el ``Data`` físico ahí es un ROJO FALSO (los mods viven en
#:   ``mods/`` y jamás se materializan a disco); la visibilidad se demuestra
#:   con el contrato VFS específico del backend.
DataVisibilityDomain = Literal["physical", "virtual_usvfs"]

#: Únicos dominios admitidos. Cualquier otro valor —capacidad ausente, un mock
#: fabricando atributos, un dominio inventado— es INDETERMINADO.
_DOMINIOS_DE_VISIBILIDAD: frozenset[str] = frozenset({"physical", "virtual_usvfs"})


def resolve_data_visibility_domain(spawn_strategy: DynDOLODSpawnStrategy | None) -> DataVisibilityDomain:
    """Resuelve el namespace que el backend de *spawn_strategy* consumirá.

    ``None`` conserva el default histórico standalone — ``"physical"`` — y con
    él U-01 activo (backwards compatibility). Una strategy inyectada DEBE
    declarar la capability ``data_visibility_domain`` con un valor conocido;
    lo indeterminado lanza :class:`DataVisibilityDomainError` (fail-closed):
    desconocido nunca desactiva el gate físico ni se asume brokered.

    La validación es por VALOR, no por clase: el servicio jamás pregunta
    ``isinstance`` (prohibido por la arquitectura del runner) y un
    ``MagicMock`` —que fabrica cualquier atributo— fabrica un valor que no es
    un dominio conocido y falla cerrado en vez de producir un falso virtual.
    Un wrapper/decorator delega la propiedad por el contrato normal y resuelve
    igual que la strategy real.
    """
    if spawn_strategy is None:
        return "physical"
    dominio = getattr(spawn_strategy, "data_visibility_domain", None)
    if dominio == "physical":
        return "physical"
    if dominio == "virtual_usvfs":
        return "virtual_usvfs"
    raise DataVisibilityDomainError(
        f"la strategy de spawn {type(spawn_strategy).__name__} no declara una capability "
        "data_visibility_domain válida ('physical' | 'virtual_usvfs'): sin el namespace que "
        "consumirá el backend no se puede decidir si la medición física de visibilidad (U-01) "
        "aplica. Lo indeterminado falla cerrado: declará la capability en el contrato del strategy."
    )


def normalize_dyndolod_spawn_strategy(
    spawn_strategy: DynDOLODSpawnStrategy | None,
) -> DynDOLODSpawnStrategy:
    """Devuelve la strategy EFECTIVA sin interpretar truthiness.

    None es el único valor que significa usar standalone. Un wrapper o
    strategy válida puede implementar __bool__/__len__ y resultar falsey;
    tratarla con `or` cambiaría silenciosamente el backend después de haber
    resuelto su data_visibility_domain. La identidad del objeto efectivo se
    preserva para que servicio, runner y preflight describan la misma ejecución.
    """
    if spawn_strategy is None:
        return StandaloneDynDOLODSpawnStrategy()
    return spawn_strategy


@dataclass(frozen=True, slots=True)
class PreflightDeBackend:
    """Veredicto de «¿este backend puede servir una corrida AHORA?» (B-3 / H-6).

    ``listo=False`` siempre trae un ``motivo`` legible por el operador: quien recibe el corte
    tiene que poder leer POR QUÉ no hay backend (bridge sin conectar, bundle viejo, barrera de
    contención puesta) sin ir a buscarlo a un log. Se construye con :meth:`ok` y
    :meth:`bloqueado`.
    """

    listo: bool
    motivo: str = ""

    @classmethod
    def ok(cls) -> PreflightDeBackend:
        return cls(listo=True)

    @classmethod
    def bloqueado(cls, motivo: str) -> PreflightDeBackend:
        if not motivo.strip():
            raise ValueError("un backend no listo tiene que decir por qué: el motivo no puede ser vacío")
        return cls(listo=False, motivo=motivo)


async def preflight_del_backend(spawn_strategy: object) -> PreflightDeBackend:
    """La ÚNICA pieza que le pregunta a una strategy si su backend está listo. Fail-closed.

    Toda pregunta al operador anterior al ``spawn`` (la aprobación remota de la configuración
    del runner, el guard de etapas previas de la GUI asistida y el del agente remoto) pasa por
    acá antes de preguntar: aprobar una corrida que el backend no puede arrancar es aprobar
    nada. El fail-closed vive en UNA pieza —en vez de repartirlo en tres sitios, que es como
    nace el defecto del hermano que quedó sin el chequeo— y cubre tres casos:

    * la strategy no declara la capability ⇒ no listo (no se adivina el backend);
    * devuelve algo que no es un :class:`PreflightDeBackend` ⇒ no listo;
    * la capability lanza ⇒ no listo, con el error en el motivo.

    ``asyncio.CancelledError`` NO se traga: cancelar la corrida tiene que seguir cancelándola.

    **Log once (SOP §5 regla 5):** el registro de la excepción es el DIAGNÓSTICO (lleva la traza local que no
    viaja al operador) y por eso no lleva ``pipeline_stage``; el que cuenta como registro de la etapa es el del
    corte, que decide el desenlace en cada sitio. Etiquetar los dos contaría dos veces el mismo intento.
    """
    nombre = type(spawn_strategy).__name__
    preflight = getattr(spawn_strategy, "preflight_backend", None)
    if preflight is None:
        return PreflightDeBackend.bloqueado(
            f"el backend de spawn {nombre} no expone la capability preflight_backend: "
            "sin poder probar que el backend está listo no se le pregunta nada al operador"
        )
    try:
        veredicto = await preflight()
    except Exception as exc:  # noqa: BLE001 -- frontera: cualquier fallo del backend es "no listo", nunca "seguir"
        logger.warning(
            "preflight del backend %s falló: %s",
            nombre,
            exc,
            extra={"operation_type": "dyndolod_preflight_backend_fallo", "tx_id": _tx_id()},
            exc_info=True,
        )
        # El motivo viaja al operador (Telegram / GUI): una excepción inesperada puede traer rutas locales o detalles
        # internos, así que acá va SOLO el tipo; la traza completa quedó en el log de arriba (mismo criterio que B-1).
        # Los motivos pensados para el operador (el ``VfsBrokerError`` del broker) los devuelve la strategy tal cual.
        return PreflightDeBackend.bloqueado(
            f"el preflight del backend {nombre} falló ({type(exc).__name__}); revisá el log de Sky-Claw"
        )
    if not isinstance(veredicto, PreflightDeBackend):
        return PreflightDeBackend.bloqueado(
            f"el preflight del backend {nombre} devolvió {type(veredicto).__name__} y no un PreflightDeBackend"
        )
    return veredicto


class DynDOLODSpawnStrategy(Protocol):
    """Única frontera de backend; el resto del runner es backend-agnóstico.

    Cuatro capabilities, una por pregunta distinta:

    * ``spawn`` — cómo nace el proceso (subprocess local vs sesión USVFS).
    * ``verify_texgen_handoff`` — en qué namespace debe demostrarse la
      visibilidad del TexGen Output antes de autorizar el spawn de DynDOLOD.
      Standalone responde sobre el ``Data`` físico; brokered sobre el perfil
      MO2 + USVFS. La invariante NO cambia — sin handoff demostrado no hay
      spawn—; cambia el dominio donde la verdad existe.
    * ``data_visibility_domain`` — qué namespace leerá ESTA corrida
      (:data:`DataVisibilityDomain`). Es la precondición de todo gate que mida
      ``Data`` físico (el sensor de visibilidad de mods U-01 del preflight):
      sólo es semánticamente válido cuando el proceso consume ese ``Data``.
      Resuelta por :func:`resolve_data_visibility_domain` — ``None`` (sin
      strategy) conserva ``"physical"``; lo indeterminado falla cerrado.
    * ``preflight_backend`` — ¿puede el backend servir una corrida AHORA? (B-3).
      Lo consulta :func:`preflight_del_backend` justo antes de CUALQUIER pregunta al
      operador previa al ``spawn``: standalone responde listo sin esperar a nadie;
      brokered espera (plazo corto) a que el bridge de MO2 esté conectado y con un
      bundle que el host acepta. Es una pregunta barata y SIN efectos: no abre sesiones
      ni lanza jobs.

    **Binding gate→spawn (anti-TOCTOU):** cuando el gate aprobó, ``spawn``
    recibe por parámetro explícito el ``TexGenHandoffApproval`` —el estado
    exacto aprobado— y DEBE revalidarlo completo, fail-closed
    (``HandoffDriftError``), antes de abrir el proceso: el estado puede haber
    cambiado entre la prueba y el spawn, y un challenge reconstruido en el
    spawn certificaría el estado NUEVO, no el aprobado. ``handoff=None`` es
    exclusivamente el camino legacy sin artifact gateado ("DynDOLOD solo"):
    no hay estado aprobado que revalidar.

    Un objeto que implemente sólo ``spawn`` NO es una strategy admisible: el
    runner exige la capability explícita en el gate y falla cerrado si no está
    (ver :func:`DynDOLODRunner._verificar_handoff_de_texgen`). El runner jamás
    pregunta ``isinstance`` ni adivina el backend.
    """

    async def spawn(
        self,
        *,
        executable: pathlib.Path,
        args: list[str],
        tool_name: str,
        cwd: pathlib.Path,
        timeout: float,
        handoff: TexGenHandoffApproval | None = None,
    ) -> DynDOLODProcess: ...

    async def verify_texgen_handoff(self, request: TexGenHandoffRequest) -> TexGenHandoffResult: ...

    async def preflight_backend(self) -> PreflightDeBackend: ...

    @property
    def data_visibility_domain(self) -> DataVisibilityDomain: ...


class _StandaloneDynDOLODProcess:
    """Adaptador del subprocess histórico al puerto de DynDOLODProcess."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self._process = process

    @property
    def backend_managed(self) -> bool:
        return False

    @property
    def pid(self) -> int:
        return self._process.pid

    @property
    def returncode(self) -> int | None:
        return self._process.returncode

    @property
    def stdout(self) -> Any | None:
        return self._process.stdout

    @property
    def stderr(self) -> Any | None:
        return self._process.stderr

    def assign_job(self) -> int | None:
        return assign_kill_on_close_job(self.pid)

    def kill(self) -> None:
        self._process.kill()

    async def wait(self) -> int:
        return await self._process.wait()

    async def terminate(self) -> None:
        await kill_and_reap(self._process)

    async def captured_output(self) -> tuple[str, str] | None:
        return None


class StandaloneDynDOLODSpawnStrategy:
    """Backend local: conserva cwd, CREATE_NO_WINDOW y ``create_subprocess_exec``.

    Su gate de handoff es EL físico histórico: la primitive
    ``verificar_visibilidad_de_texgen``, completa sobre el árbol y byte a byte
    contra el ``-d:<Data>`` que DynDOLOD va a abrir. Se invoca como nombre de
    módulo —no como referencia capturada— para que el monkeypatch de los tests
    de provenance siga interceptándola.

    ``data_visibility_domain`` es ``"physical"``: este backend abre el
    ``<game>/Data`` del disco, así que los gates que miden ``Data`` físico
    (U-01 incluido) significan exactamente lo que dicen.
    """

    @property
    def data_visibility_domain(self) -> DataVisibilityDomain:
        return "physical"

    async def preflight_backend(self) -> PreflightDeBackend:
        """El backend local no depende de ningún servicio externo: nada que esperar."""
        return PreflightDeBackend.ok()

    async def spawn(
        self,
        *,
        executable: pathlib.Path,
        args: list[str],
        tool_name: str,
        cwd: pathlib.Path,
        timeout: float,
        handoff: TexGenHandoffApproval | None = None,
    ) -> DynDOLODProcess:
        del tool_name, timeout
        if handoff is not None:
            # Revalidación del approval en el BOUNDARY del spawn (anti-TOCTOU):
            # el estado pudo cambiar entre la prueba de visibilidad y acá.
            # Fail-closed: identidad del árbol autorizado + visibilidad byte-exact
            # completa, ambas contra el estado ACTUAL.
            await self._revalidar_handoff(handoff)
        kwargs: dict[str, Any] = {
            "cwd": cwd,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        process = await asyncio.create_subprocess_exec(str(executable), *args, **kwargs)
        return _StandaloneDynDOLODProcess(process)

    @staticmethod
    async def _revalidar_handoff(handoff: TexGenHandoffApproval) -> None:
        try:
            observado = await asyncio.to_thread(digest_arbol, handoff.artifact_root)
        except OSError as e:
            raise HandoffDriftError(
                f"no se pudo re-identificar el artifact '{handoff.artifact_root}' en el boundary del "
                f"spawn ({e}): el estado aprobado es indeterminado, no se lanza DynDOLOD"
            ) from e
        if (observado.digest, observado.files, observado.bytes) != (
            handoff.artifact.digest,
            handoff.artifact.files,
            handoff.artifact.bytes,
        ):
            raise HandoffDriftError(
                f"el artifact '{handoff.artifact_root}' cambió después de la aprobación del handoff "
                f"(aprobado: {handoff.artifact.files} archivo(s)/{handoff.artifact.bytes} byte(s); "
                f"actual: {observado.files} archivo(s)/{observado.bytes} byte(s)): no se lanza "
                "DynDOLOD sobre bytes que no se aprobaron"
            )
        try:
            await asyncio.to_thread(
                verificar_visibilidad_de_texgen,
                staging=handoff.artifact_root,
                data_dir=handoff.data_dir,
            )
        except TexGenVisibilityError as e:
            raise HandoffDriftError(
                f"la visibilidad física aprobada ya no se sostiene en el boundary del spawn: {e}"
            ) from e

    async def verify_texgen_handoff(self, request: TexGenHandoffRequest) -> TexGenHandoffResult:
        """Visibilidad física: TODO el staging idéntico bajo ``Data``, o bloqueo.

        Cualquier fallo del validador —ausente, parcial, bytes distintos, árbol
        ilegible— conserva la semántica histórica: es el corte "falta
        materializar" que el operador completa desplegando el árbol de mods en
        el ``Data`` físico (``docs/operations/deployment_standalone_usvfs.md``).
        """
        try:
            await asyncio.to_thread(
                verificar_visibilidad_de_texgen,
                staging=request.staging,
                data_dir=request.data_dir,
            )
            identidad = await asyncio.to_thread(digest_arbol, request.staging)
        except TexGenVisibilityError as e:
            return TexGenHandoffResult.bloqueado(str(e), pending_action="physical_deployment")
        except OSError as e:
            return TexGenHandoffResult.bloqueado(
                f"No se pudo identificar el artifact '{request.staging}' para ligarlo al spawn: {e}. "
                "No se lanza DynDOLOD sobre bytes inverificables."
            )
        return TexGenHandoffResult.aprobado(
            f"visibilidad física confirmada: la salida de TexGen es byte-exact en {request.data_dir}",
            approval=TexGenHandoffApproval(
                mod_name=request.mod_name,
                artifact_root=request.staging,
                artifact=identidad,
                data_dir=request.data_dir,
                profile=request.expected_profile,
            ),
        )


@dataclass(frozen=True, slots=True)
class ProgresoDeHerramienta:
    """Una muestra del avance de TexGen/DynDOLOD, tomada en cada latido (H-11).

    La etapa 9 dura horas y, sin esto, nadie podía distinguir «generando» de «colgado». Son HECHOS, no un
    veredicto: el umbral de «sin actividad» lo juzga quien consume la muestra (un operador, la GUI o el agente).

    ``tool_name`` es la fase vista desde el runner (``TexGen``/``DynDOLOD``). ``log_*`` salen del log de
    ``_ruta_del_log`` y son ``None`` si todavía no existe o no se puede leer; bajo USVFS ese archivo puede
    aparecer en otra capa y quedar siempre ``None`` (no medido en un rig): ``elapsed_seconds`` siempre está.
    """

    tool_name: str
    elapsed_seconds: float
    log_path: str | None = None
    log_bytes: int | None = None
    log_idle_seconds: float | None = None


#: Observador del latido: best-effort, jamás decide el resultado de la corrida.
AvisoDeProgreso = Callable[[ProgresoDeHerramienta], Awaitable[None]]


class DynDOLODRunner:
    """
    Runner asíncrono para TexGen y DynDOLOD con empaquetado automático para MO2.

    DynDOLOD es una herramienta de generación de LODs que crea objetos distantes
    y texturas optimizadas para mejorar la visualización a larga distancia.

    Patrones de salida esperados (bajo el ``external_work_root`` admitido):
    - TexGen: ``DynDOLOD/TexGen/textures/`` - Contiene texturas LOD
    - DynDOLOD: ``DynDOLOD/DynDOLOD/`` - Contiene DynDOLOD.esp y assets

    Usage:
        config = DynDOLODConfig(
            game_path=Path("C:/Games/Skyrim Special Edition"),
            mo2_path=Path("C:/Modding/MO2"),
            mo2_mods_path=Path("C:/Modding/MO2/mods"),
            dyndolod_exe=Path("C:/Modding/DynDOLOD/DynDOLODx64.exe"),
            texgen_exe=Path("C:/Modding/DynDOLOD/TexGenx64.exe"),
        )

        runner = DynDOLODRunner(config)
        result = await runner.run_full_pipeline(preset="Medium")

        if result.success:
            print(f"TexGen mod: {result.texgen_mod_path}")
            print(f"DynDOLOD mod: {result.dyndolod_mod_path}")
    """

    # Patrón regex para el post-check por LOG (los binarios son apps GUI, PE
    # Subsystem 2: no escriben a stdout/stderr; la evidencia real de una corrida
    # vive en ``Logs/{Tool}_{modo}_log.txt``).
    #
    # El `_ERROR_PATTERN` que acompañaba a este quedó sin callers en T2: su
    # trabajo —decidir qué línea del log es un error— lo hace ahora
    # `clasificar_log` con las tres cajas, y un regex de errores colgado en la
    # clase invita a que alguien lo vuelva a cablear en paralelo a la taxonomía.
    # Esa es exactamente la forma "hermano en el mismo archivo" que este repo
    # mide como su defecto dominante, así que se borra en vez de dejarse muerto.
    _WARNING_PATTERN = re.compile(
        r"(?:WARNING|Warning|WARN):\s*(.+?)(?:\n|$)",
        re.IGNORECASE | re.MULTILINE,
    )

    # Contratos físicos de staging. Los nombres de mods MO2 son conceptos
    # independientes y permanecen en *_MOD_NAME.
    TEXGEN_OUTPUT_NAME = "textures"
    DYNDOLLOD_OUTPUT_NAME = "DynDOLOD_Output"
    TEXGEN_MOD_NAME = "TexGen Output"
    DYNDOLLOD_MOD_NAME = "DynDOLOD Output"

    def __init__(
        self,
        config: DynDOLODConfig,
        *,
        readiness: CapacidadDeReadinessUIA | ReadinessMode,
        spawn_strategy: DynDOLODSpawnStrategy | None = None,
        desatendido: CapacidadDesatendidaUIA | None = None,
        on_progress: AvisoDeProgreso | None = None,
        on_fase: AvisoDeFase | None = None,
    ) -> None:
        """
        Inicializa el runner de DynDOLOD.

        Args:
            config: Configuración con paths y timeouts.
            readiness: Capacidad del protocolo UIA + HITL (T5-v2), o el opt-out
                explícito ``ReadinessMode.DISABLED_FOR_TEST`` (tests/rig: NO
                corre el protocolo). NO tiene default a propósito: ``None`` ya
                no significa "sin gate" en ningún camino — un call site nuevo
                elige, y el censo de wiring exige que los productivos elijan la
                capacidad. El post-check (artefacto, log, born-empty) sigue
                siendo la autoridad de la corrida en los dos modos.
        """
        self._config = config
        # H-11: quién recibe la muestra de cada latido. ``None`` = nadie (tests, uso directo): el latido sigue
        # solo escribiendo al logger, como siempre.
        self._on_progress = on_progress
        # #997: quién recibe la fase del modo asistido (qué espera Sky-Claw ahora) y el corte con su código tipado.
        # ``None`` = nadie (tests, uso directo). Best-effort como el latido: nunca decide la corrida.
        self._on_fase = on_fase
        self._medicion_de_progreso = _MedicionUnicaEnVuelo()
        # Guard de runtime además del tipo: el runner corre con mypy exento, así
        # que un caller sin anotaciones podría pasar ``None`` — y ese ``None``
        # volvería a ser el default silencioso que este constructor eliminó. La
        # elección es explícita o no hay runner.
        if not isinstance(readiness, (CapacidadDeReadinessUIA, ReadinessMode)):
            raise ValueError(
                "readiness es obligatorio y explícito: pasá la CapacidadDeReadinessUIA del composition "
                f"root o ReadinessMode.DISABLED_FOR_TEST (tests/rig); llegó {type(readiness).__name__}"
            )
        self._readiness = readiness
        # #661: capacidad del modo DESATENDIDO. Su ausencia NO es un permiso: una
        # corrida que lo pide sin capacidad falla con
        # UNATTENDED_CAPABILITY_UNAVAILABLE, y el modo asistido no cambia.
        self._desatendido = desatendido
        self._guarda_de_presets = (
            GuardaDePresets(desatendido.directorio_de_presets)
            if desatendido is not None and desatendido.directorio_de_presets is not None
            else None
        )
        # La selección de backend ocurre una sola vez en el seam de composición.
        # Un broker configurado no puede caer silenciosamente a este default:
        # callers brokered inyectan su strategy explícita.
        self._spawn_strategy = normalize_dyndolod_spawn_strategy(spawn_strategy)
        logger.info(
            "DynDOLODRunner inicializado: dyndolod_exe=%s, texgen_exe=%s, timeout=%ds, readiness_uia=%s, spawn=%s",
            config.dyndolod_exe,
            config.texgen_exe or "N/A",
            config.timeout_seconds,
            "cableada" if isinstance(readiness, CapacidadDeReadinessUIA) else readiness.value,
            type(self._spawn_strategy).__name__,
        )

    def _resultado_no_configurado(self, tool_name: str) -> ToolExecutionResult:
        """Fallo cerrado sin spawn: DynDOLOD administrado NO CONFIGURADO.

        Ocurre cuando el caller no inyectó ``external_work_root``: no hay
        subroot exclusivo del que derivar el ``-o:``. NO se inventa un destino
        legacy — el flujo administrado queda honestamente no configurado y el
        incidente lleva la etapa. Nunca se toca el proceso.
        """
        logger.error(
            f"{tool_name} no está configurado: falta el external_work_root del que derivar su -o:",
            extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
        )
        return ToolExecutionResult(
            success=False,
            tool_name=tool_name,
            return_code=-1,
            stdout="",
            stderr="DynDOLOD managed output not configured (external_work_root missing)",
            errors=["DynDOLOD administrado no configurado: no hay external_work_root para derivar el -o:"],
        )

    async def run_texgen(
        self,
        extra_args: list[str] | None = None,
        *,
        interaccion: InteraccionDeCorrida | None = None,
    ) -> ToolExecutionResult:
        """
        Ejecuta TexGen (etapa 9, asistida).

        CLI verificado (línea de comandos): TexGenx64.exe -sse -o:"…" -d:"…"
        [-m:"…"] [-p:"…"] -t:"…". Las comillas son de la LÍNEA; en el argv que
        construye :meth:`_build_xedit_args` no van (ver :meth:`_switch_de_ruta`).
        La herramienta es una app GUI (PE Subsystem 2): no escribe a stdout; el
        éxito se decide por exit code + artefacto + log (ver post-check).

        Args:
            extra_args: Argumentos adicionales de línea de comandos.

        Returns:
            ToolExecutionResult con el resultado de la ejecución.

        Raises:
            DynDOLODNotFoundError: Si el ejecutable de TexGen no existe.
            DynDOLODTimeoutError: Si excede el timeout.
            DynDOLODValidationError: Si ``extra_args`` no cumple el contrato
                (ver :meth:`_extra_args_admisibles`). Se lanza ANTES de tocar el
                proceso; ``run_full_pipeline`` la atrapa como
                ``DynDOLODExecutionError`` y la reporta como corrida fallida.
        """
        if self._config.texgen_exe is None:
            # Sin registro, este camino era un fallo MUDO de la etapa 9: devuelve
            # un resultado fallido y `run_full_pipeline` computa success=False
            # (pidió TexGen y TexGen no anduvo), pero el único log del incidente
            # terminaba siendo el agregado del final del pipeline. Es alcanzable
            # de verdad — un rig sin TEXGEN_EXE configurado y el default
            # `run_texgen=True`— y es lo que hacía falsa la premisa de la exención
            # de ese registro agregado ("nunca es la única señal del incidente").
            logger.error(
                "TexGen (stage 9) no está configurado: no se puede ejecutar la etapa asistida",
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
            )
            return ToolExecutionResult(
                success=False,
                tool_name="TexGen",
                return_code=-1,
                stdout="",
                stderr="TexGen executable not configured",
                errors=["TexGen executable path not provided in configuration"],
            )

        logger.info("Iniciando TexGen para generación de texturas LOD")

        if self._config.output_layout is None:
            return self._resultado_no_configurado("TexGen")

        args = self._build_xedit_args(extra_args, herramienta=HerramientaDynDOLOD.TEXGEN)

        # El log se firma ANTES de lanzar: el marcador de completitud sólo vale si
        # lo escribió ESTA corrida (ver `_firma_del_log`). El artefacto no lleva
        # firma previa desde PR-3: el subroot exclusivo nace vacío por contrato del
        # servicio, así que su contenido ya es de esta corrida.
        firma_log_previa = await asyncio.to_thread(self._firma_del_log, "TexGen")

        try:
            execution_cwd = pathlib.Path.cwd()
            stdout, stderr, return_code, duration = await self._execute_process(
                executable=self._config.texgen_exe,
                args=args,
                tool_name="TexGen",
                cwd=execution_cwd,
                interaccion=interaccion,
            )
        except DynDOLODExecutionError:
            raise
        except (TimeoutError, OSError, RuntimeError) as e:
            logger.exception(
                "Error inesperado ejecutando TexGen: %s",
                e,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
            )
            return ToolExecutionResult(
                success=False,
                tool_name="TexGen",
                return_code=-1,
                stdout="",
                stderr=str(e),
                errors=[str(e)],
            )

        post = await asyncio.to_thread(self._post_check, "TexGen", firma_log_previa)
        errors, warnings, output_path = post.errors, post.warnings, post.output_path
        # Cinco conjuntos, y ninguno es redundante: el exit code no alcanza en una
        # app GUI, el artefacto prueba que la salida requerida existe en su subroot
        # exclusivo (born-empty por el servicio, así que es de esta corrida), el
        # marcador prueba que la herramienta LLEGÓ AL FINAL, la ausencia de
        # terminales prueba que no abortó, y `procedencia_de_datos_es_confiable`
        # prueba que el binario NO declaró haber leído otro `-d:` — el artefacto
        # acredita el destino y la forma de la salida, no el árbol de datos del que
        # salió. Gatear por `not errors` —lo anterior— rechazaba todo éxito real: el
        # rig midió 121 líneas `Error:` en una corrida buena. Ver `clasificar_log`.
        # Idéntica a la de `run_dyndolod` a propósito.
        success = (
            return_code == 0
            and post.artefacto
            and post.completo
            and not post.terminales
            and post.procedencia_de_datos_es_confiable
        )

        result = ToolExecutionResult(
            success=success,
            tool_name="TexGen",
            return_code=return_code,
            stdout=stdout,
            stderr=stderr,
            output_path=output_path,
            errors=errors,
            warnings=warnings,
            duration_seconds=duration,
        )

        if result.success:
            logger.info(
                "TexGen completado exitosamente en %.1fs: %s",
                duration,
                output_path,
            )
        else:
            # `subprocess_error_extra` es la forma canónica del repo para un fallo
            # de subproceso (misma que `loot/cli.py` y `xedit/runner.py`), y lo
            # que justifica que la etapa la emita el RUNNER y no solo el servicio:
            # el exit code y la evidencia terminal viven acá, y el handler del
            # servicio nunca los reconstruye — solo ve el mensaje agregado.
            # `stderr` llega vacío casi siempre y está bien: estos binarios son
            # apps GUI (PE Subsystem 2) que no escriben a stderr, y esa ausencia
            # es en sí misma parte de la evidencia. La causa real va en el mensaje,
            # parseada del log de la herramienta por el post-check.
            logger.error(
                "TexGen falló (code %d): %s",
                return_code,
                "; ".join(errors) if errors else "Unknown error",
                extra=subprocess_error_extra(
                    operation="run_texgen",
                    tool="TexGen",
                    exit_code=return_code,
                    stderr=stderr,
                    pipeline_stage=_ETAPA_DYNDOLOD,
                    tx_id=_tx_id(),
                ),
            )

        return result

    async def run_dyndolod(
        self,
        preset: str = "Medium",
        extra_args: list[str] | None = None,
        *,
        handoff: TexGenHandoffApproval | None = None,
        interaccion: InteraccionDeCorrida | None = None,
    ) -> ToolExecutionResult:
        """
        Ejecuta DynDOLOD (etapa 9, asistida o desatendida según ``interaccion``).

        CLI verificado (línea de comandos): DynDOLODx64.exe -sse -o:"…" -d:"…"
        [-m:"…"] [-p:"…"] -t:"…". Las comillas son de la LÍNEA; en el argv que
        construye :meth:`_build_xedit_args` no van (ver :meth:`_switch_de_ruta`).
        La herramienta es una app GUI (PE Subsystem 2): no escribe a stdout; el
        éxito se decide por exit code + artefacto + log (ver post-check).

        Args:
            preset: Nivel de calidad (Low, Medium, High) — METADATO de la corrida
                (viaja por eventos, journal y preview). NO va en el argv: el
                preset lo elige el humano en el asistente GUI.
            extra_args: Argumentos adicionales de línea de comandos.
            handoff: el ``TexGenHandoffApproval`` que el gate aprobó, threadado
                hasta el spawn para su revalidación en el boundary (anti-TOCTOU).
                ``None`` es exclusivamente el camino legacy sin artifact gateado.

        Returns:
            ToolExecutionResult con el resultado de la ejecución.

        Raises:
            DynDOLODNotFoundError: Si el ejecutable no existe.
            DynDOLODTimeoutError: Si excede el timeout.
            DynDOLODValidationError: Si ``extra_args`` no cumple el contrato
                (ver :meth:`_extra_args_admisibles`). Se lanza ANTES de tocar el
                proceso; ``run_full_pipeline`` la atrapa como
                ``DynDOLODExecutionError`` y la reporta como corrida fallida.
        """
        logger.info("Iniciando DynDOLOD con preset: %s", preset)

        if self._config.output_layout is None:
            return self._resultado_no_configurado("DynDOLOD")

        args = self._build_xedit_args(extra_args, herramienta=HerramientaDynDOLOD.DYNDOLOD)

        # Ver run_texgen: el log se firma antes de lanzar; el artefacto no, porque
        # el born-empty del subroot exclusivo da la atribución física.
        firma_log_previa = await asyncio.to_thread(self._firma_del_log, "DynDOLOD")

        try:
            execution_cwd = pathlib.Path.cwd()
            stdout, stderr, return_code, duration = await self._execute_process(
                executable=self._config.dyndolod_exe,
                args=args,
                tool_name="DynDOLOD",
                cwd=execution_cwd,
                handoff=handoff,
                interaccion=interaccion,
            )
        except DynDOLODExecutionError:
            raise
        except (TimeoutError, OSError, RuntimeError) as e:
            logger.exception(
                "Error inesperado ejecutando DynDOLOD: %s",
                e,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
            )
            return ToolExecutionResult(
                success=False,
                tool_name="DynDOLOD",
                return_code=-1,
                stdout="",
                stderr=str(e),
                errors=[str(e)],
            )

        post = await asyncio.to_thread(self._post_check, "DynDOLOD", firma_log_previa)
        errors, warnings, output_path = post.errors, post.warnings, post.output_path
        # Ver `run_texgen`: misma fórmula, palabra por palabra. Que las dos sean
        # literalmente iguales es el punto — los marcadores de completitud SÍ
        # difieren por herramienta (`MARCADORES_DE_COMPLETITUD`), y ahí es donde
        # el hermano se escapa si uno de los dos lanzadores no consulta el suyo.
        # `procedencia_de_datos_es_confiable` es el conjunct que impide que un
        # resultado generado sobre otro `-d:` llegue al empaquetado: el pipeline
        # sólo empaqueta dentro de `if dyndolod_result.success`.
        success = (
            return_code == 0
            and post.artefacto
            and post.completo
            and not post.terminales
            and post.procedencia_de_datos_es_confiable
        )

        result = ToolExecutionResult(
            success=success,
            tool_name="DynDOLOD",
            return_code=return_code,
            stdout=stdout,
            stderr=stderr,
            output_path=output_path,
            errors=errors,
            warnings=warnings,
            duration_seconds=duration,
        )

        if result.success:
            logger.info(
                "DynDOLOD completado exitosamente en %.1fs: %s",
                duration,
                output_path,
            )
        else:
            # Ver `run_texgen`: misma forma canónica y mismo motivo. Que los dos
            # lanzadores la emitan es el punto — dejar uno sin cubrir es el
            # defecto hermano que `../../AGENTS.md` documenta como dominante, y
            # acá los dos son literalmente el mismo par de líneas.
            logger.error(
                "DynDOLOD falló (code %d): %s",
                return_code,
                "; ".join(errors) if errors else "Unknown error",
                extra=subprocess_error_extra(
                    operation="run_dyndolod",
                    tool="DynDOLOD",
                    exit_code=return_code,
                    stderr=stderr,
                    pipeline_stage=_ETAPA_DYNDOLOD,
                    tx_id=_tx_id(),
                ),
            )

        return result

    async def _execute_process(
        self,
        executable: pathlib.Path,
        args: list[str],
        tool_name: str,
        timeout: int | None = None,
        cwd: pathlib.Path | None = None,
        handoff: TexGenHandoffApproval | None = None,
        interaccion: InteraccionDeCorrida | None = None,
    ) -> tuple[str, str, int, float]:
        """
        Ejecuta un proceso con manejo de heartbeat para procesos largos.

        REQUISITOS:
        - Usar asyncio.create_subprocess_exec
        - Flag CREATE_NO_WINDOW (0x08000000) en Windows
        - Timeout configurable (default: 14400 segundos = 4 horas)
        - Sistema de Heartbeat: log cada 60 segundos mientras el proceso está vivo
        - Capturar stdout y stderr por separado

        Args:
            executable: Path al ejecutable.
            args: Argumentos del comando.
            tool_name: Nombre de la herramienta para logs.
            timeout: Timeout en segundos (usa config default si es None).
            cwd: Directorio de trabajo explícito del subproceso y raíz del staging.

        Returns:
            tuple[str, str, int, float]: (stdout, stderr, return_code, duration_seconds)

        Raises:
            DynDOLODNotFoundError: Si el ejecutable no existe.
            DynDOLODTimeoutError: Si se excede el timeout.
            DynDOLODExecutionError: Si el proceso falla críticamente.
        """
        effective_timeout = timeout if timeout is not None else self._config.timeout_seconds
        heartbeat_interval = self._config.heartbeat_interval

        # La strategy conserva el cwd y decide la plataforma de spawn.
        process_cwd = cwd if cwd is not None else pathlib.Path.cwd()

        # La línea real, no la lista: es la evidencia que faltaba cuando el argv
        # llegaba mangled (ver _linea_de_comando).
        logger.info(
            "Ejecutando %s: %s (timeout: %ds)",
            tool_name,
            self._linea_de_comando([str(executable), *args]),
            effective_timeout,
        )

        # P2.2 — FENCE antes del spawn. La lease de ownership vivo del workspace
        # puede perderse durante una corrida larga (TTL, reclamación por otro
        # proceso), y un spawn posterior de la MISMA corrida escribiría en un
        # root que ya no es exclusivo. Fail-closed: sin lease no hay proceso.
        if self._config.fence_ownership is not None:
            await self._config.fence_ownership()

        # P2.2 — contención FÍSICA del `-o:` efectivo antes del spawn: aunque la
        # lease lógica siga viva, un symlink/junction introducido en un ancestro
        # después del boot haría que la herramienta escriba fuera del workspace
        # admitido. Orden: ownership → cadena física → born-empty → proceso.
        self._exigir_contencion_fisica_del_destino(tool_name)

        # PR-3 — precondición born-empty INMEDIATAMENTE antes del spawn. En el
        # camino productivo la garantiza el servicio (move-aside + verificación);
        # el runner directo (rig, tests) no tenía ningún guard equivalente y el
        # artefacto presente podía ser residuo de otra corrida. I/O de disco: al
        # hilo, como el resto de las sondas.
        await asyncio.to_thread(self._exigir_root_born_empty, tool_name)

        # #661 — DESATENDIDO: lo último antes del spawn. Re-hashea el exe contra el
        # contrato aprobado, re-verifica la huella del preset aprobada y toma el
        # snapshot DURABLE del preset (la herramienta lo reescribe al iniciar).
        # Un corte acá es fail-closed sin proceso.
        preparacion: PreparacionDeSpawnDesatendido | None = None
        if interaccion is not None and interaccion.modo is ModoDeInteraccion.DESATENDIDO:
            preparacion = await self._preparar_spawn_desatendido(tool_name, executable, interaccion)

        # El reloj nace antes de pedir el backend: attestation, apertura de la
        # sesión y spawn local consumen el mismo presupuesto que readiness/HITL.
        start_time = time.monotonic()
        deadline = start_time + float(effective_timeout)

        def remaining_budget() -> float:
            return max(0.0, deadline - time.monotonic())

        try:
            try:
                presupuesto_spawn = remaining_budget()
                if presupuesto_spawn <= 0:
                    raise TimeoutError()
                proc = await _esperar_con_plazo(
                    self._spawn_strategy.spawn(
                        executable=executable,
                        args=args,
                        tool_name=tool_name,
                        cwd=process_cwd,
                        timeout=float(presupuesto_spawn),
                        handoff=handoff,
                    ),
                    timeout=presupuesto_spawn,
                )
            except FileNotFoundError:
                raise DynDOLODNotFoundError(executable) from None
            except HandoffDriftError as e:
                # El binding gate→spawn revalidó el estado aprobado y divergió: el
                # proceso NO nace. Se traduce a la familia que `run_full_pipeline`
                # reporta como corrida fallida, conservando la razón del corte.
                raise DynDOLODExecutionError(
                    f"El spawn de {tool_name} fue bloqueado en la revalidación del handoff: {e}",
                    return_code=None,
                    stderr=str(e),
                ) from e
            except TimeoutError:
                raise DynDOLODTimeoutError(effective_timeout, tool_name) from None
            except OSError as e:
                raise DynDOLODExecutionError(
                    f"Failed to start {tool_name}: {e}",
                    return_code=None,
                    stderr=str(e),
                ) from e
        except BaseException as exc:
            # #661: el proceso no nació, así que la herramienta no reescribió su
            # preset; igual se devuelve el snapshot ya, en vez de dejarlo para la
            # reconciliación de la próxima corrida. Síncrono: no hay punto de
            # cancelación entre el fallo del spawn y su propagación.
            corte_de_restauracion = self._restaurar_preset_al_salir(preparacion, tool_name, exc)
            if corte_de_restauracion is not None:
                raise corte_de_restauracion from exc
            raise

        # Un solo presupuesto whole-process desde antes del spawn. El readiness
        # (gates + HITL + aviso) consume el resto; ``proc.wait()`` nunca reinicia
        # el reloj.

        # U-07/U-02: meter el proceso (y sus descendientes) en un Job Object
        # kill-on-close. Cerrarlo (close_job, en TODA salida) aniquila cualquier
        # nieto que sobreviva —incluso reparentado tras la salida del padre—, el
        # hueco que kill_and_reap no cubre en la salida normal. No-op fuera de Windows.
        # Sólo el backend standalone reclama un Job Object en el daemon. En
        # brokered, ``assign_job()`` devuelve None: el worker/bridge es dueño del
        # Job Object que contiene el tool y sus descendientes.
        job = proc.assign_job()

        stdout_chunks: list[bytes] = []
        stderr_chunks: list[bytes] = []

        async def _drain(
            stream: asyncio.StreamReader | None,
            target: list[bytes],
        ) -> None:
            """Drena standalone; brokered no abre un segundo stream IPC."""
            if stream is None:
                return
            while True:
                chunk = await stream.read(4096)
                if not chunk:
                    break
                target.append(chunk)

        async def _heartbeat_watcher() -> None:
            """Log a heartbeat every heartbeat_interval seconds."""
            while True:
                await asyncio.sleep(heartbeat_interval)
                elapsed = time.monotonic() - start_time
                logger.info(
                    "%s heartbeat: %.1fs elapsed, process still running",
                    tool_name,
                    elapsed,
                )
                await self._reportar_progreso(tool_name, elapsed)

        drain_out = asyncio.create_task(_drain(proc.stdout, stdout_chunks))
        drain_err = asyncio.create_task(_drain(proc.stderr, stderr_chunks))
        heartbeat = asyncio.create_task(_heartbeat_watcher())

        # Sube al final del `else`: en el `finally`, False significa que una
        # excepción se está propagando (todas las ramas `except` re-lanzan).
        salida_normal = False
        try:
            # T5-v2: los drains y el heartbeat YA están vivos. El protocolo de
            # readiness espera a un humano con la GUI escribiendo su log a stderr;
            # esperarlo ANTES de crear los drains haría backpressure sobre el
            # proceso. Va DENTRO del try para que todo veredicto no-MATCH se
            # limpie con las mismas ramas que un fallo del proceso.
            # El deadline global es cota superior de las cotas internas del
            # protocolo (gate / HITL / aviso): si el resto es menor, gana el
            # presupuesto whole-process y el veredicto es DynDOLODTimeoutError.
            presupuesto = remaining_budget()
            if presupuesto <= 0:
                raise TimeoutError()
            await _esperar_con_plazo(
                self._protocolo_de_readiness(
                    tool_name=tool_name,
                    executable=executable,
                    proc=proc,
                    preparacion=preparacion,
                ),
                timeout=presupuesto,
            )
            presupuesto = remaining_budget()
            if presupuesto <= 0:
                raise TimeoutError()
            await _esperar_con_plazo(proc.wait(), timeout=presupuesto)
            if preparacion is None and isinstance(self._readiness, CapacidadDeReadinessUIA):
                # #997: entre que la herramienta cierra y la siguiente abre, Sky-Claw empaqueta y verifica: el
                # operador lee que tiene que esperar, en vez de seguir viendo «ya podés apretar».
                await self._reportar_fase(CambioDeFase(tool_name=tool_name, fase=FaseAsistida.HERRAMIENTA_TERMINO))
        except asyncio.CancelledError as exc:
            # R3 — RUNNER_P2_DOUBLE_CANCEL. Un shutdown externo debe matar el
            # árbol antes de propagar la cancelación: de otro modo DynDOLOD/TexGen
            # continúa escribiendo después de que la capa superior liberó su lock
            # o hizo rollback. La limpieza va por la unidad PROTEGIDA: corre en su
            # propia Task, se espera por el terminal handoff y absorbe
            # cancelaciones REPETIDAS — ninguna libera al caller antes de que el
            # proceso esté reapeado y los helpers terminales.
            #
            # La intención absorbida no agrega nada acá: ya estamos cancelando, y
            # el resultado externo es esta misma `CancelledError`. Se conserva el
            # contrato previo de la falla de limpieza como causa sobre la excepción original.
            _intencion, falla_limpieza = await _cerrar_recursos_del_proceso(proc, heartbeat, drain_out, drain_err)
            if falla_limpieza is not None:
                raise exc from falla_limpieza
            raise
        except DynDOLODExecutionError as exc:
            # Rechazo pre-generación del protocolo de readiness (UIA no-MATCH,
            # deny/timeout/canal, proceso muerto durante la espera): mismo cleanup
            # que un fallo del proceso, pero el veredicto TIPADO se re-lanza tal
            # cual — envolverlo en "Unexpected error" borraría la razón del corte.
            # `_post_check` nunca corre: la excepción sale de `_execute_process`
            # antes de que los lanzadores lleguen a él, así que no se empaqueta ni
            # se avanza al tool siguiente.
            #
            # F1: si el caller pidió cancelación mientras la limpieza corría, esa
            # cancelación GANA como resultado externo y el veredicto tipado queda
            # como causa — nunca se devuelve un veredicto ordinario después de que
            # el caller pidió cancelación.
            intencion, falla_limpieza = await _cerrar_recursos_del_proceso(proc, heartbeat, drain_out, drain_err)
            if intencion is not None:
                raise asyncio.CancelledError() from _encadenar_falla_de_limpieza(exc, falla_limpieza)
            if falla_limpieza is not None:
                raise exc from falla_limpieza
            raise
        except TimeoutError:
            # Global timeout exceeded — kill process tree (evita nietos como
            # TexGen huérfanos) y cancela las tasks de monitoreo.
            #
            # F1: mismo contrato que la rama tipada — manda la cancelación del
            # caller y el veredicto `DynDOLODTimeoutError` viaja como causa.
            intencion, falla_limpieza = await _cerrar_recursos_del_proceso(proc, heartbeat, drain_out, drain_err)
            veredicto_timeout = DynDOLODTimeoutError(effective_timeout, tool_name)
            if intencion is not None:
                raise asyncio.CancelledError() from _encadenar_falla_de_limpieza(veredicto_timeout, falla_limpieza)
            raise veredicto_timeout from falla_limpieza
        except Exception as e:  # noqa: BLE001
            # La falla de la limpieza —si la hubo— ya quedó registrada UNA vez con
            # `exc_info` por la unidad de limpieza: no se pierde y no se repite.
            # Acá la causa directa sigue siendo `e` (el error inesperado que explica
            # el corte), pero la falla de limpieza —si la hubo— se encadena al FINAL
            # de la cadena causal (`veredicto -> e -> falla_limpieza`) para que
            # `exception_forbids_rollback` la detecte y vete el rollback.
            intencion, falla_limpieza = await _cerrar_recursos_del_proceso(proc, heartbeat, drain_out, drain_err)
            veredicto = DynDOLODExecutionError(
                f"Unexpected error during {tool_name} execution: {e}",
                return_code=proc.returncode,
                stderr=str(e),
            )
            veredicto.__cause__ = e
            if falla_limpieza is not None:
                _encadenar_falla_de_limpieza(veredicto, falla_limpieza)
            if intencion is not None:
                raise asyncio.CancelledError() from veredicto
            raise veredicto from veredicto.__cause__
        else:
            # Process exited normally — cancel heartbeat and wait for drains to finish.
            # Limpieza resistente a cancelación (R3): aísla y propaga la cancelación
            # del caller sin suprimirla, y asegura helpers_terminal antes de close_job.
            await _limpiar_helpers_en_salida_normal(tool_name, heartbeat, drain_out, drain_err)
            salida_normal = True
        finally:
            # U-07: cerrar el job en TODA salida — y EXACTAMENTE una vez. Un
            # `finally` (y no una llamada por rama) es lo que hace que "toda
            # salida" cubra también el camino de éxito y la cancelación del
            # propio cleanup, y que el cierre no se pueda saltear moviendo una
            # rama. Corre DESPUÉS de la limpieza: cuando el job se cierra, el
            # proceso ya está reapeado y los helpers son terminales — el nieto
            # que sobrevivió heredando el pipe (el que dispara el drain-timeout
            # de arriba) ya no es alcanzable por PID porque su padre salió, pero
            # el job lo retiene por membresía.
            close_job(job)
            # #661 P8: con el proceso reapeado y el job cerrado, el preset vuelve a
            # su snapshot. Síncrono a propósito (no es un punto de cancelación). Un
            # restore fallido se vuelve parte del resultado en las DOS salidas: con
            # una excepción propagándose, `_restaurar_preset_al_salir` decide si la
            # reemplaza por el corte combinado (que la lleva como causa); en la
            # salida normal, el corte se lanza abajo.
            propagando = None if salida_normal else sys.exception()
            corte_de_restauracion = self._restaurar_preset_al_salir(preparacion, tool_name, propagando)
            if corte_de_restauracion is not None and propagando is not None:
                raise corte_de_restauracion from propagando

        if corte_de_restauracion is not None:
            raise corte_de_restauracion

        duration = time.monotonic() - start_time
        stdout_text = b"".join(stdout_chunks).decode(errors="replace")
        stderr_text = b"".join(stderr_chunks).decode(errors="replace")
        # El backend brokered entrega sólo la captura terminal bounded del
        # worker; nunca se reconstruye streaming durante UIA/HITL.
        terminal_output = await proc.captured_output()
        if terminal_output is not None:
            stdout_text, stderr_text = terminal_output

        logger.info(
            "%s finalizado: return_code=%d, duration=%.1fs",
            tool_name,
            proc.returncode if proc.returncode is not None else -1,
            duration,
        )

        return (
            stdout_text,
            stderr_text,
            proc.returncode if proc.returncode is not None else -1,
            duration,
        )

    # =========================================================================
    # T5-v2 — protocolo de readiness: UIA read-only + confirmación humana
    # =========================================================================

    def _expected_output_de(self, tool_name: str) -> pathlib.Path:
        """El subroot EXCLUSIVO que la GUI debe mostrar para ``tool_name``.

        Una sola autoridad: el layout derivado de ``external_work_root`` — la
        MISMA fuente que :meth:`_build_xedit_args` serializa en ``-o:`` vía
        ``layout.raiz_de(herramienta)``. NUNCA ``family_root`` (no es output, no
        se empaqueta), ni el game tree, ni el target legacy de recovery: comparar
        contra algo distinto del ``-o:`` efectivo certificaría una GUI que
        escribe donde no se la administró.
        """
        try:
            herramienta = _HERRAMIENTA_POR_TOOL[tool_name]
        except KeyError:
            raise DynDOLODValidationError(
                f"herramienta desconocida para el gate UIA de Output: {tool_name!r}"
            ) from None
        layout = self._config.output_layout
        if layout is None:
            raise DynDOLODValidationError(f"{tool_name}: no hay layout administrado del que derivar el Output esperado")
        return layout.raiz_de(herramienta)

    def _solicitud_de_preflight(self, tool_name: str, executable: pathlib.Path, pid: int) -> SolicitudPreflightUIA:
        """Arma la solicitud del gate con el expected del layout y el selector medido.

        El selector sale de ``selector_de_output`` (una sola tabla medida), no de
        un ``if tool_name == ...`` local: dos mapeos divergentes entre TexGen y
        DynDOLOD es exactamente la clase de defecto que este repo mide.
        """
        return SolicitudPreflightUIA(
            tool=tool_name,
            ejecutable_esperado=str(executable),
            salida_administrada_esperada=str(self._expected_output_de(tool_name)),
            criterios_del_control=selector_de_output(tool_name),
            pid=pid,
        )

    def _capacidad_de_readiness(self) -> CapacidadDeReadinessUIA:
        """La capacidad cableada, o un error de programación si no la hay.

        El constructor ya separó ``ReadinessMode.DISABLED_FOR_TEST`` de la
        capacidad, así que este helper sólo puede fallar por un bug del runner
        (llamar al protocolo sin haber pasado por ``_protocolo_de_readiness``).
        """
        capacidad = self._readiness
        if not isinstance(capacidad, CapacidadDeReadinessUIA):
            raise DynDOLODExecutionError("el protocolo de readiness no está habilitado en este runner")
        return capacidad

    async def _observar_output_con_gate(
        self,
        *,
        tool_name: str,
        executable: pathlib.Path,
        proc: DynDOLODProcess,
        politica: PoliticaDeReintento,
        timeout_segundos: float,
        intervalo_segundos: float,
    ) -> ResultadoPreflightUIA:
        """Observa el Output una vez (acotado) y devuelve el veredicto SIN interpretarlo.

        La ejecución entera vive en ``capacidad.ejecutor``: en producción es un
        helper descartable (una llamada COM colgada no sobrevive al deadline) y en
        tests/rig es el mismo gate puro en un hilo con observadores falsos. Acá
        sólo queda la COORDINACIÓN con la vida del proceso observado:

        * si el proceso muere durante la observación, se cancela el ejecutor (el
          helper productivo se mata y se reapea) y se devuelve
          :func:`resultado_proceso_muerto` — no se espera un deadline entero por
          un binario que ya no existe;
        * la cancelación externa se propaga: este ``finally`` cancela y espera las
          dos tareas, y el ``CancelledError`` sube solo.

        **No decide**: un MISMATCH es un MISMATCH y lo devuelve tal cual. Quién
        puede seguir es la policy del caller (``clasificar_initial`` para el
        initial; ``EstadoPreflight.MATCH`` para el final).
        """
        capacidad = self._capacidad_de_readiness()
        solicitud = self._solicitud_de_preflight(tool_name, executable, proc.pid)
        observacion = asyncio.ensure_future(
            capacidad.ejecutor.ejecutar(
                solicitud,
                politica=politica,
                timeout_segundos=timeout_segundos,
                intervalo_segundos=intervalo_segundos,
            )
        )
        vigilia = asyncio.ensure_future(self._vigilar_proceso(proc))
        try:
            listas, _ = await asyncio.wait({observacion, vigilia}, return_when=asyncio.FIRST_COMPLETED)
            # Si las dos terminaron a la vez, gana el veredicto: la observación
            # terminó de leer antes de que la muerte fuera cierta para el gate.
            if observacion in listas:
                return observacion.result()
            return resultado_proceso_muerto(solicitud)
        finally:
            # Sin tareas huérfanas: la que siga viva se cancela y se espera. Para
            # el ejecutor productivo, esta cancelación es la que mata y reapea al
            # helper bloqueado — la cota real, no la espera.
            for tarea in (observacion, vigilia):
                if not tarea.done():
                    tarea.cancel()
            await asyncio.gather(observacion, vigilia, return_exceptions=True)

    async def _protocolo_de_readiness(
        self,
        *,
        tool_name: str,
        executable: pathlib.Path,
        proc: DynDOLODProcess,
        preparacion: PreparacionDeSpawnDesatendido | None = None,
    ) -> None:
        """Initial gate → confirmación humana → final gate, sobre la MISMA instancia.

        En una corrida DESATENDIDA (``preparacion`` presente) el significado del
        HITL asistido se reemplaza formalmente: el operador ya aprobó la
        configuración antes del spawn, y este punto delega en el driver UIA
        (:meth:`_protocolo_desatendido`), que lleva la GUI hasta el cierre.

        Corre DESPUÉS del spawn y con los drains ya vivos (ver ``_execute_process``):
        esperar acá sin drenar los pipes haría backpressure sobre una app GUI que
        escribe su log a stderr.

        **Initial readiness ≠ autorización final.** El initial gate pregunta si la
        GUI está LISTA PARA CONFIGURARLA: un ``MISMATCH`` concluyente —proceso e
        identidad probados, ventana y control únicos, valor legible y
        canonicalizable— habilita la corrección humana (el rig real midió que
        TexGen pre-carga un preset rancio al abrir). Ese MISMATCH NO autoriza
        Start: la confirmación del operador es "terminé de configurar", y el final
        gate RE-OBSERVA desde cero y sólo ``EstadoPreflight.MATCH`` deja seguir.
        Todo lo que un humano no puede resolver en esta instancia (sensor caído,
        identidad no demostrable, ambigüedad, enumeración incompleta) sigue
        fail-closed en el initial.

        Read-only de punta a punta: "Start habilitado" significa que Sky-Claw
        terminó sus gates y deja al operador continuar a mano en la herramienta ya
        abierta. Acá NO se pulsa Start, ni se habilita un botón, ni se escribe el
        preset, ni se inyecta input.
        """
        if preparacion is not None:
            await self._protocolo_desatendido(
                tool_name=tool_name,
                executable=executable,
                proc=proc,
                preparacion=preparacion,
            )
            return
        capacidad = self._readiness
        if isinstance(capacidad, ReadinessMode):
            # Opt-out explícito (tests/rig): modo directo, sin gate ni HITL.
            return

        # #997: cada paso del protocolo le dice al operador qué espera Sky-Claw ahora, y cada corte avisa su código
        # TIPADO justo antes del ``raise`` (enumerado por AST en ``tests/test_dyndolod_guia_fases.py``). Los avisos son
        # best-effort: no cambian ni el orden ni el veredicto de los gates.
        await self._reportar_fase(CambioDeFase(tool_name=tool_name, fase=FaseAsistida.ABRIENDO_VENTANA))
        resultado_inicial = await self._observar_output_con_gate(
            tool_name=tool_name,
            executable=executable,
            proc=proc,
            politica=PoliticaDeReintento.INICIO,
            timeout_segundos=capacidad.gate_timeout_segundos,
            intervalo_segundos=capacidad.gate_intervalo_segundos,
        )
        veredicto = clasificar_initial(resultado_inicial)
        if veredicto is VeredictoInitial.BLOCKED:
            # UIA caída, identidad no demostrable, ambigüedad, enumeración
            # incompleta o errores estructurales: el humano no arregla ninguna de
            # esas desde esta GUI, así que el proceso muere sin convocarlo.
            await self._reportar_corte(tool_name, resultado_inicial.razon)
            raise DynDOLODPreflightUIAError(resultado_inicial)

        # CONFIGURABLE_MISMATCH llega acá con el valor observado: el pedido HITL
        # le dice al operador QUÉ corregir, citando el expected del layout (la
        # misma fuente del -o:). MATCH también convoca: el operador todavía tiene
        # que elegir preset/worldspaces, y el campo Output es editable mientras
        # tanto.
        await self._reportar_fase(
            CambioDeFase(
                tool_name=tool_name,
                fase=FaseAsistida.ESPERANDO_TU_APROBACION,
                esperado=str(self._expected_output_de(tool_name)),
            )
        )
        confirmacion = await self._confirmar_configuracion(
            tool_name=tool_name,
            executable=executable,
            proc=proc,
            observed_output=resultado_inicial.valor_observado,
        )
        valor_esperado = str(self._expected_output_de(tool_name))
        if confirmacion is None:
            await self._reportar_corte(tool_name, ResolucionProtocoloReadiness.PROCESO_TERMINO)
            raise DynDOLODReadinessProtocolError(
                ResolucionProtocoloReadiness.PROCESO_TERMINO,
                tool_name=tool_name,
                pid=proc.pid,
                valor_esperado=valor_esperado,
            )
        if confirmacion is not ResultadoConfirmacion.APROBADA:
            await self._reportar_corte(tool_name, ResolucionProtocoloReadiness(confirmacion.value))
            raise DynDOLODReadinessProtocolError(
                ResolucionProtocoloReadiness(confirmacion.value),
                tool_name=tool_name,
                pid=proc.pid,
                valor_esperado=valor_esperado,
            )

        # Entre el initial gate y este punto el operador eligió preset y
        # worldspaces, y el campo Output de ambas GUIs es EDITABLE: el veredicto
        # del initial gate ya no certifica este instante. Se re-observa — nunca se
        # reusa el resultado anterior, y la excepción del initial (un MISMATCH
        # corregible) NO aplica acá: sólo MATCH autoriza.
        await self._reportar_fase(CambioDeFase(tool_name=tool_name, fase=FaseAsistida.VERIFICANDO_OUTPUT))
        resultado_final = await self._observar_output_con_gate(
            tool_name=tool_name,
            executable=executable,
            proc=proc,
            politica=PoliticaDeReintento.FINAL,
            timeout_segundos=capacidad.gate_final_timeout_segundos,
            intervalo_segundos=capacidad.gate_final_intervalo_segundos,
        )
        if resultado_final.estado is not EstadoPreflight.MATCH:
            await self._reportar_corte(tool_name, resultado_final.razon)
            raise DynDOLODPreflightUIAError(resultado_final)
        await self._reportar_fase(CambioDeFase(tool_name=tool_name, fase=FaseAsistida.PODES_APRETAR_START))
        await self._informar_operador(
            tool_name=tool_name,
            mensaje="Output verificado contra la raíz administrada: podés continuar con Start.",
        )

    async def _confirmar_configuracion(
        self,
        *,
        tool_name: str,
        executable: pathlib.Path,
        proc: DynDOLODProcess,
        observed_output: str | None = None,
    ) -> ResultadoConfirmacion | None:
        """Espera la confirmación humana, en carrera con la muerte del proceso.

        ``None`` = el proceso murió durante la espera. No es una decisión del
        humano ni del canal, así que viaja SEPARADO de ``ResultadoConfirmacion``:
        ese enum jamás debe mentir con un valor que el operador no eligió.

        ``observed_output`` es el valor crudo del initial gate: el adaptador HITL
        lo cita en el prompt para que el operador sepa QUÉ corregir. No se
        recalcula ni se relee acá — la instrucción habla del estado que el gate
        acaba de certificar como legible.
        """
        capacidad = self._capacidad_de_readiness()
        solicitud = OperatorConfigurationReadyRequest(
            tool_name=tool_name,
            pid=proc.pid,
            executable=executable,
            expected_output=self._expected_output_de(tool_name),
            timeout_seconds=capacidad.readiness_timeout_segundos,
            observed_output=observed_output,
        )
        confirmacion = asyncio.ensure_future(self._confirmar_acotado(solicitud))
        vigilia = asyncio.ensure_future(self._vigilar_proceso(proc))
        try:
            listas, _ = await asyncio.wait({confirmacion, vigilia}, return_when=asyncio.FIRST_COMPLETED)
            if vigilia in listas:
                # Muerte del proceso: esperar el deadline entero sólo dilataría el
                # rojo, y una ronda más de UIA no resucita al binario.
                return None
            return confirmacion.result()
        finally:
            # Sin tasks huérfanas: la que siga viva se cancela y se espera. El
            # `finally` de `request_approval` limpia su pendiente y dispara
            # `on_cancel`, así que la UI no queda accionable.
            for tarea in (confirmacion, vigilia):
                if not tarea.done():
                    tarea.cancel()
            await asyncio.gather(confirmacion, vigilia, return_exceptions=True)

    async def _confirmar_acotado(self, solicitud: OperatorConfigurationReadyRequest) -> ResultadoConfirmacion:
        """Acota el callable del canal humano y aplasta sus fallos a fail-closed."""
        capacidad = self._capacidad_de_readiness()
        try:
            resultado = await _esperar_con_plazo(
                capacidad.confirmador.confirmar(solicitud),
                timeout=solicitud.timeout_seconds + capacidad.gracia_externa_segundos,
            )
        except TimeoutError:
            return ResultadoConfirmacion.TIMEOUT
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- canal humano: cualquier fallo es "no disponible", nunca "seguir"
            logger.warning(
                "el confirmador de readiness falló; se corta fail-closed",
                exc_info=True,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
            )
            return ResultadoConfirmacion.CANAL_NO_DISPONIBLE
        if not isinstance(resultado, ResultadoConfirmacion):
            logger.warning(
                "el confirmador de readiness devolvió un valor fuera de contrato; se corta fail-closed",
                extra={
                    "pipeline_stage": _ETAPA_DYNDOLOD,
                    "tx_id": _tx_id(),
                    "tipo": type(resultado).__name__,
                },
            )
            return ResultadoConfirmacion.CANAL_NO_DISPONIBLE
        return resultado

    async def _vigilar_proceso(self, proc: DynDOLODProcess) -> None:
        """Devuelve en cuanto el proceso muere, para cortar sin esperar el deadline."""
        capacidad = self._capacidad_de_readiness()
        while proc.returncode is None:
            await asyncio.sleep(capacidad.intervalo_vigilia_segundos)

    async def _informar_operador(self, *, tool_name: str, mensaje: str) -> None:
        """Aviso post-final-MATCH. Best-effort: nunca gatea una corrida ya verificada."""
        capacidad = self._capacidad_de_readiness()
        try:
            await _esperar_con_plazo(
                capacidad.confirmador.informar(tool=tool_name, mensaje=mensaje),
                timeout=capacidad.gracia_externa_segundos,
            )
        except TimeoutError:
            logger.warning(
                "el aviso al operador de %s excedió su cota",
                tool_name,
                extra={"operation_type": "dyndolod_aviso_operador_incompleto", "tx_id": _tx_id()},
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- aviso best-effort, nunca gatea
            logger.warning(
                "no se pudo avisar al operador sobre %s",
                tool_name,
                exc_info=True,
                extra={"operation_type": "dyndolod_aviso_operador_fallido", "tx_id": _tx_id()},
            )

    # =========================================================================
    # #661 — etapa 9 DESATENDIDA: preparación, aprobación remota y driver UIA
    # =========================================================================

    def _corte_desatendido(
        self,
        interaccion: InteraccionDeCorrida | None,
        codigo: CodigoDesatendido,
        detalle: str,
        *,
        tool_name: str,
    ) -> DynDOLODDesatendidoError:
        """El ÚNICO constructor de cortes desatendidos: registra el código en la corrida."""
        if interaccion is not None:
            interaccion.codigos.append(codigo)
        return DynDOLODDesatendidoError(codigo, detalle, tool_name=tool_name)

    def _resultado_de_corte(self, codigo: CodigoDesatendido, detalle: str) -> DynDOLODPipelineResult:
        """Corte ANTES de spawnear nada: no hay herramienta corrida ni nada que empaquetar."""
        mensaje = f"{codigo.value}: {detalle}"
        logger.error(
            "Etapa 9 desatendida cortada antes del spawn: %s",
            mensaje,
            extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
        )
        return DynDOLODPipelineResult(
            success=False,
            texgen_result=None,
            dyndolod_result=None,
            errors=[mensaje],
            codigos_desatendido=(codigo.value,),
        )

    async def _preparar_interaccion(
        self,
        modo: ModoDeInteraccion,
        *,
        run_texgen: bool,
        preset: str,
        preparada: InteraccionDeCorrida | None = None,
    ) -> InteraccionDeCorrida | DynDOLODPipelineResult:
        """Reconciliación de presets + la interacción de la corrida.

        Corre dentro de ``run_full_pipeline``, o sea BAJO el lock de etapa 9 del
        servicio. La reconciliación de residuos corre en LOS DOS modos: un
        snapshot de una corrida desatendida que murió se devuelve antes de que
        cualquier corrida nueva deje que la herramienta reescriba el preset otra
        vez. ``preparada`` es la interacción que el servicio ya aprobó ANTES del
        lock (:meth:`preparar_interaccion_desatendida`); sin ella —runner directo
        de rig o tests— la aprobación se pide acá.
        """
        guarda = self._guarda_de_presets
        if guarda is not None:
            try:
                restaurados = await asyncio.to_thread(guarda.reconciliar)
            except PresetError as exc:
                return self._resultado_de_corte(
                    CodigoDesatendido.PRESET_RESTORE_FAILED,
                    f"un preset de una corrida anterior no se pudo restaurar: {exc}",
                )
            if restaurados:
                logger.info("presets de una corrida anterior reconciliados: %s", [str(r) for r in restaurados])
        if preparada is not None:
            if modo is not ModoDeInteraccion.DESATENDIDO or preparada.modo is not ModoDeInteraccion.DESATENDIDO:
                return self._resultado_de_corte(
                    CodigoDesatendido.UNATTENDED_CONTRACT_VIOLATION,
                    f"la interacción preparada es {preparada.modo.value} y la corrida pidió {modo.value}",
                )
            return preparada
        if modo is ModoDeInteraccion.ASISTIDO:
            return InteraccionDeCorrida(modo=modo)
        return await self.preparar_interaccion_desatendida(run_texgen=run_texgen, preset=preset)

    async def verificar_backend_listo(self) -> PreflightDeBackend:
        """¿Puede el backend de ESTA corrida servirla ahora? Delega en el fail-closed único."""
        return await preflight_del_backend(self._spawn_strategy)

    async def preparar_interaccion_desatendida(
        self,
        *,
        run_texgen: bool,
        preset: str,
        create_snapshot: bool = True,
    ) -> InteraccionDeCorrida | DynDOLODPipelineResult:
        """Contrato por build, huellas de presets y aprobación remota. SIN efectos en disco.

        Público porque el servicio lo llama ANTES de tomar el lock de etapa 9 y de
        apartar los mods de LOD previos: la respuesta del operador puede tardar
        hasta ``aprobacion_timeout_segundos`` y esa espera no puede retener el lock
        ni dejar el juego sin LODs. Sólo lee (SHA de los exes, presets); el re-hash
        anti-TOCTOU y el snapshot del preset siguen justo antes de cada spawn
        (``_preparar_spawn_desatendido``). Devuelve la interacción aprobada o el
        resultado fallido del corte.
        """
        guarda = self._guarda_de_presets
        capacidad = self._desatendido
        if capacidad is None or guarda is None:
            return self._resultado_de_corte(
                CodigoDesatendido.UNATTENDED_CAPABILITY_UNAVAILABLE,
                "este runner no tiene cableado el driver desatendido (o su estado durable de presets); "
                "no hay fallback a modo asistido: lanzá la corrida asistida explícitamente",
            )
        if self._config.output_layout is None:
            # Estado normal sin DynDOLOD administrado. Sin layout no hay Output que
            # aprobar ni que escribir por UIA, y como esto corre ANTES del lock del
            # servicio, una excepción saldría de `execute` en vez de su resultado.
            return self._resultado_de_corte(
                CodigoDesatendido.UNATTENDED_CAPABILITY_UNAVAILABLE,
                "DynDOLOD administrado no configurado (falta external_work_root): no hay Output administrado "
                "que aprobar ni que escribir; configuralo o lanzá la corrida asistida explícitamente",
            )
        herramientas: list[tuple[str, pathlib.Path]] = []
        if run_texgen and self._config.texgen_exe is not None:
            herramientas.append(("TexGen", self._config.texgen_exe))
        herramientas.append(("DynDOLOD", self._config.dyndolod_exe))

        aprobadas: dict[str, HerramientaAprobada] = {}
        resumenes: list[ResumenDeHerramienta] = []
        for tool_name, ejecutable in herramientas:
            try:
                sha = await asyncio.to_thread(_sha256_de_archivo, ejecutable)
            except OSError as exc:
                return self._resultado_de_corte(
                    CodigoDesatendido.UNATTENDED_BUILD_UNSUPPORTED,
                    f"{tool_name}: no se pudo leer {ejecutable} para identificar el build: {exc}",
                )
            contrato = resolver_contrato(tool_name, sha, self._modo())
            if contrato is None:
                return self._resultado_de_corte(
                    CodigoDesatendido.UNATTENDED_BUILD_UNSUPPORTED,
                    f"{tool_name} sha256={sha} en modo {self._modo()} no tiene contrato de UI medido; "
                    "sólo los builds medidos en rig corren desatendidos",
                )
            ruta_preset = ejecutable.parent.joinpath(*contrato.preset_relativo)
            try:
                estado = await asyncio.to_thread(
                    leer_estado_de_preset,
                    ruta_preset,
                    seccion=contrato.seccion_preset,
                    clave_de_calidad=contrato.clave_preset_de_calidad,
                )
            except PresetError as exc:
                return self._resultado_de_corte(CodigoDesatendido.PRESET_MISMATCH, f"{tool_name}: {exc}")
            if not estado.presente or estado.huella is None:
                return self._resultado_de_corte(
                    CodigoDesatendido.PRESET_ABSENT,
                    f"{tool_name}: no existe {ruta_preset}; corré la etapa una vez en modo ASISTIDO para que la "
                    "herramienta guarde su configuración, y después repetila desatendida",
                )
            if contrato.clave_preset_de_calidad is not None and estado.preset_de_calidad != preset:
                return self._resultado_de_corte(
                    CodigoDesatendido.PRESET_MISMATCH,
                    f"{tool_name}: el preset guardado es {estado.preset_de_calidad!r} y la corrida pidió {preset!r}; "
                    f"repetí con preset={estado.preset_de_calidad!r} o reconfigurá en modo asistido",
                )
            aprobadas[tool_name] = HerramientaAprobada(
                contrato=contrato,
                ruta_preset=ruta_preset,
                huella_preset=estado.huella,
            )
            resumenes.append(
                ResumenDeHerramienta(
                    tool=tool_name,
                    version=contrato.version,
                    exe_sha256=sha,
                    preset=str(ruta_preset),
                    preset_huella=estado.huella,
                    preset_de_calidad=estado.preset_de_calidad,
                    output_esperado=str(self._expected_output_de(tool_name)),
                )
            )

        # B-3: lo barato y determinista (contrato, presets) corrió arriba y corta por su propia causa SIN
        # hacer esperar al bridge; acá, ya sólo falta preguntar. Ninguna pregunta al operador sale hacia un
        # backend que no puede arrancar la corrida: aprobarla sería aprobar una corrida condenada.
        backend = await self.verificar_backend_listo()
        if not backend.listo:
            return self._resultado_de_corte(CodigoDesatendido.BACKEND_NOT_READY, backend.motivo)

        decision = await consultar_aprobador(
            lambda: capacidad.aprobador.aprobar_configuracion(
                SolicitudAprobacionDesatendida(
                    herramientas=tuple(resumenes),
                    preset_pedido=preset,
                    run_texgen=run_texgen,
                    timeout_seconds=capacidad.aprobacion_timeout_segundos,
                    create_snapshot=create_snapshot,
                )
            ),
            timeout_segundos=capacidad.aprobacion_timeout_segundos,
            gracia_segundos=capacidad.gracia_externa_segundos,
        )
        if decision is not ResultadoConfirmacion.APROBADA:
            return self._resultado_de_corte(
                CodigoDesatendido.UNATTENDED_CONFIGURATION_NOT_APPROVED,
                f"el operador no aprobó la configuración desatendida: {decision.value}",
            )
        return InteraccionDeCorrida(modo=ModoDeInteraccion.DESATENDIDO, aprobadas=aprobadas)

    async def _preparar_spawn_desatendido(
        self,
        tool_name: str,
        executable: pathlib.Path,
        interaccion: InteraccionDeCorrida,
    ) -> PreparacionDeSpawnDesatendido:
        """Re-verificación anti-TOCTOU aprobación→spawn y snapshot durable del preset."""
        aprobada = interaccion.aprobadas.get(tool_name)
        if aprobada is None or self._guarda_de_presets is None:
            raise self._corte_desatendido(
                interaccion,
                CodigoDesatendido.UNATTENDED_CONTRACT_VIOLATION,
                "la herramienta no está en la configuración aprobada de esta corrida",
                tool_name=tool_name,
            )
        try:
            sha = await asyncio.to_thread(_sha256_de_archivo, executable)
        except OSError as exc:
            raise self._corte_desatendido(
                interaccion,
                CodigoDesatendido.UNATTENDED_BUILD_UNSUPPORTED,
                f"no se pudo re-hashear {executable}: {exc}",
                tool_name=tool_name,
            ) from exc
        if sha != aprobada.contrato.exe_sha256:
            raise self._corte_desatendido(
                interaccion,
                CodigoDesatendido.UNATTENDED_BUILD_UNSUPPORTED,
                f"el ejecutable cambió desde la aprobación (sha256 {sha})",
                tool_name=tool_name,
            )
        contrato = aprobada.contrato
        try:
            estado = await asyncio.to_thread(
                leer_estado_de_preset,
                aprobada.ruta_preset,
                seccion=contrato.seccion_preset,
                clave_de_calidad=contrato.clave_preset_de_calidad,
            )
        except PresetError as exc:
            raise self._corte_desatendido(
                interaccion, CodigoDesatendido.PRESET_MISMATCH, str(exc), tool_name=tool_name
            ) from exc
        if estado.huella != aprobada.huella_preset:
            raise self._corte_desatendido(
                interaccion,
                CodigoDesatendido.PRESET_MISMATCH,
                f"el preset {aprobada.ruta_preset} cambió desde la aprobación",
                tool_name=tool_name,
            )
        try:
            # La huella se compara contra los MISMOS bytes que se snapshotean: un
            # cambio entre la verificación de arriba y este snapshot corta acá.
            registro = await asyncio.to_thread(
                self._guarda_de_presets.proteger,
                aprobada.ruta_preset,
                huella_aprobada=aprobada.huella_preset,
            )
        except PresetCambiadoError as exc:
            raise self._corte_desatendido(
                interaccion,
                CodigoDesatendido.PRESET_MISMATCH,
                f"el preset {aprobada.ruta_preset} cambió desde la aprobación: {exc}",
                tool_name=tool_name,
            ) from exc
        except PresetError as exc:
            raise self._corte_desatendido(
                interaccion,
                CodigoDesatendido.PRESET_RESTORE_FAILED,
                f"no se pudo tomar el snapshot que garantiza el restore del preset: {exc}",
                tool_name=tool_name,
            ) from exc
        return PreparacionDeSpawnDesatendido(interaccion=interaccion, aprobada=aprobada, registro=registro)

    def _restaurar_preset_sin_gatear(
        self,
        preparacion: PreparacionDeSpawnDesatendido | None,
        tool_name: str,
    ) -> PresetError | None:
        """Restore del snapshot. Nunca lanza: devuelve el error para que el llamador decida.

        Es síncrono porque corre en ``finally``/``except BaseException`` de
        ``_execute_process``: sin ``await`` no hay punto de cancelación que deje
        el preset a medio restaurar (un archivo de decenas de KB).
        """
        if preparacion is None or self._guarda_de_presets is None:
            return None
        try:
            self._guarda_de_presets.restaurar(preparacion.registro)
        except PresetError as exc:
            # El incidente ya lo reporta quien corta la corrida (el corte de la
            # salida normal o la excepción que está propagando); esto es la causa.
            logger.warning(
                "%s: el preset no se pudo restaurar tras la corrida desatendida: %s",
                tool_name,
                exc,
                extra={"operation_type": "dyndolod_preset_no_restaurado", "tx_id": _tx_id()},
            )
            return exc
        return None

    def _restaurar_preset_al_salir(
        self,
        preparacion: PreparacionDeSpawnDesatendido | None,
        tool_name: str,
        propagando: BaseException | None,
    ) -> DynDOLODDesatendidoError | None:
        """Restore del preset en TODA salida de ``_execute_process``, y su veredicto.

        Un restore fallido nunca queda sólo en el log: el preset del usuario quedó
        alterado y hay un registro durable pendiente, así que el resultado de la
        corrida lo tiene que nombrar. Según cómo se esté saliendo:

        * salida normal (``propagando`` es ``None``): el corte PRESET_RESTORE_FAILED;
        * un fallo de herramienta propagándose (``DynDOLODExecutionError``): un corte
          cuyo mensaje nombra LOS DOS códigos, con el fallo original como causa —la
          cadena que recorre el veto de rollback no cambia— y su ``return_code``;
        * cancelación u otra ``BaseException``: manda esa salida (la cancelación del
          caller gana, como en F1); el código igual queda registrado en la corrida.

        Devuelve el corte que el llamador tiene que lanzar, o ``None``.
        """
        fallo = self._restaurar_preset_sin_gatear(preparacion, tool_name)
        if preparacion is None or fallo is None:
            return None
        detalle = f"{fallo}; el snapshot durable queda para la reconciliación"
        if propagando is None:
            return self._corte_desatendido(
                preparacion.interaccion, CodigoDesatendido.PRESET_RESTORE_FAILED, detalle, tool_name=tool_name
            )
        if not isinstance(propagando, DynDOLODExecutionError):
            preparacion.interaccion.codigos.append(CodigoDesatendido.PRESET_RESTORE_FAILED)
            return None
        corte = self._corte_desatendido(
            preparacion.interaccion,
            CodigoDesatendido.PRESET_RESTORE_FAILED,
            f"{detalle}; corte original: {propagando}",
            tool_name=tool_name,
        )
        corte.return_code = propagando.return_code
        return corte

    async def _protocolo_desatendido(
        self,
        *,
        tool_name: str,
        executable: pathlib.Path,
        proc: DynDOLODProcess,
        preparacion: PreparacionDeSpawnDesatendido,
    ) -> None:
        """Driver UIA desde el spawn hasta el cierre. Todo corte es DynDOLODDesatendidoError."""
        capacidad = self._desatendido
        if capacidad is None:
            raise self._corte_desatendido(
                preparacion.interaccion,
                CodigoDesatendido.UNATTENDED_CAPABILITY_UNAVAILABLE,
                "la capacidad desatendida desapareció entre la preparación y el spawn",
                tool_name=tool_name,
            )
        raiz = self._expected_output_de(tool_name)
        ctx = ContextoDeConduccion(
            contrato=preparacion.aprobada.contrato,
            pid=proc.pid,
            ejecutable=str(executable),
            output_esperado=str(raiz),
            raiz_output=raiz,
            ruta_log=self._ruta_del_log(tool_name),
        )
        conductor = ConductorDesatendido(capacidad)
        ledger = LedgerDeAcciones()

        def _vivo() -> bool:
            return proc.returncode is None

        try:
            await conductor.conducir_hasta_inicio(ctx, ledger, proceso_vivo=_vivo)
            await informar_sin_gatear(
                capacidad.aprobador,
                tool=tool_name,
                mensaje=(
                    f"{tool_name}: generación iniciada sin intervención (Output administrado {raiz}). "
                    "Sky-Claw cierra la herramienta cuando termine."
                ),
                cota=capacidad.gracia_externa_segundos,
            )
            await conductor.esperar_fin_y_cerrar(ctx, ledger, proceso_vivo=_vivo)
        except DesatendidoError as exc:
            raise self._corte_desatendido(
                preparacion.interaccion, exc.codigo, exc.detalle, tool_name=tool_name
            ) from exc
        finally:
            logger.info(
                "%s desatendido: ledger de acciones %s",
                tool_name,
                [(e.accion_id, e.estado.value, e.hresult) for e in ledger.entradas],
            )

    async def _package_output_as_mod(
        self,
        output_path: pathlib.Path,
        mod_name: str,
        *,
        preservar_directorio_raiz: bool = False,
        veto_de_rollback: Callable[[], bool] | None = None,
    ) -> pathlib.Path:
        """
        Empaqueta la salida de una herramienta como un mod válido para MO2.

        La sustitución del mod anterior es TRANSACCIONAL (#592 finding 2): el
        destino se aparta con un move-aside O(1) y sólo se descarta cuando la
        versión nueva —copia completa + ``meta.ini``— está confirmada. Ante
        cualquier fallo, el estado previo vuelve byte-exacto.

        Pasos:
        1. Validar ownership de la fuente, forma del árbol y destino no enlazado
        2. Medir el presupuesto de COEXISTENCIA (fuente vs. espacio libre)
        3. Apartar el mod previo (``DirectoryRollback``) y crear el nuevo
        4. Copiar el contenido de output_path o preservar esa raíz Data-relative
        5. Generar meta.ini válido, y recién entonces descartar el backup
        6. Exigir que el rollback haya CONFIRMADO su finalización (review F4):
           `finalization_completed=False` ⇒ fallo cerrado, nunca éxito

        Contrato de éxito (review F4 del PR #709): este método devuelve
        ``mod_path`` SÓLO si el ``DirectoryRollback`` cerró con
        ``finalization_completed=True``. Una copia completa **no** demuestra una
        finalización autorizada: si el veto denegó el descarte, si el descarte
        falló, o si el validador final rechazó el target, el backup recuperable
        se preserva y la corrida sale por ``DynDOLODValidationError`` — con el
        residuo nombrado en el mensaje y la causa del descarte encadenada cuando
        existe. La excepción original del body nunca se enmascara: el chequeo
        vive sólo en el camino limpio.

        Args:
            output_path: Path al directorio de salida de la herramienta.
            mod_name: Nombre del mod a crear.
            preservar_directorio_raiz: Si es True, copia ``output_path`` como
                hijo del mod. TexGen lo necesita porque su artefacto físico es
                ``root/textures`` y ``textures`` forma parte del layout Data.
            veto_de_rollback: Veto consultado justo antes de restaurar el mod
                previo. El servicio pasa el MISMO criterio que usa para sus
                ``DirectoryRollback`` (``not lock.lease_lost``): sin exclusividad
                no se restaura, porque hacerlo pisaría la salida de un dueño
                concurrente. ``None`` = runner directo de test/rig, sin leases
                que consultar: se restaura.

        Returns:
            pathlib.Path: Ruta al directorio del mod creado.

        Raises:
            DynDOLODValidationError: Si falla la creación del mod.
        """
        mod_path = self._config.mo2_mods_path / mod_name

        logger.info("Empaquetando mod: %s -> %s", output_path, mod_path)

        # P2.2 — FENCE antes del packaging: copiar es una mutación que lee el
        # root exclusivo de la herramienta; si la lease de ownership vivo se
        # perdió, otro proceso puede estar mutando ese root y los bytes leídos no
        # serían atribuibles a esta corrida. Fail-closed antes de tocar `mods/`.
        if self._config.fence_ownership is not None:
            await self._config.fence_ownership()

        try:
            # OWNERSHIP antes que existencia: la FAMILIA ``<external>/DynDOLOD`` es
            # un namespace que CONTIENE a los dos subroots de herramienta, así que
            # sus hijos no se pueden atribuir a una sola. Empaquetarla entera
            # copiaría artefactos de TexGen dentro de "DynDOLOD Output", y el
            # operador terminaría con el mismo contenido desplegado por dos mods
            # distintos (review de #493, hallazgo A). P2.1 separó los subroots:
            # cada herramienta escribe en el suyo, y ESOS sí son unidades propias.
            #
            # Se prohíbe el OWNERSHIP, no la DETECCIÓN: ``_candidatos_de_salida``
            # sigue reconociendo el root de cada herramienta (interpretación B de
            # ``-o:``, gateada por ``DynDOLOD.esp``), porque saber DÓNDE escribió
            # la herramienta es una pregunta distinta de a quién pertenece lo que
            # hay ahí. Y no se filtra por nombre: excluir ``textures`` dejaría
            # pasar cualquier otro hijo ajeno de la familia —un ``DynDOLOD_Output``
            # de una corrida anterior, un backup de move-aside— con el mismo
            # resultado. Lo que no es empaquetable es el DIRECTORIO de FAMILIA, no
            # una lista de sus hijos.
            #
            # Está PRIMERO, antes del chequeo de existencia, porque la respuesta no
            # depende del estado del disco: la raíz compartida no es una unidad
            # empaquetable ni cuando está poblada ni cuando no.
            if self._es_la_raiz_administrada(output_path):
                raise DynDOLODValidationError(
                    f"'{output_path}' es la raíz de FAMILIA (namespace) que contiene a los subroots "
                    f"exclusivos de TexGen y DynDOLOD, no una salida propia de una herramienta: no se "
                    f"puede empaquetar como '{mod_name}' sin atribuirle hijos que pueden ser de la otra. "
                    "La herramienta escribió en el namespace compartido en vez de en su subroot de "
                    "staging; revisá el destino real de la corrida antes de reintentar.",
                    output_path=output_path,
                )

            # P2.2 — OWNERSHIP de la fuente: el mod sólo copia bytes del subroot de
            # SU herramienta. Un path fuera (familia, sibling, legacy, exterior) o
            # un enlace que resuelve afuera es fail-closed.
            await self._exigir_fuente_del_subroot(output_path, mod_name)

            # R2 — RUNNER_P1_REPARSE_COPY: el guard del subroot cubre la cadena
            # root→source, no los descendientes. Recorrer el árbol ANTES de
            # `exists`/`iterdir` (que seguirían una raíz redirigida), y antes de
            # cualquier mutación del mod previo. La clasificación central mira
            # cada entrada sin seguirla; no se autoriza `copytree` con un árbol
            # que el inventario link-aware omitiría.
            #
            # El scan también corre en una Task privada con terminal handoff:
            # cancelar `to_thread` sólo cancelaría el await, no el hilo que puede
            # conservar handles del workspace. Esperar el mismo handoff de R1
            # impide que rollback/lease avancen, y propaga CancelledError antes
            # de entrar al worker mutante de abajo.
            try:
                worker_scan = asyncio.create_task(asyncio.to_thread(exigir_arbol_copiable_sin_reparse, output_path))
                await _esperar_terminalidad_del_worker(worker_scan)
            except FileNotFoundError as exc:
                raise DynDOLODValidationError(
                    f"Output directory does not exist: {output_path}",
                    output_path=output_path,
                ) from exc
            except OSError as exc:
                raise DynDOLODValidationError(
                    f"No se puede empaquetar la fuente '{output_path}' para '{mod_name}': {exc}",
                    output_path=output_path,
                ) from exc

            # Verificar que el directorio de salida existe
            if not output_path.exists():
                raise DynDOLODValidationError(
                    f"Output directory does not exist: {output_path}",
                    output_path=output_path,
                )

            # Verificar que tiene contenido
            if not any(output_path.iterdir()):
                raise DynDOLODValidationError(
                    f"Output directory is empty: {output_path}",
                    output_path=output_path,
                )

            # Fail-closed si el destino es un enlace: `mod_path` cuelga de
            # `mods/` del usuario, y el borrado de abajo destruiría el árbol al
            # que apunta en vez del output previo de DynDOLOD. Mismo criterio y
            # mismo orden que `grass_profile.build_config_mod` y
            # `vfs.delete_mod_files`.
            try:
                tipo_de_enlace = await asyncio.to_thread(link_kind_or_raise_with_retry, mod_path)
            except OSError as exc:
                raise DynDOLODValidationError(
                    f"No se pudo inspeccionar el mod de salida '{mod_name}' antes de limpiarlo: {exc}",
                    output_path=mod_path,
                ) from exc
            if tipo_de_enlace is not None:
                raise DynDOLODValidationError(
                    f"El mod de salida '{mod_name}' es un enlace ({tipo_de_enlace}), no un "
                    "directorio real: limpiarlo borraría el árbol al que apunta. Reemplazá "
                    "el enlace por una carpeta real para empaquetar la salida.",
                    output_path=mod_path,
                )

            # #592 finding 2 — PRESUPUESTO ANTES DE MUTAR NADA.
            #
            # El orden anterior era `rmtree_link_aware(mod_path)` → medir →
            # `copytree`: el mod anterior desaparecía ANTES de saber si el nuevo
            # podía empaquetarse, y con `create_snapshot=False` —renuncia válida
            # del operador— ningún `DirectoryRollback` del servicio lo cubría. Un
            # ENOSPC, una copia parcial o un `meta.ini` fallido dejaban al
            # operador sin la última generación de LODs.
            #
            # El presupuesto es de COEXISTENCIA, no de "espacio recuperable": el
            # mod previo sigue ocupando su lugar hasta que el nuevo esté completo,
            # así que `shutil.disk_usage` —medido con el árbol anterior todavía en
            # disco— es el número honesto. Borrar el previo para liberar espacio y
            # medir después es exactamente el defecto: con 500 MiB libres, un
            # previo de 2 GiB y un nuevo de 3 GiB, la cuenta "corregida" daría
            # 2,5 GiB y seguiría rechazando, pero habiendo ya destruido el previo.
            #
            # Medir acá —y no dentro del worker mutante— es lo que hace que un
            # rechazo por capacidad no mute el destino.
            #
            # El scan NO puede ser un `to_thread` pelado (review Codex #709 F1):
            # `_bytes_del_arbol` recorre TODO el árbol fuente —miles de archivos
            # en una salida real de DynDOLOD—, y cancelar el `await` no detiene el
            # hilo. El hilo seguiría con handles abiertos dentro de un root que el
            # unwind va a RENOMBRAR (los `DirectoryRollback` del servicio) mientras
            # las leases de etapa 9 se sueltan y otro dueño puede adquirir el
            # workspace. Es el mismo modo de falla que R1/R2 cerraron para el
            # pre-scan y para el worker mutante, así que usa la MISMA primitiva:
            # Task propia + terminal handoff. Sigue corriendo ANTES de cualquier
            # mutación del destino, que es lo que exige el presupuesto.
            def _presupuesto() -> tuple[int, int]:
                return _bytes_del_arbol(output_path), _espacio_libre_en(mod_path.parent)

            worker_presupuesto = asyncio.create_task(asyncio.to_thread(_presupuesto))
            await _esperar_terminalidad_del_worker(worker_presupuesto)
            necesarios, disponibles = worker_presupuesto.result()
            if necesarios > disponibles:
                raise DynDOLODValidationError(
                    f"No hay espacio en el volumen de '{mod_path.parent}' para empaquetar "
                    f"'{mod_name}': la fuente pesa {necesarios} bytes y hay {disponibles} libres. "
                    "El mod previo se conserva hasta que el nuevo esté completo, así que el "
                    "presupuesto exige que ambos coexistan y no se libera borrándolo. "
                    "El staging raw y sus backups quedan intactos; liberá espacio y reintentá.",
                    output_path=output_path,
                )

            def _empaquetar_sincrono() -> None:
                # Todo el cuerpo de abajo es I/O bloqueante — copiar la salida
                # de DynDOLOD mueve miles de archivos de LOD, texturas y
                # meshes. Un solo `to_thread` para toda la fase, no uno por
                # llamada: el mismo idioma que `snapshot_manager.py` usa para
                # sus fases de borrado/copia (`_limpiar`, `_calc_dir_size_and_remove`).
                # Correrlo en el hilo del event loop congelaba la UI de
                # NiceGUI y desconectaba WebSockets durante el empaquetado.
                #
                # Acá NO hay `rmtree` del mod previo: el `DirectoryRollback` de
                # afuera ya lo apartó con un rename O(1), así que `mod_path` no
                # existe (o no existía nunca, en una primera instalación).
                mod_path.mkdir(parents=True, exist_ok=True)

                # TexGen entrega ``root/textures`` como artefacto/fuente exacta,
                # pero el root del mod MO2 tiene que conservar ``textures/``.
                # DynDOLOD, en cambio, ya entrega un staging cuyo CONTENIDO es
                # Data-relative y conserva el comportamiento histórico.
                items = [output_path] if preservar_directorio_raiz else list(output_path.iterdir())
                for item in items:
                    src = item
                    dst = mod_path / item.name
                    if src.is_dir():
                        shutil.copytree(src, dst)
                    else:
                        shutil.copy2(src, dst)

                # Generar meta.ini
                self._generate_meta_ini(mod_path, mod_name)

            # #592 finding 2 — SUSTITUCIÓN TRANSACCIONAL DEL MOD ANTERIOR.
            #
            # Propiedad del mecanismo, no recordatorio de proceso: *el mod previo
            # sólo puede desaparecer cuando existe una versión nueva completa y
            # confirmada*. `DirectoryRollback` implementa exactamente ese
            # protocolo —move-aside O(1) a un hermano con nombre exclusivo,
            # restore ante CUALQUIER fallo, descarte recién tras el éxito— y ya
            # está probado en el paquete. En particular:
            #
            #   * con `create_snapshot=True` el servicio ya apartó `mod_path`
            #     antes del run (y lo recreó vacío, que se descarta abajo), así que
            #     acá no hay nada que mover (no hay doble move-aside ni doble
            #     rollback);
            #   * el residuo se llama `<name>.rollback-<nonce>`, que es
            #     exactamente la forma que `rollback_reconciler` enumera para el
            #     productor `dyndolod`: una muerte dura entre el move-aside y la
            #     copia se recupera en el arranque siguiente sin inventar un
            #     segundo sistema de recovery;
            #   * `limpiar_readonly_al_borrar=True` porque este árbol lo generó
            #     una herramienta externa de Windows y puede venir con
            #     `FILE_ATTRIBUTE_READONLY` — sin el flag, el descarte del backup
            #     falla en el camino de ÉXITO y deja el residuo huérfano;
            #   * `should_rollback=veto_de_rollback` es el MISMO veto de lease que
            #     el servicio usa para sus propios `DirectoryRollback`: sin
            #     exclusividad no se restaura, porque hacerlo pisaría la salida de
            #     un dueño concurrente (el backup queda para recuperación manual).
            # R0 brokered 1: con `create_snapshot=True` el servicio apartó el mod y
            # lo recreó VACÍO (el perfil lo sigue habilitando). Esa carpeta —y sólo
            # ésa, la que el servicio declara— no protege nada: se descarta acá para que el move-aside de abajo no deje
            # un SEGUNDO backup del mismo mod —vacío— que la recuperación de
            # arranque tendría que desambiguar. Sigue valiendo "no hay doble
            # move-aside". `rmdir` falla si tiene contenido: un mod previo real
            # (create_snapshot=False) se aparta como siempre.
            # Hasta terminal: una cancelación no suelta el rollback ni la lease con
            # el `rmdir` todavía en vuelo (review Codex P1, PR #993).
            if mod_path in _MODS_RECREADOS_VACIOS.get():
                await mutar_hasta_terminal(descartar_si_es_carpeta_vacia, mod_path)
            async with DirectoryRollback(
                mod_path,
                should_rollback=veto_de_rollback,
                limpiar_readonly_al_borrar=True,
            ) as rollback:
                # R1 — RUNNER_P1_PACKAGING_CANCEL: `_empaquetar_sincrono` muta disco
                # y su hilo nativo NO se puede cancelar cancelando el await. Task
                # propia + terminal handoff común: ninguna cancelación (ni repetida)
                # suelta al caller antes de que el worker sea terminal — recién
                # entonces puede empezar rollback/cleanup/lease release. Y el
                # `__aexit__` de arriba corre DESPUÉS, así que el orden
                # `worker_terminal < rollback < lease_released` se conserva.
                worker_mutante = asyncio.create_task(asyncio.to_thread(_empaquetar_sincrono))
                await _esperar_terminalidad_del_worker(worker_mutante)

                # Review Codex #709 F2 — FENCE FRESCO antes de tomar el camino de
                # ÉXITO.
                #
                # `should_rollback` sólo se consulta en el camino de EXCEPCIÓN (o
                # al restaurar un target vacío). Si la lease de etapa 9 se pierde
                # DURANTE la copia y el worker igual termina bien, `__aexit__`
                # tomaría el camino de éxito y descartaría el backup del mod
                # previo SIN consultar nada: la corrida declararía éxito sobre
                # bytes que ya no son atribuibles a ella —el mismo motivo por el
                # que existe el fence previo al packaging— y borraría la última
                # copia buena. Fencear acá convierte la pérdida de lease en una
                # excepción DENTRO del `async with`, así el veto ve el fallo, el
                # restore se omite y el backup queda para recuperación manual en
                # vez de descartarse.
                if self._config.fence_ownership is not None:
                    await self._config.fence_ownership()

            # Review F4 del PR #709 — UNA COPIA COMPLETA NO DEMUESTRA UNA
            # FINALIZACIÓN AUTORIZADA.
            #
            # F3 preservó el backup cuando la lease se pierde dentro del cleanup,
            # pero el runner seguía saliendo por acá como si nada: nadie leía
            # `finalization_completed`, así que se logueaba "Mod empaquetado
            # exitosamente" y se devolvía `mod_path` con el rollback SIN
            # confirmar. Es un falso éxito por partida doble: (a) los bytes que
            # esta corrida escribió dejaron de ser atribuibles a ella en el
            # momento en que perdió la exclusividad —otro dueño pudo tomar el
            # recurso en esa ventana— y (b) el pipeline seguía hacia una etapa
            # que depende de un packaging no confirmado.
            #
            # `finalization_completed` es la ÚNICA señal honesta de que el
            # protocolo cerró: queda en `False` cuando el veto denegó el descarte,
            # cuando el descarte falló con `OSError` y cuando el validador final
            # rechazó el target. En los tres casos la respuesta correcta es la
            # misma —fail-closed— y el backup recuperable ya está preservado en
            # disco por el propio protocolo: no se restaura encima de un posible
            # nuevo dueño ni se descarta sin autoridad vigente.
            #
            # El corte se hace ACÁ y no dentro de `DirectoryRollback.__aexit__` a
            # propósito: otros consumidores dependen de su contrato best-effort
            # —nunca lanzar, nunca enmascarar la excepción del body— y volverlo
            # fail-closed globalmente les cambiaría el comportamiento. La
            # política de "esto es un fallo" es de quien empaqueta.
            if not rollback.finalization_completed:
                destino_del_backup = (
                    f"el backup del mod anterior quedó en '{rollback.backup}', intacto para recuperación manual."
                    if rollback.backup is not None
                    else "no había un mod anterior que preservar (primera instalación)."
                )
                error = DynDOLODValidationError(
                    f"Empaquetado de '{mod_name}' NO confirmado: la finalización del rollback no se "
                    f"completó (`finalization_completed=False`), así que la corrida no puede declarar "
                    f"éxito sobre bytes que ya no son atribuibles a ella. El mod nuevo quedó en "
                    f"'{mod_path}'; {destino_del_backup}",
                    output_path=mod_path,
                )
                # La causa del descarte fallido, si la hubo, viaja encadenada:
                # `__aexit__` la traga por diseño y sin esto se perdía.
                if rollback.cleanup_error is not None:
                    raise error from rollback.cleanup_error
                raise error

            logger.info("Mod empaquetado exitosamente: %s", mod_path)
            return mod_path

        except DynDOLODValidationError:
            raise
        except PermissionError as e:
            raise DynDOLODValidationError(
                f"Permission denied creating mod: {e}",
                output_path=mod_path,
            ) from e
        except OSError as e:
            raise DynDOLODValidationError(
                f"Failed to package mod: {e}",
                output_path=mod_path,
            ) from e

    async def _verificar_handoff_de_texgen(self, request: TexGenHandoffRequest) -> TexGenHandoffResult:
        """Gate de handoff TexGen → DynDOLOD: autoridad del artifact + capability del backend.

        Dos piezas, y cada una prueba una propiedad distinta (no se solapan):

        1. **Autoridad del artifact** (backend-neutral, acá): si el caller aportó
           la identidad durable (``request.authorized``), el árbol autorizado se
           vuelve a digerir y se compara (digest/files/bytes). Cierra la ventana
           entre la consulta de resume y el spawn: un artifact mutado después de
           la identidad durable bloquea aunque la consulta previa haya coincidido.
        2. **Visibilidad en el namespace del consumidor** (capability explícita
           ``verify_texgen_handoff`` de la strategy): standalone responde sobre el
           ``Data`` físico; brokered sobre el perfil MO2 + USVFS.

        Fail-closed en cada capa. Un objeto que implementa ``spawn`` pero no la
        capability de verificación NO obtiene un default permisivo: sin la
        capability no hay forma de demostrar que DynDOLOD verá el TexGen Output
        autorizado, y el gate bloquea. El runner jamás pregunta ``isinstance``
        del backend: una sola llamada polimórfica.
        """
        if request.authorized is not None:
            esperado = request.authorized
            try:
                observado = await asyncio.to_thread(digest_arbol, request.staging)
            except OSError as e:
                return TexGenHandoffResult.bloqueado(
                    f"No se pudo identificar el artifact '{request.staging}' contra la identidad durable "
                    f"autorizada: {e}. No se lanza DynDOLOD sobre bytes inverificables."
                )
            if (observado.digest, observado.files, observado.bytes) != (
                esperado.digest,
                esperado.files,
                esperado.bytes,
            ):
                return TexGenHandoffResult.bloqueado(
                    f"El artifact '{request.staging}' cambió después de su identidad durable "
                    f"(autorizado: {esperado.files} archivo(s)/{esperado.bytes} byte(s)/{esperado.digest[:12]}; "
                    f"observado: {observado.files} archivo(s)/{observado.bytes} byte(s)/{observado.digest[:12]}): "
                    "no se lanza DynDOLOD sobre bytes que no se pueden atribuir."
                )
        verificar = getattr(self._spawn_strategy, "verify_texgen_handoff", None)
        if not callable(verificar):
            return TexGenHandoffResult.bloqueado(
                f"el backend de spawn {type(self._spawn_strategy).__name__} no expone la capability "
                "verify_texgen_handoff: sin ella no se puede demostrar que DynDOLOD verá el TexGen "
                "Output autorizado"
            )
        resultado = await verificar(request)
        if not isinstance(resultado, TexGenHandoffResult):
            return TexGenHandoffResult.bloqueado(
                f"verify_texgen_handoff devolvió {type(resultado).__name__} en vez de "
                "TexGenHandoffResult: fuera de contrato, se bloquea cerrado"
            )
        return resultado

    async def run_full_pipeline(
        self,
        run_texgen: bool = True,
        preset: str = "Medium",
        texgen_args: list[str] | None = None,
        dyndolod_args: list[str] | None = None,
        *,
        expected_profile: str | None = None,
        authorized_identity: TreeDigest | None = None,
        veto_de_rollback: Callable[[], bool] | None = None,
        modo_de_interaccion: ModoDeInteraccion = ModoDeInteraccion.ASISTIDO,
        interaccion: InteraccionDeCorrida | None = None,
    ) -> DynDOLODPipelineResult:
        """
        Ejecuta el pipeline completo: TexGen → Empaquetado → DynDOLOD → Empaquetado.

        Flujo:
        1. Ejecutar TexGen (si run_texgen=True)
        2. Empaquetar ``textures`` como "TexGen Output", preservando esa raíz
        3. Verificar el HANDOFF de esa salida bajo el namespace en el que
           DynDOLOD la va a leer. Empaquetar en ``mods/`` no lo demuestra. El
           dominio de la prueba lo elige el backend por su capability
           ``verify_texgen_handoff``: standalone exige visibilidad byte-exact en
           el ``-d:<Data>`` físico; brokered exige perfil MO2 correcto, mod
           habilitado y efectivo, identidad del artifact y evidencia runtime
           USVFS. Sin esa prueba, fail-closed — DynDOLOD no se lanza.
        4. Ejecutar DynDOLOD — SÓLO si la etapa TexGen de esta corrida quedó apta:
           veredicto válido, output atribuible, packaging exitoso y handoff
           demostrado. Cualquier fallo anterior corta ANTES del spawn.
        5. Empaquetar DynDOLOD_Output como "DynDOLOD Output"

        Args:
            run_texgen: Si True, ejecuta TexGen antes de DynDOLOD.
            preset: Nivel de calidad para DynDOLOD (Low, Medium, High).
            texgen_args: Argumentos adicionales para TexGen.
            dyndolod_args: Argumentos adicionales para DynDOLOD.
            expected_profile: perfil MO2 dueño del artifact (el que usará el
                VfsJob de DynDOLOD). El gate brokered lo exige coincidente con
                el perfil del backend; ``None`` es UNKNOWN y bloquea ahí.
            authorized_identity: identidad durable (digest/files/bytes) del
                artifact cuando existe un handoff que la certifica; el gate la
                re-verifica cerca del spawn. ``None`` = sin autoridad durable
                previa (primera corrida, camino legacy).
            veto_de_rollback: veto consultado antes de restaurar el mod previo
                en la sustitución transaccional de ``_package_output_as_mod``
                (#592 finding 2). El servicio pasa el mismo criterio que usa
                para sus ``DirectoryRollback``; ``None`` = runner directo de
                test/rig, sin leases que consultar.
            modo_de_interaccion: ASISTIDO (protocolo T5-v2, default histórico) o
                DESATENDIDO (#661: contrato de build + aprobación remota de la
                configuración + driver UIA). Sin fallback entre los dos.
            interaccion: la interacción DESATENDIDA que el caller ya aprobó
                antes de su lock (:meth:`preparar_interaccion_desatendida`).
                ``None`` = se prepara acá (runner directo de rig/tests).

        Returns:
            DynDOLODPipelineResult con resultados completos.
        """
        logger.info(
            "Iniciando pipeline DynDOLOD completo: run_texgen=%s, preset=%s, modo=%s",
            run_texgen,
            preset,
            modo_de_interaccion.value,
        )

        # #661: la interacción se decide UNA vez por corrida y viaja explícita a
        # los dos lanzadores. En modo desatendido incluye la aprobación remota de
        # la configuración; un corte acá no spawnea nada.
        preparacion_de_corrida = await self._preparar_interaccion(
            modo_de_interaccion,
            run_texgen=run_texgen,
            preset=preset,
            preparada=interaccion,
        )
        if isinstance(preparacion_de_corrida, DynDOLODPipelineResult):
            return preparacion_de_corrida
        interaccion = preparacion_de_corrida

        errors: list[str] = []
        texgen_result: ToolExecutionResult | None = None
        dyndolod_result: ToolExecutionResult | None = None
        texgen_mod_path: pathlib.Path | None = None
        dyndolod_mod_path: pathlib.Path | None = None
        # C (review de #493): el gate de VISIBILIDAD. Mide exactamente eso —que la
        # salida que ESTA corrida generó es visible en el namespace que DynDOLOD
        # va a abrir (``Data`` físico standalone, overlay MO2/USVFS brokered)— y
        # nada más. Arranca en True porque sin `run_texgen` no hay salida nueva
        # cuya visibilidad afirmar: con la etapa apagada esa proposición no tiene
        # sujeto. Bajarlo NO autoriza DynDOLOD por sí solo: el spawn lo decide el
        # gate del paso 2, que además exige que la etapa TexGen de esta corrida
        # haya quedado apta (ver `dyndolod_bloqueado_por`).
        handoff_verificado = True
        #: F1: sube SÓLO cuando el corte es "falta la acción humana de handoff",
        #: nunca cuando algo se rompió. Es la condición que autoriza al servicio a
        #: preservar el mod de TexGen, así que un `True` de más equivale a dejar en
        #: disco una mutación de una corrida fallida.
        needs_deployment = False
        #: CUÁL acción humana completa el handoff (physical_deployment /
        #: profile_enablement). Lo decide el veredicto del gate; con needs=False
        #: es irrelevante y viaja en None.
        handoff_pending_action: HandoffPendingAction | None = None
        #: Estado EXACTO aprobado por el gate (binding anti-TOCTOU). Se threada
        #: hasta ``spawn``, que lo revalida en su boundary antes de abrir el
        #: proceso: la ventana entre la prueba y el spawn no puede autorizar un
        #: estado que nadie aprobó. ``None`` = gate no corrió (legacy).
        handoff_para_spawn: TexGenHandoffApproval | None = None
        #: Causa honesta del último bloqueo de handoff (para el gate del paso 2).
        handoff_motivo: str | None = None
        # D2 (PR #493): sube ANTES de invocar el empaquetado de TexGen. Es la
        # evidencia que el servicio usa para distinguir la clase A del supersede
        # ("el artifact empaquetado nunca se tocó") de B/C ("el reemplazo
        # empezó y puede no ser restaurable"). El empaquetado es la ÚNICA
        # mutación del artifact final; TexGen solo escribe el staging crudo.
        texgen_packaging_attempted = False

        # Paso 1: Ejecutar TexGen si está habilitado
        if run_texgen:
            try:
                texgen_result = await self.run_texgen(extra_args=texgen_args, interaccion=interaccion)

                if texgen_result.success and texgen_result.output_path:
                    # Empaquetar TexGen Output
                    try:
                        texgen_packaging_attempted = True
                        texgen_mod_path = await self._package_output_as_mod(
                            texgen_result.output_path,
                            self.TEXGEN_MOD_NAME,
                            preservar_directorio_raiz=True,
                            veto_de_rollback=veto_de_rollback,
                        )
                    except DynDOLODValidationError as e:
                        errors.append(f"Failed to package TexGen output: {e}")
                        # CON etapa: el mod de TexGen no llegó a `mods/`, así que
                        # MO2 no despliega sus texturas y la etapa no produjo su
                        # resultado. La fórmula de `success` de más abajo ahora lo
                        # mira (antes exigía solo que TexGen hubiera ANDADO, y este
                        # registro quedaba como única señal de una corrida que se
                        # reportaba exitosa), así que el agregado también se emite:
                        # dos registros del runner para un incidente, uno con la
                        # causa y otro con el resultado, que es la forma normal.
                        logger.error(
                            "Error empaquetando TexGen: %s",
                            e,
                            extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
                        )

                    # C (review de #493): empaquetar NO es desplegar, y ÉSTE es el
                    # único momento en que la diferencia se puede afirmar — con la
                    # salida de esta corrida ya en la mano y ANTES de gastar los
                    # 30+ min de DynDOLOD.
                    #
                    # El handoff se demuestra en el NAMESPACE DEL BACKEND que va a
                    # consumir el artifact (capability `verify_texgen_handoff`):
                    # standalone lanza DynDOLOD contra el `-d:<Data>` FÍSICO y
                    # exige el árbol materializado byte a byte; brokered lo lanza
                    # bajo la USVFS de MO2 y exige perfil correcto, mod habilitado
                    # y efectivo, identidad del artifact y evidencia runtime USVFS.
                    # Empaquetar en `<mo2>/mods` no lo demuestra en NINGUNO de los
                    # dos dominios. Sin esa prueba, fail-closed: DynDOLOD generaba
                    # LODs contra texturas que nunca vio, salía con código 0 y el
                    # pipeline reportaba verde.
                    #
                    # Cuelga de `texgen_mod_path`, o sea de la cadena completa
                    # (corrida → veredicto → empaquetado → visibilidad): si el
                    # empaquetado ya falló, el pipeline sale rojo por su cuenta y
                    # esa consecuencia transaccional está decidida aparte (review
                    # Qodo #471). Este gate agrega UN corte nuevo, no reabre ése.
                    if texgen_mod_path is not None:
                        data_dir = self._config.data_dir
                        if data_dir is None:
                            handoff_verificado = False
                            errors.append(
                                "No hay un Data configurado contra el cual verificar que la salida "
                                "de TexGen sea visible para DynDOLOD."
                            )
                        else:
                            veredicto_handoff = await self._verificar_handoff_de_texgen(
                                TexGenHandoffRequest(
                                    mod_name=self.TEXGEN_MOD_NAME,
                                    staging=texgen_result.output_path,
                                    data_dir=data_dir,
                                    expected_profile=expected_profile,
                                    # Primera corrida: la autoridad es el staging
                                    # born-empty de ESTA corrida; no hay handoff
                                    # durable previo que consulte.
                                    authorized=None,
                                )
                            )
                            # verified ⟺ approval presente (invariante del tipo):
                            # el estado aprobado viaja al spawn aunque el corte
                            # posterior lo pueda volver irrelevante.
                            handoff_para_spawn = veredicto_handoff.approval
                            if not veredicto_handoff.verified:
                                handoff_verificado = False
                                handoff_motivo = veredicto_handoff.reason
                                # F1 (review de #493): acá —y sólo acá— el rojo NO
                                # es un fallo de herramienta. TexGen corrió, su
                                # veredicto pasó y su mod quedó empaquetado y
                                # validado en `mods/`; lo único que falta es la
                                # ACCIÓN HUMANA de handoff que el backend declara
                                # (materializar el árbol en el Data físico /
                                # habilitar el mod en el perfil MO2 — Sky-Claw no
                                # edita modlist.txt). Marcarla es lo que le permite
                                # al servicio PRESERVAR ese mod en vez de revertirlo:
                                # sin esta distinción, el rollback borraba exactamente
                                # el artefacto que el mensaje de error manda entregar,
                                # y el reintento regeneraba lo mismo para volver a
                                # fallar. Un bloqueo duro (drift, identidad dudosa,
                                # bridge caído) viene sin acción pendiente y NO se
                                # preserva como "listo para entregar".
                                if veredicto_handoff.pending_action is not None:
                                    needs_deployment = True
                                    handoff_pending_action = veredicto_handoff.pending_action
                                errors.append(veredicto_handoff.reason)
                                logger.error(
                                    "El handoff de TexGen no está demostrado para DynDOLOD: %s",
                                    veredicto_handoff.reason,
                                    extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
                                )
                elif not texgen_result.success:
                    errors.extend(texgen_result.errors)
                else:
                    # F3 (éxito inconsistente): `success=True` sin `output_path`.
                    # El post-check resuelve la salida antes de construir el
                    # resultado, así que un None acá significa que no hay árbol
                    # atribuible: nada que empaquetar ni cuya visibilidad
                    # verificar. Antes este estado caía ENTRE las dos ramas de
                    # arriba sin agregar ningún error y DynDOLOD arrancaba igual.
                    errors.append(
                        "TexGen reportó éxito pero no dejó un output_path atribuible: sin su "
                        "salida no hay nada que empaquetar ni cuya visibilidad verificar."
                    )

            except DynDOLODExecutionError as e:
                errors.append(f"TexGen execution failed: {e}")
                # Primer registro del incidente: `run_texgen` relanza esta familia
                # sin loguear (`except DynDOLODExecutionError: raise`) para no
                # duplicar, así que la etapa tiene que salir de acá.
                logger.error(
                    "Error ejecutando TexGen: %s",
                    e,
                    extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
                )
                texgen_result = ToolExecutionResult(
                    success=False,
                    tool_name="TexGen",
                    return_code=e.return_code or -1,
                    stdout="",
                    stderr=e.stderr or "",
                    errors=[str(e)],
                )
        else:
            # F1-resume: la continuación después de un despliegue. Sin `run_texgen`
            # no hay salida NUEVA que gatear, pero sí puede haber una salida
            # PRESERVADA de una corrida anterior que cortó por visibilidad — y ésa
            # es justamente la que el operador acaba de materializar. Verificarla
            # contra el `Data` cierra el ciclo sin volver a correr TexGen, que es
            # lo que exige no depender de que el binario sea determinista: la
            # autoridad es el artefacto guardado, no una regeneración que podría
            # diferir.
            #
            # Cuelga de que el mod EXISTA, y ése es el recorte que no rompe el uso
            # legítimo preexistente: "DynDOLOD sin TexGen porque sus texturas ya
            # existen" sigue funcionando igual cuando Sky-Claw nunca empaquetó un
            # TexGen Output. Si el mod está, en cambio, es el artefacto de este
            # pipeline y DynDOLOD tiene que ver EXACTAMENTE esos bytes: dejarlo
            # pasar por `exists()` sería el mismo falso verde que el gate C cierra
            # una capa más arriba.
            mods_path = self._config.mo2_mods_path
            data_dir = self._config.data_dir
            staging_preservado = (
                mods_path / self.TEXGEN_MOD_NAME / self.TEXGEN_OUTPUT_NAME if mods_path is not None else None
            )
            if staging_preservado is not None and staging_preservado.is_dir():
                if data_dir is None:
                    handoff_verificado = False
                    errors.append(
                        "Hay un TexGen Output empaquetado pero no hay un Data configurado contra el "
                        "cual verificar que sea visible para DynDOLOD."
                    )
                else:
                    veredicto_handoff = await self._verificar_handoff_de_texgen(
                        TexGenHandoffRequest(
                            mod_name=self.TEXGEN_MOD_NAME,
                            staging=staging_preservado,
                            data_dir=data_dir,
                            expected_profile=expected_profile,
                            # Resume: la identidad durable del handoff (si el
                            # servicio la aporta) es la autoridad, y el gate la
                            # re-verifica acá para cerrar la ventana TOCTOU entre
                            # la consulta de resume y el spawn.
                            authorized=authorized_identity,
                        )
                    )
                    handoff_para_spawn = veredicto_handoff.approval
                    if not veredicto_handoff.verified:
                        handoff_verificado = False
                        handoff_motivo = veredicto_handoff.reason
                        if veredicto_handoff.pending_action is not None:
                            needs_deployment = True
                            handoff_pending_action = veredicto_handoff.pending_action
                        errors.append(veredicto_handoff.reason)
                        logger.error(
                            "El handoff del TexGen Output empaquetado no está demostrado para DynDOLOD: %s",
                            veredicto_handoff.reason,
                            extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
                        )

        # Paso 2: Ejecutar DynDOLOD — SÓLO si la etapa TexGen de ESTA corrida
        # quedó apta para el handoff y su salida quedó demostrada ante el `Data`.
        # Con `run_texgen=True` eso exige la cadena completa: veredicto válido →
        # output atribuible → packaging exitoso → visibilidad demostrada.
        # Nota: DynDOLOD puede ejecutarse sin TexGen si sus texturas ya existen.
        #
        # Una sola autoridad decide el spawn: `dyndolod_bloqueado_por` es None
        # exactamente cuando TODAS las condiciones pasan, y su valor cuando no —
        # la razón honesta del corte, que el log nombra en vez de afirmar "no
        # visible" de una salida que quizá nunca existió. No reemplaza a
        # `handoff_verificado` (que sigue midiendo SÓLO visibilidad) ni duplica la
        # fórmula de `success`: computa la franquicia del spawn y deja que la
        # fórmula final —que exige `dyndolod_result` no nulo— haga el resto.
        dyndolod_bloqueado_por: str | None = None
        if run_texgen:
            gate_state = TexGenGateState(
                texgen_result=texgen_result,
                texgen_mod_path=texgen_mod_path,
                handoff_verificado=handoff_verificado,
                data_dir=self._config.data_dir,
                texgen_mod_name=self.TEXGEN_MOD_NAME,
                motivo_handoff=handoff_motivo,
            )
            dyndolod_bloqueado_por = evaluar_gate_texgen(gate_state)
        elif not handoff_verificado:
            if self._config.data_dir is None:
                dyndolod_bloqueado_por = (
                    f"no hay Data configurado para verificar el '{self.TEXGEN_MOD_NAME}' preservado"
                )
            else:
                dyndolod_bloqueado_por = handoff_motivo or (
                    f"el '{self.TEXGEN_MOD_NAME}' preservado no es visible en {self._config.data_dir}"
                )

        if dyndolod_bloqueado_por is not None:
            logger.error(
                "DynDOLOD no se lanza: %s. La etapa se corta ANTES del spawn — es el único punto "
                "donde el fallo cuesta segundos y no 30+ min.",
                dyndolod_bloqueado_por,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
            )
            if not errors:
                errors.append(dyndolod_bloqueado_por)
        else:
            try:
                dyndolod_result = await self.run_dyndolod(
                    preset=preset,
                    extra_args=dyndolod_args,
                    handoff=handoff_para_spawn,
                    interaccion=interaccion,
                )

                if dyndolod_result.success and dyndolod_result.output_path:
                    # Empaquetar DynDOLOD Output
                    try:
                        dyndolod_mod_path = await self._package_output_as_mod(
                            dyndolod_result.output_path,
                            self.DYNDOLLOD_MOD_NAME,
                            veto_de_rollback=veto_de_rollback,
                        )
                    except DynDOLODValidationError as e:
                        errors.append(f"Failed to package DynDOLOD output: {e}")
                        logger.error(
                            "Error empaquetando DynDOLOD: %s",
                            e,
                            extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
                        )
                elif not dyndolod_result.success:
                    errors.extend(dyndolod_result.errors)

            except DynDOLODExecutionError as e:
                errors.append(f"DynDOLOD execution failed: {e}")
                # Ver el gemelo de TexGen: `run_dyndolod` relanza esta familia sin
                # loguear, así que la etapa sale de acá.
                logger.error(
                    "Error ejecutando DynDOLOD: %s",
                    e,
                    extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
                )
                dyndolod_result = ToolExecutionResult(
                    success=False,
                    tool_name="DynDOLOD",
                    return_code=e.return_code or -1,
                    stdout="",
                    stderr=e.stderr or "",
                    errors=[str(e)],
                )

        # Determinar éxito general.
        #
        # Las DOS ramas exigen lo mismo: que la herramienta haya andado Y que su
        # mod se haya empaquetado. La rama de TexGen pedía solo lo primero, y esa
        # asimetría dentro de una sola expresión era un falso verde: la corrida de
        # DynDOLOD sale bien igual y el pipeline reportaba éxito mientras el mod de
        # TexGen nunca llegaba a `mods/` — MO2 no lo despliega y el juego queda con
        # los meshes de LOD sin las texturas que les corresponden.
        #
        # **Este comentario decía que DynDOLOD lee las texturas de TexGen del
        # staging crudo del `-o:` y eso es FALSO para el deployment soportado.**
        # `-o:` es la salida de cada herramienta, no una entrada de la otra:
        # DynDOLOD lee lo que haya en el `-d:<Data>` que recibe, y Sky-Claw corre
        # standalone, así que ese `Data` es el FÍSICO y un mod bajo `<mo2>/mods` no
        # está ahí. La premisa hacía invisible el hallazgo C de #493 — mientras
        # pareciera que el handoff viajaba por el `-o:` compartido, no había nada
        # que verificar. La afirmación correcta es que **empaquetar no es
        # visibilidad**, y por eso DynDOLOD ahora sólo se lanza después de que
        # `verificar_visibilidad_de_texgen` demuestre que la salida de ESTA corrida
        # está, con los mismos bytes, bajo el `Data` que el binario va a abrir.
        # No se reemplaza una afirmación por otra sin ancla: la sostienen
        # `test_no_se_lanza_dyndolod_si_texgen_no_es_visible_en_data` (sin
        # visibilidad no hay spawn) y `test_se_lanza_dyndolod_cuando_texgen_es_
        # visible_en_data` (con visibilidad, sí).
        #
        # Se corrige acá (y no en un PR aparte) porque es este PR el que vuelve la
        # contradicción OBSERVABLE: desde que el fallo del empaquetado lleva
        # `pipeline_stage=9`, un dashboard cuenta un fallo de etapa 9 para un
        # `tx_id` cuyo journal commiteó éxito — dos señales persistidas
        # contradiciéndose sobre la misma transacción (review Qodo, PR #471).
        #
        # CONSECUENCIA, decidida y no lateral (review Qodo, PR #471, "Regresión
        # transaccional"): un fallo SOLO del empaquetado de TexGen tumba la
        # corrida entera — el servicio lanza, el journal no commitea. Es lo
        # correcto y es la doctrina del repo (U-11: no reportar éxito sobre un
        # estado indeterminado; nada de commits parciales): con el mod de TexGen
        # ausente el resultado NO es usable —MO2 no despliega esas texturas y el
        # juego queda con los meshes de LOD sin ellas—, así que "éxito parcial"
        # sería el falso verde de nuevo, con otra cara.
        #
        # Desde el gate fail-stop del paso 2 la consecuencia es MÁS corta de lo
        # que era cuando este comentario se escribió: el empaquetado fallido de
        # TexGen corta ANTES del spawn, así que no hay "mod de DynDOLOD recién
        # empaquetado" que el rollback deba retirar — DynDOLOD ni siquiera
        # arrancó y el único staging que queda es el crudo del `-o:`, que está
        # explícitamente fuera del move-aside. Lo que se pierde sigue siendo
        # acotado y lo que hay que rehacer es la corrida, no trabajo perdido.
        # Anclado en
        # `test_el_empaquetado_fallido_de_texgen_no_commitea_la_transaccion`.
        success = (
            dyndolod_result is not None
            and dyndolod_result.success
            and dyndolod_mod_path is not None
            and (
                not run_texgen or (texgen_result is not None and texgen_result.success and texgen_mod_path is not None)
            )
        )

        result = DynDOLODPipelineResult(
            success=success,
            texgen_result=texgen_result,
            dyndolod_result=dyndolod_result,
            texgen_mod_path=texgen_mod_path,
            dyndolod_mod_path=dyndolod_mod_path,
            errors=errors,
            # `and not success` es defensa en profundidad, no adorno: "hay algo que
            # entregar" y "el pipeline salió bien" son mutuamente excluyentes por
            # construcción —el gate que lo prende también baja `handoff_verificado`
            # y sin él `dyndolod_result` queda en None—, pero el servicio PRESERVA
            # una mutación cuando lee este flag, y un futuro camino que lo prendiera
            # sobre una corrida exitosa dejaría un move-aside sin confirmar.
            needs_deployment=needs_deployment and not success,
            # La acción pendiente sólo significa algo junto al flag: con éxito no
            # hay espera humana, y viajar con valor sería una mentira empaquetada.
            handoff_action=handoff_pending_action if not success else None,
            texgen_packaging_attempted=texgen_packaging_attempted,
            codigos_desatendido=tuple(codigo.value for codigo in interaccion.codigos),
        )

        if result.success:
            logger.info(
                "Pipeline DynDOLOD completado exitosamente: TexGen=%s, DynDOLOD=%s",
                texgen_mod_path,
                dyndolod_mod_path,
            )
        else:
            # SIN `pipeline_stage`, y es el registro más tentador de etiquetar del
            # archivo. Es el AGREGADO —el resultado del pipeline, no la causa— y
            # gemelo exacto de `dyndolod_pipeline_failed` (`_log_result_error`) en
            # el servicio: por construcción repite un incidente que un registro
            # más específico y CON etapa ya reportó antes en este mismo método
            # (fallo del lanzador, del empaquetado, o TexGen sin configurar).
            # Etiquetarlo sumaba una fila más por incidente sobre las dos que ya
            # cuestan las dos capas. Su premisa —nunca es la única señal— la
            # verifican dos tests, uno textual y uno de comportamiento
            # (`test_el_registro_agregado_del_runner_siempre_tiene_companero_con_etapa`
            # y `test_texgen_sin_configurar_emite_un_registro_de_etapa_9`).
            logger.error(
                "Pipeline DynDOLOD falló: %s",
                "; ".join(errors) if errors else "Unknown error",
                extra={"operation_type": "dyndolod_runner_pipeline_failed", "tx_id": _tx_id()},
            )

        return result

    # =========================================================================
    # Métodos Auxiliares
    # =========================================================================

    def _build_xedit_args(self, extra_args: list[str] | None, *, herramienta: HerramientaDynDOLOD) -> list[str]:
        """Construye el argv de TexGen/DynDOLOD contra el contrato verificado.

        Fuente: ``dyndolod.info/Help/Command-Line-Argument`` (doc oficial),
        ``Docs/DynDOLOD-Shortcut.txt`` del paquete y el parser que ambos binarios
        heredan de xEdit (``xeInit.pas``: ``-T:``/``-P:`` con dos puntos y valor).
        El vector viejo (``-game SSE``, ``-p <preset>``, ``-t`` pelado,
        ``--expert``) no existe: se ignora en silencio. ``--expert`` no es un
        argumento (se activa con ``Expert=1`` en el INI) y el preset lo elige el
        humano en el asistente GUI — la etapa 9 es asistida.

        Un ÚNICO helper para los dos ejecutables: comparten el parser; que fueran
        dos funciones distintas es exactamente cómo un fix aterriza en uno y no
        en el otro (el defecto hermano dominante de este repo). P2.1 sólo cambia
        la SELECCIÓN del valor de ``-o:`` según ``herramienta``: cada una recibe
        su subroot exclusivo del layout, nunca la raíz de familia.

        Args:
            extra_args: Argumentos adicionales (API pública existente).
            herramienta: Dueña del ``-o:``. Enum, no string libre: la única
                forma de obtener una raíz es ``layout.raiz_de(herramienta)``,
                que no puede devolver ``family_root``.

        Returns:
            Lista de argumentos para create_subprocess_exec.
        """
        # Game mode: switch suelto, sin valor, desde el campo tipado de la config
        # (decisión única en __post_init__). Sin él DynDOLOD arranca en modo
        # -tes5 (Skyrim LE), busca la clave de registro de LE y muere con
        # "Fatal: Could not determine ... installation path" — el error del rig.
        game_mode = "-tes5vr" if self._config.game_mode == "tes5vr" else "-sse"
        args: list[str] = [game_mode]

        # Los cinco -X: de la doc, un elemento de argv por switch: dos puntos,
        # directorios con \ final y SIN comillas (las pone list2cmdline; ver
        # _switch_de_ruta). -o:/-d:/-t: siempre (tienen default derivado);
        # -m:/-p: solo explícitos. El -o: sale del layout admitido: TexGen y
        # DynDOLOD reciben subroots HERMANOS y distintos, nunca el compartido.
        layout = self._config.output_layout
        raiz_de_salida = layout.raiz_de(herramienta) if layout is not None else None
        switches = (
            ("o", raiz_de_salida, True),
            ("d", self._config.data_dir, True),
            ("m", self._config.ini_dir, True),
            ("p", self._config.plugins_file, False),
            ("t", self._config.temp_dir, True),
        )
        for letra, ruta, es_directorio in switches:
            if ruta is not None:
                args.append(self._switch_de_ruta(letra, ruta, directorio=es_directorio))

        # SIN guard de truthiness: `if extra_args:` mandaba a `""`, `{}`, `0`,
        # `False` y `()` por el camino de "no hay argumentos" en vez del de
        # validación, o sea que la regla (1) no los veía (hallazgo de CodeRabbit
        # en #462). La ausencia se expresa con `None`, y el que decide es
        # `_extra_args_admisibles` — no la truthiness del valor.
        args.extend(self._extra_args_admisibles(extra_args))

        logger.debug("DynDOLOD/TexGen CLI args: %s", self._linea_de_comando(args))
        return args

    @staticmethod
    def _extra_args_admisibles(extra_args: object) -> list[str]:
        """Los ``extra_args`` del caller, o ``DynDOLODValidationError``. Fail-closed.

        **La ausencia se expresa con ``None``, no con "algo falsy".** ``None`` →
        ``[]``; ``[]`` → ``[]``; una ``list[str]`` no vacía pasa por las cuatro
        reglas; **cualquier otra cosa se rechaza, sea falsy o no**. La distinción
        importa porque antes el llamador hacía ``if extra_args:`` y mandaba ``""``,
        ``{}``, ``0``, ``False`` y ``()`` por el camino de "no hay argumentos": la
        regla (1) no llegaba a verlos y un payload con el tipo equivocado se leía
        como "el operador no pidió extras" (hallazgo de CodeRabbit en #462).
        Colapsar esos valores contra ``[]`` es la misma clase de error que despojar
        comillas en silencio — esconde el bug del caller en vez de reportarlo.

        Cuatro reglas, y ninguna normaliza: **rechazan**.

        1. **Tiene que ser ``list[str]`` (o ``None``).** El valor entra por payload
           y los type hints no validan datos en runtime:
           ``GenerateLodsStrategy._filter_payload`` filtra la CLAVE
           (``texgen_args``/``dyndolod_args`` están en ``_VALID_LOD_KEYS``) sin
           mirar el tipo ni el valor. Un ``str`` suelto se extendería **carácter
           por carácter** sobre el argv.
        2. **Ningún elemento puede traer comillas propias.** Arreglar
           :meth:`_switch_de_ruta` y dejar esta puerta abierta es el defecto hermano
           del repo en su forma pura: ``extra_args`` se extendía verbatim, así que un
           ``-o:"C:\\...\\"`` que entre por acá reproduce el
           ``Can not create path C:\\C:\\...`` sin pasar por el helper.
        3. **Ningún elemento puede redefinir un switch administrado**
           (``-o:``/``-d:``/``-m:``/``-p:``/``-t:``, case-insensitive, y también en
           sus formas ``/o:``, con whitespace líder y **peladas**: ``-o``,
           ``/D``, ``-t`` — ver ``_SWITCH_ADMINISTRADO``). Esos cinco tienen
           dueño: :class:`DynDOLODConfig`. Que el payload los re-suministre crea
           dos fuentes de verdad y rompe las premisas del staging, del post-check
           y del rollback — y el parser de xEdit no documenta cuál gana si el
           switch aparece dos veces, así que el resultado sería indeterminado
           además de ambiguo. La forma pelada entra por la misma razón: si el
           parser la honra, es la misma segunda fuente; si no, rechazarla no le
           cuesta nada a ningún caller legítimo. El delimitador es ``:``,
           whitespace o fin del elemento, así que los switches ajenos que
           comparten letra inicial (``-debug``, ``-other``) siguen permitidos.

        4. **Ningún elemento puede introducir un segundo game mode**
           (``-sse``/``-tes5``/``-tes5vr``/… — ver ``_GAME_MODES_ADMINISTRADOS``).
           Lo administra :class:`DynDOLODConfig` por campo tipado, resuelto una
           sola vez en ``__post_init__``. Es un switch SUELTO, sin ``:``, así que
           la regla (3) no lo alcanzaba; y su daño es mayor que el de una ruta
           desviada: ``-tes5`` manda la corrida a buscar la instalación de Skyrim
           LE y muere con ``Could not determine ... installation path`` (el error
           del rig del 2026-08-05), ``-tes5vr`` contra un rig SSE corre con las
           definiciones equivocadas.

        Las (3) y (4) son las correcciones que pidieron las reviews del PR #462
        sobre la (2): con solo la (2), un ``-o:C:\\otra\\ruta\\`` sin comillas
        pasaba y pisaba la raíz administrada, y un ``-tes5`` pelado pasaba y
        cambiaba el juego. `_switch_de_ruta` sigue siendo el ÚNICO constructor de
        los switches de ruta que Sky-Claw administra, y ``_build_xedit_args`` el
        único emisor del game mode.

        Se valida en :meth:`_build_xedit_args` porque es la pieza ÚNICA que los dos
        ejecutables atraviesan: puesta en un solo lanzador, el otro queda sin cubrir.
        ``run_full_pipeline`` ya traduce ``DynDOLODExecutionError`` a un resultado
        fallido, así que esto degrada a rojo reportado, no a excepción sin manejar.

        Sigue fuera de alcance agregar switches ajenos del parser de xEdit
        (``-B:``, ``-C:``, ``-D:``, ``-S:``…): son legítimos como extensión y no
        colisionan con nada que Sky-Claw administre.

        El nombre evita a propósito el prefijo ``_valida``: ese prefijo declara
        pertenencia a la familia del post-check (``test_dyndolod_service.py``,
        "métodos que sondean el disco para dar el veredicto"), y esto no toca disco
        ni decide veredicto. El ancla congelada lo detectó al primer intento.
        """
        # `None` es la ÚNICA forma de decir "sin argumentos extra". Se chequea por
        # identidad y no por truthiness justamente para que `""`/`{}`/`0`/`False`/`()`
        # caigan en el rechazo de abajo en vez de colarse como lista vacía.
        if extra_args is None:
            return []

        if not isinstance(extra_args, list) or not all(isinstance(a, str) for a in extra_args):
            raise DynDOLODValidationError(
                "extra_args tiene que ser list[str] o None: viene de payload y los type hints no "
                "validan en runtime (un str suelto se extendería carácter por carácter). La ausencia "
                "se expresa con None — un valor falsy de otro tipo es un bug del caller, no una lista "
                f"vacía. Recibido: {extra_args!r}"
            )

        con_comillas = [a for a in extra_args if '"' in a]
        if con_comillas:
            raise DynDOLODValidationError(
                "extra_args no puede contener comillas: en un elemento de argv pasan a ser "
                "parte del valor y DynDOLOD muere con 'Can not create path C:\\C:\\...'. "
                f"Pasá la ruta sin comillas. Ofensores: {con_comillas}"
            )

        reservados = [a for a in extra_args if _SWITCH_ADMINISTRADO.match(a)]
        if reservados:
            raise DynDOLODValidationError(
                "extra_args no puede redefinir los switches de ruta que administra DynDOLODConfig "
                "(-o:/-d:/-m:/-p:/-t:): serían dos fuentes de verdad y romperían las premisas del "
                f"staging, el post-check y el rollback. Ofensores: {reservados}"
            )

        modos = [
            a
            for a in extra_args
            if (m := _GAME_MODE_SUELTO.match(a)) and m.group(1).lower() in _GAME_MODES_ADMINISTRADOS
        ]
        if modos:
            raise DynDOLODValidationError(
                "extra_args no puede introducir un segundo game mode: lo administra DynDOLODConfig "
                "(campo `game_mode`, resuelto una sola vez en __post_init__). Un game mode de más no "
                "desvía una ruta, cambia el juego — `-tes5` manda la corrida a buscar la instalación "
                "de Skyrim LE y muere con 'Could not determine installation path', y el parser de "
                f"xEdit no documenta cuál gana si aparecen dos. Ofensores: {modos}"
            )
        return extra_args

    @staticmethod
    def _linea_de_comando(args: list[str]) -> str:
        """Los ``args`` tal como los va a recibir el proceso, para los logs.

        En Windows se serializa con ``subprocess.list2cmdline`` —la misma función
        que usa ``create_subprocess_exec``— en vez de ``" ".join``. No es cosmético:
        el bug de las comillas de :meth:`_switch_de_ruta` era invisible porque los
        dos sitios que loguean el argv mostraban la LISTA, no la línea real, así
        que el ``-o:\\"C:\\...`` mangled nunca apareció en ningún log. Fuera de
        Windows ``list2cmdline`` no aplica (aplica reglas de quoting de MS) y el
        join simple alcanza: ahí ``create_subprocess_exec`` pasa el argv directo.
        """
        if sys.platform == "win32":
            return subprocess.list2cmdline(args)
        return " ".join(args)

    @staticmethod
    def _switch_de_ruta(letra: str, ruta: pathlib.Path, *, directorio: bool) -> str:
        """Formatea ``-X:<ruta>`` como ELEMENTO DE ARGV: dos puntos, ``\\`` final en
        directorios (``-p:`` es un archivo: sin ``\\``) y **sin comillas**.

        Sin los dos puntos el parser de xEdit ignora el switch en silencio.

        **Las comillas de la doc pertenecen a la línea de comandos, no al valor.**
        ``dyndolod.info/Help/Command-Line-Argument`` escribe ``-o:"c:\\Output\\"``
        porque documenta lo que se tipea en un ``.lnk`` o en el campo *Arguments*
        de MO2: ahí las comillas las consume el parser de Windows y nunca llegan
        al programa. Embebidas en el elemento de la lista pasan a ser parte del
        VALOR — ``create_subprocess_exec`` serializa con
        ``subprocess.list2cmdline``, que escapa la comilla interna como ``\\"``, y
        el programa recibe ``-o:"C:\\...\\"`` con las comillas literales adentro.
        ``"C:\\...`` no es una ruta absoluta para DynDOLOD, que le antepone el
        drive actual y muere con ``Can not create path C:\\C:\\...``. Medido en
        rig el 2026-08-10: con este defecto **ninguna** corrida de TexGen ni de
        DynDOLOD podía arrancar (2/2 binarios), incluso con el entorno correcto.

        Quitar el ``\\`` final NO arregla eso: ``-p:"archivo"`` no lleva backslash
        y llega igual con las comillas adentro. Y además contradice al binario,
        que documenta *"All path parameters must be specified with trailing
        backslash"*. Lo que sobra son las comillas: ``list2cmdline`` ya cita el
        argumento cuando hace falta.

        **Cuando el argumento trae espacios, ``list2cmdline`` lo cita y duplica el
        backslash final** para que no escape su propia comilla de cierre: correcto
        bajo las reglas de la CRT, y **no** bajo las de Delphi, que nunca trata el
        backslash como escape. Esa es la rama que corre SIEMPRE en un rig real —el
        juego vive en ``Skyrim Special Edition`` y los INI bajo ``My Games``—, así
        que el caso sin espacios es el sintético.

        **Y T5 lo respondió una corrida real: el binario TOLERA el duplicado.** El
        rig commiteado ``docs/validation/2026-09-13_pr580_real_rig/`` lanzó los dos
        binarios por el runner con la raíz administrada con espacios. La línea real
        enviada (``dyndolod-command.txt``; ``texgen-command.txt`` idéntico en forma):

        ``"C:\\Modding\\DynDOLOD RigTest\\DynDOLODx64.exe" -sse "-o:E:\\Sky-Claw T5
        Rig\\PR2 Work\\DynDOLOD\\DynDOLOD\\\\" "-d:C:\\Modding\\DynDOLOD
        RigTest\\_rig_test\\data\\\\" …``

        y lo que el binario parseó (``dyndolod-log.txt:12`` / ``texgen-log.txt:11``):

        ``Using Output Path: E:\\Sky-Claw T5 Rig\\PR2 Work\\DynDOLOD\\DynDOLOD\\``

        El backslash duplicado **desapareció en el eco** y las escrituras aterrizaron
        en el root declarado, con espacios, en ``-o:``, ``-d:``, ``-m:`` y ``-t:``.
        Es la opción A de las tres candidatas: **dejar el duplicado**, que es lo que
        este método hace. El mismo vector está en el rig previo
        (``docs/validation/2026-09-10_t5v2_dyndolod_stage9.md``, criterio 4: eco
        exacto en ambos binarios). El eco del binario se consume además como
        evidencia post-run en :func:`evaluar_evidencia_de_rutas` — ver el bloque
        "EVIDENCIA DE RUTAS DECLARADAS POR EL BINARIO".

        Anclas, y su alcance exacto — los tests que solo miraban el string que
        Sky-Claw produce congelaron el defecto en vez de atajarlo:

        * ``test_dyndolod_argv_sin_espacios_sobrevive_los_dos_parsers``: con rutas
          sin espacios ``list2cmdline`` no cita, y el parser de la CRT y el de
          Delphi ven ambos exactamente este argv. Verificación real.
        * ``test_dyndolod_argv_con_espacios_diverge_entre_crt_y_delphi``: con
          espacios ``list2cmdline`` cita y **duplica el backslash final** (regla de
          la CRT que Delphi no implementa), así que el binario ve un ``\\`` de más.
          El test sigue anclando esa divergencia de SERIALIZACIÓN —sigue siendo
          cierta y es la rama que corre siempre en un rig real—, pero ya no la
          declara pendiente: T5 la cerró midiendo que el binario normaliza el
          duplicado (``docs/validation/2026-09-13_pr580_real_rig/``). Si alguien
          cambia la serialización y los dos parsers pasan a coincidir, el test se
          pone ROJO y obliga a releer esta decisión.
        """
        texto = str(ruta)
        if directorio and not texto.endswith("\\"):
            texto += "\\"
        return f"-{letra}:{texto}"

    def _modo(self) -> str:
        """Modo del juego para el nombre del log (``DynDOLOD_SSE_log.txt``/``_TES5VR``).

        Lee el campo tipado de la config — nunca la heurística de ruta, que
        quedó resuelta en un único punto (``__post_init__``).
        """
        return "TES5VR" if self._config.game_mode == "tes5vr" else "SSE"

    def _ruta_del_log(self, tool: str) -> pathlib.Path:
        """Dónde vive el log de ``tool``. Fuente única para leerlo y para firmarlo.

        Que la firma previa y la lectura del post-check resuelvan el path por
        caminos distintos es cómo se llega a firmar un archivo y leer otro.
        """
        exe = (
            self._config.texgen_exe
            if tool == "TexGen" and self._config.texgen_exe is not None
            else self._config.dyndolod_exe
        )
        return exe.parent / "Logs" / f"{tool}_{self._modo()}_log.txt"

    def _medir_progreso(self, tool_name: str, elapsed_seconds: float) -> ProgresoDeHerramienta:
        """Toma la muestra del latido: tiempo transcurrido y, si existe, tamaño y antigüedad del log.

        Bloqueante (un ``stat``): se llama desde un hilo. Solo LEE metadatos del log por la misma ruta que usa el
        post-check (``_ruta_del_log``); no abre ni parsea el archivo. Sin log todavía (o ilegible) queda solo el
        tiempo. La antigüedad nunca es negativa aunque el reloj del archivo vaya adelantado.
        """
        ruta = self._ruta_del_log(tool_name)
        try:
            estado = ruta.stat()
        except OSError:
            return ProgresoDeHerramienta(tool_name=tool_name, elapsed_seconds=elapsed_seconds)
        return ProgresoDeHerramienta(
            tool_name=tool_name,
            elapsed_seconds=elapsed_seconds,
            log_path=str(ruta),
            log_bytes=estado.st_size,
            log_idle_seconds=max(0.0, time.time() - estado.st_mtime),
        )

    async def _reportar_progreso(self, tool_name: str, elapsed_seconds: float) -> None:
        """Entrega la muestra del latido al observador, best-effort: su falla NO cambia la corrida (H-11).

        El latido corre en su propia tarea y la limpieza la cancela al terminar el proceso, así que un observador
        que no vuelve no retrasa el fin de la corrida, y su entrega tiene un plazo
        (``_PLAZO_DEL_AVISO_DE_PROGRESO_S``) para no frenar los latidos siguientes. La medición del log tiene a lo sumo
        UNA en vuelo (``_MedicionUnicaEnVuelo``): un ``stat`` colgado no acumula hilos ni agota el executor por defecto. La
        cancelación se propaga; cualquier otra falla (el bus caído, un snapshot que no se pudo armar) se registra y el
        latido sigue con el próximo intervalo.
        """
        aviso = self._on_progress
        if aviso is None:
            return

        async def _medir_y_entregar() -> None:
            progreso = await self._medicion_de_progreso.medir(self._medir_progreso, tool_name, elapsed_seconds)
            if progreso is None:  # la medición anterior sigue en vuelo (``stat`` colgado): esta muestra se omite
                return
            await aviso(progreso)

        try:
            # Acotado: un observador (o un ``stat`` sobre un disco de red caído) que no vuelve dejaría al latido sin
            # llegar a su próximo ``sleep`` ni a su próximo log durante horas. Al vencer, el plazo cancela la entrega y
            # levanta ``TimeoutError``, que cae en el ``except Exception`` de abajo (se registra y el latido sigue).
            # La cancelación EXTERNA (la limpieza de la corrida) atraviesa el plazo y se propaga abajo: por eso es
            # ``_esperar_con_plazo`` y NO ``asyncio.wait_for``, que en 3.11 puede tragársela y dejar vivo al latido.
            await _esperar_con_plazo(_medir_y_entregar(), timeout=_PLAZO_DEL_AVISO_DE_PROGRESO_S)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- observador best-effort: nunca decide ni rompe la corrida
            logger.warning(
                "no se pudo reportar el progreso de %s",
                tool_name,
                exc_info=True,
                extra={"operation_type": "dyndolod_progreso_no_reportado", "tx_id": _tx_id()},
            )

    async def _reportar_fase(self, cambio: CambioDeFase) -> None:
        """Entrega la fase del asistido al observador (#997), best-effort: su falla NO cambia la corrida.

        Mismo contrato que :meth:`_reportar_progreso`: acotado por ``_PLAZO_DEL_AVISO_DE_PROGRESO_S`` (un observador
        que no vuelve no puede frenar el protocolo de readiness), la cancelación externa se propaga, y cualquier otra
        falla se registra y se sigue.
        """
        aviso = self._on_fase
        if aviso is None:
            return
        try:
            await _esperar_con_plazo(aviso(cambio), timeout=_PLAZO_DEL_AVISO_DE_PROGRESO_S)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- observador best-effort: nunca decide ni rompe la corrida
            logger.warning(
                "no se pudo avisar la fase %s de %s",
                cambio.fase.value,
                cambio.tool_name,
                exc_info=True,
                extra={"operation_type": "dyndolod_fase_no_reportada", "tx_id": _tx_id()},
            )

    async def _reportar_corte(self, tool_name: str, corte: Corte) -> None:
        """Avisa el corte del protocolo con su código TIPADO, para que la guía lo explique sin parsear el mensaje."""
        await self._reportar_fase(CambioDeFase(tool_name=tool_name, fase=FaseAsistida.CORTADA, corte=corte))

    def _firma_del_log(self, tool: str) -> tuple[int | str, ...] | None:
        """Firma de CONTINUIDAD del log ANTES de lanzar: ``(tamaño, digest)``.

        Sin esto el conjunto de completitud es falsificable con estado viejo, y de
        la peor manera: una corrida anterior exitosa deja su log CON el marcador;
        la corrida de hoy escribe su salida —el subroot nace vacío, así que el
        artefacto presente es legítimamente de hoy— y muere antes de reescribir o
        flushear el log. Los conjuntos quedan satisfechos (`rc == 0`, artefacto
        presente, marcador presente, sin terminales) sobre una generación a medias,
        y el pipeline la empaqueta. Hallazgo P1 del revisor Codex en el PR #488.

        **Por qué NO es ``mtime + tamaño``**: acá hace falta algo más fuerte que
        detectar que el archivo CAMBIÓ —hay que poder recortar el prefijo viejo
        para quedarse con lo que escribió esta corrida—, y `mtime + tamaño`
        **no distingue un append de una reescritura que termina más grande**: las
        dos crecen. Recortar sobre esa suposición deja afuera bytes de la corrida
        actual, y si entre ellos hay un `Fatal:` el veredicto sale verde sobre una
        corrida que abortó. El digest del contenido previo convierte "supongo que
        apendeó" en algo demostrable: después de la corrida se re-firma el prefijo
        y se compara.

        El tamaño sale de contar lo que se firmó, no de un ``stat`` aparte: así la
        firma y su tamaño no pueden descalzarse si el archivo cambia en el medio.
        ``None`` sigue reservado a "no se pudo sondear" — distinto de
        :data:`_SIN_LOG`, que acá significa "no había log". Colapsarlos haría
        fail-OPEN.
        """
        log = self._ruta_del_log(tool)
        try:
            with log.open("rb") as fh:
                tamano, digest = _digest_de_stream(fh)
        except FileNotFoundError:
            return _SIN_LOG
        except OSError as e:
            logger.warning(
                "No se pudo firmar el log de %s (%s): %s",
                tool,
                log,
                e,
                extra={"operation_type": "dyndolod_firma_de_log_fallida", "tx_id": _tx_id()},
            )
            return None
        return (tamano, digest)

    def _digest_del_prefijo(self, tool: str, hasta_byte: int) -> str | None:
        """Re-firma los primeros ``hasta_byte`` bytes del log, para probar el append.

        Es la mitad que faltaba de :meth:`_firma_del_log`: si este digest coincide
        con el de antes de lanzar, el prefijo llegó intacto al final de la corrida
        y recortarlo es lícito. Si no coincide —o si el archivo ya no tiene ni
        siquiera esos bytes—, hubo reescritura y no hay append que recortar.

        ``None`` significa "no se pudo demostrar", nunca "está bien". No registra:
        es SONDA y no veredicto, igual que :meth:`_leer_log` — el motivo se lo
        pone :meth:`_validar_completitud_de_la_corrida` y la etapa la emite el
        lanzador, con exit code, tx_id y evidencia. Un registro por incidente.
        """
        log = self._ruta_del_log(tool)
        try:
            with log.open("rb") as fh:
                leidos, digest = _digest_de_stream(fh, limite=hasta_byte)
        except OSError:
            return None
        if leidos != hasta_byte:
            # El archivo achicó entre el sondeo del tamaño y esta relectura: no hay
            # prefijo que comparar, así que no hay nada que demostrar.
            return None
        return digest

    def _validar_completitud_de_la_corrida(
        self,
        tool: str,
        texto: str,
        marcador_en_el_archivo: bool,
        firma_previa_del_log: tuple[int | str, ...] | None,
    ) -> tuple[bool, str | None, str]:
        """¿Qué parte del log escribió ESTA corrida, y lo declaró terminado?

        Comparar sólo la firma del archivo alcanza si el binario TRUNCA el log en
        cada corrida, pero el log normal de DynDOLOD **apendea** entre sesiones
        (dyndolod.info/Messages: *"All messages are appended … when the tool is
        closed"*; sólo el debug log se reescribe por sesión). Con append, una
        corrida anterior exitosa deja su marcador en el archivo, la de hoy apendea
        sus líneas de arranque —la firma CAMBIA—, muere a mitad con `rc == 0` y
        toca la salida: los cuatro conjuntos satisfechos sobre trabajo a medias.
        Por eso el veredicto se evalúa sobre **los bytes que agregó esta corrida**.

        **El append hay que demostrarlo, no suponerlo.** `mtime + tamaño` no
        distingue un append de una reescritura que termina MÁS GRANDE que el
        archivo previo: las dos crecen y las dos cambian de mtime. Recortar
        ``bytes[:previo]`` sobre esa suposición deja afuera bytes que escribió la
        corrida ACTUAL, y si entre ellos hay un `Fatal:` el resultado es un falso
        verde sobre una corrida que abortó — medido, no hipotético. Por eso la
        firma previa incluye el **digest del contenido** y acá se re-firma el
        prefijo: recortar sólo es lícito cuando ``bytes[:previo]`` sigue siendo
        exactamente lo que había antes de lanzar.

        Los cuatro desenlaces posibles, y ninguno adivina:

        - **No había log antes.** Todo el archivo es de esta corrida, sin frontera
          que demostrar.
        - **Creció y el prefijo coincide.** Append DEMOSTRADO: la evidencia es la
          cola ``bytes[previo:]``.
        - **Creció y el prefijo NO coincide.** Fue reescrito, no apendeado: no se
          recorta un prefijo que cambió. Fail-closed.
        - **Mismo tamaño, o más chico.** No hay bytes nuevos demostrables, o el
          prefijo previo ya no está. Fail-closed. Un `mtime` distinto sobre el
          mismo tamaño no prueba que la corrida haya escrito nada.

        **La misma delimitación vale para los terminales**, no sólo para el
        marcador: un `Fatal:` de una sesión fallida anterior queda en el prefijo
        de un log que apendea y, clasificado sobre el log completo, enrojecería
        para siempre TODA corrida buena posterior — un falso rojo que no se
        auto-repara hasta que el operador trunque el log a mano. Por eso esta
        función devuelve además el TEXTO atribuible, y el llamador clasifica el
        veredicto entero —marcador y terminales— sobre él. Las dos mitades tienen
        que valer a la vez: un terminal heredado no tumba una corrida buena, un
        marcador heredado no la aprueba, y un terminal ACTUAL nunca queda afuera
        por haber supuesto un append que nadie demostró.

        *Revisores qodo y CodeRabbit, PR #488; el contraejemplo de la reescritura
        que crece se reprodujo antes de escribir esto.*

        Returns:
            ``(completo, motivo, de_esta_corrida)``. `motivo` es ``None`` cuando
            no hay nada que explicarle al operador: o la corrida está completa, o
            el marcador simplemente no aparece y el diagnóstico genérico lo pone
            el llamador. `de_esta_corrida` es el texto que esta corrida agregó
            —el archivo entero si no había log, la cola si el append quedó
            demostrado, y ``""`` cuando no hay ventana atribuible—: es la
            evidencia sobre la que se clasifican los terminales, y vacía significa
            que ninguna línea histórica se le atribuye a esta corrida.
        """
        # Cuando la frontera es INDETERMINADA la ventana atribuible es vacía
        # (``""``), no el archivo completo: sin frontera no hay con qué afirmar que
        # UNA línea histórica es de esta corrida, y atribuirle un `Fatal:` viejo
        # ensucia el diagnóstico con una falsa causa. El run sigue fail-closed por
        # el motivo; la evidencia se declara indeterminada en vez de heredarse.
        #
        # Ningún motivo de esta familia puede afirmar que el marcador está en el
        # archivo: se emiten ANTES de mirarlo, así que la afirmación sería falsa
        # justo cuando el log no lo tiene.
        if firma_previa_del_log is None:
            return (
                False,
                f"No se pudo sondear el log de {tool} ANTES de lanzar, así que no hay con qué "
                "distinguir lo que escribió esta corrida de lo que ya estaba.",
                "",
            )

        firma_actual = self._firma_del_log(tool)
        if firma_actual is None:
            return (
                False,
                f"No se pudo sondear el log de {tool} DESPUÉS de la corrida, así que no hay con qué "
                "verificar qué escribió.",
                "",
            )
        if firma_actual == _SIN_LOG:
            return (
                False,
                f"El log de {tool} desapareció entre que se leyó y que se verificó: no se reporta "
                "éxito sobre evidencia que ya no está.",
                "",
            )

        if firma_previa_del_log == _SIN_LOG:
            # No había log antes: todo el archivo es de esta corrida y no hay
            # frontera que demostrar.
            de_esta_corrida = texto
        else:
            previo = int(firma_previa_del_log[0])
            actual = int(firma_actual[0])
            if actual < previo:
                return (
                    False,
                    f"El log de {tool} es MÁS CHICO que antes de lanzar: fue truncado o reemplazado, "
                    "así que no hay forma de delimitar qué escribió esta corrida.",
                    "",
                )
            if actual == previo:
                return (
                    False,
                    f"El log de {tool} no creció durante la corrida: sin bytes nuevos no hay evidencia "
                    "que atribuirle, y un mtime distinto sobre el mismo tamaño no prueba que haya "
                    "escrito algo.",
                    "",
                )

            # Creció. Que haya crecido NO prueba que sea un append: una reescritura
            # que termina más grande tiene la misma firma. Se demuestra re-firmando
            # el prefijo, y sólo si sigue intacto se lo recorta.
            digest_del_prefijo = self._digest_del_prefijo(tool, previo)
            if digest_del_prefijo is None:
                return (
                    False,
                    f"No se pudo releer el prefijo del log de {tool} para verificar que la corrida lo "
                    "haya apendeado en vez de reescribirlo.",
                    "",
                )
            if digest_del_prefijo != str(firma_previa_del_log[1]):
                return (
                    False,
                    f"El log de {tool} creció, pero sus primeros {previo} bytes ya no son los que "
                    "tenía antes de lanzar: fue reescrito, no apendeado. No se recorta un prefijo "
                    "que cambió, porque ahí puede haber quedado lo que escribió esta corrida.",
                    "",
                )

            de_esta_corrida = self._leer_log(tool, desde_byte=previo)
            if de_esta_corrida is None:
                return (
                    False,
                    f"No se pudo releer el log de {tool} para aislar lo que escribió esta corrida.",
                    "",
                )

        # Si el marcador no está en NINGUNA parte del archivo, tampoco está en la
        # ventana: el diagnóstico genérico lo pone el llamador.
        if not marcador_en_el_archivo:
            return False, None, de_esta_corrida

        if any(marcador in de_esta_corrida for marcador in MARCADORES_DE_COMPLETITUD[tool]):
            return True, None, de_esta_corrida
        return (
            False,
            f"El marcador de completitud de {tool} está en el log, pero en la parte que YA existía "
            "antes de esta corrida: es de una corrida anterior. Ésta no declaró haber terminado.",
            de_esta_corrida,
        )

    def _candidatos_de_salida(self, tool: str) -> list[pathlib.Path]:
        """Dónde puede haber aterrizado la salida de ``tool``, en orden de preferencia.

        Fuente ÚNICA de la lista: la resolución de salida (``_find_*_output``) y
        el post-check tienen que mirar el mismo conjunto. Que cada uno tuviera el
        suyo es cómo se llega a que el preflight opine sobre un lugar donde el
        tool no escribe.

        TexGen lleva UN solo candidato a propósito (review de #440): el binario
        escribe ``texgen_root/textures`` y aceptar su raíz como fallback dejaría
        pasar el staging de DynDOLOD de una corrida previa como si fuera salida
        de TexGen. DynDOLOD sí puede caer en su root exclusivo (interpretación B
        de ``-o:``) porque su gate exige ``DynDOLOD.esp``; ése es el único
        fallback y vive bajo el subroot de DynDOLOD, nunca bajo la familia ni el
        subroot de la hermana.
        """
        layout = self._config.output_layout
        if layout is None:
            return []
        if tool == "TexGen":
            return [layout.texgen_root / self.TEXGEN_OUTPUT_NAME]
        return [layout.dyndolod_root / self.DYNDOLLOD_OUTPUT_NAME, layout.dyndolod_root]

    def _es_la_raiz_administrada(self, candidato: pathlib.Path) -> bool:
        """¿``candidato`` ES la raíz de FAMILIA (namespace, no salida de tool)?

        La familia ``<external>/DynDOLOD`` contiene a los dos subroots exclusivos
        y NO es empaquetable: empaquetarla entera copiaría hijos que pueden
        pertenecer a cualquiera de las dos herramientas. A diferencia del modelo
        viejo, los subroots de herramienta SÍ son unidades propias —DynDOLOD
        puede escribir directo en el suyo— así que este predicado apunta a la
        FAMILIA, no a los roots de tool.

        Se compara sobre rutas RESUELTAS y no léxicamente: el layout se construye
        sobre el ``external_work_root`` admitido, mientras que un ``output_path``
        puede llegar con un junction o un ``..`` en el medio; ``Path.__eq__`` es
        léxico y diría "no son la misma" sobre el mismo directorio.

        Fail-closed si no se puede resolver: "no pude decidir de quién es" no
        habilita empaquetarlo.
        """
        layout = self._config.output_layout
        if layout is None:
            return False
        try:
            return candidato.resolve() == layout.family_root.resolve()
        except OSError as e:
            logger.warning(
                "No se pudo resolver '%s' contra la raíz administrada: %s",
                candidato,
                e,
                extra={"operation_type": "dyndolod_resolucion_de_ownership_fallida", "tx_id": _tx_id()},
            )
            return True

    def _raiz_exclusiva_de_la_herramienta(self, mod_name: str) -> pathlib.Path | None:
        """Subroot exclusivo dueño del mod ``mod_name``, o ``None`` si no es administrado.

        El nombre del mod es la identidad con la que el runner empaqueta; mapearlo
        acá, UNA vez, evita que el chequeo de pertenencia de la fuente dependa de
        una lista de call sites que se desactualiza.
        """
        layout = self._config.output_layout
        if layout is None:
            return None
        if mod_name == self.TEXGEN_MOD_NAME:
            return layout.texgen_root
        if mod_name == self.DYNDOLLOD_MOD_NAME:
            return layout.dyndolod_root
        return None

    def _exigir_contencion_fisica_del_destino(self, tool_name: str) -> None:
        """El ``-o:`` efectivo cuelga FÍSICAMENTE del `external_work_root`.

        Enunciado como propiedad del mecanismo: *el path que se pasa al binario
        pertenece a la cadena física real del workspace admitido*. La lease
        lógica de P2.0 sigue apuntando al path registrado aunque un componente
        intermedio haya sido reemplazado por un junction; este guard es el que ve
        esa sustitución, porque inspecciona cada componente con ``lstat`` sin
        seguir enlaces (ver :func:`~sky_claw.app.security.links.exigir_contencion_fisica`).

        Sin layout/external (runner directo de test/rig) no hay workspace
        admitido contra el cual contrastar: el llamador ya decidió correr fuera
        del boundary administrado. Una herramienta que no esté en
        :data:`_HERRAMIENTA_POR_TOOL` es fail-closed: no se puede afirmar la
        contención de un ``-o:`` que no se sabe construir.
        """
        layout = self._config.output_layout
        externo = self._config.external_work_root
        # `isinstance` defensivo (mismo idioma que el resto del árbol): los
        # dobles de test pasan `MagicMock` como config, y una `Path` mockeada no
        # tiene cadena física que validar.
        if not isinstance(layout, DynDOLODOutputLayout) or not isinstance(externo, pathlib.Path):
            return
        herramienta = _HERRAMIENTA_POR_TOOL.get(tool_name)
        if herramienta is None:
            raise DynDOLODValidationError(
                f"Herramienta desconocida para el guard de contención física del -o:: {tool_name!r}"
            )
        exigir_contencion_fisica(externo, layout.raiz_de(herramienta))

    def _exigir_root_born_empty(self, tool_name: str) -> None:
        """El root del tool no contiene residuo justo antes del spawn (PR-3).

        La atribución física del artefacto —lo que reemplazó al gate de frescura
        retirado— descansa en que el root exclusivo nazca vacío. El servicio lo
        garantiza con el move-aside + `_preparar_root_vacio`; el runner también se
        usa directo (rig, tests), y ahí nadie más lo verifica. Este guard corre
        INMEDIATAMENTE antes de ``create_subprocess_exec``: si hay residuo de otra
        corrida, la herramienta escribiría sobre un árbol ajeno y su salida no
        sería atribuible. Fail-closed: no se lanza.

        Root AUSENTE pasa: no hay residuo que contaminar y la herramienta crea su
        root (en el camino productivo el servicio ya lo creó vacío). Sin layout
        (runner sin workspace administrado) también pasa: no hay subroot del cual
        afirmar la precondición, y los lanzadores ya fallaron cerrado antes por
        NO CONFIGURADO. Una herramienta fuera de :data:`_HERRAMIENTA_POR_TOOL` es
        fail-closed, igual que en el guard de contención física.
        """
        layout = self._config.output_layout
        # `isinstance` defensivo (mismo idioma que el resto del archivo): los
        # dobles de test pasan `MagicMock` como config.
        if not isinstance(layout, DynDOLODOutputLayout):
            return
        herramienta = _HERRAMIENTA_POR_TOOL.get(tool_name)
        if herramienta is None:
            raise DynDOLODValidationError(f"Herramienta desconocida para el guard born-empty del root: {tool_name!r}")
        root = layout.raiz_de(herramienta)
        if not root.exists():
            return
        if not root.is_dir():
            raise DynDOLODExecutionError(
                f"El root de staging '{root}' existe pero no es un directorio: no se lanza {tool_name}."
            )
        if any(root.iterdir()):
            entradas = sorted(hijo.name for hijo in root.iterdir())[:5]
            raise DynDOLODExecutionError(
                f"El root de staging '{root}' no está vacío antes del spawn de {tool_name} ({entradas}): "
                "la herramienta escribiría sobre residuo de otra corrida y su salida no sería atribuible. "
                "No se lanza."
            )

    async def _exigir_fuente_del_subroot(self, output_path: pathlib.Path, mod_name: str) -> None:
        """La fuente del packaging pertenece al subroot EXCLUSIVO de su herramienta.

        P2.1 modeló los subroots exclusivos; P2.2 cierra la propiedad de que el
        empaquetado copie ÚNICAMENTE bytes de esa superficie. Sin este chequeo, un
        ``output_path`` arbitrario (la familia, el root hermano, el árbol legacy,
        cualquier ruta de afuera o un enlace que resuelve afuera) se copiaría como
        si fuera la salida de la herramienta.

        Tres capas, en orden: contención LÉXICA sobre rutas resueltas, contención
        FÍSICA componente a componente (``exigir_contencion_fisica``, que detecta
        un symlink o junction introducido en un ancestro después del boot — el
        caso que la comparación de ``resolve()`` no ve porque ambas puntas
        resuelven al mismo árbol externo), y revisión del enlace del leaf.

        ``mod_name`` no administrado (p.ej. el mod con traversal sintético de un
        test de correlación) no tiene subroot asignable: se deja pasar — el
        sandbox de ``meta.ini`` es quien custodia ese destino.
        """
        raiz = self._raiz_exclusiva_de_la_herramienta(mod_name)
        if raiz is None:
            return
        try:
            resuelta = output_path.resolve(strict=False)
            raiz_resuelta = raiz.resolve(strict=False)
        except OSError as exc:
            raise DynDOLODValidationError(
                f"No se pudo resolver la fuente '{output_path}' contra el subroot de la herramienta: {exc}",
                output_path=output_path,
            ) from exc
        if resuelta != raiz_resuelta and raiz_resuelta not in resuelta.parents:
            raise DynDOLODValidationError(
                f"La fuente '{output_path}' no cuelga del subroot exclusivo '{raiz}' de la herramienta: "
                "empaquetarla copiaría bytes de otra superficie (familia, root hermano, raíz legacy o "
                "fuera del workspace). La salida de cada herramienta sólo puede venir de SU subroot.",
                output_path=output_path,
            )
        externo = self._config.external_work_root
        if externo is not None:
            try:
                await asyncio.to_thread(
                    exigir_contencion_fisica,
                    externo,
                    output_path,
                    exigir_existencia=True,
                )
            except OSError as exc:
                raise DynDOLODValidationError(
                    f"La fuente '{output_path}' no pertenece FÍSICAMENTE al workspace admitido "
                    f"'{externo}': {exc}. Empaquetarla copiaría bytes de un árbol redirigido.",
                    output_path=output_path,
                ) from exc
        try:
            tipo_de_enlace = await asyncio.to_thread(link_kind_or_raise_with_retry, output_path)
        except OSError as exc:
            raise DynDOLODValidationError(
                f"No se pudo inspeccionar la fuente '{output_path}' antes de empaquetarla: {exc}",
                output_path=output_path,
            ) from exc
        if tipo_de_enlace is not None:
            raise DynDOLODValidationError(
                f"La fuente '{output_path}' es un enlace ({tipo_de_enlace}), no un directorio real: "
                "copiarla seguiría el vínculo fuera de su subroot. Reemplazá el enlace por la salida real.",
                output_path=output_path,
            )

    def _post_check(
        self,
        tool: str,
        firma_previa_del_log: tuple[int | str, ...] | None = None,
    ) -> _PostCheck:
        """Veredicto de la corrida: log + artefacto. TODO el I/O, acá.

        **Es una función síncrona a propósito, y sus llamadores la envuelven en
        un único ``asyncio.to_thread``.** El post-check toca disco dos veces
        (leer el log, resolver y validar el staging) y el log de DynDOLOD llega
        a decenas de MB en sesiones largas: hacerlo en el hilo del event loop
        congela la UI de NiceGUI y retrasa el bus de eventos (P2 de
        ``coding_conventions.md``). Una sola frontera para toda la fase, no un
        ``to_thread`` por llamada — el mismo idioma que ``_empaquetar_sincrono``
        usa en ``_package_output_as_mod``.

        Evalúa TODOS los candidatos y se queda con el primero que tiene artefacto
        válido. Elegir el path primero y validarlo después descartaba una corrida
        buena cuando los dos candidatos coexisten; hoy el subroot nace vacío por
        contrato del servicio, así que los candidatos sólo pueden contener salida
        de ESTA corrida.

        **PR-3: la firma pre/post del artefacto ya no existe.** El predicado
        "algo cambió" era un ∃ que nacía de que el staging no se limpiaba entre
        corridas; el move-aside del root completo + la verificación de 0 entradas
        antes del spawn lo vuelven redundante: "lo que hay adentro" y "lo que esta
        corrida generó" son el mismo conjunto. La atribución del LOG sigue viva
        porque el log NO vive dentro del root born-empty (ver
        :meth:`_validar_completitud_de_la_corrida`).

        Args:
            tool: ``"TexGen"`` o ``"DynDOLOD"``.
            firma_previa_del_log: firma de continuidad del log tomada ANTES de
                lanzar el proceso (ver :meth:`_firma_del_log`).

        Returns:
            :class:`_PostCheck` con el staging elegido, el veredicto de artefacto
            y los errores/warnings del log.
        """
        texto = self._leer_log(tool)
        # Evidencia de rutas declaradas por el binario (Findings 4 y 5 de #592).
        # Se computa SÓLO sobre la ventana atribuible a esta corrida y queda en
        # ``None`` cuando no hay ventana (sin log, o frontera indeterminada).
        evidencia: EvidenciaDeRutas | None = None
        if texto is None:
            # Sin log no hay marcador de completitud, y el gate de artefacto solo
            # prueba que la salida existe, no que la corrida haya terminado.
            # Fail-closed: "no pude verificar que terminó" no es "terminó bien".
            terminales: list[str] = []
            warnings: list[str] = []
            completo = False
            errors = [
                f"El log de {tool} no está o no se pudo leer, así que no hay forma de verificar "
                "que la corrida haya terminado. No se reporta éxito sobre completitud indeterminada."
            ]
        else:
            terminales, warnings, marcador_en_el_archivo = self._parse_log(texto, tool)

            # El marcador tiene que ser de ESTA corrida, no de la anterior. Un log
            # viejo con marcador + una corrida que escribió su salida y murió antes
            # de reescribirlo satisface los conjuntos (rc, artefacto presente,
            # marcador, sin terminales) sobre trabajo a medias.
            completo, motivo, de_esta_corrida = self._validar_completitud_de_la_corrida(
                tool, texto, marcador_en_el_archivo, firma_previa_del_log
            )
            # La MISMA delimitación vale para los terminales: un `Fatal:` de una
            # sesión anterior vive en el prefijo de un log que apendea y no puede
            # enrojecer la corrida que no lo emitió (dyndolod.info/Messages: "All
            # messages are appended … when the tool is closed"). Si la evidencia de
            # esta corrida difiere del archivo completo, se reclasifica sobre ella.
            if de_esta_corrida != texto:
                terminales, warnings, _ = self._parse_log(de_esta_corrida, tool)
            # La MISMA ventana delimita la evidencia de rutas: el eco de una
            # sesión anterior que vive en el prefijo de un log que apendea no
            # puede prestarse como declaración de esta corrida.
            evidencia = self._evidencia_de_rutas(de_esta_corrida, tool)
            errors = list(terminales)
            if motivo:
                errors.append(motivo)

            # Sin esto, una corrida incompleta y sin terminales dejaba `errors`
            # vacío y los lanzadores reportaban "Unknown error" — una fuente nueva
            # de error desconocido fuera de `normalize_tool_result`, que es lo que
            # el contrato de `../../AGENTS.md` prohíbe.
            if not completo and not errors:
                errors.append(
                    f"{tool} no declaró en su log que hubiera terminado (falta su marcador de "
                    "completitud). La corrida quedó a medias o el log no llegó a escribirse entero."
                )

            # FAIL-CLOSED DE PROCEDENCIA (P1 de la revisión de #592). El eco del
            # `-d:` es evidencia ATRIBUIBLE a esta corrida —la delimitó
            # `_validar_completitud_de_la_corrida`— y no ambigua (si lo fuera, el
            # veredicto sería INDETERMINADO). Un `DIFIERE` afirma que el binario
            # parseó un árbol de datos DISTINTO del configurado: los LODs podrían
            # estar generados sobre otro `Data`, y el artefacto presente sólo prueba
            # el destino y la FORMA de la salida, no su procedencia. Se emite en
            # TODOS los desenlaces —con y sin artefacto— porque la contradicción no
            # depende de que la salida haya aparecido, y sin el mensaje el lanzador
            # registraría "Unknown error".
            #
            # NO se convierte AUSENTE/INDETERMINADO en fallo: un binario que no
            # emita el formato, o una config sin `data_dir`, no declaran nada.
            if evidencia is not None and evidencia.datos_desviados():
                errors.append(self._diagnostico_de_datos_desviados(tool, evidencia.data))

        candidatos = self._candidatos_de_salida(tool)
        if not candidatos:
            return _PostCheck(
                output_path=None,
                artefacto=False,
                errors=errors,
                warnings=warnings,
                completo=completo,
                terminales=terminales,
                evidencia_rutas=evidencia,
            )

        for candidato in candidatos:
            if self._tiene_artefacto(tool, candidato):
                # El artefacto está: la autoridad del DESTINO es el artefacto físico,
                # así que un desvío de `-o:` no tumba la corrida — se advierte, y la
                # advertencia viaja además en el resultado estructurado para que GUI
                # y agentes la vean sin mirar los logs de la aplicación.
                #
                # El desvío de `-d:` es otra cosa y ya quedó en `errors` unas líneas
                # arriba: es fail-closed por procedencia, y lo aplica el predicado de
                # éxito de los dos lanzadores vía
                # `_PostCheck.procedencia_de_datos_es_confiable`.
                advertencias = self._advertencias_de_evidencia_contradictoria(tool, evidencia)
                return _PostCheck(
                    output_path=candidato,
                    artefacto=True,
                    errors=errors,
                    warnings=[*warnings, *advertencias],
                    completo=completo,
                    terminales=terminales,
                    evidencia_rutas=evidencia,
                )

        # Ninguno pasó: se reporta el candidato primario para que el operador
        # sepa dónde se buscó, y se compone el diagnóstico de Finding 4 — qué
        # artefacto falta, de qué herramienta, dónde se lo esperaba y, si hay
        # evidencia verificable, qué ruta declaró el binario.
        errors.append(self._diagnostico_de_artefacto_ausente(tool, candidatos, evidencia))
        return _PostCheck(
            output_path=candidatos[0],
            artefacto=False,
            errors=errors,
            warnings=warnings,
            completo=completo,
            terminales=terminales,
            evidencia_rutas=evidencia,
        )

    def _evidencia_de_rutas(self, ventana_de_la_corrida: str, tool: str) -> EvidenciaDeRutas | None:
        """Rutas declaradas por el binario en la ventana ATRIBUIBLE a esta corrida.

        Sin I/O: recibe el texto que ya aisló
        :meth:`_validar_completitud_de_la_corrida` —por eso no pertenece a la
        familia del post-check que el ancla congela, igual que
        :func:`clasificar_log`—. Ventana vacía (frontera indeterminada: log
        reescrito o truncado) devuelve ``None``, que es "no hay evidencia
        atribuible" y NO "la corrida no declaró rutas": colapsar los dos haría
        que un log reescrito preste evidencia que no le corresponde.
        """
        if not ventana_de_la_corrida:
            return None
        layout = self._config.output_layout
        herramienta = _HERRAMIENTA_POR_TOOL.get(tool)
        raiz = (
            layout.raiz_de(herramienta)
            if isinstance(layout, DynDOLODOutputLayout) and herramienta is not None
            else None
        )
        return evaluar_evidencia_de_rutas(
            ventana_de_la_corrida,
            raiz_de_salida=raiz,
            data_dir=self._config.data_dir,
        )

    def _advertencias_de_evidencia_contradictoria(self, tool: str, evidencia: EvidenciaDeRutas | None) -> list[str]:
        """Advertencias ESTRUCTURADAS por el desvío de ``-o:``, con el artefacto presente.

        Nivel WARNING y no error, por las tres razones que el handoff del PR
        declara: (1) el eco mide el parse del argv, no el destino de escritura —
        el rig 2026-08-11 lo midió divergente del preset—, así que no impugna al
        artefacto, que es la autoridad del DESTINO; (2) el formato está medido sólo
        sobre Alpha-209 y endurecerlo a fallo cerrado extrapolaría el rig a
        versiones no verificadas; (3) el criterio del eco como condición ya fue
        retirado una vez (roadmap v1).

        **Sólo la clave ``output``.** El desvío de ``-d:`` es fail-closed: viaja
        por ``errors`` y por :attr:`_PostCheck.procedencia_de_datos_es_confiable`.
        Anunciarlo además como advertencia serían dos mensajes con consecuencias
        distintas sobre la misma evidencia.

        Devuelve las advertencias además de registrarlas. Hasta que esto devolvía
        ``None``, ``_post_check`` entregaba los warnings parseados del log sin
        tocar, así que GUI y agentes recibían un resultado exitoso sin ninguna
        señal de la discrepancia salvo que alguien mirara los logs de la
        aplicación — el hallazgo que motivó este cambio.
        """
        if evidencia is None or not evidencia.salida_desviada():
            return []
        ev = evidencia.output
        mensaje = (
            f"{tool} declaró en su arranque 'Using Output Path: {ev.declarada}', distinta de la raíz "
            f"administrada '{ev.configurada}' que Sky-Claw le pasó por -o:. El artefacto está en el "
            f"subroot administrado, así que la corrida no se tumba por esto: el eco refleja el argumento "
            f"que el binario parseó, no el destino de escritura. Revisá la configuración y el campo "
            f"Output de la GUI si la discrepancia se repite."
        )
        logger.warning(
            "%s",
            mensaje,
            extra={
                "operation_type": "dyndolod_ruta_declarada_discrepante",
                "pipeline_stage": _ETAPA_DYNDOLOD,
                "tx_id": _tx_id(),
            },
        )
        return [mensaje]

    def _diagnostico_de_datos_desviados(self, tool: str, ev: EvidenciaDeRuta) -> str:
        """Error de procedencia: el binario declaró un ``-d:`` distinto del configurado.

        Afirma la OBSERVACIÓN —qué declaró el binario y contra qué se lo contrastó—
        y la consecuencia de aceptación, no una causa física: el eco acredita el
        argumento que el binario parseó, no el árbol que terminó leyendo. Distinto
        de una discrepancia de ``-o:``: acá no se afirma que el destino de escritura
        haya cambiado, se afirma que los DATOS pueden no ser los configurados.

        Va a ``errors`` y, con eso, al registro del lanzador: sin este mensaje una
        corrida rechazada por procedencia se reportaba como "Unknown error".
        """
        return (
            f"{tool} declaró en su arranque 'Using Skyrim Special Edition Data Path: {ev.declarada}', "
            f"distinta del Data configurado '{ev.configurada}' que Sky-Claw le pasó por -d:. El artefacto "
            f"en el subroot administrado acredita el destino y la forma de la salida, no que los LODs se "
            f"hayan generado sobre el árbol de datos configurado: la corrida no se acepta y su resultado "
            f"no se empaqueta."
        )

    def _diagnostico_de_artefacto_ausente(
        self,
        tool: str,
        candidatos: list[pathlib.Path],
        evidencia: EvidenciaDeRutas | None,
    ) -> str:
        """Mensaje de Finding 4: qué falta, dónde se lo esperaba y qué se sabe de la ruta.

        Dos desenlaces, y ninguno inventa causa:

        * **DIFIERE** — el binario declaró una ruta de salida distinta de la
          administrada: la DISCREPANCIA queda confirmada por la evidencia de esta
          corrida —las dos rutas nombradas—, pero la CAUSA del artefacto ausente
          NO. El eco acredita el argumento parseado, no el destino físico de
          escritura: afirmar causalidad manda al operador a accionar sobre algo
          que la evidencia no sostiene.
        * **COINCIDE / AUSENTE / sin ventana** — no hay evidencia de desvío: la
          causa es POSIBLE y el mensaje sugiere revisar el campo Output de la
          GUI, que es donde el rig midió la precarga del preset. No se afirma que
          el preset haya causado el fallo: el valor efectivo no se conoce.

        La categoría se conserva: esto va a ``errors`` y la corrida sigue siendo
        fallo, porque el artefacto requerido no está.
        """
        if tool == "TexGen":
            artefacto = f"el subárbol '{self.TEXGEN_OUTPUT_NAME}' no vacío"
        else:
            # Dos candidatos aceptados (`_candidatos_de_salida`): el subárbol y, por la
            # interpretación B de `-o:`, el subroot exclusivo mismo.
            artefacto = (
                f"el archivo '{_ARTEFACTO_DYNDOLOD}' (en {self.DYNDOLLOD_OUTPUT_NAME}/ "
                f"o directamente en el subroot de DynDOLOD)"
            )
        partes = [
            f"No se encontró el artefacto de {tool}: falta {artefacto} en el subroot administrado "
            f"({', '.join(str(c) for c in candidatos)})."
        ]
        if evidencia is not None and evidencia.salida_desviada():
            ev = evidencia.output
            partes.append(
                f"Discrepancia CONFIRMADA en esta corrida: {tool} declaró "
                f"'Using Output Path: {ev.declarada}', distinta de la raíz administrada "
                f"'{ev.configurada}' que Sky-Claw le pasó por -o:. El eco acredita el argumento que el "
                f"binario parseó, no el destino de escritura: la causa del artefacto ausente NO queda "
                f"demostrada por esta evidencia."
            )
            if evidencia.datos_desviados():
                partes.append(
                    f"También declaró una ruta de datos distinta de la configurada: "
                    f"'{evidencia.data.declarada}' != '{evidencia.data.configurada}'."
                )
        else:
            partes.append(
                f"No hay evidencia de una ruta de salida distinta de la administrada: revisá el campo "
                f"Output en la GUI de {tool} —un preset persistido puede precargarlo con otro valor— "
                f"y volvé a lanzar. Sin esa evidencia no se puede atribuir el fallo a una causa puntual."
            )
        return " ".join(partes)

    def _tiene_artefacto(self, tool: str, candidato: pathlib.Path) -> bool:
        """¿``candidato`` contiene una salida válida de ``tool``?

        TexGen no tiene un artefacto con nombre propio que gatear (su salida son
        texturas): el criterio es "existe y no está vacío". DynDOLOD exige
        ``DynDOLOD.esp`` como archivo (U-06).
        """
        if tool != "TexGen":
            return self._validar_salida_dyndolod(candidato)
        try:
            return candidato.exists() and any(candidato.iterdir())
        except OSError as e:
            # Sonda sobre UN candidato: devuelve False y el veredicto lo emite
            # `run_texgen` con la etapa.
            logger.warning(
                "No se pudo sondear el staging de TexGen (%s): %s",
                candidato,
                e,
                extra={"operation_type": "dyndolod_sondeo_de_staging_fallido", "tx_id": _tx_id()},
            )
            return False

    def _leer_log(self, tool: str, desde_byte: int = 0) -> str | None:
        """Lee el log real de la herramienta: ``Logs/{tool}_{modo}_log.txt``.

        ``desde_byte`` recorta el prefijo que ya existía ANTES de la corrida, para
        preguntarle al log qué se escribió en ÉSTA. Se corta sobre los bytes y no
        sobre el texto decodificado porque el offset viene de ``st_size``, que es
        bytes: cortar un `str` por esa posición desalinea cualquier log no-ASCII.

        Síncrona a propósito: corre dentro del ``to_thread`` de
        :meth:`_post_check`, que es su único llamador.

        Los binarios son apps GUI (PE Subsystem 2): no escriben a stdout ni
        stderr, así que la evidencia de una corrida vive en su log. Ausencia del
        log → ``None``, y desde T2 eso **falla la corrida**: sin log no hay
        marcador de completitud, y "no pude verificar que terminó" no puede
        significar "terminó bien". El veredicto lo emite el lanzador; acá solo
        se sondea.

        **Decodificación:** :data:`_CODECS_DEL_LOG` en orden, estrictos, y recién
        si ninguno decodifica se cae a ``cp1252`` con ``errors="replace"``. Leer
        ``cp1252`` primero —o pasarle ``errors="replace"`` al primer intento—
        vuelve el fallback inalcanzable: ``cp1252`` acepta casi cualquier byte,
        así que un log utf-8 legítimo salía mojibake y nadie se enteraba.
        """
        log_path = self._ruta_del_log(tool)
        try:
            crudo = log_path.read_bytes()[desde_byte:]
        except FileNotFoundError:
            # Registro de SONDA, no de veredicto: la etapa la emite el lanzador
            # (`run_texgen`/`run_dyndolod`) al componer su resultado con la
            # completitud que este `None` deja en False. Ver la exención de
            # `dyndolod_log_ausente` en `tests/test_dyndolod_service.py`.
            logger.warning(
                "Log de %s no encontrado: %s",
                tool,
                log_path,
                extra={"operation_type": "dyndolod_log_ausente", "tx_id": _tx_id()},
            )
            return None
        except OSError as e:
            logger.warning(
                "No se pudo leer el log de %s (%s): %s",
                tool,
                log_path,
                e,
                extra={"operation_type": "dyndolod_log_ilegible", "tx_id": _tx_id()},
            )
            return None

        for codec in _CODECS_DEL_LOG:
            try:
                return crudo.decode(codec)
            except UnicodeDecodeError:
                continue
        return crudo.decode("cp1252", errors="replace")

    def _parse_log(self, texto: str, tool: str) -> tuple[list[str], list[str], bool]:
        """Clasifica el log REAL en terminal / no-fatal / completitud.

        Delega la clasificación en :func:`clasificar_log` —texto puro, sin
        disco— y se queda con lo que sí necesita el runner: sumar los `Warning:`
        que el binario emite explícitamente al ruido de dominio, y loguear las
        rutas que la herramienta resolvió (``Using Temp Path:``, ``Using plugin
        list:``) como evidencia de efecto para el post-check (U-06).

        Args:
            texto: contenido del log.
            tool: ``"TexGen"`` o ``"DynDOLOD"`` — los marcadores de completitud
                son distintos por binario y pasarlos mal deja media etapa sin gate.

        Returns:
            ``(terminales, warnings, completo)``.
        """
        terminales, warnings, completo = clasificar_log(texto, tool)

        # Se agrega la LÍNEA COMPLETA, no el `group(1)` del patrón. `clasificar_log`
        # ya puso líneas completas en `warnings`, así que extraer solo el mensaje
        # mezclaba dos formas en una misma lista y volvía inútil el dedupe entre las
        # dos fuentes: `"2 texturas omitidas"` nunca es igual a
        # `"[00:02] Warning: 2 texturas omitidas"`, así que un `Warning:` que además
        # fuera no-fatal de dominio aparecía dos veces, con dos formatos.
        # El dedupe va contra un set y no contra la lista: `limpia not in warnings`
        # es una búsqueda lineal por cada línea del log, y el log de DynDOLOD llega
        # a decenas de MB. La lista se conserva porque el ORDEN es lo que el
        # operador lee; el set sólo responde la pertenencia.
        vistos_warnings = set(warnings)
        for linea in texto.splitlines():
            limpia = linea.strip()
            if limpia and self._WARNING_PATTERN.search(limpia) and limpia not in vistos_warnings:
                vistos_warnings.add(limpia)
                warnings.append(limpia)

        for linea in texto.splitlines():
            if "Using" in linea:
                logger.info("Rutas resueltas por la herramienta: %s", linea.strip())

        logger.debug(
            "Parse log de %s: terminales=%d, warnings=%d, completo=%s",
            tool,
            len(terminales),
            len(warnings),
            completo,
        )
        return terminales, warnings, completo

    def _generate_meta_ini(self, mod_path: pathlib.Path, mod_name: str) -> None:
        """
        Genera el archivo meta.ini para MO2.

        Args:
            mod_path: Path al directorio del mod.
            mod_name: Nombre del mod.
        """
        # S2-FIX: Validate target path is within MO2 mods sandbox.
        from sky_claw.app.security.path_validator import PathValidator, PathViolationError

        meta_ini_path = mod_path / "meta.ini"
        validator = PathValidator(roots=[self._config.mo2_mods_path])
        try:
            validator.validate(meta_ini_path, strict_symlink=False)
        except PathViolationError:
            # CON etapa: `PathViolationError` no es `OSError` ni
            # `DynDOLODValidationError`, así que ningún `except` del runner la
            # atrapa — escapa entera de `run_full_pipeline` hasta el
            # `except Exception` del servicio. Es el único registro QUE EMITE
            # ESTE RUNNER para el incidente (el servicio emite el suyo, como en
            # todos los demás: dos capas, un incidente, y por eso la métrica es
            # COUNT(DISTINCT tx_id)), y además es un hecho distinto y condicional
            # —un bloqueo de sandbox que aborta el empaquetado y tumba la
            # corrida—, no una repetición mecánica de otro registro del runner.
            logger.error(
                "Path traversal blocked for meta.ini: %s",
                meta_ini_path,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": _tx_id()},
            )
            raise

        config = configparser.ConfigParser()
        config["General"] = {
            "modid": "0",
            "version": "1.0.0",
            "name": mod_name,
            "comments": "Generated by Sky Claw",
        }

        try:
            with open(meta_ini_path, "w", encoding="utf-8") as f:
                config.write(f)
            logger.debug("meta.ini generado: %s", meta_ini_path)
        except OSError as e:
            # SIN etapa: loguea y RELANZA, y el `except OSError` de
            # `_package_output_as_mod` convierte esa excepción en el
            # `DynDOLODValidationError` que `run_full_pipeline` sí reporta con
            # etapa. Es la repetición que §5 regla 5 prohíbe contar dos veces.
            # El registro se conserva (en vez de borrarlo, que es lo que la regla
            # prescribe para un guard redundante) porque nombra el artefacto
            # —meta.ini— que el mensaje del handler no menciona.
            logger.error(
                "Error generando meta.ini: %s",
                e,
                extra={"operation_type": "dyndolod_meta_ini_no_escrito", "tx_id": _tx_id()},
            )
            raise

    def _find_texgen_output(self) -> pathlib.Path | None:
        """Staging de TexGen: SOLO ``root/textures``.

        A diferencia de DynDOLOD, TexGen NO tiene un artefacto con nombre propio
        que gatear (su salida son texturas), así que un fallback a ``root`` sería
        un falso verde: si una corrida previa de DynDOLOD dejó
        ``root/DynDOLOD_Output``, ``any(root.iterdir())`` lo aceptaría como salida
        de TexGen y el empaquetado copiaría el staging de DynDOLOD dentro de
        "TexGen Output". Por eso ``_candidatos_de_salida`` le da UN solo
        candidato físico: si no existe, el gate de artefacto falla (fail-closed).
        """
        candidatos = self._candidatos_de_salida("TexGen")
        return candidatos[0] if candidatos else None

    def _find_dyndolod_output(self) -> pathlib.Path | None:
        """Staging de DynDOLOD: determinista bajo la raíz administrada (``-o:``).

        Resolución por PATH, sin validar el artefacto — la usa quien solo necesita
        saber dónde miraría el post-check. El veredicto real lo da
        :meth:`_post_check`, que evalúa todos los candidatos y elige el que tiene
        artefacto válido: acá el primero no vacío alcanza.
        """
        candidatos = self._candidatos_de_salida("DynDOLOD")
        if not candidatos:
            return None
        for candidato in candidatos:
            if candidato.exists() and any(candidato.iterdir()):
                return candidato
        return candidatos[0]

    async def validate_dyndolod_output(self, output_path: pathlib.Path) -> bool:
        """Valida la salida de DynDOLOD sin bloquear el event loop.

        API pública (la consume ``DynDOLODPipelineService.execute``); el trabajo
        real —``iterdir``/``glob`` sobre un árbol de GBs— vive en la variante
        síncrona y cruza a un hilo. Dentro del runner, el post-check llama
        directo a :meth:`_validar_salida_dyndolod` porque ya corre en un hilo.

        Args:
            output_path: Path al directorio de salida.

        Returns:
            True si la salida parece válida, False en caso contrario.
        """
        return await asyncio.to_thread(self._validar_salida_dyndolod, output_path)

    def _validar_salida_dyndolod(self, output_path: pathlib.Path) -> bool:
        """
        Valida que la salida de DynDOLOD sea válida.

        Realiza validaciones básicas de integridad:
        - El directorio existe y tiene contenido
        - Contiene DynDOLOD.esp
        - Contiene al menos algunos assets esperados

        Args:
            output_path: Path al directorio de salida.

        Returns:
            True si la salida parece válida, False en caso contrario.
        """
        logger.debug("Validando DynDOLOD output: %s", output_path)

        # NINGUNO de los registros de abajo lleva `pipeline_stage`, y el motivo es
        # el mismo para los seis: este método tiene DOS contextos de llamada con
        # significados distintos, y no puede distinguirlos sin averiguar quién lo
        # llamó. Como SONDA (`_tiene_artefacto`, sobre los dos candidatos de
        # staging de DynDOLOD) un resultado negativo es lo NORMAL — que el primer
        # candidato no tenga el artefacto es el caso esperado, y el veredicto lo
        # emite `run_dyndolod` con la etapa. Como GATE del servicio
        # (`validate_dyndolod_output`) el fallo lo reporta con etapa el `except`
        # del servicio. En ninguno de los dos es este método quien decide, así que
        # etiquetar acá sumaría un fallo de etapa 9 por cada candidato sondeado en
        # corridas perfectamente sanas. El SOP §5 pide ramificar cuando el handler
        # cubre dos momentos; acá no se puede, y se exime con `operation_type`
        # propio por registro (`_REGISTROS_EXENTOS_DE_ETAPA_RUNNER`).
        try:
            # Verificar existencia
            if not output_path.exists():
                logger.warning(
                    "Directorio de salida no existe: %s",
                    output_path,
                    extra={"operation_type": "dyndolod_validacion_sin_directorio", "tx_id": _tx_id()},
                )
                return False

            # Verificar que tiene contenido
            items = list(output_path.iterdir())
            if not items:
                logger.warning(
                    "Directorio de salida vacío: %s",
                    output_path,
                    extra={"operation_type": "dyndolod_validacion_directorio_vacio", "tx_id": _tx_id()},
                )
                return False

            # Buscar DynDOLOD.esp
            esp_files = list(output_path.glob("*.esp"))
            if not esp_files:
                logger.warning(
                    "No se encontró archivo ESP en: %s",
                    output_path,
                    extra={"operation_type": "dyndolod_validacion_sin_esp", "tx_id": _tx_id()},
                )
                return False

            # U-06: exigir DynDOLOD.esp, no cualquier .esp. Antes esto solo
            # logueaba un warning y caía igual en ``return True``, así que un run
            # que dejó ESPs sueltos (o el output de otra tool) se validaba como
            # bueno y los stages siguientes construían sobre LODs inexistentes.
            # ``is_file()`` y no ``exists()``: un DIRECTORIO llamado DynDOLOD.esp
            # pasaría el chequeo de existencia y se empaquetaría sin el plugin.
            dyndolod_esp = output_path / _ARTEFACTO_DYNDOLOD
            if not dyndolod_esp.is_file():
                # El más tentador de etiquetar de los seis —suena a fallo
                # definitivo— y sigue siendo el resultado de sondear UN candidato
                # de dos. Ver el comentario al tope del método.
                logger.error(
                    "DynDOLOD.esp no encontrado en %s; encontrados: %s",
                    output_path,
                    [e.name for e in esp_files],
                    extra={"operation_type": "dyndolod_validacion_sin_dyndolod_esp", "tx_id": _tx_id()},
                )
                return False

            logger.info(
                "DynDOLOD output validado: %s (%d items)",
                output_path,
                len(items),
            )
            return True

        except OSError as e:
            logger.error(
                "Error de I/O validando output %s: %s",
                output_path,
                e,
                extra={"operation_type": "dyndolod_validacion_io_fallida", "tx_id": _tx_id()},
            )
            return False
        except RuntimeError as e:
            logger.exception(
                "Error inesperado validando output %s: %s",
                output_path,
                e,
                extra={"operation_type": "dyndolod_validacion_inesperada", "tx_id": _tx_id()},
            )
            return False


__all__ = [
    "DataVisibilityDomain",
    "DataVisibilityDomainError",
    "DynDOLODConfig",
    "DynDOLODExecutionError",
    "DynDOLODNotFoundError",
    "DynDOLODPipelineResult",
    "DynDOLODRunner",
    "DynDOLODTimeoutError",
    "PreflightDeBackend",
    "preflight_del_backend",
    "resolve_data_visibility_domain",
]
