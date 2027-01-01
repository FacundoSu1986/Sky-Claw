from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

import aiosqlite
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from sky_claw.app.core.bootstrap_lock import async_bootstrap_lock
from sky_claw.app.core.db_lifecycle import BUSY_TIMEOUT_POR_DEFECTO_MS, cerrar_conexion, convertir_a_wal
from sky_claw.app.core.errors import SecurityViolationError, VaultStorageError
from sky_claw.app.security.file_permissions import restrict_to_owner

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

logger = logging.getLogger("SkyClaw.CredentialVault")

#: Presupuesto de la exclusión de bootstrap (D2). Mismo valor que la familia.
#: Gobierna la ADQUISICIÓN, no la conversión: ``convertir_a_wal`` corre después,
#: con su propio presupuesto (``_wal_timeout_ms``).
_TIMEOUT_BOOTSTRAP_S: float = 30.0

#: Margen reservado DENTRO del presupuesto del pool para la finalización de
#: ``convertir_a_wal`` (restaurar busy_timeout, cerrar la conexión fallida y
#: propagar). Medido en este entorno sobre 120 iteraciones reales: mediana
#: 3.75 ms, p99 5.89 ms, máximo 133.6 ms. 250 ms cubre el máximo observado con
#: ~1.9x de holgura y es el 5% del presupuesto por defecto (5 s): no duplica
#: el budget WAL ni levanta el timeout público del pool.
_MARGEN_FINALIZACION_WAL_MS = 250


def _presupuesto_wal_ms(timeout_s: float) -> int:
    """Deriva el presupuesto interno del exterior; nunca lo excede."""
    return max(0, int(timeout_s * 1000) - _MARGEN_FINALIZACION_WAL_MS)


async def _asegurar_schema_vault(conn: aiosqlite.Connection) -> None:
    """Crea la tabla de la bóveda y commitea. Idempotente.

    Función de módulo, no método: la usan los DOS niveles del boundary —el pool
    (``_SQLitePool._create_connection``, dentro de la exclusión) y el propio
    ``CredentialVault.initialize()`` (verificación sobre una conexión del pool).
    Definirla en una sola clase obligaría a la otra a llamarla a través de un
    objeto que no la posee.
    """
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS sky_vault (
            service TEXT PRIMARY KEY,
            cipher_text TEXT NOT NULL
        )"""
    )
    await conn.commit()


async def _verificar_schema_vault(conn: aiosqlite.Connection) -> None:
    """Verifica de SOLO LECTURA que la tabla de la bóveda existe. NO crea nada.

    F05 (D R2). ``initialize()`` re-emitía ``CREATE TABLE IF NOT EXISTS`` sobre
    una conexión del pool. El mandato es explícito: *"No considerar CREATE TABLE
    IF NOT EXISTS equivalente a una consulta de verificación."* Y con razón —
    no son equivalentes en ninguna dimensión que importe acá:

    - Un ``CREATE`` vuelve a entrar al camino de escritura: toma el lock de
      escritura del archivo, puede bloquearse contra otro writer y, si la
      conexión del pool está en un estado raro, "verifica" creando.
    - Un ``CREATE IF NOT EXISTS`` exitoso NO distingue "la tabla ya estaba" de
      "la tabla no estaba y la acabo de crear". Es decir: un bootstrap que
      falló silenciosamente queda enmascarado como éxito en el siguiente
      ``initialize()``.
    - La creación tiene UN dueño: ``_create_connection``, dentro de la
      exclusión de bootstrap, que ya commitea. Repetirla acá es el segundo
      llamador del mismo DDL —el defecto dominante del repo.

    Esta consulta sí distingue los dos casos, y falla cerrado si el schema no
    está: la bóveda se declararía lista para operar sin poder guardar nada.
    """
    async with conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sky_vault'") as cursor:
        fila = await cursor.fetchone()
    if fila is None:
        # ``raise`` explícito, no ``assert``: bajo ``-O`` el assert desaparece y
        # la bóveda se declararía inicializada sin schema.
        raise VaultStorageError("la bóveda no tiene schema y no se puede inicializar")


class _SQLitePool:
    """Async-safe SQLite connection pool with Zero-Trust timeouts.

    Uses a semaphore to cap concurrent connections and a queue for
    reuse. Connections are created lazily and live until the pool is
    closed. Each connection is born with WAL pragmas applied.
    """

    def __init__(
        self,
        db_path: str,
        max_size: int = 5,
        timeout: float = BUSY_TIMEOUT_POR_DEFECTO_MS / 1000.0,
    ) -> None:
        if max_size <= 0:
            raise ValueError("pool_size must be a positive integer")
        if timeout <= 0:
            raise ValueError("pool timeout must be positive")
        self._db_path = db_path
        self._max_size = max_size
        self._timeout = timeout
        # WAL-03: el reintento acotado debe terminar ANTES del ``wait_for``
        # exterior para que el error SQLite original gane contra el timeout
        # del pool. Presupuesto derivado, nunca un valor paralelo.
        self._wal_timeout_ms = _presupuesto_wal_ms(timeout)
        # BoundedSemaphore (not plain Semaphore) is required so that
        # release() raises ValueError when the counter would exceed max_size.
        # This lets close() and the CancelledError handler detect over-release.
        self._semaphore = asyncio.BoundedSemaphore(max_size)
        self._pool: asyncio.Queue[aiosqlite.Connection] = asyncio.Queue(maxsize=max_size)
        self._closed = False
        self._close_lock = asyncio.Lock()
        # CV-1 — contrato estricto de close(): al retornar no queda ninguna
        # conexión viva. _in_flight cuenta los acquire que pasaron el re-check
        # de _closed (cubre también la ventana de _create_connection, donde la
        # conexión todavía no existe); _borrowed son las conexiones ya
        # entregadas, visibles para el force-close si expira el presupuesto.
        self._in_flight = 0
        self._all_returned = asyncio.Event()
        self._all_returned.set()
        self._borrowed: set[aiosqlite.Connection] = set()
        # F02 (D R3): conexiones de aperturas fallidas cuyo cierre NO se
        # confirmó. Nunca llegaron al pool (su único dueño era el ``return`` que
        # no ocurrió), así que si se las abandonara quedarían fuera de todo
        # alcance: fd vivo y worker non-daemon impidiendo que el proceso
        # termine. Retenerlas acá es lo que hace que ``close()`` las reintente y
        # pueda informar el resultado.
        self._aperturas_sin_confirmar: set[aiosqlite.Connection] = set()
        # F02 (D R4) — "cerrado" y "shutdown completo" son DOS hechos, no uno.
        # ------------------------------------------------------------------
        # ``_closed`` dice "el pool no admite nuevas adquisiciones". Se fija al
        # principio de ``close()``, es irreversible y es correcto: es lo que
        # despierta a los waiters del semáforo y hace que los borrowers en vuelo
        # fallen cerrado.
        #
        # ``_shutdown_completo`` dice, en cambio, si el último ``close()``
        # terminó con TODO cierre confirmado. Antes ambos hechos compartían
        # ``_closed``, y de ahí salía el defecto que midió la auditoría: una
        # conexión retenida cuyo cierre volvía a fallar dejaba ``_closed`` en
        # True igual, así que el guard de entrada de ``close()`` no distinguía
        # "ya drenado" de "retorné con pendientes" y hacía que todo shutdown
        # posterior fuese un no-op. La conexión quedaba viva para siempre: fd y
        # worker non-daemon filtrados, con el proceso incapaz de terminar.
        #
        # Arranca en ``False`` a propósito: "todavía no se intentó" no es "se
        # completó". Un ``close()`` que nunca corrió no puede leerse como éxito.
        self._shutdown_completo = False
        # ``_drenaje_iniciado`` separa la parte NO idempotente del shutdown
        # (cerrar lo que está en el pool y lo prestado) de la parte que SÍ debe
        # repetirse (reclamar las retenidas). Sin esta separación, "reintentar
        # el reclamo" y "re-drenar lo ya cerrado" quedan pegados: re-drenar
        # produce ``ValueError: Connection closed`` de aiosqlite y se leería
        # como un cierre fallido que no ocurrió.
        self._drenaje_iniciado = False
        # F01 (D R5) — EL DRENAJE TAMBIÉN POSEE LO QUE NO SE PUDO CERRAR.
        # -----------------------------------------------------------------
        # ``_drenar`` saca cada conexión de la cola con ``get_nowait()``. Desde
        # ese instante la conexión ya no está en ``_pool``: si su cierre no se
        # confirma, el único dueño posible es este conjunto. Antes se llamaba
        # ``conn.close()`` a secas y una excepción escapaba dejándola sin dueño
        # —ni cola, ni ``_borrowed``, ni retenidas—: fd vivo y worker non-daemon
        # que nadie podía ya cerrar. Con el cierre pasado por la política
        # compartida y su desenlace retenido acá, ``close()`` la reintenta.
        self._drenaje_sin_confirmar: set[aiosqlite.Connection] = set()
        # F02 (D R5) — UN SOLO DUEÑO DE LA FINALIZACIÓN.
        # -------------------------------------------------
        # ``_close_lock`` protegía las BANDERAS: se tomaba para fijar
        # ``_closed`` y ``_drenaje_iniciado`` y se soltaba antes de trabajar. Un
        # segundo ``close()`` entraba mientras el primero estaba bloqueado
        # cerrando una conexión viva, veía ``_drenaje_iniciado=True``, se
        # saltaba el drenaje, reclamaba un conjunto vacío y publicaba
        # ``shutdown_completo=True``: el veredicto se publicaba sin haber
        # ocurrido el shutdown.
        #
        # ``_close_lock`` es el ``asyncio.Lock`` que ya existía; lo que cambia es
        # su ALCANCE: pasa a cubrir el trabajo entero, no sólo las banderas. La
        # exclusión es la que el objeto ya tenía — no se agrega un mecanismo
        # paralelo, y el orden que hay que garantizar es causal (que el veredicto
        # se escriba antes de soltar el lock), no temporal.
        # Conexiones que ``_drenar`` YA retiró de la cola y todavía no cerró. Es
        # el candado contra el doble cierre: una conexión vive acá mientras cruza
        # de la cola a cualquiera de las dos estructuras de retenidas, así que
        # ningún reclamo puede tomarla en el medio y cerrarla dos veces.
        self._en_drenaje: set[aiosqlite.Connection] = set()
        # F03 (D R5) — LA RETENCIÓN TIENE UNA COTA EXPLÍCITA.
        # -------------------------------------------------
        # ``_finalizar_apertura_fallida`` hacía ``add(conn)`` sin límite: cinco
        # aperturas fallidas dejaban cinco conexiones retenidas, cada una con su
        # worker non-daemon, mientras el pool SEGUÍA admitiendo adquisiciones.
        # El techo natural es lo que el pool puede sostener vivo a la vez —su
        # admisión, ``_max_size``, no un número suelto—: por encima de eso el
        # exceso no se puede ni usar ni reducir, sólo acumular.
        self._cota_retenidas = max_size

    async def _create_connection(self) -> aiosqlite.Connection:
        # M-01.1 triage: exención deliberada del contrato M-01. El vault es un
        # boundary de seguridad con pool propio acotado (BoundedSemaphore +
        # timeout) sobre un archivo con ACL owner-only; compartir la conexión
        # singleton del lifecycle rompería su modelo de concurrencia y mezclaría
        # conexiones sensibles con las generales (ver db_lifecycle.py).
        #
        # D-R1-03 — la exclusión cubre el CONNECT, no sólo la conversión
        # -----------------------------------------------------------------
        # La versión anterior abría ``aiosqlite.connect`` FUERA del lock y
        # tomaba la exclusión sólo para ``convertir_a_wal``. Eso dejaba fuera
        # justo la parte que crea estado persistente: la creación inicial de
        # ``sky_vault`` (``initialize()``) y su commit corren sobre una conexión
        # que nadie coordinó cross-process. Dos procesos podían crear la bóveda
        # a la vez, o uno observar el archivo a medio crear.
        #
        # El orden ahora es ``path → bootstrap → connect``. El lockfile se
        # deriva de la ruta canónica del ARCHIVO, no de la conexión, así que
        # tomarlo antes de conectar es válido y es lo que hace que "existe la
        # bóveda" sea una decisión única entre procesos.
        #
        # Lo que la exclusión NO cubre: la vida de la conexión ni las
        # operaciones normales del pool (lecturas/escrituras de secretos). Su
        # ``meta`` siguen siendo la ruta canónica y el lockfile — nunca el
        # contenido de la base, credenciales ni claves.
        # ``conn`` se declara ANTES del ``async with`` para que el ``except``
        # exterior —el que cubre la SALIDA del lock— pueda distinguir "la
        # conexión ya existía y hay que cerrarla" de "el fallo ocurrió antes del
        # connect y no hay nada que cerrar". Referenciarla sin inicializar
        # produciría un ``UnboundLocalError`` que sustituiría la causa real.
        conn: aiosqlite.Connection | None = None
        try:
            async with async_bootstrap_lock(self._db_path, timeout=_TIMEOUT_BOOTSTRAP_S):
                conn = await aiosqlite.connect(self._db_path)
                # REV-01: el presupuesto WAL derivado es SOLO para la conversión;
                # la conexión publicada conserva el busy_timeout operativo de 5 s.
                #
                # D2: ``convertir_a_wal`` cambia el modo de journal del ARCHIVO, no
                # de la conexión: dos procesos convirtiendo a la vez dejan al
                # perdedor en SQLITE_READONLY.
                await convertir_a_wal(
                    conn,
                    busy_timeout_ms=self._wal_timeout_ms,
                    busy_timeout_operativo_ms=BUSY_TIMEOUT_POR_DEFECTO_MS,
                )
                await conn.execute("PRAGMA synchronous=NORMAL;")
                # D-R1-03: el schema inicial se crea DENTRO de la misma
                # exclusión, con su commit. Antes vivía en ``initialize()``,
                # fuera de todo lock: dos procesos podían emitir el
                # ``CREATE TABLE IF NOT EXISTS sky_vault`` a la vez y el
                # perdedor quedaba expuesto a un schema a medio crear.
                await _asegurar_schema_vault(conn)
        except BaseException as error:
            # F02 (D R3) — UN SOLO DUEÑO DEL CIERRE.
            # -----------------------------------------------------------------
            # Antes había DOS ``close()``: uno en un ``except`` interno al cuerpo
            # del ``async with`` (fallos de WAL/DDL) y otro en un ``except``
            # exterior (fallos al SALIR del lock). Un fallo de WAL o de DDL
            # ejecutaba los DOS sobre la MISMA conexión, porque el exterior veía
            # ``conn is not None``. La auditoría independiente lo midió: exactamente
            # dos llamadas a ``close()``.
            #
            # No es un no-op: ``aiosqlite`` levanta ``ValueError: Connection
            # closed`` en el segundo cierre, y el ``except`` que lo envolvía lo
            # registraba como "el cierre también falló" — un diagnóstico FALSO,
            # porque el cierre no falló: ya había ocurrido.
            #
            # Un único ``except`` envolviendo el ``async with`` COMPLETO —cuerpo y
            # salida— cubre los dos caminos con un solo cierre. ``conn is not None``
            # distingue "el fallo ocurrió antes del connect" (no hay nada que
            # cerrar) de "hay una conexión que finalizar".
            #
            # No se usa ``contextlib.suppress``: el desenlace del cierre se
            # CARACTERIZA (``cerrar_conexion``) y un cierre no confirmado se
            # retiene, no se traga.
            if conn is not None:
                await self._finalizar_apertura_fallida(conn, error)
            raise
        # Se llega acá SÓLO si el ``async with`` completó: el ``connect`` está
        # en su primera línea, así que ``conn`` es no-None. Se comprueba en vez
        # de afirmarlo para que mypy estreche el tipo y para que una futura
        # reordenación del cuerpo rompa acá, de forma legible, en lugar de
        # publicar ``None`` como conexión.
        if conn is None:
            raise VaultStorageError("el bootstrap de la bóveda terminó sin conexión")
        return conn

    async def _finalizar_apertura_fallida(
        self,
        conn: aiosqlite.Connection,
        error_primario: BaseException,
    ) -> None:
        """Finaliza la conexión de una apertura fallida. ÚNICO dueño del cierre.

        F02 (D R3). Reemplaza los dos cierres que había —uno interno al cuerpo del
        lock y otro al salir— y que un fallo de WAL o de DDL ejecutaba AMBOS sobre
        la misma conexión.

        Reutiliza ``cerrar_conexion`` de ``db_lifecycle``: la caracterización
        CLOSE-1..CLOSE-5 y el completado blindado son los mismos que usa el
        manager para sus propias conexiones. No se reimplementa la matriz — el
        pool privado aporta lo único que le es propio, que es DÓNDE se retiene
        una conexión cuyo cierre no se confirmó.

        Política:

        - ``shielded=True``: la conexión ya no tiene dueño usable. Dejar el cierre
          a medias deja un fd vivo y un worker non-daemon que impide que el
          proceso termine, así que el cierre se completa aunque cancelen.
        - Cierre CONFIRMADO: se acabó. No se vuelve a cerrar — "se llamó a close"
          no es "se confirmó el cierre", pero tampoco hace falta llamarlo dos
          veces.
        - Cierre NO confirmado: NO se abandona el ownership. Se registra en
          ``_aperturas_sin_confirmar`` y ``close()`` del pool lo reintenta y lo
          informa. Abandonarla sería la fuga que este contrato existe para
          impedir.
        - El error PRIMARIO nunca se reemplaza. El del cierre es diagnóstico y se
          registra; sustituirlo borraría la causa real (WAL, DDL o la salida del
          lock).
        - Si la cancelación externa apareció durante el cierre y el primario NO es
          una cancelación, se propaga la cancelación con el primario encadenado:
          descartarla convertiría una cancelación en un error.
        """
        outcome = await cerrar_conexion(conn, shielded=True)

        if not outcome.closed:
            self._retener(conn, "apertura")
            logger.error(
                "CredentialVault: el cierre de la conexión de una apertura fallida NO se "
                "confirmó (%r); se retiene el ownership para que close() del pool lo reintente",
                outcome.error,
            )
        elif outcome.error is not None:
            logger.error(
                "CredentialVault: el cierre de la conexión de una apertura fallida falló (%r); "
                "se propaga el error primario",
                outcome.error,
            )

        if outcome.cancellation is not None and not isinstance(error_primario, asyncio.CancelledError):
            raise outcome.cancellation from error_primario

    def _retenidas(self) -> int:
        """Cuántas conexiones tiene retenidas el pool sin confirmar su cierre.

        F03 (D R5). Única lectura del número que la cota compara. Se cuenta sobre
        las DOS estructuras —apertura fallida y drenaje— porque el techo protege
        al pool, no a un camino: si cada camino tuviera su propio contador, dos
        caminos con la misma cota retendrían el doble.
        """
        return len(self._aperturas_sin_confirmar) + len(self._drenaje_sin_confirmar)

    def _hay_cupo_para_retener(self) -> bool:
        """¿La retención de una conexión más cabe dentro de la cota?

        F03 (D R5). Es la pregunta que ``acquire`` hace ANTES de crear una
        conexión y la que ``_retener`` hace antes de sumar. Fallar cerrado
        significa exactamente esto: con la cota llena no se crea una conexión
        nueva, porque crearla obligaría a retenerla y la retención ya no tiene
        lugar. Una conexión que no se crea no puede quedar sin dueño ni dejar un
        worker non-daemon imposible de recolectar.
        """
        return self._retenidas() < self._cota_retenidas

    def _retener(self, conn: aiosqlite.Connection, origen: str) -> None:
        """Registra ``conn`` como pendiente. ÚNICO punto de retención.

        F03 (D R5). Dos caminos retienen una conexión cuyo cierre no se confirmó
        —la apertura fallida y el drenaje— y ninguno puede tener su propia
        política: el defecto dominante del repo es justamente arreglar un hermano
        y no al otro, y acá el hermano pequeño es el que acumularía.

        La cota NO se aplica acá rechazando la conexión: una conexión que ya
        existe y cuyo cierre falló no se puede abandonar —eso sería el defecto de
        F01 con otro disfraz—. Se aplica ANTES, en ``acquire``, negándose a crear
        la conexión que no habría dónde retener (``_hay_cupo_para_retener``). Este
        método deja constancia de la retención; si el conteo llegara a superar la
        cota es que la puerta de ``acquire`` tiene una fuga, y eso se registra
        como error en vez de pasar inadvertido — "fallar cerrado" tiene que ser
        observable, no silencioso.
        """
        self._aperturas_sin_confirmar.add(conn)
        pendientes = self._retenidas()
        if pendientes > self._cota_retenidas:
            logger.error(
                "Vault pool: la retención (%d) superó la cota (%d) por el camino '%s'. La cota se "
                "aplica negando la creación en acquire(); que se haya superado significa que una "
                "conexión se creó sin consultarla",
                pendientes,
                self._cota_retenidas,
                origen,
            )

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[aiosqlite.Connection]:
        """Obtain a connection from the pool, returning it on exit."""
        if self._closed:
            raise VaultStorageError("SQLite connection pool is closed")

        # Wait for a slot (bounded concurrency).
        _semaphore_acquired = False
        try:
            await asyncio.wait_for(self._semaphore.acquire(), timeout=self._timeout)
            _semaphore_acquired = True
        except TimeoutError as exc:
            raise VaultStorageError(f"SQLite pool timeout ({self._timeout}s) acquiring connection") from exc
        except BaseException:
            # asyncio.wait_for may internally decrement the semaphore before
            # propagating CancelledError (Python 3.11 simultaneous-completion
            # race).  If it did, _semaphore_acquired is still False here but
            # the permit is gone.  BoundedSemaphore.release() raises ValueError
            # when already at max_size (i.e. acquire never completed), so
            # suppressing ValueError makes this safe in both branches.
            if not _semaphore_acquired:
                with suppress(ValueError):
                    self._semaphore.release()
            raise

        # Semaphore is now held unconditionally; release it in every exit path
        # to avoid permit leaks on CancelledError or close()-race.
        try:
            # Re-check after the await: close() may have flipped _closed while
            # this coroutine was suspended on the semaphore.
            if self._closed:
                raise VaultStorageError("SQLite connection pool is closed")

            # CV-1: desde acá este acquire cuenta como in-flight para que
            # close() lo espere, incluso mientras la conexión se está creando.
            self._in_flight += 1
            self._all_returned.clear()
            try:
                conn: aiosqlite.Connection
                # Try to reuse an existing connection first.
                try:
                    conn = self._pool.get_nowait()
                except asyncio.QueueEmpty:
                    # F03 (D R5) — FALLA CERRADO ANTES DE CREAR.
                    # --------------------------------------
                    # Si la retención está en la cota, crear una conexión nueva
                    # es abrir un recurso que, si su apertura o su cierre fallan,
                    # no habría dónde retener sin salirse de la cota. Se niega
                    # ANTES de crear: una conexión que no se crea no puede quedar
                    # sin dueño ni dejar un worker non-daemon imposible de
                    # recolectar, que es exactamente el daño que F03 mide. Reusar
                    # una existente sigue permitido — no suma un recurso nuevo.
                    if not self._hay_cupo_para_retener():
                        logger.error(
                            "Vault pool: %d conexión(es) retenida(s) sin confirmar llegaron a la cota "
                            "(%d); se rechaza la creación de una nueva conexión hasta que close() "
                            "libere las retenidas",
                            self._retenidas(),
                            self._cota_retenidas,
                        )
                        # from None: el QueueEmpty que abrió esta rama es el
                        # desencadenante, no la causa. Encadenarlo haría que el
                        # traceback del consumidor hablara de una cola vacía
                        # cuando lo que pasó es que la retención llegó a su cota.
                        raise VaultStorageError(
                            "SQLite pool: la retención de conexiones sin confirmar alcanzó su cota "
                            f"({self._cota_retenidas}); no se crean conexiones nuevas hasta liberarlas"
                        ) from None
                    try:
                        conn = await asyncio.wait_for(self._create_connection(), timeout=self._timeout)
                    except TimeoutError as exc:
                        raise VaultStorageError(f"SQLite pool timeout ({self._timeout}s) creating connection") from exc
                    # CV-1 (review PR #263): si close() corrió mientras la
                    # conexión se creaba, no entregarla — muere acá y el
                    # borrower falla cerrado, igual que un waiter despertado
                    # por close(). Sin esto, un close() cuya espera expiró
                    # podría retornar y esta conexión quedaría viva post-close
                    # (no está en _borrowed, así que el force-close no la ve).
                    if self._closed:
                        with suppress(ValueError):
                            await conn.close()
                        # from None: el QueueEmpty de arriba es incidental
                        # (solo significó "no había conexión para reusar"),
                        # no la causa del fail-closed.
                        raise VaultStorageError("SQLite connection pool is closed") from None

                self._borrowed.add(conn)
                try:
                    yield conn
                finally:
                    self._borrowed.discard(conn)
                    if self._closed:
                        # close() pudo habérnosla cerrado por force-close:
                        # aiosqlite tolera el doble close(), pero un close
                        # concurrente puede levantar ValueError("Connection
                        # closed") — inocuo acá, el pool está muerto.
                        with suppress(ValueError):
                            await conn.close()
                    else:
                        try:
                            self._pool.put_nowait(conn)
                        except asyncio.QueueFull:
                            await conn.close()
            finally:
                self._in_flight -= 1
                if self._in_flight == 0:
                    self._all_returned.set()
        finally:
            # suppress(ValueError) handles the close()-race: close() releases
            # permits to wake waiting tasks, inflating the counter; an active
            # holder that finishes after that would exceed the bound on release.
            # Since _closed is set, the pool is dead anyway so the permit count
            # no longer matters.
            with suppress(ValueError):
                self._semaphore.release()

    @property
    def shutdown_completo(self) -> bool:
        """¿El ÚLTIMO ``close()`` terminó con todos los cierres confirmados?

        Es el veredicto que ``_closed`` no puede dar: ``_closed`` sólo dice "no
        admite más adquisiciones", y puede ser True con conexiones todavía
        retenidas sin confirmar. Un shutdown incompleto se puede reintentar; el
        pool, en cambio, ya no se reabre.
        """
        return self._shutdown_completo

    async def _reclamar_aperturas_sin_confirmar(self) -> None:
        """Reintenta el cierre de las conexiones retenidas.

        Es el ÚNICO sitio donde se decide el ownership de una conexión retenida:
        cierre CONFIRMADO ⇒ se retira del conjunto; cierre NO confirmado ⇒ se
        conserva. No se reimplementa la política — ``cerrar_conexion`` con
        ``shielded=True`` y su ``_CloseOutcome`` son los mismos que usa
        ``_finalizar_apertura_fallida``, así que CLOSE-1..CLOSE-5 se interpretan
        igual en los dos caminos.

        Idempotente por construcción: sólo recorre lo que sigue en el conjunto,
        así que una conexión ya confirmada no se vuelve a cerrar (y no aparece
        el ``ValueError: Connection closed`` de aiosqlite, que se reportaría como
        un fallo de cierre que no ocurrió). Y no crece: sólo AGREGA
        ``_finalizar_apertura_fallida``, que ya no corre porque el pool está
        cerrado a nuevas adquisiciones.

        La cancelación no se descarta: si ``cerrar_conexion`` devuelve una
        CLOSE-4 (fallo con cancelación externa) se propaga DESPUÉS de asentar
        el estado, para que quien llamó sepa que lo cancelaron aunque el
        veredicto del shutdown ya esté calculado.

        No devuelve nada a propósito: el veredicto es
        ``self._aperturas_sin_confirmar`` leído DESPUÉS de la llamada, y
        ``close()`` lo lee en su ``finally``. Un valor de retorno sería un
        segundo canal para el mismo hecho, y el que se olvide de mirarlo
        reintroduce el defecto.

        F01 (D R5). Recorre las DOS estructuras de retenidas, no sólo la de
        aperturas: un fallo de drenaje retiene por el mismo motivo y con las
        mismas consecuencias. Mientras una conexión está en ``_en_drenaje`` nadie
        más la reclama, así que un cierre no puede duplicarse entre el drenaje en
        curso y este reintento.
        """
        cancelacion_externa: asyncio.CancelledError | None = None
        pendientes: dict[int, tuple[aiosqlite.Connection, set[aiosqlite.Connection]]] = {}
        for coleccion in (self._aperturas_sin_confirmar, self._drenaje_sin_confirmar):
            for conn in list(coleccion):
                if conn in self._en_drenaje:
                    # El drenaje la tiene tomada: sacarla de la cola no es
                    # dueño distinto, y cerrarla desde acá la cerraría dos veces.
                    continue
                pendientes.setdefault(id(conn), (conn, coleccion))

        for conn, coleccion in pendientes.values():
            outcome = await cerrar_conexion(conn, shielded=True)
            if outcome.closed:
                coleccion.discard(conn)
            else:
                logger.error(
                    "Vault pool close(): el cierre de una conexión retenida SIGUE sin confirmarse (%r); queda retenida",
                    outcome.error,
                )
            if outcome.cancellation is not None and cancelacion_externa is None:
                cancelacion_externa = outcome.cancellation

        restantes = len(self._aperturas_sin_confirmar) + len(self._drenaje_sin_confirmar)
        if restantes:
            logger.warning(
                "Vault pool close(): %d conexión(es) quedan con cierre no confirmado tras el reintento",
                restantes,
            )
        if cancelacion_externa is not None:
            raise cancelacion_externa

    async def close(self) -> None:
        """Drain the pool and close every connection.

        CV-1 — contrato estricto: al retornar no queda ninguna conexión viva
        al DB de secretos. Se espera (acotado por ``self._timeout``, el mismo
        presupuesto Zero-Trust del pool) a que los acquire in-flight devuelvan
        sus conexiones; si expira, las prestadas se cierran a la fuerza y se
        deja registro (warning).

        F02 (D R4) — idempotencia CON estado, no por salida temprana.
        ---------------------------------------------------------------
        Antes el método abría con ``if self._closed: return``, y ``_closed`` se
        fijaba antes de reclamar las retenidas. Con un cierre sin confirmar, esa
        salida hacía que el pool no volviera a intentarlo NUNCA. Ahora:

        - la sección crítica bajo ``_close_lock`` sólo fija "no admitir más";
        - el drenaje de la primera vez corre UNA sola vez (``_drenaje_iniciado``),
          porque repetirlo re-cerraría conexiones ya cerradas;
        - el reclamo de las retenidas corre en CADA llamada, que es lo único
          que puede cambiar de resultado — es el reintento que el contrato pide;
        - el veredicto se publica en ``shutdown_completo``, así que un llamador
          (o el teardown) distingue un shutdown completo de uno que no lo fue.

        F02 (D R5) — UN SOLO DUEÑO DEL TRABAJO, NO DE LA BANDERA.
        ---------------------------------------------------------
        La versión de R4 tomaba ``_close_lock`` sólo para fijar las banderas y
        soltaba el lock ANTES de drenar. Un segundo ``close()`` entraba mientras
        el primero estaba bloqueado cerrando una conexión viva, veía
        ``_drenaje_iniciado=True``, se saltaba el drenaje, reclamaba un conjunto
        vacío y publicaba ``shutdown_completo=True``: un éxito que no había
        ocurrido. La exclusión protegía las BANDERAS, no el RESULTADO.

        Ahora ``_close_lock`` cubre la operación de finalización COMPLETA —el
        drenaje y el reclamo— y el veredicto se publica adentro, antes de
        liberarlo. Un segundo ``close()`` no puede entrar mientras el primero
        tiene una conexión a medio cerrar: espera, y cuando entra encuentra el
        veredicto del primero ya asentado sobre un estado ya quieto. Es la
        exclusión existente —no una nueva— con el alcance que le faltaba.

        El riesgo simétrico —que el que espera, al entrar, repita el trabajo del
        primero— lo cubren tres cosas: ``_drenaje_iniciado`` hace que el drenaje
        corra una sola vez, el reclamo sólo toma lo que SIGUE en las estructuras
        de retenidas (lo confirmado ya salió de ellas), y una conexión que el
        drenaje tiene tomada está en ``_en_drenaje`` y ningún reclamo la toca.

        El reclamo NO se salta en las llamadas siguientes, aunque el veredicto
        anterior haya sido ``True``: es la única vía de recuperación de lo que
        quedó pendiente, y §3.2 exige que una llamada posterior complete el
        drenaje que la anterior no pudo. Lo que se evita no es reclamar, es
        reclamar lo ya confirmado — y eso lo evita el conjunto, no una bandera.
        """

        async with self._close_lock:
            self._closed = True

            # El drenaje corre una sola vez: repetirlo re-cerraría conexiones ya
            # cerradas (``ValueError: Connection closed`` de aiosqlite, que se
            # leería como un fallo que no ocurrió).
            #
            # F04 (verificación de cierre). ``_drenaje_iniciado`` NO puede
            # quedar en ``True`` si ``_drenar()`` no completó: la bandera dice
            # "esto ya se intentó hasta el final", no "esto se empezó". Si una
            # cancelación —o cualquier excepción— aborta el drenaje a mitad de la
            # cola, dejarla puesta hace que el próximo ``close()`` se salte el
            # drenaje con conexiones todavía en ``_pool``, y como una conexión que
            # nunca salió de la cola no está en ninguna estructura de retenidas,
            # el pool publicaría ``shutdown_completo=True`` con una conexión viva.
            # Se repliega la bandera para que el reintento drene lo que faltó; las
            # ya cerradas salieron de la cola, así que no se re-cierran.
            if not self._drenaje_iniciado:
                self._drenaje_iniciado = True
                try:
                    await self._drenar()
                finally:
                    # La bandera sólo queda puesta si el drenaje dejó la cola
                    # VACÍA. No alcanza con "no lanzó excepción": un cierre que
                    # no se confirma es un desenlace retenido, no una excepción,
                    # y el drenaje puede salir con conexiones todavía encoladas.
                    # Es el estado del TRABAJO lo que la bandera tiene que
                    # reflejar, no el modo de salida.
                    if not self._pool.empty():
                        self._drenaje_iniciado = False

            # El reclamo corre en CADA llamada, y adentro del lock: así un
            # segundo ``close()`` no puede observar un veredicto mientras el
            # primero todavía tiene un cierre sin confirmar en la mano.
            #
            # La cancelación se propaga DESPUÉS de asentar el estado. Si saliera
            # de acá sin escribir el veredicto, el pool conservaría el del cierre
            # ANTERIOR aunque en éste no haya quedado nada pendiente.
            cancelacion: BaseException | None = None
            try:
                await self._reclamar_aperturas_sin_confirmar()
            except asyncio.CancelledError as exc:
                cancelacion = exc
            finally:
                self._shutdown_completo = not self._verdadero_pendiente()

            if cancelacion is not None:
                raise cancelacion

    def _verdadero_pendiente(self) -> bool:
        """¿Queda algún recurso cuyo cierre NO se confirmó?

        F01 (D R5). El veredicto de R4 era ``not self._aperturas_sin_confirmar``:
        una sola fuente. Con el drenaje también retenido, un fallo de drenaje no
        entraba en esa cuenta y el pool publicaba éxito con una conexión viva.
        La pregunta "¿quedó algo pendiente?" se hace acá, en un solo sitio, sobre
        TODAS las estructuras que pueden poseer un cierre sin confirmar; un
        veredicto que mire una sola vuelve a mentir en cuanto aparezca otra.

        F04 (verificación de cierre). ¿Y la COLA? Una conexión que nunca salió de
        ``_pool`` no está en ninguno de los tres conjuntos —se pueblan al SACARLA
        de la cola—, así que en principio el veredicto podría no verla. Se midió
        que no puede pasar, y por eso la cola NO se consulta acá:

        - si el drenaje se ABORTA, el control sale de ``close()`` antes del
          ``try/finally`` que escribe el veredicto, así que esta función ni corre;
        - si el drenaje COMPLETA, ``_cerrar_encoladas`` vació la cola.

        No hay tercer caso: ``_reclamar_aperturas_sin_confirmar`` no toca la cola.
        Una consulta a ``_pool`` acá sería código que ningún test puede hacer
        fallar —y, medido con el mutante que la borra, ningún test falla—: una
        rama que nunca decide es decoración, no gobierno. Lo que sí está anclado,
        y es lo que cierra el defecto, es que ``_drenaje_iniciado`` sólo quede
        puesta si el drenaje dejó la cola vacía (ver ``close()``).

        Si algún día aparece un camino que aborte el drenaje SIN salir de
        ``close()``, esta es la primera suposición que hay que revisar — y el
        escenario que lo demuestre tendrá que nacer con su mutante.
        """
        if self._aperturas_sin_confirmar or self._drenaje_sin_confirmar or self._en_drenaje:
            return True
        return bool(self._borrowed) or self._in_flight > 0

    async def _drenar(self) -> None:
        """Cierra lo publicable y lo prestado. Se ejecuta UNA sola vez por pool.

        Separado de ``close()`` porque mezclarlo con el reclamo de retenidas
        obligaba a repetir el drenaje en cada llamada, y un drain repetido sobre
        conexiones ya cerradas produce ``ValueError: Connection closed`` de
        aiosqlite — que se leería como "el cierre falló" cuando el cierre ya
        había ocurrido. Es el mismo diagnóstico falso que F02 (D R3) atajó.

        F01 (D R5). Cada conexión que sale de la cola queda bajo custodia del
        pool ANTES de que su cierre empiece y hasta que ese cierre se confirma:

        - mientras se cierra vive en ``_en_drenaje``;
        - si el cierre NO se confirma, pasa a ``_drenaje_sin_confirmar`` y
          ``close()`` la reintenta;
        - si se confirma, sale de las dos.

        Antes se llamaba ``conn.close()`` a secas: una excepción escapaba de acá
        con la conexión ya fuera de la cola y sin dueño en ninguna estructura.
        El cierre pasa por ``cerrar_conexion``, la misma política compartida que
        usa la apertura fallida; no se reimplementa la matriz CLOSE-1..CLOSE-5.
        """
        # Unblock any coroutines suspended on the semaphore so they observe
        # _closed immediately via the post-acquire re-check and raise cleanly,
        # instead of waiting up to self._timeout seconds for a slot.
        # suppress(ValueError): BoundedSemaphore raises when released above its
        # bound. This happens if close() is called while no tasks are waiting
        # (all permits already free). Stop releasing as soon as the bound is hit.
        for _ in range(self._max_size):
            with suppress(ValueError):
                self._semaphore.release()

        await self._cerrar_encoladas()

        # CV-1: esperar a que los acquire in-flight (prestadas o en creación)
        # terminen y cierren/devuelvan su conexión. Presupuesto acotado: un
        # borrower colgado no puede colgar el shutdown.
        try:
            await asyncio.wait_for(self._all_returned.wait(), timeout=self._timeout)
        except TimeoutError:
            logger.warning(
                "Vault pool close(): %d conexión(es) prestada(s) sin devolver y %d acquire(s) "
                "in-flight tras %.1fs — force-close.",
                len(self._borrowed),
                self._in_flight,
                self._timeout,
            )
            # El force-close tampoco puede ser un ``close()`` crudo: la conexión
            # de un borrower que no volvió es justo la que puede resistirse, y
            # abandonarla ahí repetiría el defecto de F01 por la puerta del
            # presupuesto agotado. Se le pasa por la misma custodia.
            for conn in list(self._borrowed):
                await self._cerrar_bajo_custodia(conn)

        # Re-drain de seguridad: put_nowait está guardado por _closed así que
        # no debería entrar nada nuevo, pero un drain vacío es barato.
        await self._cerrar_encoladas()

    async def _cerrar_encoladas(self) -> None:
        """Vacía la cola cerrando cada conexión bajo custodia del pool."""
        while True:
            try:
                conn = self._pool.get_nowait()
            except asyncio.QueueEmpty:
                return
            await self._cerrar_bajo_custodia(conn)

    async def _cerrar_bajo_custodia(self, conn: aiosqlite.Connection) -> None:
        """Cierra ``conn`` sin perder el ownership si el cierre no se confirma.

        La conexión entra en ``_en_drenaje`` ANTES de cerrar: desde que salió de
        la cola hasta que su desenlace se asienta no hay ningún instante en que
        nadie la posea, ni ningún instante en que dos caminos puedan tomarla a la
        vez. Al salir, o está confirmada como cerrada, o está en
        ``_drenaje_sin_confirmar``.
        """
        self._en_drenaje.add(conn)
        try:
            outcome = await cerrar_conexion(conn, shielded=True)
        finally:
            self._en_drenaje.discard(conn)

        if outcome.closed:
            self._drenaje_sin_confirmar.discard(conn)
        else:
            self._drenaje_sin_confirmar.add(conn)
            logger.error(
                "Vault pool close(): el cierre de una conexión del pool NO se confirmó (%r); "
                "se retiene el ownership y queda pendiente para el reintento de close()",
                outcome.error,
            )

        if outcome.cancellation is not None:
            # CLOSE-4: el cierre no se confirmó Y hay cancelación externa. Se
            # propaga después de asentar el estado —la conexión ya está en
            # ``_drenaje_sin_confirmar``— para no convertir una cancelación en
            # un cierre exitoso ni en un cierre fallido.
            raise outcome.cancellation


class CredentialVault:
    """Bóveda Criptográfica asíncrona para Zero-Trust y secretos en WAL."""

    @staticmethod
    def _write_salt_atomic(path: str | Path, data: bytes) -> None:
        """Write *data* to *path* atomically to prevent TOCTOU and partial writes.

        Mirrors the pattern used in GovernanceManager._get_or_create_hmac_key:
        write to a sibling .tmp file, restrict permissions, then rename into place.
        The temp file is unlinked on any error so no partial artifact is left behind.

        T1-03 — Symlink hardening:

        - If ``target`` already exists as a symbolic link, refuse: an
          attacker who can write to the directory could swap the existing
          salt with a symlink pointing to an arbitrary file, and our
          ``tmp.replace(target)`` would happily overwrite the link target.
        - If ``tmp`` exists as a symbolic link before we write, remove it
          (it was placed by an attacker to redirect our write).
        - The temp file is created with ``O_NOFOLLOW | O_EXCL`` so an
          attacker cannot race-inject a symlink between our existence check
          and the actual open.
        - After hardening permissions and before the final ``replace``, the
          target is re-checked: if a symlink appeared in the meantime,
          unlink the tmp and raise.
        """
        target = Path(path)
        tmp = target.with_name(target.name + ".tmp")

        # ----- Pre-checks (PR #141 review fix) -----
        # 1. Target symlink check: NO swallow this PermissionError via the
        #    OSError catch below (PermissionError es subclase de OSError, asi
        #    que el try/except OSError de la version anterior la tragaba).
        #    Hacemos esta validacion FUERA del try.
        if target.is_symlink():
            raise PermissionError(f"Refusing to write through pre-existing symlink: {target}")

        # 2. Unlink proactivo de cualquier tmp pre-existente (review fix):
        #    - Si es symlink: hostil, removerlo.
        #    - Si es regular: leftover de un crash previo entre el create_temp
        #      y el replace(). El O_EXCL del open habria fallado y abortado
        #      la inicializacion del vault para un startup completo.
        #      Removerlo aqui hace el crash recovery automatico.
        with suppress(OSError):
            if tmp.is_symlink() or tmp.exists():
                tmp.unlink()

        # Build open flags: O_NOFOLLOW prevents following a symlink at the
        # last moment, O_EXCL ensures we are the creator (no pre-existing
        # regular file we'd inadvertently truncate-and-poison).
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW

        try:
            fd = os.open(tmp, flags, 0o600)
            try:
                # Write in a loop because os.write may return fewer bytes
                # than requested under signal interruption on some platforms.
                view = memoryview(data)
                written = 0
                while written < len(view):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        raise OSError("os.write returned non-positive count")
                    written += n
            finally:
                os.close(fd)

            restrict_to_owner(tmp)

            # Re-validate target right before replace: an attacker may have
            # raced a symlink into place after our pre-check.
            if target.exists() and target.is_symlink():
                tmp.unlink(missing_ok=True)
                raise PermissionError(f"Symlink appeared at {target} between pre-check and replace")

            tmp.replace(target)
        except (OSError, RuntimeError):
            tmp.unlink(missing_ok=True)
            raise

    @staticmethod
    def _read_and_validate_salt(path: str | Path) -> bytes | None:
        """Lee el salt desde *path*. Devuelve None si no existe, no se puede leer o
        no tiene exactamente 32 bytes (formato inválido = corrupto)."""
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return None
        if len(data) != 32:
            logger.warning("Salt en %s con longitud %d (esperado 32) — descartado.", path, len(data))
            return None
        return data

    @staticmethod
    def _get_or_create_salt(salt_dir: Path | None = None) -> bytes:
        """
        Genera o recupera el salt único por máquina con fallback de backup.

        El salt se persiste en DOS archivos espejo para tolerar corrupción:
          - primary: ~/.sky_claw/vault_salt.bin
          - backup:  ~/.sky_claw/vault_salt.bin.backup

        Estrategia de recuperación:
          1. Si ambos existen y coinciden → devolver primary.
          2. Si divergen → loguear CRITICAL y preferir primary (autoridad), reescribir backup.
          3. Si solo primary existe → sincronizar backup desde primary.
          4. Si solo backup existe → restaurar primary desde backup.
          5. Si ninguno existe → generar nuevo (LOG CRITICAL: secretos previos irrecuperables).

        Returns:
            bytes: Salt de 32 bytes (256 bits) para PBKDF2HMAC.
        """
        resolved_salt_dir = salt_dir or (Path.home() / ".sky_claw")
        salt_file = resolved_salt_dir / "vault_salt.bin"
        backup_file = resolved_salt_dir / "vault_salt.bin.backup"

        try:
            resolved_salt_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            restrict_to_owner(resolved_salt_dir)

            primary = CredentialVault._read_and_validate_salt(salt_file)
            backup = CredentialVault._read_and_validate_salt(backup_file)

            if primary is not None and backup is not None:
                if primary == backup:
                    logger.debug("Salt existente recuperado correctamente (primary == backup).")
                    return primary
                logger.critical(
                    "SECURITY: %s y %s divergen. Reteniendo primary y reescribiendo backup. "
                    "Investigar posible manipulación o copia parcial entre máquinas.",
                    salt_file,
                    backup_file,
                )
                CredentialVault._write_salt_atomic(backup_file, primary)
                return primary

            if primary is not None:
                logger.warning("Salt backup ausente — sincronizando desde primary.")
                CredentialVault._write_salt_atomic(backup_file, primary)
                return primary

            if backup is not None:
                logger.warning("Salt primary corrupto/ausente — restaurando desde backup.")
                CredentialVault._write_salt_atomic(salt_file, backup)
                return backup

            # Caso 5: ningún salt válido — generar nuevo (operación destructiva).
            salt = os.urandom(32)
            CredentialVault._write_salt_atomic(salt_file, salt)
            CredentialVault._write_salt_atomic(backup_file, salt)
            logger.critical(
                "SECURITY: nuevo salt generado en %s (+ backup). "
                "Cualquier secreto cifrado con un salt anterior queda IRRECUPERABLE.",
                salt_file,
            )
            return salt

        except OSError as e:
            logger.critical(
                "CRITICAL: Vault salt file I/O failed: %s. "
                "Please manually create %s with 32 random bytes (and a sibling .backup) and retry.",
                e,
                salt_file,
            )
            raise RuntimeError("Vault salt initialization failed — refusing to use weak deterministic fallback") from e
        # Non-OSError exceptions (programming bugs, permission model errors, etc.)
        # propagate unwrapped so the full traceback is preserved for diagnosis.

    def __init__(
        self,
        db_path: str,
        master_key: bytes | str,
        *,
        pool_size: int = 5,
        salt_dir: Path | None = None,
    ) -> None:
        """Inicializa la bóveda con el path a la DB SQLite local para almacenar
        los cibercódigos. La clave maestra inyectada se deriva con PBKDF2
        para obtener una clave fuerte de 32 bytes para Fernet.

        El salt es generado dinámicamente (os.urandom) y persistido en disco
        de forma segura por _get_or_create_salt(). Nunca se usa un salt estático.
        """
        if pool_size <= 0:
            raise ValueError("pool_size must be a positive integer")

        try:
            salt = self._get_or_create_salt(salt_dir)
        except RuntimeError:
            logger.critical(
                "SECURITY: CredentialVault cannot obtain a cryptographic salt. "
                "Vault initialization aborted to prevent insecure key derivation."
            )
            raise
        try:
            kdf = PBKDF2HMAC(
                algorithm=hashes.SHA256(),
                length=32,
                salt=salt,
                iterations=480000,
            )
            key_material = master_key if isinstance(master_key, bytes) else master_key.encode("utf-8")
            derived_key = base64.urlsafe_b64encode(kdf.derive(key_material))
            self.fernet = Fernet(derived_key)
        except (TypeError, ValueError) as exc:
            logger.critical(
                "SECURITY: KDF key derivation failed during CredentialVault init: %s",
                exc,
            )
            raise RuntimeError("CredentialVault KDF initialization failed — vault is unusable") from exc
        self.db_path = db_path
        self._pool = _SQLitePool(db_path, max_size=pool_size)

    async def initialize(self) -> None:
        """Verifica que el schema de la bóveda exista. NO lo crea.

        F05 (D R2). El schema lo crea ``_create_connection`` dentro de
        ``async_bootstrap_lock``, con su commit — es el ÚNICO dueño de esa
        decisión, y toda conexión del pool pasa por ahí. Este método era un
        segundo emisor del mismo DDL, fuera de la exclusión: el defecto
        dominante del repo, *arreglar un hermano y no al otro*.

        El mandato pide reemplazarlo por *"una verificación de sólo lectura
        donde aplique"* y prohíbe tratar ``CREATE TABLE IF NOT EXISTS`` como
        equivalente a una consulta de verificación. ``_verificar_schema_vault``
        hace exactamente eso: lee ``sqlite_master`` y falla cerrado si la tabla
        no está, en vez de crear en silencio y declarar éxito.
        """
        try:
            async with self._pool.acquire() as conn:
                await _verificar_schema_vault(conn)
            logger.info("🔐 Bóveda de credenciales instanciada e inicializada (Zero Trust local SQLite).")
        except VaultStorageError:
            raise
        except aiosqlite.Error as exc:
            logger.error("Fallo al inicializar Bóveda Criptográfica: %s", exc)
            raise VaultStorageError("Vault storage initialization failed") from exc

    async def get_secret(self, service_name: str) -> str | None:
        """Retrieve and decrypt a stored secret.

        Returns:
            The plaintext secret, or ``None`` ONLY when no row exists for
            ``service_name`` (secret legitimately not configured).

        Raises:
            VaultStorageError: The underlying SQLite store failed
                (disk I/O, lock, schema). Caller should treat as transient
                operational fault; eligible for retry/alerting.
            SecurityViolationError: Ciphertext failed integrity check
                (possible tampering or key/salt mismatch). Caller MUST NOT
                swallow — this is a security incident.
        """
        svc_hash = hashlib.sha256(service_name.encode()).hexdigest()[:8]
        try:
            async with (
                self._pool.acquire() as conn,
                conn.execute(
                    "SELECT cipher_text FROM sky_vault WHERE service = ?",
                    (service_name,),
                ) as cursor,
            ):
                row = await cursor.fetchone()
                if not row:
                    return None  # Secreto legítimamente no configurado
                cipher_text = row[0].encode("utf-8")
                try:
                    plain_secret = self.fernet.decrypt(cipher_text).decode("utf-8")
                except InvalidToken as decrypt_exc:
                    logger.critical(
                        "SECURITY: Vault tampering detected for service_hash=%s. "
                        "Ciphertext integrity check failed — possible corruption or key mismatch.",
                        svc_hash,
                    )
                    raise SecurityViolationError("Vault integrity check failed — possible tampering") from decrypt_exc
                return plain_secret
        except (VaultStorageError, SecurityViolationError):
            raise
        except aiosqlite.Error as db_exc:
            logger.exception("RCA (Vault): Database error accessing service_hash=%s.", svc_hash)
            raise VaultStorageError(f"Vault storage read failed for service_hash={svc_hash}") from db_exc

    async def set_secret(self, service_name: str, plain_secret: str) -> bool:
        """Cifra en memoria y almacena en SQLite safely."""
        svc_hash = hashlib.sha256(service_name.encode()).hexdigest()[:8]
        try:
            cipher_text = self.fernet.encrypt(plain_secret.encode("utf-8")).decode("utf-8")
            async with self._pool.acquire() as conn:
                await conn.execute(
                    "INSERT OR REPLACE INTO sky_vault (service, cipher_text) VALUES (?, ?)",
                    (service_name, cipher_text),
                )
                await conn.commit()
            logger.info("🛡️ Secreto guardado exitosamente en bóveda (service_hash=%s).", svc_hash)
            return True
        except VaultStorageError:
            raise
        except aiosqlite.Error as exc:
            logger.exception("RCA (Vault): Error persistiendo secreto (service_hash=%s).", svc_hash)
            raise VaultStorageError(f"Vault storage write failed for service_hash={svc_hash}") from exc
        except (TypeError, ValueError) as exc:
            logger.exception("RCA (Vault): Error cifrando secreto (service_hash=%s).", svc_hash)
            raise VaultStorageError(f"Vault encryption write failed for service_hash={svc_hash}") from exc

    @property
    def shutdown_completo(self) -> bool:
        """¿El ÚLTIMO ``close()`` terminó con TODO cierre confirmado?

        §6 (D R5). ``CredentialVault.close()`` era un passthrough
        —``await self._pool.close()``— sin veredicto: el consumidor público (el
        teardown de la app, el manager) no podía distinguir "cerré todo" de
        "retorné con conexiones vivas", y el único sitio donde ese hecho existía
        era un atributo del pool privado. Publicarlo acá no cambia el retorno de
        ``close()`` —un cierre normal sigue siendo un retorno normal y una
        cancelación sigue propagándose—, que es lo que §6 exige.

        Arranca en ``False``: "todavía no se intentó" no es "se completó".
        """
        return self._pool.shutdown_completo

    async def close(self) -> None:
        """Cierra ordenadamente el pool de conexiones subyacente.

        El resultado se consulta en ``shutdown_completo``: un cierre que no pudo
        confirmar todos los cierres retorna igual, pero NO se informa como
        completo — presentarlo como éxito haría que el consumidor no reintente ni
        alerte mientras el worker non-daemon impide terminar el proceso.
        """
        await self._pool.close()
