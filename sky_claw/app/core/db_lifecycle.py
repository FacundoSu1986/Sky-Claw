"""DatabaseLifecycleManager — SQLite WAL lifecycle management for Sky-Claw.

Manages the full lifecycle of SQLite database connections with WAL mode:
- Initialization with orphaned WAL recovery
- Periodic checkpointing (PASSIVE) to prevent unbounded WAL growth
- Graceful shutdown with TRUNCATE checkpoint to eliminate WAL files
- Health monitoring of WAL file sizes
- Signal handlers for SIGINT/SIGTERM to ensure checkpoint on process exit

Design invariants:
- Every init must check for orphaned WAL files and recover them.
- Every shutdown must execute PRAGMA wal_checkpoint(TRUNCATE) before close.
- Signal handlers have a hard 10-second timeout to prevent zombie processes.
- All pragmas are applied once per connection, not per transaction.
- No circular imports with database.py — this module is standalone.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import logging
import sqlite3
import time
import weakref
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, NamedTuple

import aiosqlite
from pydantic import BaseModel, ConfigDict, Field

from sky_claw.app.core.bootstrap_lock import async_bootstrap_lock

logger = logging.getLogger("SkyClaw.DatabaseLifecycle")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_CHECKPOINT_INTERVAL_SECONDS = 300  # 5 minutes
WAL_WARNING_THRESHOLD_BYTES = 10_485_760  # 10 MB
WAL_CRITICAL_THRESHOLD_BYTES = 52_428_800  # 50 MB
SHUTDOWN_CHECKPOINT_TIMEOUT_SECONDS = 10

# Intervalo entre reintentos de la conversión a WAL (ver ``_enter_wal_mode``).
# El sleep NO es el mecanismo de corrección —el límite es la ventana de
# ``busy_timeout_ms`` y el arbitraje es de SQLite—; sólo evita un spin cerrado
# entre intento e intento.
_CONVERSION_WAL_RETRY_SLEEP_S = 0.005

#: Ventana de espera de las aperturas standalone: el default de ``sqlite3.connect`` y del config.
BUSY_TIMEOUT_POR_DEFECTO_MS = 5000

#: Presupuesto de la exclusión de bootstrap del lifecycle (D1).
#:
#: Cubre la adquisición COMPLETA —identidad canónica del recurso, directorio de
#: locks, cerrojo intraproceso y byte-lock—, no cada reintento. El bootstrap de
#: un path es corto (connect + WAL + pragmas); un presupuesto amplio sólo se
#: consume cuando otro PROCESO está inicializando la misma base, y en ese caso
#: esperar es exactamente lo correcto: el que llega segundo encuentra el trabajo
#: hecho en vez de competir por él.
_TIMEOUT_BOOTSTRAP_S: float = 30.0

#: Techo representable por la API C de SQLite (``int`` con signo de 32 bits).
#: Medido en este entorno (SQLite 3.45.1): ``PRAGMA busy_timeout=2147483648``
#: devuelve 0, es decir SILENCIA el busy handler. Un valor mayor no significa
#: "esperar más", sino "no esperar": se rechaza en la puerta.
BUSY_TIMEOUT_MAX_MS = 2_147_483_647

#: Seams privados para reloj/sleep controlados en tests. La firma pública de
#: ``convertir_a_wal`` no cambia: esto NO es un parámetro inyectable más.
_monotono = time.monotonic
_dormir = asyncio.sleep


class _Desenlace(NamedTuple):
    """Cómo terminó la fase de conversión, ANTES de restaurar el timeout.

    El discriminante es EXPLÍCITO y no inferido de la cadena de excepciones:
    el camino que llega a la restauración es "salida anómala", no "salida por
    cancelación", y confundirlos es justo el defecto R2-01.

    - ``es_cancelacion``: el primario es un ``CancelledError`` (cancelación
      INTRÍNSECA de la conversión).

    Sólo hay UN campo, y a propósito. Hubo un ``hubo_error_real`` derivado de
    ``ultimo_error is not None`` —la fase de reintento— para distinguir "fallo
    real" de "cancelación". Se midió que derivaba mal (un fallo del PRIMER
    intento, no reintentable, dejaba el flag en ``False``) y, al reordenar la
    precedencia a "cancelación externa > cancelación del primario > fallo
    real", quedó sin lectores: un campo sólo-escrito es decoración, así que se
    eliminó en vez de dejarlo documentando una decisión que ya no gobierna.
    """

    error: BaseException
    es_cancelacion: bool


# Familia de contención de locks REINTENTABLE, decisión código por código.
# Corrupción, malformed DB, I/O y permisos NUNCA se reintentan. La lista es
# EXPLÍCITA: aceptar la familia completa por máscara ``& 0xFF`` trae
# extendidos no deseados (p. ej. SQLITE_BUSY_SNAPSHOT exige rollback +
# nueva transacción, no retry ciego).
#
#   SQLITE_BUSY              (5)    → reintentable: hay otro owner activo;
#                                      ``PRAGMA journal_mode=WAL`` lo
#                                      recibe del bypass del busy handler
#                                      en la promoción de locks.
#   SQLITE_BUSY_RECOVERY     (261)  → reintentable: otra conexión está
#                                      en WAL recovery; la ventana del
#                                      busy handler es la misma que la
#                                      del outer budget.
#   SQLITE_LOCKED            (6)    → reintentable: lock de tabla de
#                                      otra conexión; basta esperar.
#   SQLITE_LOCKED_SHAREDCACHE (262) → reintentable: variante shared-cache.
#
# Excluidos DELIBERADAMENTE (pese a ``& 0xFF``):
#   SQLITE_BUSY_SNAPSHOT    (517)  → exige rollback + nueva transacción
#                                    (el snapshot de lectura no puede
#                                    promoverse). En
#                                    ``_enter_wal_mode`` sobre conexión
#                                    fresh/autocommit es INALCANZABLE;
#                                    si llegara, fallar-closed /
#                                    propagar es preferible a reintentar
#                                    especulativamente.
#   SQLITE_BUSY_TIMEOUT     (773)  → la espera del busy handler agotó
#                                    la ventana LOCAL del stmt; el
#                                    outer budget ya la gobierna, un
#                                    retry duplica la espera sin
#                                    cambiar el estado.
#   Cualquier otro extendido o base: NO retry (fail-closed).
_CODIGOS_DE_CONTENCION_REINTENTABLES: frozenset[int] = frozenset(
    {
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_BUSY_RECOVERY,
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_LOCKED_SHAREDCACHE,
    }
)


def _es_contencion_de_bloqueo(error: sqlite3.OperationalError) -> bool:
    """True SOLO para la familia de contención de locks REINTENTABLE.

    La clasificación es por ``sqlite_errorcode`` (disponible desde
    Python 3.11, el mínimo de este repo), nunca por máscara
    ``(codigo & 0xFF)``: aceptar el base code trae extendidos no
    reintentables (BUSY_SNAPSHOT, BUSY_TIMEOUT) y compromete la
    clasificación. Si el atributo no viniera poblado — versiones de
    ``sqlite3`` con bug o envolturas no estándar — el fallback
    compara contra los strings CANÓNICOS de SQLite
    (``"database is locked"`` / ``"database table is locked"``) con
    igualdad exacta: nunca substrings de "busy" o "locked" que
    reintentarían condiciones ajenas.
    """
    codigo = getattr(error, "sqlite_errorcode", None)
    if codigo is not None:
        return codigo in _CODIGOS_DE_CONTENCION_REINTENTABLES
    mensaje = str(error)
    return mensaje == "database is locked" or mensaje == "database table is locked"


def _validar_busy_timeout_ms(busy_timeout_ms: int) -> None:
    """Dominio único del presupuesto: int estricto, 0 <= ms <= INT32_MAX.

    ``bool`` se rechaza explícitamente: ``True`` es ``1`` en Python y un
    ``busy_timeout_ms=True`` convertiría la ventana de 5 s en 1 ms sin que
    ningún llamador lo notara. El techo no es arbitrario: por encima de
    ``INT_MAX`` SQLite devuelve 0 (ver ``BUSY_TIMEOUT_MAX_MS``).
    """
    if isinstance(busy_timeout_ms, bool) or not isinstance(busy_timeout_ms, int):
        raise TypeError("busy_timeout_ms debe ser un int (bool/float/str no admitidos)")
    if not 0 <= busy_timeout_ms <= BUSY_TIMEOUT_MAX_MS:
        raise ValueError(f"busy_timeout_ms fuera de rango: {busy_timeout_ms}")


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


async def convertir_a_wal(
    conn: aiosqlite.Connection,
    *,
    busy_timeout_ms: int,
    busy_timeout_operativo_ms: int | None = None,
) -> None:
    """Convierte la DB a WAL con reintento acotado por ``busy_timeout_ms``.

    Es la ÚNICA ejecución del pragma de conversión en ``sky_claw/``: el lifecycle y toda
    apertura standalone (locks, journal, registros, DLQ, vault, historial del router) pasan
    por acá. Lo ancla ``tests/test_conversion_wal_standalone.py`` por AST y con SQLite real.

    Por qué el reintento existe (demostrado con SQLite real, no asumido):
    ``PRAGMA journal_mode=WAL`` sobre un archivo que NO está en WAL promueve
    el lock de SHARED a EXCLUSIVE. Cuando DOS conexiones corren la conversión
    a la vez —dos ``DatabaseLifecycleManager`` independientes sobre el mismo
    archivo, cuyos locks Python por path son por-instancia y no se arbitran
    entre sí— SQLite devuelve SQLITE_BUSY al perdedor INMEDIATAMENTE, sin
    invocar el busy handler: es la evitación de deadlock documentada para la
    promoción de locks ("if SQLite determines that invoking the busy handler
    could result in a deadlock... it will go ahead and return SQLITE_BUSY").
    Ningún ``busy_timeout`` salva ese caso porque el handler no llega a
    correr. Ese era el fallo de CI (run 33223088993, windows-latest/py3.11):
    ``_init_single`` → ``_apply_pragmas`` → ``journal_mode=WAL`` →
    "database is locked" en el primer intento, envuelto en
    ``JournalConnectionError`` por el ``open()`` del journal.

    Contrato: mientras el lock incompatible se libere DENTRO de la ventana
    configurada, la conversión progresa; si el holder lo retiene más allá,
    falla de forma limitada y diagnosticable con el MISMO error, sin esperar
    infinitamente. Reintentar la MISMA sentencia sobre la misma conexión es
    seguro: el pragma fallido no abre transacción ni deja estado. Sólo se
    reintenta la familia BUSY/LOCKED (``_es_contencion_de_bloqueo``, con la
    decisión código por código documentada ahí); BUSY_SNAPSHOT, BUSY_TIMEOUT
    y códigos no listados propagan al primer intento.

    Contrato temporal: deadline ABSOLUTO con reloj monotónico; cada intento
    ajusta su ``PRAGMA busy_timeout`` al RESTANTE vigente (recalculado tras
    cada error), y el sleep se capita con ese mismo restante. No se inicia
    un intento nuevo vencido el deadline. ``busy_timeout_ms=0`` significa un
    intento fail-fast, no cero intentos. El budget gobierna la CONTENCIÓN;
    un pequeño sobrepaso por scheduling no se promete evitar.

    Contrato de errores (explícito): éxito → se consumió la fila y SQLite
    devolvió ``'wal'`` (cualquier otro modo, o ausencia de fila, falla
    cerrado); contención agotada → se propaga el ÚLTIMO error real de
    SQLite; error no reintentable o cancelación → se propaga el original.
    La restauración al ``busy_timeout`` operativo corre en TODAS las salidas:
    una conexión publicada con ``busy_timeout=0`` dejaría sin protección al
    siguiente caller. Que la restauración HAYA TERMINADO es lo único que se
    promete — que no ocurra nada más durante ella es R2-01:

    - Fallo ordinario de la restauración: se registra en el log y se encadena
      como ``__context__`` del error primario, que se propaga. El error de
      cierre nunca sustituye al primario.
    - Cancelación EXTERNA EFECTIVA durante la restauración (``Task.cancel()``
      sobre esta tarea): se propaga ``CancelledError`` —la tarea queda
      ``cancelled()``— y el diagnóstico anterior queda como ``__context__``
      de ese ``CancelledError``, sin ciclos y sin perder la cadena previa.
      La petición del llamador NO se consume: ``Task.cancelling()`` es estado
      compartido del caller y esta capa no lo modifica (R2-FINAL-01).
    - Si el primario ya era ``CancelledError``, gana ésa: se propaga y la
      cancelación/fallo de la restauración queda en la cadena.
    - Si la tarea NO fue cancelada desde afuera y la restauración levanta
      ``CancelledError`` (cancelación nacida dentro del cierre de aiosqlite),
      se trata como error de cierre del primer punto: se registra y se
      propaga el primario.

    Si el primario es una cancelación, el llamador debe cerrar la conexión en
    su camino de error; esta función no la cierra (todas las aperturas lo
    hacen así: rollback o ``close()`` no confirmado ⇒ fail-closed).

    ``busy_timeout_ms`` se valida en la puerta (int estricto, no bool,
    0..INT32_MAX) y ``DatabaseLifecycleConfig`` usa el MISMO dominio.

    REV-01: ``busy_timeout_ms`` es SOLO el presupuesto de CONVERSIÓN. El valor
    que se restaura para la conexión publicada es ``busy_timeout_operativo_ms``
    (por defecto, el mismo). El vault los separa: su presupuesto derivado no
    puede convertirse en la latencia permanente de las operaciones CRUD.

    REV-03: el deadline se revalida DESPUÉS de configurar cada busy_timeout;
    el primer intento es obligatorio, los siguientes no. ``busy_timeout_ms=0``
    instala 0 (fail-fast real), nunca 1 ms.

    R2-01: ver el contrato de errores — la cancelación externa se propaga como
    ``CancelledError`` (antes se adjuntaba como ``__context__`` del
    ``OperationalError`` y la tarea seguía sin estar cancelada, así que el
    llamador no podía distinguir "cancelado" de "falló").

    R2-FINAL-01: no se consume la petición de cancelación del llamador. Una
    versión anterior llamaba ``Task.uncancel()`` y exigía ``cancelling() == 0``
    al salir; ese requisito era artificial (lo introdujo el implementador, no
    el contrato) y en 3.13+ interfiere con la política de ``asyncio.timeout()``
    del caller. Ver ``_cancelacion_externa_efectiva``.

    Alcance de la propiedad, enunciado sin overclaim: la carrera
    REPRODUCIDA (dos conversiones DELETE→WAL superpuestas, o un writer en
    RESERVED durante la promoción) corresponde a la conversión misma. En
    los estados observados con el archivo ya en WAL —writer o reader en
    vuelo— el pragma devolvió 'wal' sin esperar. NO se afirma que el
    pragma jamás pueda devolver BUSY por otra vía interna (p. ej. durante
    WAL recovery de otra conexión): si lo hiciera, este reintento acotado
    lo cubre igual, porque el criterio es el CÓDIGO del error (familia
    BUSY/LOCKED explícitamente listada) y no el origen del conflicto.
    """
    _validar_busy_timeout_ms(busy_timeout_ms)
    operativo = busy_timeout_ms if busy_timeout_operativo_ms is None else busy_timeout_operativo_ms
    _validar_busy_timeout_ms(operativo)
    # R2-FINAL-01: huella del contador AL ENTRAR. Es lo que permite distinguir
    # "el llamador me canceló ahora" de "quedó una petición vieja de una
    # operación anterior del mismo Task". Un valor absoluto no sirve: medido,
    # tras propagar un ``CancelledError`` sin consumirlo el contador PERSISTE
    # en 1, y entonces la operación siguiente se auto-clasificaría como
    # cancelada. No se consume nada: se compara contra la línea de base.
    cancelaciones_al_entrar = _cancelaciones_de_la_tarea()
    deadline = _monotono() + busy_timeout_ms / 1000.0
    ultimo_error: sqlite3.OperationalError | None = None
    desenlace: _Desenlace | None = None
    try:
        while True:
            # Deadline ABSOLUTO y monotónico. El primer intento corre siempre;
            # los posteriores NO arrancan si el presupuesto ya se agotó.
            restante = deadline - _monotono()
            if restante <= 0 and ultimo_error is not None:
                raise ultimo_error
            # budget 0 = fail-fast REAL: busy_timeout=0, sin ventana de 1 ms.
            restante_ms = 0 if busy_timeout_ms == 0 else max(1, int(restante * 1000))
            await conn.execute(f"PRAGMA busy_timeout={restante_ms}")
            # REV-03: el reloj puede agotarse DURANTE esa configuración.
            # Sólo se revalida en reintentos: el primero es obligatorio.
            if ultimo_error is not None and deadline - _monotono() <= 0:
                raise ultimo_error
            try:
                # Se CONSUME el resultado y se cierra el cursor: que
                # ``execute`` no lance NO prueba que SQLite pusiera WAL.
                async with conn.execute("PRAGMA journal_mode=WAL") as cursor:
                    fila = await cursor.fetchone()
            except sqlite3.OperationalError as error:
                if not _es_contencion_de_bloqueo(error):
                    raise
                ultimo_error = error
                # Recalcular DESPUÉS del error: el ``restante`` de antes del
                # pragma ya es viejo y dormir con él sobrepasa el presupuesto.
                restante = deadline - _monotono()
                if restante <= 0:
                    raise
                await _dormir(min(_CONVERSION_WAL_RETRY_SLEEP_S, restante))
            else:
                modo = fila[0] if fila else ""
                if str(modo).lower() != "wal":
                    raise sqlite3.OperationalError(f"PRAGMA journal_mode=WAL devolvió {modo!r} en lugar de 'wal'")
                break
    except BaseException as error:
        # Atrapa TAMBIÉN CancelledError: la restauración no puede quedar
        # condicionada a que la salida sea "normal".
        desenlace = _Desenlace(
            error=error,
            es_cancelacion=isinstance(error, asyncio.CancelledError),
        )

    # Restauración en TODAS las salidas al valor OPERATIVO, nunca al presupuesto
    # de conversión. UN SOLO sitio, a propósito: antes había dos (uno en el
    # camino feliz con ``return`` propio y otro en el de error) y el del camino
    # feliz no consultaba la política de cancelación, así que una cancelación
    # entregada justo ahí propagaba ``CancelledError`` dejando ``cancelling()==1``
    # y contaminaba el ``await`` siguiente del mismo ``Task`` con una
    # cancelación que el llamador no podía atribuir a su propia llamada
    # (defecto medido: ``['primera: cancelada', 'segunda: CANCELADA SIN
    # PETICIÓN']``). Un solo sitio hace imposible que los dos caminos diverjan.
    cleanup_error: BaseException | None = None
    try:
        await conn.execute(f"PRAGMA busy_timeout={operativo}")
    except BaseException as error_de_limpieza:
        cleanup_error = error_de_limpieza

    if desenlace is None:
        # Salida normal: no hay primario que propagar. Lo único que puede
        # exigir una salida excepcional es un fallo (o cancelación) de la
        # propia restauración, o una cancelación externa que se haya entregado
        # durante ella.
        if cleanup_error is not None:
            # Se consulta la política: el switch puede haberse entregado en el
            # ``await`` de arriba y, en ese caso, la petición es del llamador.
            if _cancelacion_externa_efectiva(cancelaciones_al_entrar):
                logger.warning(
                    "Restauración de busy_timeout interrumpida por cancelación externa",
                    exc_info=(type(cleanup_error), cleanup_error, cleanup_error.__traceback__),
                )
                raise asyncio.CancelledError(cleanup_error)
            raise cleanup_error
        # La restauración resolvió bien y no hay primario: se retorna.
        #
        # MEDIDO (se deja anotado porque una llamada que nunca hace nada es
        # sospechosa por defecto): en este punto una cancelación NUEVA NO es
        # alcanzable. Con restauración exitosa y sin ``await`` interrumpible,
        # un ``Task.cancel()`` pedido durante ella no se entrega en ningún
        # punto de suspensión de esta función; con un ``await`` interrumpible,
        # la cancelación interrumpe ESE ``await``, así que ``cleanup_error``
        # deja de ser ``None`` y manda la rama de arriba.
        #
        # R2-FINAL-01: la consulta es de SÓLO LECTURA y compara contra la
        # huella de entrada. Antes consumía el switch con ``uncancel()``; se
        # eliminó porque no hay necesidad contractual demostrada y sí un riesgo
        # cross-version (3.13+) de interferir con la política de
        # ``asyncio.timeout()`` del caller. Se conserva la consulta como guarda
        # honesta: si la restauración gana un punto de suspensión nuevo, esta
        # línea documenta que el caso es alcanzable y hay que revisarlo (no se
        # "arregla" consumiendo nada).
        _cancelacion_externa_efectiva(cancelaciones_al_entrar)
        return

    original = desenlace.error

    # La consulta de cancelación se hace UNA sola vez, DESPUÉS del cleanup (ahí
    # es donde el switch puede haberse entregado) y su resultado se usa en
    # TODAS las ramas. R2-FINAL-01: la consulta ya NO consume el switch
    # (``_cancelacion_externa_efectiva`` sólo lee), así que consultarla de nuevo
    # daría el mismo resultado. Se mantiene la única consulta por claridad, no
    # porque consuma nada.
    #
    # NO se condiciona a ``cleanup_error is not None``: medido, con el cleanup
    # fallando por el MISMO ``CancelledError`` que interrumpió el ``await`` la
    # guarda era redundante, pero hay un caso en que el cleanup resuelve
    # **antes** de que la cancelación se entregue y la petición queda registrada
    # en el ``Task`` sin error de limpieza. Ahí la consulta contra la huella de
    # entrada es la que detecta que la cancelación es de ESTA llamada, y no se
    # hereda del contador persistente de una operación anterior (R2-FINAL-01).
    externa = _cancelacion_externa_efectiva(cancelaciones_al_entrar)

    # PRECEDENCIA, en un solo lugar y en este orden:
    #   1. cancelación externa efectiva  -> manda (el llamador pidió cancelar)
    #   2. el primario ya era cancelación -> se propaga tal cual
    #   3. fallo real                     -> manda el primario, con el error de
    #                                       la restauración encadenado
    if externa:
        # ``cleanup_error`` puede ser ``None`` (la restauración resolvió antes de
        # que la cancelación se entregara): en ese caso no hay traza de limpieza
        # que loguear.
        if cleanup_error is not None:
            logger.warning(
                "Restauración de busy_timeout interrumpida por cancelación externa",
                exc_info=(type(cleanup_error), cleanup_error, cleanup_error.__traceback__),
            )
        else:
            logger.warning(
                "Cancelación externa del llamador detectada tras la restauración de busy_timeout "
                "(no se consume: el contador queda para el caller)"
            )
        # Se propaga una cancelación NUEVA (no la del cleanup: esa murió con el
        # ``await``) y el primario se adjunta como contexto, sin ciclos y sin
        # ``from`` — que agregaría una causa nueva y desplazaría el diagnóstico
        # previo.
        cancelacion = asyncio.CancelledError(original)
        _adjuntar_contexto_si_falta(cancelacion, original)
        raise cancelacion
    if desenlace.es_cancelacion:
        if cleanup_error is not None:
            logger.warning(
                "No se pudo restaurar busy_timeout tras una cancelación de la conversión a WAL",
                exc_info=(type(cleanup_error), cleanup_error, cleanup_error.__traceback__),
            )
        raise original
    if cleanup_error is not None:
        _encadenar_contexto(original, cleanup_error)
        logger.warning(
            "No se pudo restaurar busy_timeout tras un fallo al convertir a WAL",
            exc_info=(type(cleanup_error), cleanup_error, cleanup_error.__traceback__),
        )
    raise original


def _cancelaciones_de_la_tarea() -> int:
    """Peticiones de cancelación acumuladas por la tarea actual (sólo lectura).

    Devuelve 0 si no hay tarea. NUNCA modifica el contador.
    """
    tarea = asyncio.current_task()
    if tarea is None:
        return 0
    return tarea.cancelling()


def _cancelacion_externa_efectiva(al_entrar: int) -> bool:
    """True si una cancelación NUEVA interrumpió la operación actual.

    Evidencia, no inferencia: se compara el contador ``Task.cancelling()``
    contra la huella tomada al entrar (``al_entrar``). La función SÓLO LEE:
    nunca consume la petición del llamador.

    Por qué una huella y no un valor absoluto. Medido en la versión objetivo
    (3.11.9) con sincronización determinista: tras propagar un
    ``CancelledError`` que nadie consumió, ``Task.cancelling()`` **persiste**
    en 1 durante el resto de la vida de la corrutina. Con la comparación
    absoluta ``cancelling() >= 1``, la operación SIGUIENTE del mismo ``Task``
    se clasificaría como cancelada sin que nadie la haya cancelado — un falso
    positivo, y exactamente el defecto que el contrato quiere evitar. Con la
    huella, la petición vieja se descuenta y sólo cuenta lo que se pidió
    DURANTE esta llamada.

    R2-FINAL-01 — por qué NO se llama ``uncancel()``. Una versión anterior
    consumía el switch cuando ``cancelling() == 1`` y exigía
    ``cancelling() == 0`` al salir. Ese requisito **no lo pidió nadie**: no es
    contrato del llamador ni de ``asyncio``, lo introdujo el implementador.
    Medido en 3.11.9: consumir no cambiaba ninguna propiedad observable
    (ni el veredicto de ``asyncio.timeout()``, ni ``Task.cancelled()``, ni la
    reaparición de la cancelación en el ``await`` siguiente); la sonda
    ``probe_leak`` mostró además que la operación siguiente NO se auto-cancela
    aunque el contador quede en 1, porque el runtime sólo vuelve a lanzar por
    peticiones NUEVAS. Es decir: no hay necesidad demostrada.

    En cambio sí hay riesgo demostrado por el Tech Lead en 3.13.5: consumir
    una cancelación **ajena** puede hacer que ``asyncio.timeout()`` deje de
    atribuirse su propio vencimiento y entregue ``TimeoutError`` donde
    correspondía ``CancelledError``. Entre 3.12 y 3.13 cambió la semántica de
    ``uncancel()`` y ``timeout()`` re-consulta el contador; el contador es
    estado COMPARTIDO con el caller, así que tocarlo es disponer de estado que
    no es nuestro.

    Regla: el ``CancelledError`` se PROPAGA y la tarea queda ``cancelled()``
    sola — lo hace el runtime al salir la excepción de la corrutina. El
    diagnóstico previo se conserva por encadenamiento normal (``__context__``).
    Que ``cancelling()`` vuelva a cero NO se promete: es del caller.
    """
    return _cancelaciones_de_la_tarea() > al_entrar


def _encadenar_contexto(primario: BaseException, secundario: BaseException) -> None:
    """Adjunta ``secundario`` a la cadena de ``primario`` sin ciclos.

    Si la restauración levanta la MISMA instancia que el primario (un doble
    que reintenta el error ya capturado), encadenarla produciría
    ``original.__context__ = original``: la cadena pasaría a ser circular y el
    traceback quedaría inservible. En ese caso no hay información nueva que
    agregar y no se toca nada.

    No hay un ``if secundario is primario`` aparte: el recorrido arranca en
    ``primario``, así que ese caso lo corta la primera iteración. Un guard
    redundante delante habría sido código muerto — se midió con el mutante
    que lo eliminaba y el resultado era idéntico (equivalente), no un
    superviviente silencioso.
    """
    actual: BaseException | None = primario
    while actual is not None:
        if actual is secundario:
            return
        actual = actual.__context__
    secundario.__context__ = primario.__context__
    primario.__context__ = secundario


def _adjuntar_contexto_si_falta(cancelacion: BaseException, diagnostico: BaseException) -> None:
    """Restaura el diagnóstico que la propagación del ``CancelledError`` descartó.

    Medido en CPython 3.11 en vez de asumido: un ``raise`` pelado dentro de un
    ``except`` limpia ``__context__``, y el contexto se vuelve a sobrescribir al
    salir del ``except`` con la excepción en curso. Por eso acá sólo se
    re-adjunta la instancia —después de esta asignación nunca hay un ``raise``
    dentro del mismo frame de ``except``— y sin crear ciclos.
    """
    if cancelacion is diagnostico:
        return
    actual = cancelacion.__context__
    while actual is not None:
        if actual is diagnostico:
            return
        actual = actual.__context__
    cancelacion.__context__ = diagnostico


class DatabaseLifecycleConfig(BaseModel):
    """Immutable configuration for DatabaseLifecycleManager."""

    model_config = ConfigDict(strict=True, frozen=True)

    wal_checkpoint_interval_seconds: int = DEFAULT_CHECKPOINT_INTERVAL_SECONDS
    wal_warning_threshold_bytes: int = WAL_WARNING_THRESHOLD_BYTES
    wal_critical_threshold_bytes: int = WAL_CRITICAL_THRESHOLD_BYTES
    enable_auto_checkpoint: bool = True
    enable_signal_handlers: bool = True
    busy_timeout_ms: int = Field(default=BUSY_TIMEOUT_POR_DEFECTO_MS, ge=0, le=BUSY_TIMEOUT_MAX_MS)
    synchronous_mode: str = "NORMAL"
    recover_orphaned_wal: bool = True


class WALHealth(BaseModel):
    """Health status of a single database's WAL file."""

    model_config = ConfigDict(strict=True, frozen=True)

    db_path: str
    wal_exists: bool
    wal_size_bytes: int
    status: str  # "healthy" | "warning" | "critical" | "unknown"
    message: str = ""


class _DatabaseOperationCancelled(asyncio.CancelledError):
    """Distingue una operación DB cancelada de la cancelación del llamador."""

    def __init__(self, cause: asyncio.CancelledError) -> None:
        super().__init__(*cause.args)
        self.cause = cause


class _DatabaseOperationFailedAfterCancellation(asyncio.CancelledError):
    """Conserva cancelación externa y fallo posterior de la operación DB."""

    def __init__(
        self,
        cancellation: asyncio.CancelledError,
        operation_error: BaseException,
    ) -> None:
        super().__init__(*cancellation.args)
        self.cancellation = cancellation
        self.operation_error = operation_error


class DatabaseLifecycleShuttingDownError(RuntimeError):
    """El manager dejó de admitir trabajo porque el shutdown ya empezó.

    Fail-closed deliberado: entregar una conexión acá reabriría una DB que el
    shutdown ya cerró —o está por cerrar— y nadie volvería a cerrarla. La
    reapertura existe, pero es EXPLÍCITA (``init_all()``) y está serializada
    contra el shutdown; nunca es un efecto lateral de pedir una conexión.
    """


class DatabaseShutdownIncompleteError(RuntimeError):
    """Shutdown reintentable porque aun quedan conexiones gestionadas."""

    def __init__(self, retained_paths: tuple[str, ...]) -> None:
        self.retained_paths = retained_paths
        super().__init__("Database shutdown incomplete; retained managed connections: " + ", ".join(retained_paths))


class DatabaseConnectionQuarantinedError(RuntimeError):
    """El path quedó fail-closed y no puede entregar ni abrir conexiones.

    Dos situaciones lo producen y ambas son el MISMO hecho: la conexión vigente
    dejó de ser utilizable y todavía no hay un reemplazo coherente.

    - Un cierre NO confirmado: la instancia sigue registrada porque perder el
      ownership de una conexión que quizá siga viva es peor que retenerla, pero
      entregarla otra vez devolvería un objeto dañado. Se recupera reintentando
      ``shutdown_all()``, que es quien conserva el derecho a cerrarla.
    - Una ventana de ``recover_connection()`` en curso: el archivo está por
      moverse y abrir una conexión "fresh" ahí la ataría al inodo que el rename
      se lleva. Se levanta sola si la ventana COMPLETA la reconstrucción.

    Las dos se retiran contra EVIDENCIA, y por eso son asimétricas. El cierre no
    confirmado la tiene: cuando ``shutdown_all()`` consigue cerrar ESA conexión,
    el motivo desapareció y la marca se retira con ella, una por una. Una
    recovery ABORTADA no tiene ninguna evidencia equivalente —el archivo
    condenado sigue en el path porque el rename que iba a retirarlo falló—, así
    que su marca no la levanta ninguna transición de este manager: ni
    ``init_all()`` ni ``shutdown_all()``. Es deliberado y tiene un costo real:
    ese path queda fail-closed para toda la vida del manager, y un
    ``init_all()`` posterior FALLA mientras el path siga registrado. La salida es
    un manager nuevo (reinicio del proceso), donde el consumidor vuelve a
    validar el archivo en su ``open()`` antes de que nadie lo use. Es el precio
    de no volver a publicar una DB que alguien declaró corrupta.
    """


class DatabaseConnectionReplacedError(RuntimeError):
    """La conexión que se pedía invalidar ya no es la vigente del path.

    Guard de identidad (ABA): el caller quería retirar A y el registro apunta a
    B. Cerrar o expulsar B sería destruir una conexión sana de otro dueño, así
    que la invalidación no toca nada y avisa.
    """


class DatabaseTransactionAlreadyOpenError(RuntimeError):
    """El boundary transaccional recibió una conexión con una transacción abierta.

    F01 (D R3). ``transactional_bootstrap`` emite su propio ``BEGIN IMMEDIATE``,
    así que entrar con una transacción ya abierta significa una de dos cosas, y
    ninguna admite adivinar:

    - la conexión es de otro dueño, o
    - quedó sucia por un defecto anterior.

    En los dos casos revertirla "por las dudas" destruiría trabajo ajeno y
    borraría la evidencia del defecto previo; adoptarla publicaría estado
    residual como si fuera propio. Se falla cerrado y se deja el estado como
    está, para que el dueño lo resuelva.

    No se cuarentena el path: la cuarentena afirma "esta conexión no sirve" y
    acá no se midió eso — lo que se midió es que no es nuestra. El fallo es
    observable por excepción y se repite mientras el residuo exista, que es
    justamente lo que se busca: que no pase inadvertido.
    """


class _CloseOutcome(NamedTuple):
    """Desenlace REAL de un cierre físico, con sus tres ejes separados.

    Existe porque ``BaseException | None`` no alcanza: colapsa CLOSE-3
    (cancelación externa y la conexión SÍ cerró) contra CLOSE-5 (el cierre se
    canceló solo y la conexión sigue viva). Ambos son ``CancelledError`` y sin
    embargo tienen ownership opuesto, así que el llamador no puede distinguirlos
    y termina eligiendo mal quién conserva la conexión.

    ``closed`` es la ÚNICA señal que gobierna ownership; ``cancellation`` es
    ortogonal (hay que restaurarla haya cerrado o no) y ``error`` es diagnóstico.
    """

    closed: bool
    error: BaseException | None
    cancellation: asyncio.CancelledError | None


# ---------------------------------------------------------------------------
# Primitivos compartidos de finalización
# ---------------------------------------------------------------------------
#
# F02 (D R3). ``CredentialVault`` tiene pool PRIVADO: no hay admisión, ni
# ``L_path``, ni registro de conexiones, ni cuarentena — el mecanismo del
# manager no aplica. Lo que SÍ aplica es cómo se completa una operación de base
# de datos bajo cancelación y cómo se caracteriza un cierre. Eso se extrajo acá,
# a nivel de módulo, para que el pool privado lo REUSE en vez de reimplementar
# una segunda política de finalización. El manager conserva sus métodos como
# delegadores, así que sus llamadores y sus anclas no cambian.


async def completar_operacion_db(awaitable: Awaitable[object]) -> None:
    """Completa una operación SQLite aunque el llamador sea cancelado.

    ``Awaitable[object]`` y no ``Awaitable[None]``: el primitivo completa la
    operación y DESCARTA su resultado, así que sirve igual para ``commit()``
    (que no devuelve nada) que para ``execute()`` (que devuelve un cursor). El
    tipo anterior mentía sobre el segundo caso y mypy lo detectó.
    """
    task = asyncio.ensure_future(awaitable)
    cancelación: asyncio.CancelledError | None = None
    current_task = asyncio.current_task()

    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as error:
            cancelación_externa = not task.cancelled() or (current_task is not None and current_task.cancelling() > 0)
            if cancelación_externa and cancelación is None:
                cancelación = error
        except BaseException:
            if task.done():
                break
            raise

    try:
        task.result()
    except asyncio.CancelledError as error:
        if cancelación is not None:
            raise _DatabaseOperationFailedAfterCancellation(
                cancelación,
                error,
            ) from error
        raise _DatabaseOperationCancelled(error) from error
    except BaseException as error:
        if cancelación is not None:
            raise _DatabaseOperationFailedAfterCancellation(
                cancelación,
                error,
            ) from error
        raise

    if cancelación is not None:
        raise cancelación


async def cerrar_conexion(
    conn: aiosqlite.Connection,
    *,
    shielded: bool,
) -> _CloseOutcome:
    """Cierra una conexión y CARACTERIZA el resultado, sin decidir ownership.

    ``shielded`` decide si la cancelación del llamador puede abortar el cierre,
    y las dos respuestas son correctas para distintos dueños:

    - ``True`` — el cierre corre DENTRO de una unidad ajena (rollback fallido de
      ``transaction()``, rescate de ``_init_single``, apertura fallida del pool
      privado del vault). Ahí la conexión es compartida o ya no tiene dueño
      usable, y dejarla a medio cerrar rompe a terceros o deja un worker
      non-daemon vivo, así que el cierre se completa aunque cancelen.
    - ``False`` — el cierre ES el trabajo del llamador (ventana de
      ``recover_connection()``). Blindarlo volvería incancelable una recovery
      trabada, y además rompe el contrato de que una cancelación externa llegue
      al cierre conservando su identidad.

    Los cinco desenlaces de la matriz, y por qué ninguno se infiere del tipo de
    la excepción sola:

    - CLOSE-1 retorno limpio ................ cerró.
    - CLOSE-2 excepción ordinaria ........... NO cerró (fd probablemente vivo).
    - CLOSE-3 ``CancelledError`` pelada ..... SÍ cerró. Blindado,
      ``completar_operacion_db`` sólo la levanta DESPUÉS de que ``task.result()``
      salió bien: la cancelación es del llamador y el cierre ya terminó.
    - CLOSE-4 ``…FailedAfterCancellation`` .. NO cerró, y además hay una
      cancelación externa que conservar. Devolver sólo el error la descartaba en
      silencio.
    - CLOSE-5 ``…OperationCancelled`` ....... NO cerró; la cancelación nació
      dentro del cierre y no hay nada externo que restaurar, así que viaja como
      error de diagnóstico y no como cancelación.

    El orden de los ``except`` importa: las dos privadas son subclases de
    ``CancelledError`` y tienen que filtrarse antes que la pelada.
    """
    if not shielded:
        try:
            await conn.close()
        except asyncio.CancelledError as error:
            tarea = asyncio.current_task()
            # `cancelling() > 0` es la evidencia de que la cancelación se pidió
            # sobre ESTA tarea: sólo entonces hay identidad externa que
            # conservar. Si no, la cancelación nació dentro del cierre (CLOSE-5)
            # y es un fallo más, no algo que restaurar.
            if tarea is not None and tarea.cancelling() > 0:
                return _CloseOutcome(False, None, error)
            return _CloseOutcome(False, error, None)
        except BaseException as error:
            return _CloseOutcome(False, error, None)
        return _CloseOutcome(True, None, None)

    try:
        await completar_operacion_db(conn.close())
    except _DatabaseOperationFailedAfterCancellation as error:  # CLOSE-4
        return _CloseOutcome(False, error.operation_error, error.cancellation)
    except _DatabaseOperationCancelled as error:  # CLOSE-5
        return _CloseOutcome(False, error.cause, None)
    except asyncio.CancelledError as error:  # CLOSE-3
        return _CloseOutcome(True, None, error)
    except BaseException as error:  # CLOSE-2
        return _CloseOutcome(False, error, None)
    return _CloseOutcome(True, None, None)  # CLOSE-1


# ---------------------------------------------------------------------------
# DatabaseLifecycleManager
# ---------------------------------------------------------------------------


class DatabaseLifecycleManager:
    """Manages SQLite WAL lifecycle across multiple database files.

    CONTRATO M-01: Punto de entrada centralizado para conexiones aiosqlite en
    los módulos cubiertos por M-01. Todos ellos deben pedir su conexión vía
    ``await lifecycle.get_connection(path)`` en lugar de ejecutar
    ``aiosqlite.connect(path)`` directamente. Esto garantiza:

    - WAL recovery automática para archivos huérfanos.
    - Pragmas hardenizadas consistentes según la ``DatabaseLifecycleConfig``
      activa (defaults: synchronous=NORMAL, busy_timeout=5000,
      foreign_keys=ON, temp_store=MEMORY).
    - Shutdown coordinado vía ``shutdown_all()`` que ejecuta TRUNCATE
      checkpoint y elimina los ``-wal``/``-shm``.

    Módulos cubiertos por M-01/M-01.1: ``core/database.py``,
    ``db/async_registry.py``, ``db/journal.py``, ``security/governance.py``,
    ``db/locks.py``, ``agent/router.py``, ``core/dlq_manager.py`` (los tres
    últimos migrados en M-01.1 con DI opcional ``lifecycle=``; sin él
    conservan su fallback directo pre-M-01 para tests/standalone).

    Exenciones deliberadas (triage M-01.1 — NO migrar sin nueva razón):
    - ``security/credential_vault.py``: pool propio acotado
      (BoundedSemaphore + timeout) sobre un archivo con ACL owner-only;
      es un boundary de seguridad con su propio modelo de concurrencia.
    - ``agent/context_manager.py``: lecturas read-only por-operación
      contra el registry (WAL: los lectores no bloquean escritores).
    - ``db/registry.py``: legacy sin usos en producción.

    Usage::

        lifecycle = DatabaseLifecycleManager(
            db_paths=[Path("sky_claw_state.db")],
        )
        await lifecycle.init_all()
        # ... application runs ...
        await lifecycle.shutdown_all()

    For signal-based graceful shutdown::

        lifecycle.register_graceful_shutdown()
    """

    def __init__(
        self,
        db_paths: list[Path] | None = None,
        config: DatabaseLifecycleConfig | None = None,
    ) -> None:
        self._config = config or DatabaseLifecycleConfig()
        self._db_paths: list[Path] = list(db_paths) if db_paths else []
        self._connections: dict[str, aiosqlite.Connection] = {}
        # Per-path write lock shared by every wrapper reusing the same managed
        # connection (see get_write_lock) — closes the shared-connection write race.
        self._write_locks: dict[str, asyncio.Lock] = {}
        # Paths fail-closed: `_resolve_connection` no los entrega NI abre un
        # reemplazo. Retener una conexión que no se pudo cerrar sin marcar el
        # path sólo cambia una fuga de ownership por una conexión envenenada —
        # el siguiente `operation()` recibía la entrada retenida y toda query
        # fallaba. Un set por path, no una FSM: el único estado que las carreras
        # reproducidas obligan a distinguir.
        self._quarantined_paths: set[str] = set()
        self._registered_signals: bool = False
        # Lock para garantizar singleton por path ante llamadas concurrentes
        self._init_lock = asyncio.Lock()

        # Estado de admisión. Una sola transición viva, y serializada:
        #
        #     RUNNING --shutdown_all()--> SHUTTING_DOWN --...--> CLOSED
        #        ^                                                  |
        #        +---------------- init_all() ----------------------+
        #
        # `_transition_lock` se sostiene durante TODO `init_all()` y TODO
        # `shutdown_all()`: sin eso, una reapertura puede colarse entre el
        # drenaje y el cierre y volver a admitir trabajo a mitad del apagado.
        # El booleano solo tampoco alcanza — el contrato exige ESPERAR lo ya
        # admitido, y para eso hace falta saber cuánto hay en vuelo.
        self._transition_lock = asyncio.Lock()
        self._shutting_down: bool = False
        self._closed: bool = False
        self._admitted: int = 0
        self._drained: asyncio.Event = asyncio.Event()
        self._drained.set()

    def add_db_path(self, path: Path) -> None:
        """Register an additional database path for lifecycle management."""
        resolved = path.resolve()
        if resolved not in [p.resolve() for p in self._db_paths]:
            self._db_paths.append(path)

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------

    async def init_all(self) -> None:
        """Initialize all registered databases with WAL recovery + pragmas.

        For each database:
        1. Check for orphaned WAL/SHM files → recover if found.
        2. Open connection with WAL mode and hardened pragmas.
        3. Verify pragmas are correctly applied.

        P0-3: además arma acá la red de ``atexit``, para que la garantía viaje
        con el objeto que la necesita en vez de depender de que cada caller se
        acuerde de registrarla (que es exactamente cómo
        ``register_atexit_handler`` terminó sin un solo caller en el árbol).
        Se registra aunque ``_db_paths`` esté vacío: ``get_connection`` da de
        alta los paths on-demand y ``_sync_shutdown`` los lee recién al salir.

        Raises:
            DatabaseLifecycleShuttingDownError: si el shutdown anterior quedó
                incompleto.
            DatabaseConnectionQuarantinedError: si algún path registrado sigue
                fail-closed. Reabrir NO levanta cuarentenas, de ningún origen.
        """
        # Reapertura EXPLÍCITA, serializada e idempotente por path.
        #
        # * `_transition_lock` cubre TODA la reapertura, así que no puede
        #   colarse entre el drenaje y el cierre de un shutdown en curso. Si hay
        #   uno activo, esto espera a que termine y recién entonces reabre. Es
        #   también lo que impide que el shutdown observe la init a medio abrir:
        #   sin poseer el lock, el shutdown no alcanza el drenaje, y la init lo
        #   libera recién después de registrar sus conexiones.
        # * La admisión de la reapertura es uniformidad/defensa en profundidad,
        #   no el mecanismo necesario para el caso init-vs-shutdown: ese
        #   interleaving ya está cerrado por el transition lock. Se conserva
        #   para que init_all participe del mismo régimen que las demás rutas.
        # * Por path, la decisión de abrir participa del boundary completo
        #   (transition → path → init, el mismo orden por path que
        #   `operation()`): `_resolve_connection` es la única pieza que abre,
        #   y re-chequea el registro DENTRO de `_init_lock` antes de decidir.
        #   RUNNING → init_all es por tanto idempotente: un path ya
        #   inicializado conserva SU conexión — nunca la reemplaza.
        # * Fail-closed ESTRECHO (P2): tras un shutdown INCOMPLETO queda una
        #   entrada retenida cuya conexión ya está muerta, y la idempotencia
        #   la reutilizaría entregando un objeto inservible. Sólo ese estado
        #   (`_shutting_down` sin `_closed`) rechaza la reapertura: RUNNING
        #   sano y CLOSED siguen permitidos.
        async with self._transition_lock:
            if self._shutting_down and not self._closed:
                raise DatabaseLifecycleShuttingDownError(
                    "Previous shutdown did not complete; retry shutdown_all() before init_all()."
                )
            self._shutting_down = False
            self._closed = False
            # `init_all()` NO levanta cuarentenas. Ninguna, de ningún origen.
            #
            # Antes rescataba las que no tenían conexión retenida, razonando que
            # "no quedó nada dañado que reutilizar, así que reabrir es seguro (el
            # consumidor revalida)". Las dos mitades del razonamiento son falsas:
            #
            # * Ausencia de conexión retenida prueba OWNERSHIP DEL HANDLE, no
            #   coherencia del ARCHIVO. Y es peor que eso: los únicos dos lugares
            #   que marcan un path son el cierre NO confirmado —que retiene la
            #   entrada— y la ventana de `recover_connection()` —que la retira
            #   tras cerrar—, así que `p not in _connections` seleccionaba
            #   EXACTAMENTE las recoveries abortadas. El caso que rescataba era
            #   precisamente aquel en que el archivo declarado corrupto puede
            #   seguir en el path porque el rename que iba a retirarlo falló.
            # * "El consumidor revalida" no es una garantía que este lado pueda
            #   hacer valer. El único `PRAGMA quick_check` del árbol vive en
            #   `AsyncModRegistry.open()`; `init_all()` ni lo ejecuta ni puede
            #   exigirlo, y `_resolve_connection` publica la conexión reabierta a
            #   CUALQUIER consumidor vía `operation()`/`get_connection()` — así
            #   que la reapertura llegaba antes que la revalidación, si es que
            #   alguna vez llegaba.
            #
            # Una recovery incompleta queda fail-closed y NO sale por acá. El
            # shutdown tampoco la levanta: cerrar lo registrado no repara un
            # archivo. Un path marcado que esté en `_db_paths` hace que esta
            # reapertura falle con `DatabaseConnectionQuarantinedError` desde
            # `_resolve_connection`, mismo desenlace que ya tenía el cierre no
            # confirmado: las dos cuarentenas sobreviven a `init_all()`, y por
            # el mismo motivo.
            if self._config.enable_auto_checkpoint:
                self.register_atexit_handler()
            self._admit()
            try:
                for db_path in self._db_paths:
                    async with self.get_write_lock(db_path):
                        await self._resolve_connection(db_path)
            finally:
                self._release()

    async def _init_single(self, db_path: Path) -> None:
        """Initialize a single database with recovery and pragmas.

        D1 — el bootstrap de un path es una carrera CROSS-PROCESS
        ---------------------------------------------------------
        ``_init_single`` abre la base, fija ``busy_timeout`` y convierte el
        archivo a WAL. ``convertir_a_wal`` cambia el modo de journal del
        ARCHIVO —no de la conexión—, así que dos procesos que inicialicen la
        misma base a la vez compiten por estado a nivel de archivo y el perdedor
        puede quedar con ``SQLITE_READONLY`` permanente o con el WAL a medio
        convertir. El ``_init_lock`` del manager es un ``asyncio.Lock``:
        serializa dentro de ESTE intérprete y no dice nada sobre otro proceso.

        Por eso el cuerpo corre bajo ``async_bootstrap_lock``. El orden de
        adquisición es el único compatible con los caminos reales:

            transition → path (write lock) → init_lock → bootstrap

        ``operation()``/``init_all()`` ya toman el path ANTES de llegar acá, así
        que el bootstrap queda como el eslabón más interno. Invertirlo
        (bootstrap → path) cerraría un ciclo con cualquier consumidor que
        sostenga el path y espere el bootstrap.
        """
        path_str = str(db_path.resolve())
        # D-R1-01 — la publicación va FUERA de la exclusión
        # --------------------------------------------------
        # ``self._connections[path_str] = conn`` es la PUBLICACIÓN del pool: es
        # lo que hace que ``get_connection`` devuelva esta conexión para siempre.
        # Tiene que ejecutarse sólo si el ``async with`` cerró LIMPIO.
        #
        # ``async_bootstrap_lock`` lanza ``BootstrapLockError`` desde su
        # ``finally`` cuando la liberación falla sin excepción primaria. Un
        # gestor que lanza en ``__aexit__`` aborta las sentencias que siguen al
        # bloque, así que publicar afuera invierte exactamente el desenlace
        # incorrecto: escribir la publicación como última línea del cuerpo la
        # ejecuta igual en ese caso, y entonces el llamador ve una excepción
        # mientras el pool ya considera el path inicializado.
        #
        # ``conn`` se liga a ``None`` antes del ``try`` para que el ``except``
        # nunca lea una local sin ligar; el ``except`` sólo corre si el bloque
        # falló y el registro ya apunta a nuestra conexión.
        conn: aiosqlite.Connection | None = None
        # F01 (D R2): marca de "el ``except`` interno del bootstrap ya resolvió el
        # cierre de esta conexión". Se liga ANTES del ``try`` porque el ``except``
        # exterior puede correr sin que el ``try`` interno llegue a ejecutarse
        # (p. ej. ``aiosqlite.connect`` lanza): leerla sin ligar sería un
        # ``UnboundLocalError`` que taparía el error real.
        cierre_interno_intentado = False
        try:
            async with async_bootstrap_lock(path_str, timeout=_TIMEOUT_BOOTSTRAP_S):
                # Step 1: Check for orphaned WAL files (crash recovery)
                #
                # E R1 (integración): origin/main agregó el flag
                # ``recover_orphaned_wal`` a ``DatabaseLifecycleConfig`` para
                # poder APAGAR el recovery (necesario en los rigs que exigen
                # observar el WAL huérfano sin que el manager lo consuma). El
                # candidato, en paralelo, MOVIÓ este bloque del preludio de
                # ``_init_single`` al cuerpo de la exclusión cross-process, para
                # que el recovery y la apertura ocurran bajo el mismo lock. Las
                # dos cosas son compatibles y se conservan juntas: el flag se
                # respeta en el punto al que migró el bloque, no se reabre el
                # preludio (eso reintroduciría la carrera que el candidato cerró).
                wal_path = Path(path_str + "-wal")
                shm_path = Path(path_str + "-shm")

                if self._config.recover_orphaned_wal and (wal_path.exists() or shm_path.exists()):
                    logger.warning(
                        "Recovering from orphaned WAL file at %s (wal=%s, shm=%s)",
                        path_str,
                        wal_path.exists(),
                        shm_path.exists(),
                    )
                    await self._recover_orphaned_wal(db_path, wal_path, shm_path)
                    # Cierre NO confirmado dentro del recovery (clase C vía
                    # ``_cerrar_conexion_de_recovery``; en clase A y B el error
                    # propaga y nunca se llega acá): la conexión temporal quedó
                    # registrada como única owner y el path fail-closed. Publicar
                    # acá una conexión nueva PISA esa entrada y destruye el único
                    # owner de una conexión posiblemente viva — exactamente lo que
                    # la cuarentena existe para impedir. La señal es el REGISTRO,
                    # no la membresía en ``_quarantined_paths``: en la ventana de
                    # ``recover_connection()`` el path YA está cuarentenado por la
                    # propia ventana (con el registro vacío), y ahí el reabrir es
                    # legítimo. Al llegar acá el registro ESTABA vacío para este
                    # path (``_resolve_connection`` sólo llama a ``_init_single``
                    # tras el doble chequeo bajo ``_init_lock``), así que cualquier
                    # entrada presente la puso el recovery. Fail-closed inmediato:
                    # ninguna ruta de inicialización abre ni publica reemplazo; la
                    # salida es reintentar ``shutdown_all()`` (contrato de la
                    # cuarentena).
                    if self._connections.get(path_str) is not None:
                        raise DatabaseConnectionQuarantinedError(
                            f"Recovery for {path_str} ended with an unconfirmed close; "
                            "the temporary connection is retained and the path is quarantined"
                        )

                # Step 2: Open connection and apply pragmas. Until registration succeeds,
                # this local scope is the connection's only owner.
                conn = await aiosqlite.connect(path_str)
                try:
                    conn.row_factory = aiosqlite.Row
                    await self._apply_pragmas(conn, path_str)
                except BaseException:
                    # CancelledError is a BaseException on Python 3.11. The close must
                    # finish before the original startup failure is propagated.
                    # Sin `_invalidate_under_boundary`: esta conexión NUNCA llegó a
                    # registrarse (el registro es la línea siguiente al try), así que no
                    # hay entrada que mutar ni identidad que custodiar — sólo cerrar.
                    #
                    # F01 (D R2): este ``except`` es el que distingue FALLO INTERNO
                    # del bootstrap de FALLO AL SALIR de la exclusión. El ``except``
                    # exterior también ve ``conn`` no registrada y no puede saber, por
                    # sí solo, si esta rama ya cerró la conexión; sin la marca,
                    # intentaría cerrarla por segunda vez (y sobre una conexión ya
                    # cerrada el veredicto de ``_close_connection`` no es
                    # information sobre el estado real).
                    cierre_interno_intentado = True
                    outcome = await self._close_connection(conn, shielded=True)
                    if not outcome.closed:
                        # FALLO INTERNO con cierre NO confirmado: la conexión sigue
                        # viva y sin dueño. Misma política que F01: retener
                        # ownership y dejar el path fail-closed, en vez de anotar el
                        # error y abandonarla.
                        self._retener_ownership_tras_cierre_no_confirmado(db_path, conn, outcome)
                    elif outcome.error is not None and not isinstance(outcome.error, asyncio.CancelledError):
                        logger.critical(
                            "DatabaseLifecycle: no se pudo cerrar la conexión no registrada para %s",
                            path_str,
                            exc_info=(
                                type(outcome.error),
                                outcome.error,
                                outcome.error.__traceback__,
                            ),
                        )
                    raise

                logger.info("DatabaseLifecycle: initialized %s with WAL mode", path_str)
            self._connections[path_str] = conn
        except BaseException:
            # F01 (D R2) — tres desenlaces, y hasta acá dos de ellos estaban
            # confundidos en una sola condición.
            #
            # (a) ``cierre_interno_intentado``: el fallo vino del bootstrap
            #     interno (``_apply_pragmas``). Esa rama YA resolvió el cierre —y
            #     ya retuvo ownership si no se confirmó—. Volver a cerrar sería
            #     pedirle a una conexión ya cerrada un veredicto que no describe
            #     su estado, y si retuvo ownership el registro AHORA la contiene,
            #     así que caería en (c) y ``_invalidate_under_boundary`` la
            #     cerraría por segunda vez. Nada que hacer: propagar.
            #
            # (b) ``conn`` abierta y el registro NO la contiene: se abrió pero
            #     NUNCA llegó al pool. Es el camino que abrió esta revisión: la
            #     publicación quedó fuera del ``async with``, así que un fallo al
            #     SALIR de la exclusión salta acá con el registro vacío. La
            #     auditoría midió exactamente esto — ``closed=False``,
            #     ``registered=False``. ``_invalidate_under_boundary`` NO sirve
            #     acá: su guard de identidad devuelve ``None`` para una conexión
            #     no registrada y con él se pierde la cuarentena, además de que su
            #     contrato asume una entrada que custodiar. Se usa la política que
            #     YA existe para "conexión no publicada cuyo cierre hay que
            #     resolver": la misma del recovery.
            #
            # (c) ``conn`` publicada y el registro la contiene: el bloque absorbió
            #     la publicación y falló después. Se deshace con el mecanismo que
            #     ya gobierna este caso: ``_invalidate_under_boundary`` cierra
            #     PRIMERO y muta el registro DESPUÉS —al revés dejaría la conexión
            #     sin owner ni forma de reintentar el cierre—, con guard de
            #     identidad (no pisa un reemplazo) y cuarentena si el cierre no se
            #     confirma. No se vuelve a tomar ``L_path``: ``_init_single`` corre
            #     bajo ``_init_lock`` con el path ya tomado (``asyncio.Lock`` no es
            #     reentrante).
            if conn is not None and not cierre_interno_intentado:
                if self._connections.get(path_str) is conn:
                    await self._invalidate_under_boundary(db_path, conn, shielded=True)
                else:
                    outcome = await self._close_connection(conn, shielded=True)
                    if not outcome.closed:
                        # Cierre NO confirmado: la conexión sigue viva. Retener
                        # ownership es obligatorio —si no, su fd queda fuera del
                        # registro y sin nadie que reintente— y el path
                        # fail-closed.
                        self._retener_ownership_tras_cierre_no_confirmado(db_path, conn, outcome)
                    # Cierre confirmado: no queda NADA que publicar. El registro
                    # del path se deja intacto a propósito: acá estaba vacío para
                    # este path (``_resolve_connection`` sólo entra tras el doble
                    # chequeo bajo ``_init_lock``), así que no hay entrada fantasma
                    # que crear ni ajena que pisar. Y no se reabre: el llamador
                    # reintenta.
            raise

    async def _recover_orphaned_wal(
        self,
        db_path: Path,
        wal_path: Path,
        shm_path: Path,
    ) -> None:
        """Recover data from orphaned WAL files before normal init.

        Abre una conexión temporal, fuerza un checkpoint TRUNCATE y la
        cierra. Clasificación de errores, de específico a general:

        - Contención (BUSY/LOCKED, clasificada por
          ``_es_contencion_de_bloqueo``, NUNCA por la clase Python
          sola): PROPAGA sin rename forense — la invariante de la
          ronda (``CONTENCIÓN != CORRUPCIÓN``).
        - Cancelación (``BaseException``): PROPAGA con su identidad,
          sin rename.
        - Cualquier otro error (``OperationalError`` no-contención —
          I/O, permisos, malformed — o ``Exception`` genérica):
          rename forense, mismo comportamiento histórico. El error se
          TRAGA después del rename (el archivo queda a salvo del
          próximo recovery; el siguiente intento puede fallar limpio).
        """
        path_str = str(db_path)
        conn: aiosqlite.Connection | None = None
        try:
            conn = await aiosqlite.connect(path_str)
            # Mismo orden que _apply_pragmas (hermano): el knob configurado
            # gobierna desde el primer statement que puede esperar, y la
            # conversión lleva su reintento acotado. En el caso normal el
            # archivo ya está en WAL (los sidecars lo prueban) y el pragma es
            # un no-op; la conversión REAL sólo ocurre en el borde de un crash
            # a mitad de conversión (header aún en delete) — exactamente la
            # ventana donde puede competir con otro manager, así que participa
            # del mismo mecanismo.
            await conn.execute(f"PRAGMA busy_timeout={self._config.busy_timeout_ms}")
            await self._enter_wal_mode(conn, path_str)
            # Force checkpoint to flush WAL contents into main DB
            await conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            await conn.close()
            conn = None
        except sqlite3.OperationalError as error_sql:
            # Clasificar por ``_es_contencion_de_bloqueo``, NO por la
            # clase Python: un ``OperationalError`` de I/O o permisos
            # no es contención y no debe propagar como si lo fuera.
            if _es_contencion_de_bloqueo(error_sql):
                # Clase A: contención. PROPAGA sin rename.
                logger.error(
                    "DatabaseLifecycle: WAL recovery encontró contención para %s: %s",
                    path_str,
                    error_sql,
                )
                if conn is not None:
                    await self._cerrar_conexion_de_recovery(conn, db_path)
                raise
            # ``OperationalError`` NO-contención → clase C.
            await self._recovery_rename_forense(path_str, wal_path, conn)
        except Exception:
            # Clase C: error no-sqlite (OSError, RuntimeError...) → clase C.
            await self._recovery_rename_forense(path_str, wal_path, conn)
        except BaseException:
            # Clase B: cancelación (CancelledError) o cualquier
            # ``BaseException`` no-sqlite (KeyboardInterrupt, SystemExit).
            # PROPAGA con su identidad, sin rename.
            if conn is not None:
                await self._cerrar_conexion_de_recovery(conn, db_path)
            raise

    async def _recovery_rename_forense(
        self,
        path_str: str,
        wal_path: Path,
        conn: aiosqlite.Connection | None,
    ) -> None:
        """Rename forense del WAL huérfano (clase C).

        El error de recovery que justifica el rename NO se propaga:
        el archivo queda a salvo del próximo recovery renombrado a
        ``*.corrupted.*``, y el siguiente intento puede fallar limpio
        (o tener éxito si el rename libera el sidecar).

        Cierre NO confirmado => NO rename. Si el cierre de la conexión
        temporal no se confirmó, el archivo sigue bajo una conexión
        posiblemente viva: moverlo ahí destrozaría la integridad del inodo
        bajo un writer activo. El WAL queda intacto en su nombre original y
        el path cuarentena fail-closed lo cubre al siguiente init.
        """
        logger.error(
            "DatabaseLifecycle: WAL recovery FAILED para %s (rename forense)",
            path_str,
        )
        cierre_confirmado = True
        if conn is not None:
            cierre_confirmado = await self._cerrar_conexion_de_recovery(conn, Path(path_str))

        timestamp = int(time.time())
        if wal_path.exists() and cierre_confirmado:
            corrupted_name = f"{path_str}-wal.corrupted.{timestamp}"
            try:
                import shutil

                shutil.move(str(wal_path), corrupted_name)
                logger.error(
                    "Renamed corrupted WAL to %s for forensics",
                    corrupted_name,
                )
            except OSError:
                logger.error("Could not rename corrupted WAL file")

    # Return: True si el cierre se confirmó, False si no (ownership
    # retained dejado por la cuarentena, hasta que shutdown_all() reintente).
    async def _cerrar_conexion_de_recovery(
        self,
        conn: aiosqlite.Connection,
        db_path: Path,
    ) -> bool:
        """Cierra la conexión temporal del recovery preservando la cancelación.

        Usa ``_close_connection`` con ``shielded=True`` para que el
        cierre se complete aunque la cancelación externa haya llegado
        al recovery (close failure no debe perder el cancel original).

        Close NO confirmado: delega en
        ``_retener_ownership_tras_cierre_no_confirmado``, que registra la
        conexión bajo la clave canónica del path (si no hay ya una entrada)
        para que ``shutdown_all()`` pueda reintentar el cierre, y deja el path
        fail-closed (cuarentena). Sin el registro, el fallo de cierre quedaría
        oculto y la conexión filtraría para siempre.

        Returns:
            True si el cierre fue confirmado; False si se retuvo
            ownership tras un cierre no confirmado. El recovery usa
            este valor para decidir si es seguro renombrar el WAL
            (cierre confirmado → sí; cierre no confirmado → no).
        """
        outcome = await self._close_connection(conn, shielded=True)
        if outcome.closed:
            return True
        self._retener_ownership_tras_cierre_no_confirmado(db_path, conn, outcome)
        return False

    def _retener_ownership_tras_cierre_no_confirmado(
        self,
        db_path: Path | str,
        conn: aiosqlite.Connection,
        outcome: _CloseOutcome,
    ) -> None:
        """Política ÚNICA de ownership para una conexión con cierre no confirmado.

        La conexión quedó viva y sin dueño: nadie más la va a cerrar. Hay que
        (a) registrarla bajo la clave canónica del path —sin pisar una entrada
        de otro dueño— para que ``shutdown_all()`` pueda reintentar el cierre, y
        (b) dejar el path fail-closed (cuarentena), porque la entrada retenida
        ya no sirve para trabajo nuevo.

        Es la política compartida por los dos caminos que pueden terminar con un
        cierre no confirmado de una conexión que NO está publicada en el pool:
        el recovery (``_cerrar_conexion_de_recovery``) y el bootstrap abortado
        en la salida de la exclusión (``_init_single``). Vive en un solo lugar a
        propósito: dos copias divergen, y la que se olvide deja la fuga invisible
        —que es exactamente el defecto que F01 documenta.
        """
        path_key = self._resolve_key(db_path)
        if self._connections.get(path_key) is not conn:
            self._connections[path_key] = conn
        self._quarantined_paths.add(path_key)
        if outcome.error is not None and not isinstance(outcome.error, asyncio.CancelledError):
            logger.critical(
                "DatabaseLifecycle: no se pudo cerrar la conexión para %s; ownership retenido y path en cuarentena",
                path_key,
                exc_info=(
                    type(outcome.error),
                    outcome.error,
                    outcome.error.__traceback__,
                ),
            )

    async def _enter_wal_mode(self, conn: aiosqlite.Connection, path_str: str) -> None:
        """Convierte a WAL con el reintento compartido, en la ventana del config (ver ``convertir_a_wal``)."""
        await convertir_a_wal(conn, busy_timeout_ms=self._config.busy_timeout_ms)

    async def _apply_pragmas(self, conn: aiosqlite.Connection, path_str: str) -> None:
        """Apply hardened SQLite pragmas to a connection.

        El orden NO es cosmético: ``busy_timeout`` se instala ANTES del primer
        pragma que puede esperar por otro owner (la conversión a WAL), para que
        el knob configurado —no el default de 5s de ``sqlite3.connect``—
        gobierne toda la ventana de inicialización. OJO con la distinción: la
        conexión recién abierta YA tiene un busy handler de ~5s (default de
        ``sqlite3.connect``); este reorden no repara la race observada en CI
        (ahí el handler no corría porque SQLite lo BYPASEA en la promoción de
        locks, ver ``_enter_wal_mode``). Repara la integridad del knob: con el
        orden viejo, ``busy_timeout_ms`` no gobernaba el primer statement que
        espera. La conversión a WAL además lleva su propio reintento acotado:
        ver ``_enter_wal_mode``.
        """
        cfg = self._config

        await conn.execute(f"PRAGMA busy_timeout={cfg.busy_timeout_ms}")
        await self._enter_wal_mode(conn, path_str)
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.execute(f"PRAGMA synchronous={cfg.synchronous_mode}")
        await conn.execute("PRAGMA temp_store=MEMORY")

        # Verify critical pragmas
        async with conn.execute("PRAGMA journal_mode") as cursor:
            row = await cursor.fetchone()
            mode = row[0] if row else ""
            if mode != "wal":
                logger.error(
                    "PRAGMA journal_mode returned '%s' instead of 'wal' for %s",
                    mode,
                    path_str,
                )

        async with conn.execute("PRAGMA foreign_keys") as cursor:
            row = await cursor.fetchone()
            fk = row[0] if row else 0
            if fk != 1:
                logger.error(
                    "PRAGMA foreign_keys returned %s instead of 1 for %s",
                    fk,
                    path_str,
                )

    # ------------------------------------------------------------------
    # Checkpointing
    # ------------------------------------------------------------------

    async def checkpoint_all(self, mode: str = "PASSIVE") -> dict[str, dict[str, Any]]:
        """Execute WAL checkpoint on all managed connections.

        Args:
            mode: Checkpoint mode — "PASSIVE" (non-blocking) for periodic
                maintenance, "TRUNCATE" for shutdown.

        Returns:
            Dict mapping db_path → checkpoint result info.
        """
        # El checkpoint periódico (`MaintenanceDaemon`) emite SQL sobre la
        # conexión compartida, así que participa del boundary como cualquier
        # otra operación. No ser un wrapper no lo exime: el inventario que sólo
        # miraba consumidores de `get_connection` se lo perdía justamente por
        # eso — éste usa conexiones YA resueltas.
        #
        # El checkpoint del shutdown NO pasa por acá: usa
        # `_checkpoint_all_under_boundary`, porque a esa altura el drenaje ya
        # garantizó exclusividad y volver a tomar el lock sería innecesario.
        self._admit()
        try:
            return await self._checkpoint_all_under_boundary(mode, con_boundary=True)
        finally:
            self._release()

    async def _checkpoint_all_under_boundary(
        self,
        mode: str = "PASSIVE",
        *,
        con_boundary: bool = False,
    ) -> dict[str, dict[str, Any]]:
        """Cuerpo del checkpoint.

        ``con_boundary=True`` toma el lock de cada path (camino periódico).
        ``False`` asume exclusividad ya garantizada por el drenaje del shutdown:
        tomarlo ahí no aportaría nada y arriesga una doble adquisición.

        Un path en cuarentena se SALTA, en los dos caminos. El checkpoint itera
        ``_connections`` directamente, así que no pasa por el guard de
        ``_resolve_connection`` y era la única ruta que seguía emitiendo SQL
        sobre una conexión que este mismo manager declaró inservible: la que
        queda retenida tras un cierre no confirmado existe SÓLO para poder
        reintentar su cierre, y mientras tanto ``operation()`` la rechaza. Que
        el mantenimiento periódico le mandara ``PRAGMA wal_checkpoint`` cada
        cinco minutos contradecía ese fail-closed. Saltarla puede dejar WAL sin
        truncar en ese path; es la opción correcta igualmente, porque el
        resultado de un checkpoint sobre un handle de estado desconocido no es
        información en la que se pueda basar nada.
        """
        results: dict[str, dict[str, Any]] = {}
        for path_str, conn in list(self._connections.items()):
            lock = self.get_write_lock(path_str) if con_boundary else contextlib.nullcontext()
            async with lock:
                if self._connections.get(path_str) is not conn:
                    continue
                # Dentro del lock, junto al guard de identidad: la cuarentena
                # pudo instalarse mientras esperábamos el lock, y ese es
                # justamente el interleaving que hay que cubrir.
                if path_str in self._quarantined_paths:
                    logger.warning(
                        "DatabaseLifecycle: checkpoint (%s) OMITIDO para %s — el path está en cuarentena "
                        "y su conexión sólo se retiene para reintentar el cierre",
                        mode,
                        path_str,
                    )
                    continue
                await self._checkpoint_one(path_str, conn, mode, results)
        return results

    async def _checkpoint_one(
        self,
        path_str: str,
        conn: aiosqlite.Connection,
        mode: str,
        results: dict[str, dict[str, Any]],
    ) -> None:
        """Checkpoint de una sola conexión; el boundary lo decide el llamador."""
        if True:  # noqa: SIM103 — conserva la indentación del cuerpo original
            try:
                iniciado = time.monotonic()
                if mode == "TRUNCATE":
                    logger.info(
                        "WAL checkpoint iniciado (%s) para %s",
                        mode,
                        path_str,
                        extra={"event": "db_checkpoint_started", "database_path": path_str, "checkpoint_mode": mode},
                    )
                # Log WAL size before checkpoint
                wal_size_before = self._get_wal_size(path_str)

                async with conn.execute(f"PRAGMA wal_checkpoint({mode})") as cursor:
                    row = await cursor.fetchone()
                    result = {
                        "busy": row[0] if row else -1,
                        "log_frames": row[1] if row else -1,
                        "checkpointed_frames": row[2] if row else -1,
                        "wal_size_before": wal_size_before,
                        "wal_size_after": self._get_wal_size(path_str),
                        "mode": mode,
                    }
                    results[path_str] = result

                    logger.info(
                        "WAL checkpoint (%s) for %s: %d frames checkpointed, WAL size %d→%d bytes, busy=%d, %.3fs",
                        mode,
                        path_str,
                        result["checkpointed_frames"],
                        wal_size_before,
                        result["wal_size_after"],
                        result["busy"],
                        time.monotonic() - iniciado,
                        extra={
                            "event": "db_checkpoint_finished",
                            "database_path": path_str,
                            "checkpoint_mode": mode,
                            "checkpoint_busy": result["busy"],
                        },
                    )

                    # Exceptional TRUNCATE if WAL exceeds critical threshold
                    if mode == "PASSIVE" and wal_size_before > self._config.wal_critical_threshold_bytes:
                        logger.warning(
                            "WAL size %d bytes exceeds critical threshold %d — executing emergency TRUNCATE for %s",
                            wal_size_before,
                            self._config.wal_critical_threshold_bytes,
                            path_str,
                        )
                        await conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

            except Exception as e:
                logger.error("WAL checkpoint failed for %s: %s", path_str, e)
                results[path_str] = {"error": str(e), "mode": mode}

    def _get_wal_size(self, db_path: str) -> int:
        """Get the size of the WAL file for a database, or 0 if not found."""
        wal_path = Path(db_path + "-wal")
        try:
            return wal_path.stat().st_size if wal_path.exists() else 0
        except OSError:
            return 0

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    async def shutdown_all(self) -> None:
        """Gracefully shutdown all database connections.

        1. Execute TRUNCATE checkpoint on all connections.
        2. Close all connections.
        3. Verify WAL/SHM files were eliminated.
        """
        async with self._transition_lock:
            await self._shutdown_all_under_transition()

    async def _shutdown_all_under_transition(self) -> None:
        """Cuerpo del shutdown; el llamador sostiene ``_transition_lock``.

        Ese lock es lo que impide que un ``init_all()`` concurrente reabra la
        admisión entre el drenaje y el cierre.
        """
        # 1. Cerrar la puerta ANTES de cualquier await. Va antes del
        #    early-return porque "shutdown pedido" es un hecho aunque no haya
        #    nada registrado.
        self._shutting_down = True

        # 2. Esperar lo YA admitido: operaciones e inicializaciones. Sin esto,
        #    una init suspendida registra su conexión después de que el shutdown
        #    se declaró completo y queda abierta para siempre; y el cierre puede
        #    correr bajo una operación en vuelo. El drenaje termina porque la
        #    puerta ya está cerrada.
        logger.info(
            "DatabaseLifecycle: inicia drenaje de %d operaciones admitidas",
            self._admitted,
            extra={"event": "db_shutdown_drain_started", "admitted_operations": self._admitted},
        )
        await self._drained.wait()

        if not self._connections:
            self._closed = True
            # Sin `clear()`: cerrar TODO lo registrado no dice nada sobre el
            # ARCHIVO de un path cuya recovery abortó. La cuarentena por cierre
            # no confirmado sí se retira, pero una por una y contra evidencia
            # real —el `discard` del Step 2, cuando ESA conexión por fin cierra—.
            # Una recovery abortada no tiene evidencia equivalente: el archivo
            # condenado sigue donde estaba porque el rename que iba a retirarlo
            # falló, y borrar la marca acá sólo movía el fail-open una
            # transición más adelante (shutdown_all -> init_all -> operation
            # volvía a publicarlo, con cero revalidaciones de por medio).
            return

        logger.info(
            "DatabaseLifecycle: shutting down %d connections...",
            len(self._connections),
        )

        # Step 1: TRUNCATE checkpoint — por la variante interna: el drenaje ya
        # garantizó exclusividad, y la pública rechazaría por SHUTTING_DOWN.
        checkpoints: dict[str, dict[str, Any]] = {}
        try:
            checkpoints = await self._checkpoint_all_under_boundary(mode="TRUNCATE")
        except Exception as e:
            logger.critical("DatabaseLifecycle: checkpoint during shutdown FAILED: %s", e)

        # Step 2: Close all connections. Cada entrada se retira solamente si
        # esa misma instancia termino de cerrar; un fallo conserva ownership
        # para que un shutdown posterior pueda reintentarlo.
        first_close_error: Exception | None = None
        for path_str, conn in list(self._connections.items()):
            # Bajo el lock del path: el cierre es EL OTRO mutador real del
            # registro, y dejarlo afuera es la asimetría que este contrato
            # elimina. Tras el drenaje no debería haber contención, pero
            # participar no es opcional según el mecanismo, sino su definición.
            async with self.get_write_lock(path_str):
                if self._connections.get(path_str) is not conn:
                    continue
                try:
                    logger.info(
                        "DatabaseLifecycle: inicia cierre de %s",
                        path_str,
                        extra={"event": "db_shutdown_connection_close_started", "database_path": path_str},
                    )
                    await conn.close()
                    logger.info(
                        "DatabaseLifecycle: closed %s",
                        path_str,
                        extra={"event": "db_shutdown_connection_closed", "database_path": path_str},
                    )
                except Exception as e:
                    logger.error("Error closing %s: %s", path_str, e)
                    if first_close_error is None:
                        first_close_error = e
                else:
                    if self._connections.get(path_str) is conn:
                        self._connections.pop(path_str)
                        # El shutdown es el owner que puede reintentar un cierre
                        # que falló antes; cuando lo consigue, el path deja de
                        # estar fail-closed y vuelve a ser reabrible.
                        self._quarantined_paths.discard(path_str)

        # Step 3: Verify WAL/SHM elimination.
        #
        # SQLite borra ``-wal``/``-shm`` solo al cerrar la ULTIMA conexion al
        # archivo. Si otro owner sigue abierto (la GUI y el SupervisorAgent
        # tienen cada uno su DatabaseAgent sobre el mismo sky_claw_state.db),
        # el que cierra primero SIEMPRE los ve presentes: avisar ahi de
        # "checkpoint incompleto" es un falso positivo garantizado en todo
        # apagado limpio, y envenena el triage real de WAL.
        #
        # El checkpoint TRUNCATE del paso 1 es el que decide: si reporto
        # ``busy == 0`` los datos ya estan en el archivo principal y los
        # sidecars restantes los explica el otro owner. Solo cuando el
        # checkpoint no pudo completarse hay motivo de alarma.
        for db_path in self._db_paths:
            # Canonizar: ``get_connection`` indexa ``_connections`` con
            # ``str(path.resolve())`` y ``checkpoint_all`` hereda esa clave,
            # pero ``_db_paths`` guarda la ruta tal cual se pasó — y el default
            # de ``DatabaseAgent`` es la relativa "sky_claw_state.db". Sin
            # resolver, el lookup de abajo falla siempre justo en producción.
            path_str = str(db_path.resolve())
            wal_path = Path(path_str + "-wal")
            shm_path = Path(path_str + "-shm")
            if not (wal_path.exists() or shm_path.exists()):
                continue
            checkpoint = checkpoints.get(path_str)
            if checkpoint is not None and checkpoint.get("busy") == 0:
                logger.info(
                    "Post-shutdown: WAL/SHM siguen presentes para %s (wal=%s, shm=%s), "
                    "pero el checkpoint TRUNCATE completo: otra conexion sigue abierta "
                    "sobre el archivo y SQLite los borrara al cerrarse la ultima.",
                    path_str,
                    wal_path.exists(),
                    shm_path.exists(),
                )
                continue
            logger.warning(
                "Post-shutdown: WAL/SHM files still present for %s "
                "(wal=%s, shm=%s). This may indicate incomplete checkpoint.",
                path_str,
                wal_path.exists(),
                shm_path.exists(),
            )

        if self._connections:
            logger.warning(
                "DatabaseLifecycle: shutdown incomplete; %d connections retained",
                len(self._connections),
            )
        else:
            logger.info("DatabaseLifecycle: shutdown complete")
            # CLOSED sólo cuando el cierre terminó de verdad. Si quedan
            # conexiones retenidas el shutdown es reintentable, y marcarlo
            # cerrado mentiría sobre un estado que todavía no se alcanzó.
            self._closed = True
            # Tampoco acá se hace `clear()`. Llegar a CLOSED prueba que ninguna
            # conexión quedó retenida; no prueba que el archivo de una recovery
            # abortada haya sido reparado. Lo que sobrevive a este punto es
            # exactamente eso —el Step 2 ya retiró, una por una, las cuarentenas
            # cuyo cierre se confirmó— y sobrevive a propósito.

        if first_close_error is not None:
            raise first_close_error
        if self._connections:
            raise DatabaseShutdownIncompleteError(tuple(self._connections))

    # ------------------------------------------------------------------
    # Health Check
    # ------------------------------------------------------------------

    async def health_check(self) -> dict[str, WALHealth]:
        """Check WAL health for all managed databases.

        Returns:
            Dict mapping db_path → WALHealth status.
        """
        results: dict[str, WALHealth] = {}
        for db_path in self._db_paths:
            path_str = str(db_path)
            wal_size = self._get_wal_size(path_str)
            wal_exists = wal_size > 0

            if wal_size > self._config.wal_critical_threshold_bytes:
                status = "critical"
                message = f"WAL size {wal_size} bytes exceeds critical threshold"
            elif wal_size > self._config.wal_warning_threshold_bytes:
                status = "warning"
                message = f"WAL size {wal_size} bytes exceeds warning threshold"
            else:
                status = "healthy"
                message = "WAL size within normal range"

            results[path_str] = WALHealth(
                db_path=path_str,
                wal_exists=wal_exists,
                wal_size_bytes=wal_size,
                status=status,
                message=message,
            )

        return results

    # ------------------------------------------------------------------
    # Atexit Handler
    # ------------------------------------------------------------------

    def register_atexit_handler(self) -> None:
        """Register atexit handler for synchronous WAL checkpoint on process exit.

        NOTE: Signal handling (SIGINT/SIGTERM) is NOT done here. The application
        entrypoint (AppContext or __main__.py) should use ``loop.add_signal_handler()``
        to set a ``shutdown_event`` that allows the async ``AsyncExitStack`` to
        unwind naturally. The WAL checkpoint will then execute via
        ``shutdown_all()`` as part of the async teardown.

        This atexit handler is a safety net for normal process exit paths
        where the async loop may have already stopped.
        """
        if self._registered_signals:
            return

        # Vía weakref, NO ``atexit.register(self._sync_shutdown)``: un bound
        # method ancla ``self`` con una referencia fuerte que el registro de
        # atexit conserva hasta el final del proceso, y con ella
        # ``self._connections``. Las conexiones aiosqlite dejarían de
        # recolectarse, su ``__del__`` —que es quien llama a ``stop()``— nunca
        # correría, y sus worker threads NO-daemon sobrevivirían. La red de
        # seguridad debe checkpointear un manager vivo, no mantenerlo vivo.
        ref = weakref.ref(self)

        def _checkpoint_si_sigue_vivo() -> None:
            manager = ref()
            if manager is not None:
                manager._sync_shutdown()

        atexit.register(_checkpoint_si_sigue_vivo)
        self._registered_signals = True
        logger.info("DatabaseLifecycle: registered atexit handler for WAL checkpoint")

    def _sync_shutdown(self) -> None:
        """Synchronous shutdown for atexit handler.

        Uses synchronous sqlite3 (not aiosqlite) since the async loop
        may have already stopped. Hard timeout of 10 seconds.
        """
        import time as _time

        start = _time.monotonic()
        for db_path in self._db_paths:
            path_str = str(db_path)
            try:
                # ``Path.as_uri()`` exige una ruta ABSOLUTA. ``_db_paths`` puede
                # contener rutas relativas: tanto ``add_db_path`` como el
                # registro perezoso de ``get_connection`` guardan el ``Path``
                # tal cual llega, sin ``.resolve()``, y ``DatabaseAgent()`` usa
                # ``"sky_claw_state.db"`` (relativo) por defecto — el path que
                # usan tanto la GUI como el SupervisorAgent. Sin ``.resolve()``
                # acá, ``as_uri()`` levanta ``ValueError`` para ese caso y el
                # ``except Exception`` de abajo lo traga: la red de atexit para
                # la DB de producción nunca checkpointearía nada.
                uri = f"{Path(path_str).resolve().as_uri()}?mode=rw"
                try:
                    conn = sqlite3.connect(uri, uri=True, timeout=2)
                except sqlite3.OperationalError:
                    continue
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.close()
                elapsed = _time.monotonic() - start
                logger.info(
                    "Sync shutdown checkpoint for %s completed in %.2fs",
                    path_str,
                    elapsed,
                )
            except Exception as e:
                elapsed = _time.monotonic() - start
                if elapsed > SHUTDOWN_CHECKPOINT_TIMEOUT_SECONDS:
                    logger.critical(
                        "Sync shutdown TIMEOUT (%.1fs) for %s — aborting checkpoint. Last error: %s",
                        elapsed,
                        path_str,
                        e,
                    )
                    break
                logger.error("Sync shutdown checkpoint failed for %s: %s", path_str, e)

    # ------------------------------------------------------------------
    # Accessors
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_key(db_path: Path | str) -> str:
        """Clave canónica del path, compartida por conexiones y locks."""
        return str((db_path if isinstance(db_path, Path) else Path(db_path)).resolve())

    def _admit(self) -> None:
        """Registra una unidad de trabajo, o la rechaza si el shutdown empezó."""
        if self._shutting_down:
            raise DatabaseLifecycleShuttingDownError(
                "DatabaseLifecycleManager is shutting down; no new work is admitted. "
                "Call init_all() to reopen it explicitly."
            )
        self._admitted += 1
        self._drained.clear()

    def _release(self) -> None:
        self._admitted -= 1
        if self._admitted <= 0:
            self._admitted = 0
            self._drained.set()

    @asynccontextmanager
    async def operation(self, db_path: Path | str) -> AsyncGenerator[aiosqlite.Connection, None]:
        """Boundary por path: admisión + conexión vigente + derecho a usarla.

        La conexión se resuelve DESPUÉS de tomar el lock, nunca antes:
        resolverla afuera y usarla adentro reintroduce resolve → await → stale,
        que es exactamente lo que este boundary existe para impedir.

        La admisión se toma ANTES de esperar el lock, y es deliberado: una
        operación ya encolada cuenta como admitida, así que el shutdown la
        espera en vez de dejarla entrar después de haber cerrado.

        Lo que NO debe quedar adentro: red, filesystem, sleeps y backoff. El
        lock protege la conexión compartida, no el trabajo ajeno a SQLite.
        """
        self._admit()
        try:
            async with self.get_write_lock(db_path):
                yield await self._resolve_connection(db_path)
        finally:
            self._release()

    async def _resolve_connection(
        self,
        db_path: Path | str,
        *,
        ignorar_cuarentena: bool = False,
    ) -> aiosqlite.Connection:
        """Devuelve la conexión del path, inicializándola si hace falta.

        Interna y SIN admisión: la toma el llamador. Separarlas evita que
        entrar al boundary cuente dos veces y, sobre todo, que un shutdown que
        arranca a mitad de camino rechace una operación ya admitida.

        Es además la ÚNICA pieza que decide abrir una conexión
        (singleton-open): el fast-path de afuera es solo ahorro de lock, y la
        decisión se re-chequea DENTRO de ``_init_lock`` inmediatamente antes de
        abrir. La usan ``operation``/``get_connection`` (bajo admisión) y
        ``init_all`` (bajo transition + lock del path): un path se inicializa
        a lo sumo una vez, y uno ya inicializado conserva su conexión.
        """
        path_obj = db_path if isinstance(db_path, Path) else Path(db_path)
        path_str = self._resolve_key(path_obj)

        # Fail-closed ANTES del fast-path: un path en cuarentena no entrega la
        # entrada retenida (estaría dañada) ni abre un reemplazo por su cuenta
        # (durante una recovery, ese reemplazo quedaría atado al inodo que el
        # rename se lleva). Sólo el dueño de la ventana lo atraviesa.
        if not ignorar_cuarentena and path_str in self._quarantined_paths:
            raise DatabaseConnectionQuarantinedError(
                f"Database path is quarantined and cannot serve connections: {path_str}"
            )

        if path_str in self._connections:
            return self._connections[path_str]

        async with self._init_lock:
            if path_str in self._connections:
                return self._connections[path_str]
            if not any(p.resolve() == path_obj.resolve() for p in self._db_paths):
                self._db_paths.append(path_obj)
            await self._init_single(path_obj)
            return self._connections[path_str]

    @asynccontextmanager
    async def bootstrap_operation(self, db_path: Path | str) -> AsyncGenerator[aiosqlite.Connection, None]:
        """Boundary de BOOTSTRAP: path → conexión → exclusión cross-process.

        D1 — dueño ÚNICO del boundary
        -----------------------------
        ``operation()`` protege la conexión compartida con un ``asyncio.Lock``
        por path: serializa dentro de este proceso. El DDL de un consumidor
        delegado (crear el schema de Locks, de Journal, del registry…) seguía
        compitiendo CROSS-PROCESS, porque el lock del path no cruza procesos y
        el DDL no es idempotente bajo concurrencia: dos ``executescript``
        simultáneos sobre la misma base dejan el schema a medias o el perdedor
        en ``SQLITE_READONLY``.

        Este boundary envuelve las dos cosas con el MISMO orden de adquisición
        que ``_init_single``::

            path (write lock) → conexión → bootstrap

        Nunca al revés. El consumidor NO debe envolver esto en su propio
        ``async_bootstrap_lock``: sería una adquisición anidada sobre el mismo
        recurso y el ``threading.Lock`` intraproceso del mecanismo no es
        reentrante (deadlock, no espera).

        La conexión se resuelve ANTES de tomar el bootstrap y con el path ya
        tomado. En la primera apertura ``_resolve_connection`` entra a
        ``_init_single``, que toma y SUELTA su propia exclusión; recién después
        se toma la de este boundary. Son dos adquisiciones SECUENCIALES, no
        anidadas — por eso ``profundidad_maxima_de_exclusion()`` se queda en 1.
        """
        self._admit()
        try:
            async with self.get_write_lock(db_path):
                conn = await self._resolve_connection(db_path)
                async with async_bootstrap_lock(self._resolve_key(db_path), timeout=_TIMEOUT_BOOTSTRAP_S):
                    yield conn
        finally:
            self._release()

    async def _begin_immediate(
        self,
        db_path: Path | str,
        conn: aiosqlite.Connection,
    ) -> None:
        """Emite ``BEGIN IMMEDIATE`` con finalización observada y reversión propia.

        F01 (D R3). El ``BEGIN`` NO es un preludio: es la primera operación de la
        transacción, y su ``await`` puede ser cancelado DESPUÉS de que SQLite ya
        la abrió. Dejarlo fuera del alcance protegido —como estaba— permitía
        exactamente eso, y la auditoría independiente lo midió con SQLite real:

            exclusión liberada: True
            transacción abierta: True
            rollbacks: 0

        La conexión es COMPARTIDA y sigue en el registro, así que no se descarta:
        se publicaba al siguiente consumidor con una transacción residual y la
        exclusión ya suelta.

        Por qué el ``await`` pelado no alcanza — medido en aiosqlite 0.22.1::

            # Connection._execute
            self._tx.put_nowait((future, function))   # ENCOLA
            return await future                       # punto de cancelación

            # _connection_worker_thread
            future, function = tx.get()
            result = function()                       # EJECUTA, pase lo que pase

        El trabajo queda encolado ANTES del punto donde la cancelación alcanza al
        llamador, y el hilo worker lo ejecuta igual. Cancelar el ``await`` no
        cancela el ``BEGIN``: sólo hace que nadie mire su resultado. Por eso hay
        que ESPERARLO (``_await_db_operation``, la política que ya usaban
        ``commit`` y ``rollback``) y después decidir con el estado real.

        Los cinco desenlaces, y por qué ninguno se decide por el tipo solo:

        - BEGIN-1 retorno limpio ............... transacción abierta, nuestra.
        - BEGIN-2 fallo del statement .......... NO hay transacción (SQLite no
          la abre si el statement devuelve error). No se revierte: revertir acá
          daría "cannot rollback - no transaction is active", que el mecanismo
          leería como rollback NO confirmado y cuarentenaría una conexión sana.
        - BEGIN-3 cancelación con el BEGIN ya completado .... se revierte.
        - BEGIN-4 cancelación y fallo a la vez .. no hay transacción; se
          conservan la cancelación (identidad) y el error (cadena causal).
        - BEGIN-5 resultado indeterminado ....... se consulta ``in_transaction``
          en vez de revertir a ciegas.

        Contrato 8: revertir una transacción que este boundary NO abrió está
        prohibido. La precondición de BEGIN-1 la vuelve distinguible: si al
        entrar ya había una, se falla cerrado sin tocarla.
        """
        if bool(conn.in_transaction):
            raise DatabaseTransactionAlreadyOpenError(
                "transactional_bootstrap recibió una conexión con una transacción "
                "ya abierta; no se revierte ni se adopta estado de otro dueño"
            )

        try:
            await self._await_db_operation(conn.execute("BEGIN IMMEDIATE"))
        except _DatabaseOperationFailedAfterCancellation as error:
            # BEGIN-4: el statement falló => no hay transacción que revertir. Se
            # preserva la cancelación con su identidad y el error encadenado.
            raise error.cancellation from error.operation_error
        except _DatabaseOperationCancelled as error:
            # BEGIN-5: la tarea que emitía el BEGIN fue cancelada, así que el
            # resultado es indeterminado. Se consulta el estado REAL en vez de
            # revertir a ciegas sobre lo que quizá nunca existió.
            if bool(conn.in_transaction):
                await self._rollback_after_failure(db_path, conn, error.cause)
            raise error.cause from error
        except asyncio.CancelledError as error:
            # BEGIN-3: ``_await_db_operation`` sólo levanta la cancelación pelada
            # DESPUÉS de que la operación terminó bien. Es decir: el BEGIN está
            # aplicado y el llamador fue cancelado. La transacción es NUESTRA y
            # está abierta, así que revertir es obligatorio.
            await self._rollback_after_failure(db_path, conn, error, error)
            raise
        except BaseException:
            # BEGIN-2: fallo real del statement, sin transacción abierta. El
            # error se propaga tal cual, sin tocar el rollback.
            raise

    @asynccontextmanager
    async def transactional_bootstrap(self, db_path: Path | str) -> AsyncGenerator[aiosqlite.Connection, None]:
        """Boundary de bootstrap CON garantías transaccionales completas.

        F02 (D R2). ``bootstrap_operation`` entrega la conexión cruda y deja
        ``BEGIN``/``commit``/``rollback`` en manos del consumidor. El consumidor
        lo hizo a mano —``dlq_manager._ensure_schema``— y lo hizo mal: puso
        ``commit()`` FUERA del ``try`` que protegía el rollback, así que un fallo
        de commit no revertía nada y dejaba una transacción abierta sobre la
        conexión COMPARTIDA. Además envolvía el rollback en un
        ``suppress(Exception)``, con lo que un rollback fallido desaparecía.

        Este boundary aporta la finalización que ya existía para ``transaction()``
        —``_rollback_after_failure``, con su matriz de cancelación y su
        cuarentena por rollback fallido— sin reabrir locks ni duplicar la
        política. El consumo es::

            async with lifecycle.transactional_bootstrap(path) as conn:
                await conn.execute(_CREATE_TABLE)   # dentro de la transacción
                await conn.execute(_CREATE_INDEX)

        El ``BEGIN IMMEDIATE`` lo emite este boundary: reserva RESERVED y
        serializa la escritura entre procesos, que es lo que el DDL del schema
        necesita cuando dos procesos arrancan a la vez.

        Adquisiciones: reusa EXACTAMENTE el orden de ``bootstrap_operation``
        (``path → conexión → bootstrap``). No se adquiere nada dos veces y no se
        anida ``transaction()`` adentro: eso volvería a tomar el lock del path y
        el ``asyncio.Lock`` no es reentrante —deadlock, no espera—.

        La cancelación y el rollback fallido se resuelven en
        ``_rollback_after_failure``; si el rollback no se confirma, ese helper
        cuarentena el path, así que el fallo es observable y no silencioso.

        F01 (D R3) — la cancelación durante el ``BEGIN``: el ``BEGIN`` ya NO se
        emite suelto. Lo emite ``_begin_immediate``, que lo completa de forma
        observada y revierte la transacción si el llamador fue cancelado en el
        camino. Antes de esa corrección, cancelar durante el ``BEGIN`` liberaba
        la exclusión con la transacción ABIERTA sobre la conexión compartida y
        cero rollbacks (medido por la auditoría independiente).
        """
        async with self.bootstrap_operation(db_path) as conn:
            # F01 (D R3): el ``BEGIN`` es la PRIMERA operación de la transacción,
            # no un preludio. Su ``await`` puede ser cancelado después de que
            # SQLite ya la abrió, y aiosqlite ejecuta el trabajo encolado aunque
            # el ``await`` muera. ``_begin_immediate`` lo completa de forma
            # observada y revierte si quedó abierto; ver su docstring para los
            # cinco desenlaces y por qué la reversión no es indiscriminada.
            await self._begin_immediate(db_path, conn)
            try:
                yield conn
            except BaseException as error:
                cancellation = error if isinstance(error, asyncio.CancelledError) else None
                await self._rollback_after_failure(db_path, conn, error, cancellation)
                raise

            # El commit está DENTRO del alcance protegido: si falla, el rollback
            # corre y la transacción no queda abierta. Es el defecto F02.
            try:
                await self._await_db_operation(conn.commit())
            except _DatabaseOperationFailedAfterCancellation as error:
                await self._rollback_after_failure(
                    db_path,
                    conn,
                    error.operation_error,
                    error.cancellation,
                )
            except _DatabaseOperationCancelled as error:
                await self._rollback_after_failure(db_path, conn, error.cause)
                raise error.cause from error
            except asyncio.CancelledError:
                # El commit terminó; sólo resta restaurar la cancelación.
                raise
            except BaseException as error:
                await self._rollback_after_failure(db_path, conn, error)
                raise

    async def get_connection(self, db_path: Path | str) -> aiosqlite.Connection:
        """Return the managed connection for db_path, initializing on demand.

        CONTRATO M-01: ningún módulo cubierto debe llamar ``aiosqlite.connect``
        directamente; pedirla acá garantiza WAL recovery, pragmas hardenizadas y
        shutdown coordinado.

        Devuelve la conexión, no el derecho a usarla: para emitir SQL sobre la
        conexión compartida hay que entrar por ``operation()``, que sostiene el
        lock del path durante toda la unidad.

        Raises:
            DatabaseLifecycleShuttingDownError: si el shutdown ya empezó. No hay
                resurrección implícita; reabrir es ``init_all()``.
        """
        self._admit()
        try:
            return await self._resolve_connection(db_path)
        finally:
            self._release()

    @staticmethod
    async def _await_db_operation(awaitable: Awaitable[object]) -> None:
        """Completa una operación SQLite aunque el llamador sea cancelado.

        Delegador de ``completar_operacion_db`` (F02/D R3): el primitivo se
        movió a nivel de módulo para que el pool privado de ``CredentialVault``
        lo reuse en vez de reimplementar una segunda política de finalización.
        El método se conserva porque es la API que usan los llamadores de este
        módulo y las anclas que los censan.

        ``Awaitable[object]``: completa y DESCARTA el resultado, así que acepta
        tanto ``commit()`` (nada) como ``execute()`` (un cursor).
        """
        await completar_operacion_db(awaitable)

    async def _close_connection(
        self,
        conn: aiosqlite.Connection,
        *,
        shielded: bool,
    ) -> _CloseOutcome:
        """Cierra una conexión y CARACTERIZA el resultado, sin decidir ownership.

        Delegador de ``cerrar_conexion`` (F02/D R3): la matriz CLOSE-1..CLOSE-5
        se movió a nivel de módulo para que el pool privado de
        ``CredentialVault`` la reuse en vez de reimplementar una segunda política
        de cierre. El método se conserva porque es la API que usan los llamadores
        de este módulo y las anclas que los censan; ver el docstring del
        primitivo para el significado de cada desenlace.
        """
        return await cerrar_conexion(conn, shielded=shielded)

    async def _invalidate_under_boundary(
        self,
        db_path: Path | str,
        expected_connection: aiosqlite.Connection,
        *,
        shielded: bool,
    ) -> _CloseOutcome | None:
        """Invalida ``expected_connection``. ASUME admisión y ``L_path`` sostenidos.

        Es el nivel interno del mecanismo compartido y NO vuelve a pedir
        ``L_path``: el camino de fallo de ``transaction()`` lo llama con el lock
        ya en la mano, y ``asyncio.Lock`` no es reentrante — pedirlo de nuevo
        cuelga la transacción fallida para siempre en vez de propagar el error.
        Quien no sostenga el boundary entra por ``recover_connection()``.

        El orden es el contrato: **cerrar primero, mutar el registro después**.
        Retirar la entrada antes del cierre deja —cuando el cierre falla— una
        conexión con su fd vivo, fuera del registro y sin ningún owner que pueda
        reintentarla; ``shutdown_all()`` después declara un cierre completo que
        nunca ocurrió. Es la misma política que ya usa el shutdown: se retira
        sólo lo que se confirmó cerrado.

        Devuelve ``None`` cuando la entrada vigente no es ``expected_connection``
        (guard de identidad ABA, por ``is``): esa conexión es de otro dueño y no
        se cierra ni se expulsa.
        """
        path_str = self._resolve_key(db_path)

        # El cierre NO se condiciona a la identidad: ``expected_connection`` es la
        # conexión que el caller tiene en la mano y ya decidió invalidar, y si
        # nadie la cierra queda viva, fuera del registro y sin owner — la fuga
        # exacta que este contrato existe para impedir. El guard de identidad
        # protege al REEMPLAZO, no exime de cerrar lo propio.
        outcome = await self._close_connection(expected_connection, shielded=shielded)

        # Guard de identidad, aplicado a la MUTACIÓN del registro. El cierre es un
        # punto de suspensión: la entrada pudo pasar a apuntar a otra conexión
        # mientras corría, y esa conexión es sana y de otro dueño. Ni pop ni
        # cuarentena: sólo se informa que no había nada nuestro que retirar.
        if self._connections.get(path_str) is not expected_connection:
            return None

        if outcome.closed:
            self._connections.pop(path_str)
        else:
            # Cierre NO confirmado: se conserva el ownership —alguien tiene que
            # poder reintentar el cierre— y el path queda fail-closed, porque la
            # entrada retenida ya no sirve para trabajo nuevo.
            self._quarantined_paths.add(path_str)
        return outcome

    async def _rollback_after_failure(
        self,
        db_path: Path | str,
        conn: aiosqlite.Connection,
        operation_error: BaseException,
        cancellation_to_restore: asyncio.CancelledError | None = None,
    ) -> None:
        """Observa rollback, cuarentena si falla y decide qué propagar."""
        rollback_error: BaseException | None = None
        rollback_cancellation: asyncio.CancelledError | None = None
        try:
            await self._await_db_operation(conn.rollback())
        except _DatabaseOperationFailedAfterCancellation as error:
            rollback_error = error.operation_error
            rollback_cancellation = error.cancellation
        except _DatabaseOperationCancelled as error:
            rollback_error = error.cause
        except asyncio.CancelledError:
            if cancellation_to_restore is None:
                raise
        except BaseException as error:
            rollback_error = error

        if rollback_error is None:
            if cancellation_to_restore is not None:
                if cancellation_to_restore is operation_error:
                    return
                raise cancellation_to_restore from operation_error
            return

        # Ya se sostienen admisión y `L_path` (venimos de `operation()`), así que
        # entra por el nivel interno. Usar el público acá self-deadlockearía.
        outcome = await self._invalidate_under_boundary(db_path, conn, shielded=True)
        close_error = outcome.error if outcome is not None else None
        # CLOSE-3/CLOSE-4: la cancelación externa observada durante el cierre es
        # tan restaurable como la del rollback; descartarla perdía la identidad.
        close_cancellation = outcome.cancellation if outcome is not None else None
        if cancellation_to_restore is operation_error:
            diagnostic_error = rollback_error
        else:
            try:
                raise rollback_error from operation_error
            except BaseException as chained_rollback_error:
                diagnostic_error = chained_rollback_error

        if close_error is not None:
            try:
                raise close_error from diagnostic_error
            except BaseException as chained_close_error:
                diagnostic_error = chained_close_error

        final_cancellation = cancellation_to_restore or rollback_cancellation or close_cancellation
        if final_cancellation is not None:
            raise final_cancellation from diagnostic_error
        raise diagnostic_error

    @asynccontextmanager
    async def transaction(
        self,
        db_path: Path | str,
    ) -> AsyncGenerator[aiosqlite.Connection, None]:
        """Serializa una transacción completa sobre la conexión compartida."""
        async with self.operation(db_path) as conn:
            try:
                yield conn
            except BaseException as error:
                cancellation = error if isinstance(error, asyncio.CancelledError) else None
                await self._rollback_after_failure(
                    db_path,
                    conn,
                    error,
                    cancellation,
                )
                raise

            try:
                await self._await_db_operation(conn.commit())
            except _DatabaseOperationFailedAfterCancellation as error:
                await self._rollback_after_failure(
                    db_path,
                    conn,
                    error.operation_error,
                    error.cancellation,
                )
            except _DatabaseOperationCancelled as error:
                await self._rollback_after_failure(db_path, conn, error.cause)
                raise error.cause from error
            except asyncio.CancelledError:
                # La cancelación se propaga después de completar el commit.
                raise
            except BaseException as error:
                await self._rollback_after_failure(db_path, conn, error)
                raise

    @asynccontextmanager
    async def _operation_under_recovery(
        self,
        db_path: Path | str,
    ) -> AsyncGenerator[aiosqlite.Connection, None]:
        """Boundary del path para el dueño de una ventana de recovery.

        Difiere de ``operation()`` en exactamente dos cosas, ambas deliberadas:
        NO vuelve a admitir —la ventana ya sostiene esa admisión, y contarla dos
        veces desalinearía el drenaje— y atraviesa la cuarentena que esa misma
        ventana instaló, que es lo que le permite abrir la conexión fresh
        mientras el resto del proceso sigue bloqueado.
        """
        async with self.get_write_lock(db_path):
            yield await self._resolve_connection(db_path, ignorar_cuarentena=True)

    @asynccontextmanager
    async def recover_connection(
        self,
        db_path: Path | str,
        expected_connection: aiosqlite.Connection,
    ) -> AsyncGenerator[Callable[[], contextlib.AbstractAsyncContextManager[aiosqlite.Connection]], None]:
        """Ventana admitida para reemplazar una conexión dañada de un path.

        Es el nivel PÚBLICO del mecanismo compartido: adquiere la admisión y
        ``L_path``, delega en ``_invalidate_under_boundary`` y suelta el lock
        antes de devolver el control. Los consumidores externos entran por acá;
        el camino de fallo de ``transaction()`` —que ya sostiene el boundary—
        entra por el helper interno.

        Entre el cierre de la conexión vieja y la apertura de la nueva hay una
        ventana donde el archivo se mueve. Sostener ``L_path`` durante todo eso
        violaría la regla de no meter filesystem, ``to_thread`` ni backoff dentro
        del lock de DB; soltarlo sin más dejaba que un ``operation()`` hermano
        abriera una conexión "fresh" sobre el archivo que estaba por renombrarse
        —y el rename se llevaba el inodo, con lo que la recovery terminaba
        escribiendo el schema dentro del backup corrupto. La cuarentena por path
        es lo que cubre esa ventana sin sostener el lock.

        Rinde un invocable que abre el boundary del path para el dueño de la
        ventana. La conexión fresh y su schema se establecen ahí adentro, y ESE
        boundary es el que define "recovery completa": la cuarentena se levanta
        sólo si su cuerpo salió limpio. Un rename que agota los reintentos, un
        schema que falla con la conexión nueva ya registrada, una cancelación a
        mitad del backoff o un cuerpo que directamente no reconstruye dejan el
        path fail-closed — antes los cuatro lo devolvían a servicio igual,
        porque el ``finally`` levantaba la cuarentena por el mero hecho de que
        la ventana hubiera terminado.

        Salir de la ventana sin haber reconstruido nada es un error de uso y se
        reporta como tal: un cierre limpio que no reabrió no puede pasar por
        recovery exitosa sólo porque nadie lanzó una excepción.

        Cómo vuelve a servicio un path cuya recovery abortó: dentro de este
        manager, NO vuelve. Ni ``init_all()`` ni ``shutdown_all()`` levantan esa
        marca, porque ninguna de las dos transiciones observa el archivo: "no
        quedó conexión retenida" y "todo lo registrado cerró" hablan del
        ownership de los handles, no de la coherencia de un archivo que sigue en
        el path justamente porque el rename que iba a retirarlo falló. Reabrirlo
        lo publicaría vía ``operation()`` sin que ningún ``quick_check`` lo
        hubiera vuelto a mirar — la revalidación vive en el consumidor, y este
        lado no puede exigirla.

        El costo es explícito: ese path queda inservible para lo que reste de
        vida del manager, y arrastra consigo a ``init_all()``. Se sale con un
        manager nuevo, donde el consumidor revalida en su ``open()`` antes de que
        el archivo llegue a nadie. Dar una salida en caliente exige que el dueño
        de la recovery pueda REINTENTARLA sobre un path sin conexión viva, que
        hoy no es expresable con esta API: ``recover_connection`` necesita una
        ``expected_connection`` que en este estado ya no existe. Queda como
        trabajo aparte, deliberadamente fuera de este contrato.

        La admisión abarca TODA la ventana —invalidación, rename, reapertura—,
        de modo que un ``shutdown_all()`` concurrente la espera en vez de cerrar
        por debajo y dejar la recovery a medio camino.

        Raises:
            DatabaseConnectionReplacedError: si ``expected_connection`` ya no es
                la vigente. No se cierra ni se expulsa el reemplazo.
            DatabaseConnectionQuarantinedError: si el cierre no se pudo
                confirmar. El ownership queda retenido y el path fail-closed;
                se recupera reintentando ``shutdown_all()``.
        """
        path_str = self._resolve_key(db_path)
        self._admit()
        cuarentena_propia = False
        reconstruido = False

        @asynccontextmanager
        async def reabrir() -> AsyncGenerator[aiosqlite.Connection, None]:
            """Boundary de reapertura; salir limpio de acá ES la señal de completitud.

            Se recalcula en cada uso: si la recovery reabre más de una vez, manda
            el último intento, no el primero que salió bien.
            """
            nonlocal reconstruido
            reconstruido = False
            async with self._operation_under_recovery(db_path) as conn:
                yield conn
            reconstruido = True

        try:
            async with self.get_write_lock(db_path):
                outcome = await self._invalidate_under_boundary(
                    db_path,
                    expected_connection,
                    # El cierre ES el trabajo de esta ventana: una cancelación
                    # externa debe poder abortarla y llegar al close con su
                    # identidad, no quedar blindada afuera.
                    shielded=False,
                )
                if outcome is None:
                    raise DatabaseConnectionReplacedError(
                        f"Expected connection is no longer the current one for {path_str}; nothing was invalidated"
                    )
                if not outcome.closed:
                    # `_invalidate_under_boundary` ya retuvo la entrada y marcó
                    # el path: acá sólo se traduce a excepción, conservando la
                    # cancelación externa con su identidad y el fallo del cierre
                    # como cadena diagnóstica.
                    quarantined = DatabaseConnectionQuarantinedError(
                        f"Could not confirm close of the managed connection for {path_str}; ownership retained"
                    )
                    if outcome.cancellation is not None:
                        # CLOSE-4: la cancelación externa manda —viaja con su
                        # identidad intacta— y el estado del cierre queda como
                        # cadena diagnóstica en vez de perderse.
                        if outcome.error is not None:
                            quarantined.__cause__ = outcome.error
                        raise outcome.cancellation from quarantined
                    if outcome.error is not None:
                        raise quarantined from outcome.error
                    raise quarantined
                if outcome.cancellation is not None:
                    # CLOSE-3: el cierre SÍ terminó, así que el ownership ya se
                    # actualizó arriba; la cancelación externa se propaga recién
                    # ahora, con su identidad intacta.
                    raise outcome.cancellation
                self._quarantined_paths.add(path_str)
                cuarentena_propia = True

            yield reabrir

            # Sólo se llega acá si el cuerpo salió limpio. Que no haya excepción
            # no prueba que se haya reconstruido nada: sin esto, una ventana que
            # nunca llamó a ``reabrir()`` devolvía el path a servicio sin
            # conexión nueva y sin que nadie se enterara.
            if not reconstruido:
                raise DatabaseConnectionQuarantinedError(
                    f"Recovery window for {path_str} ended without reopening the connection; the path stays quarantined"
                )
        finally:
            # La cuarentena se levanta sólo si ESTA ventana la instaló Y la
            # recovery llegó a un estado coherente. Las dos que sobreviven lo
            # hacen a propósito: la de un cierre no confirmado (su conexión sigue
            # retenida y sin cerrar) y la de una recovery abortada (el archivo
            # quedó a mitad de reconstruir). Ambas se levantan por transición
            # explícita, no por el próximo resolve que pase.
            if cuarentena_propia and reconstruido:
                self._quarantined_paths.discard(path_str)
            self._release()

    def get_write_lock(self, db_path: Path | str) -> asyncio.Lock:
        """Return the write lock bound to the connection for *db_path*.

        Connections are singletons per resolved path (see get_connection), so
        every ``AsyncModRegistry`` wrapper reusing the same connection must
        serialize writes through the SAME lock; a per-wrapper lock would leave
        the transaction-interleaving race open. Created lazily and cached under
        the same resolved-path key as the connection. No ``await`` between lookup
        and insert keeps this atomic on the single-threaded event loop.
        """
        path_str = str((db_path if isinstance(db_path, Path) else Path(db_path)).resolve())
        lock = self._write_locks.get(path_str)
        if lock is None:
            lock = asyncio.Lock()
            self._write_locks[path_str] = lock
        return lock

    def evict_connection(
        self,
        db_path: Path | str,
        expected_connection: aiosqlite.Connection | None = None,
    ) -> bool:
        """Remove a connection from the managed pool without closing it.

        Intended for recovery paths where the caller has already closed the
        connection (e.g. after renaming a corrupt DB file for forensics).
        After eviction, the next ``get_connection()`` call for the same path
        will open a fresh connection.

        Cuando ``expected_connection`` se proporciona, la entrada se elimina
        solo si todavia apunta a esa misma instancia. Esto evita expulsar una
        conexion reemplazada concurrentemente.

        The path remains registered in ``_db_paths`` so health_check and
        shutdown verification still track it.

        Args:
            db_path: Path to the database whose connection should be evicted.
            expected_connection: Instancia que el caller cerro y espera retirar.

        Returns:
            ``True`` si se retiro una entrada; ``False`` si no existia o habia
            sido reemplazada.
        """
        path_obj = db_path if isinstance(db_path, Path) else Path(db_path)
        path_str = str(path_obj.resolve())
        current_connection = self._connections.get(path_str)
        if current_connection is None:
            return False
        if expected_connection is not None and current_connection is not expected_connection:
            return False
        self._connections.pop(path_str)
        return True

    @property
    def managed_paths(self) -> list[str]:
        """List of currently managed database path strings."""
        return list(self._connections.keys())
