"""REV-02 / Paquete D R2 — F02: garantías transaccionales del bootstrap de schema.

Contrato (mandato D R2 \u00a73). Dos defectos medidos por la auditoría:

1. ``DLQManager._ensure_schema``, rama con lifecycle::

       await conn.execute("BEGIN IMMEDIATE")
       try:
           await conn.execute(_CREATE_TABLE)
           await conn.execute(_CREATE_INDEX)
       except BaseException:
           with contextlib.suppress(Exception):
               await conn.rollback()
           raise
       await conn.commit()          # <-- FUERA del bloque protegido

   El ``commit()`` está fuera del ``try`` que protege el rollback. Si el commit
   falla, el ``except`` no corre, NO hay rollback y la transacci\u00f3n queda ABIERTA
   sobre la conexi\u00f3n compartida. El contragolpe de la auditor\u00eda inyect\u00f3 un fallo
   de commit y encontr\u00f3 exactamente eso.

2. ``DatabaseAgent`` reemplaz\u00f3 ``transaction()`` por BEGIN/rollback/commit
   manuales, perdiendo la finalizaci\u00f3n transaccional que ya exist\u00eda.

Lo que estos tests proh\u00edben expl\u00edcitamente
==============================================
" No declarar que un rollback ocurri\u00f3 s\u00f3lo porque se intent\u00f3."
El criterio no es "se llam\u00f3 a rollback()" sino que el estado transaccional haya
quedado cerrado y observable. Cada test mira ``in_transaction`` de la conexi\u00f3n
REAL, no el log, y distingue "rollback intentado" de "rollback efectivo"
haciendo fallar el rollback y exigiendo que ESO se note.
"""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
import sqlite3
import threading
from typing import Any

import aiosqlite
import pytest

from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager
from sky_claw.app.core.dlq_manager import DLQManager


def _resolver(_tipo: str) -> Any:
    return None


def _gestor(db: pathlib.Path, lifecycle: DatabaseLifecycleManager | None = None) -> DLQManager:
    return DLQManager(db, _resolver, lifecycle=lifecycle)


def _transaccion_abierta(conn: aiosqlite.Connection) -> bool:
    """``True`` si la conexión tiene una transacción ABIERTA en este momento.

    ``in_transaction`` es una propiedad sincrónica de ``sqlite3`` (y por lo
    tanto de ``aiosqlite``) que lee el estado REAL del handle, no un contador
    del wrapper: después de ``BEGIN`` es ``True`` hasta que un commit/rollback
    lo cierre. Es la única observación que distingue "rollback intentado" de
    "transacción efectivamente cerrada".
    """
    return bool(conn.in_transaction)


def _parchar_metodos_de_conexion(
    monkeypatch: pytest.MonkeyPatch,
    *,
    nombre: str,
    sustituto: Any,
) -> None:
    """Sustituye ``aiosqlite.Connection.<nombre>`` por ``sustituto``."""
    monkeypatch.setattr(aiosqlite.Connection, nombre, sustituto)


def _execute_que_falla_si(
    original: Any,
    debe_fallar: Any,
    mensaje: str,
    vistos: list[str] | None = None,
) -> Any:
    """Devuelve un reemplazo de ``Connection._execute`` que falla según el SQL.

    Se parchea ``_execute`` y NO ``execute`` a propósito.
    ``aiosqlite.Connection.execute`` es ``@contextmanager async def`` y su
    resultado se usa de TRES formas en el código de producción::

        await conn.execute(sql)                      # awaitable
        async with conn.execute(sql) as cursor: ...  # async CM
        conn.execute(sql)                            # sólo el ``Result``

    ``aiosqlite`` lo logra porque devuelve un objeto ``Result`` que implementa
    ambos protocolos. Un reemplazo plano de ``execute`` pierde uno de los dos y
    rompe el código con ``TypeError: object _GeneratorContextManager can't be
    used in 'await' expression`` (medido). ``_execute`` es un ``async def``
    normal que recibe el SQL y la función cruda, así que parchearlo conserva las
    tres formas y adema\u0301s ve TODOS los statements.
    """

    async def _execute_instrumentado(conn_self: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
        sql = args[0] if args and isinstance(args[0], str) else ""
        if vistos is not None:
            vistos.append(sql)
        if sql and debe_fallar(sql):
            raise sqlite3.OperationalError(mensaje)
        return await original(conn_self, fn, *args, **kwargs)

    return _execute_instrumentado


# ---------------------------------------------------------------------------
# F02-1 — FALLO DE COMMIT: la transacción NO puede quedar abierta
# ---------------------------------------------------------------------------


async def test_f02_1_fallo_de_commit_no_deja_transaccion_abierta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El commit falla ⇒ rollback efectivo ⇒ ``in_transaction`` es False.

    Es el defecto textual: con el ``commit()`` fuera del ``try``, el fallo de
    commit saltaba el rollback y dejaba la transacción viva sobre la conexión
    COMPARTIDA del lifecycle. El siguiente consumidor heredaba una transacción
    ajena a medio hacer.
    """
    db = tmp_path / "f02_commit.db"
    lifecycle = DatabaseLifecycleManager()
    original_commit = aiosqlite.Connection.commit

    async def commit_que_falla(conn_self: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: el commit no se pudo completar")

    _parchar_metodos_de_conexion(monkeypatch, nombre="commit", sustituto=commit_que_falla)

    gestor = _gestor(db, lifecycle)
    try:
        # B017 deliberado: NO se restringe a ``Exception`` a propósito. El
        # contrato es que el fallo de commit se propague salga como salga; un
        # ``except Exception`` dejaría escapar CancelledError y el test
        # pasaría sin haber observado nada.
        with pytest.raises(BaseException):  # noqa: B017
            await gestor._ensure_schema()

        # Se mira el estado REAL de la conexión compartida, no el log.
        conn = await lifecycle.get_connection(db)
        abierta = _transaccion_abierta(conn)
        assert not abierta, (
            "tras el fallo de commit la conexión compartida quedó con una transacción "
            "ABIERTA: el commit estaba fuera del bloque que protege el rollback"
        )
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "commit", original_commit)
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F02-2 — FALLO DE DDL: rollback efectivo, sin tabla a medio crear
# ---------------------------------------------------------------------------


async def test_f02_2_fallo_de_ddl_revierte_y_no_deja_transaccion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El DDL falla ⇒ no queda transacción abierta ni schema parcial."""
    db = tmp_path / "f02_ddl.db"
    lifecycle = DatabaseLifecycleManager()
    original_execute = aiosqlite.Connection._execute
    vistos: list[str] = []

    monkeypatch.setattr(
        aiosqlite.Connection,
        "_execute",
        _execute_que_falla_si(
            original_execute,
            lambda sql: "INDEX" in sql.upper(),
            "fallo inyectado: el índice no se pudo crear",
            vistos,
        ),
    )

    gestor = _gestor(db, lifecycle)
    try:
        # B017 deliberado: NO se restringe a ``Exception`` a propósito. El
        # contrato es que el fallo de commit se propague salga como salga; un
        # ``except Exception`` dejaría escapar CancelledError y el test
        # pasaría sin haber observado nada.
        with pytest.raises(BaseException):  # noqa: B017
            await gestor._ensure_schema()
        assert vistos, "no se ejecutó ningún statement: el test no mide nada"

        conn = await lifecycle.get_connection(db)
        abierta = _transaccion_abierta(conn)
        assert not abierta, "el fallo de DDL dejó la transacción abierta"

        # Y el DDL se revirtió: la tabla no debe existir.
        cursor = await conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='dead_letter_events'"
        )
        fila = await cursor.fetchone()
        await cursor.close()
        assert fila is not None and int(fila[0]) == 0, (
            "el DDL revirtió la transacción pero la tabla quedó creada: no hubo rollback efectivo"
        )
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "_execute", original_execute)
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F02-3 — "rollback intentado" NO es "rollback ocurrido"
# ---------------------------------------------------------------------------


async def test_f02_3_rollback_que_falla_no_se_reporta_como_exito(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si el DDL Y el rollback fallan, el fallo del rollback no puede tragarse.

    El código previo envolvía el rollback en ``contextlib.suppress(Exception)``:
    un rollback fallido desaparecía y el llamador creía que la transacción se
    había revertido. La transacción queda abierta y NADIE se entera.
    """
    db = tmp_path / "f02_rollback.db"
    lifecycle = DatabaseLifecycleManager()
    original_execute = aiosqlite.Connection._execute
    original_rollback = aiosqlite.Connection.rollback

    async def rollback_que_falla(conn_self: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: el rollback no se pudo completar")

    monkeypatch.setattr(
        aiosqlite.Connection,
        "_execute",
        _execute_que_falla_si(
            original_execute,
            lambda sql: "CREATE" in sql.upper(),
            "fallo inyectado en el DDL",
        ),
    )
    monkeypatch.setattr(aiosqlite.Connection, "rollback", rollback_que_falla)

    clave = str(db.resolve())
    gestor = _gestor(db, lifecycle)
    try:
        with pytest.raises(BaseException) as info:
            await gestor._ensure_schema()

        # El contrato es EXACTAMENTE "no declarar que un rollback ocurrió sólo
        # porque se intentó". Un rollback fallido deja la transacción sucia, así
        # que el fallo tiene que ser observable por alguna de las dos vías
        # legítimas: viaja en la excepción propagada, o el path queda
        # fail-closed. Aquí el cierre de la conexión SÍ se confirma
        # (`_rollback_after_failure` la invalida), así que la vía correcta es la
        # excepción: se exige que el mensaje del rollback NO se haya perdido.
        mensaje = str(info.value)
        cadena: list[str] = []
        actual: BaseException | None = info.value
        while actual is not None and len(cadena) < 10:
            cadena.append(f"{type(actual).__name__}: {actual}")
            actual = actual.__cause__ or actual.__context__
        huella = " | ".join(cadena)

        en_cuarentena = clave in lifecycle._quarantined_paths
        assert en_cuarentena or "rollback" in huella.lower() or "rollback" in mensaje.lower(), (
            "el rollback falló y su fallo NO aparece en la excepción propagada "
            f"({mensaje!r}) ni dejó el path fail-closed: se está tragando en "
            f"silencio. Cadena: {huella}"
        )
    finally:
        # Restaurar ANTES de cerrar: el teardown del lifecycle emite SQL, y estos
        # sustitutos lo interceptarían.
        monkeypatch.setattr(aiosqlite.Connection, "_execute", original_execute)
        monkeypatch.setattr(aiosqlite.Connection, "rollback", original_rollback)
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F02-4 — cancelación durante la finalización: no pierde la transacción
# ---------------------------------------------------------------------------


async def test_f02_4_cancelacion_durante_el_commit_no_deja_transaccion_abierta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelan mientras corre el commit: el estado transaccional queda cerrado."""
    db = tmp_path / "f02_cancel_commit.db"
    lifecycle = DatabaseLifecycleManager()
    original_commit = aiosqlite.Connection.commit
    commit_en_vuelo = asyncio.Event()

    async def commit_lento(conn_self: Any) -> Any:
        commit_en_vuelo.set()
        await asyncio.sleep(0.2)
        return await original_commit(conn_self)

    monkeypatch.setattr(aiosqlite.Connection, "commit", commit_lento)

    gestor = _gestor(db, lifecycle)
    tarea = asyncio.create_task(gestor._ensure_schema())
    try:
        await asyncio.wait_for(commit_en_vuelo.wait(), timeout=10.0)
        tarea.cancel()
        with contextlib.suppress(BaseException):
            await tarea

        # Completada o no la cancelación, el estado transaccional no puede
        # quedar abierto sobre la conexión compartida.
        conn = await lifecycle.get_connection(db)
        abierta = _transaccion_abierta(conn)
        assert not abierta, "la cancelación durante el commit dejó la transacción abierta"
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "commit", original_commit)
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F02-5 — sin lifecycle: la rama standalone también cierra limpio
# ---------------------------------------------------------------------------


async def test_f02_5_fallo_de_commit_sin_lifecycle_no_deja_transaccion_abierta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La rama ``_write_transaction`` (sin lifecycle) también revierte su commit fallido.

    Se espía ``rollback``: cuando el commit falla, el finalizador DEBE llamar a
    rollback antes de cerrar la conexión. Y se verifica que la transacción esté
    efectivamente cerrada en ese instante — ``in_transaction`` falso—, no sólo
    que se haya invocado el método.
    """
    db = tmp_path / "f02_sin_lifecycle.db"
    original_commit = aiosqlite.Connection.commit
    original_rollback = aiosqlite.Connection.rollback
    rollbacks: list[bool] = []

    async def commit_que_falla(conn_self: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: commit")

    async def rollback_observado(conn_self: Any) -> Any:
        resultado = await original_rollback(conn_self)
        # Estado REAL tras el rollback, medido en el momento en que ocurrió.
        rollbacks.append(_transaccion_abierta(conn_self))
        return resultado

    monkeypatch.setattr(aiosqlite.Connection, "commit", commit_que_falla)
    monkeypatch.setattr(aiosqlite.Connection, "rollback", rollback_observado)

    gestor = _gestor(db)
    try:
        # B017 deliberado: NO se restringe a ``Exception`` a propósito. El
        # contrato es que el fallo de commit se propague salga como salga; un
        # ``except Exception`` dejaría escapar CancelledError y el test
        # pasaría sin haber observado nada.
        with pytest.raises(BaseException):  # noqa: B017
            await gestor._ensure_schema()
        assert rollbacks, (
            "el commit falló en la rama standalone y NUNCA se llamó a rollback: "
            "la transacción quedó abierta hasta el cierre"
        )
        assert not any(rollbacks), "se llamó a rollback pero la transacción seguía abierta después: no se revirtió nada"
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "commit", original_commit)
        monkeypatch.setattr(aiosqlite.Connection, "rollback", original_rollback)


# ===========================================================================
# F01 (D R3) — CANCELACIÓN DURANTE ``BEGIN IMMEDIATE``
# ===========================================================================
#
# DEFECTO MEDIDO POR LA AUDITORÍA INDEPENDIENTE (D R2 → D R3):
#
#     async with self.bootstrap_operation(db_path) as conn:
#         await conn.execute("BEGIN IMMEDIATE")   # <-- FUERA del try
#         try:
#             yield conn
#         except BaseException as error:
#             await self._rollback_after_failure(...)
#
# El ``BEGIN`` estaba fuera del alcance protegido con este razonamiento: "si
# falla, no hay transacción que revertir". Es cierto para un FALLO y FALSO para
# una CANCELACIÓN: ``await`` puede ser cancelado DESPUÉS de que SQLite ya abrió
# la transacción. Medido por la auditoría con SQLite real y ejecución diferida:
#
#     exclusión liberada: True
#     transacción abierta: True
#     rollbacks: 0
#
# La conexión es COMPARTIDA y sigue en el registro, así que no se descarta: se
# publica al siguiente consumidor con una transacción residual y la exclusión
# ya suelta. Es peor que el defecto de Journal, donde la conexión se descarta.
#
# ``journal.py::_ejecutar_migraciones_en_transaccion_propia`` ya resolvía esto
# con ``completar(conn.execute("BEGIN IMMEDIATE"))``: el hermano del lifecycle
# quedó sin arreglar. Estos tests cierran esa asimetría.
#
# POR QUÉ COMPUERTAS Y NO ``sleep``
# ---------------------------------
# El escenario tiene que ser determinista: se instrumenta ``_execute`` para
# bloquear el ``BEGIN`` en una compuerta, se cancela el llamador mientras está
# bloqueado y recién entonces se libera. No hay ninguna ventana temporal que
# pueda ganar o perder la carrera, así que no hay tolerancia que ensanchar.


class _Compuerta:
    """Estado observable de una corrida con el ``BEGIN`` retenido."""

    def __init__(self) -> None:
        self.entrado = asyncio.Event()
        self.liberar = asyncio.Event()
        self.vistos: list[str] = []
        self.rollbacks = 0
        self.begin_enviado = False
        # Señal de que el trabajo ENCOLADO llegó a ejecutarse en el hilo worker.
        # Es un threading.Event porque el worker corre en otro hilo.
        self.trabajo_ejecutado = threading.Event()
        # Estado transaccional medido EN EL INSTANTE en que el BEGIN se aplicó,
        # dentro del propio trabajo encolado. Es la prueba de que el escenario
        # abrió una transacción de verdad, y no se puede inferir después: una
        # vez que la corrección revierte, el estado ya es limpio.
        self.transaccion_tras_begin: bool | None = None
        self.original_execute: Any = None
        self.activo = True


def _instrumentar_begin(
    monkeypatch: pytest.MonkeyPatch,
    compuerta: _Compuerta,
    *,
    modo: str,
) -> None:
    """Retiene el ``BEGIN IMMEDIATE`` para que la cancelación sea determinista.

    ``modo="diferida"`` — **modelo FIEL de aiosqlite 0.22.1**. Su ``_execute``
    hace, en este orden::

        function = partial(fn, *args, **kwargs)
        future = loop.create_future()
        self._tx.put_nowait((future, function))   # <-- ENCOLA
        return await future                       # <-- punto de cancelación

    y su hilo worker hace::

        future, function = tx.get()
        result = function()                       # <-- EJECUTA, pase lo que pase
        if future: ... call_soon_threadsafe(set_result, future, result)

    Es decir: el trabajo se encola ANTES del punto donde la cancelación puede
    alcanzar al llamador, y el worker lo ejecuta igual. Esta instrumentación
    replica EXACTAMENTE ese encolado sobre la cola REAL de la conexión, con un
    ``future`` real, y sólo intercala una compuerta entre el ``put_nowait`` y el
    ``await future``. No es un modelo inventado: es la ventana que el diseño de
    aiosqlite ya tiene, hecha observable.

    ``modo="despues"`` — el statement YA se ejecutó (transacción abierta) y la
    compuerta retiene el retorno: la cancelación llega con el ``await`` en vuelo
    pero con el trabajo confirmado por SQLite.

    ``modo="antes_falla"`` — el statement falla al liberarse: prueba simultánea
    del fallo real y de la cancelación (contrato 7).
    """
    original = aiosqlite.Connection._execute
    compuerta.original_execute = original

    async def _execute_instrumentado(conn_self: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
        sql = args[0] if args and isinstance(args[0], str) else ""
        if sql:
            compuerta.vistos.append(sql)
        es_begin = bool(sql) and sql.strip().upper().startswith("BEGIN")
        if es_begin and compuerta.activo:
            compuerta.begin_enviado = True
            if modo == "diferida":
                # Réplica del encolado real de aiosqlite.
                def _trabajo() -> Any:
                    try:
                        resultado = fn(*args, **kwargs)
                        # Estado REAL inmediatamente después del BEGIN, medido
                        # antes de que nadie pueda revertirlo. Se corre en el
                        # hilo worker, que es el dueño del handle sqlite3.
                        compuerta.transaccion_tras_begin = bool(conn_self.in_transaction)
                        return resultado
                    finally:
                        compuerta.trabajo_ejecutado.set()

                future = asyncio.get_running_loop().create_future()
                conn_self._tx.put_nowait((future, _trabajo))
                compuerta.entrado.set()
                await compuerta.liberar.wait()
                return await future
            if modo == "antes_falla":
                compuerta.entrado.set()
                await compuerta.liberar.wait()
                raise sqlite3.OperationalError("fallo inyectado: BEGIN")
            # modo="despues"
            resultado = await original(conn_self, fn, *args, **kwargs)
            compuerta.entrado.set()
            await compuerta.liberar.wait()
            return resultado
        return await original(conn_self, fn, *args, **kwargs)

    monkeypatch.setattr(aiosqlite.Connection, "_execute", _execute_instrumentado)


def _desactivar_instrumentacion(monkeypatch: pytest.MonkeyPatch, compuerta: _Compuerta) -> None:
    """Restaura ``_execute``: el escenario ya ocurrió y no debe repetirse."""
    compuerta.activo = False
    if compuerta.original_execute is not None:
        monkeypatch.setattr(aiosqlite.Connection, "_execute", compuerta.original_execute)


def _contar_rollbacks(monkeypatch: pytest.MonkeyPatch, compuerta: _Compuerta) -> None:
    """Cuenta ``rollback()`` invocados. Cuenta el INTENTO, no el efecto."""
    original = aiosqlite.Connection.rollback

    async def _rollback_observado(conn_self: Any) -> Any:
        compuerta.rollbacks += 1
        return await original(conn_self)

    monkeypatch.setattr(aiosqlite.Connection, "rollback", _rollback_observado)


async def _esperar_cancelada(tarea: asyncio.Task[Any]) -> None:
    """Espera la tarea exigiendo que termine CANCELADA, con techo anti-cuelgue."""
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(tarea, timeout=20.0)
    assert tarea.cancelled(), "la cancelación se convirtió en otro desenlace"


async def _afirmar_conexion_utilizable(db: pathlib.Path, lifecycle: DatabaseLifecycleManager) -> None:
    """La conexión compartida NO puede quedar con transacción residual."""
    conn = await lifecycle.get_connection(db)
    assert not _transaccion_abierta(conn), (
        "se publicó una conexión COMPARTIDA con transacción residual: "
        "el siguiente consumidor heredaría una transacción que no abrió"
    )
    cursor = await conn.execute("SELECT 1")
    try:
        assert tuple(await cursor.fetchone()) == (1,)
    finally:
        await cursor.close()


# ---------------------------------------------------------------------------
# F01-1 — cancelación ANTES de enviar el BEGIN: no hay transacción que revertir
# ---------------------------------------------------------------------------


async def test_f01_1_cancelacion_antes_de_enviar_begin_no_abre_transaccion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 1: si el BEGIN nunca se envió, no se abre ni se revierte nada.

    Se retiene la ADQUISICIÓN del bootstrap (no el statement): la cancelación
    llega con el boundary todavía sin llegar al ``BEGIN``. El contrato es que
    no se emita el statement y que no se intente revertir una transacción que
    nunca existió — "rollback intentado" no es "rollback ocurrido", pero acá
    tampoco debe haber intento.
    """
    from sky_claw.app.core import db_lifecycle as dl

    db = tmp_path / "f01_1.db"
    lifecycle = DatabaseLifecycleManager()
    compuerta = _Compuerta()
    original_lock = dl.async_bootstrap_lock

    @contextlib.asynccontextmanager
    async def _bootstrap_retenido(_key: Any, timeout: float | None = None) -> Any:
        compuerta.entrado.set()
        await compuerta.liberar.wait()
        yield

    try:
        await lifecycle.get_connection(db)
        _contar_rollbacks(monkeypatch, compuerta)
        _instrumentar_begin(monkeypatch, compuerta, modo="antes")
        monkeypatch.setattr(dl, "async_bootstrap_lock", _bootstrap_retenido)

        async def _cuerpo() -> None:
            async with lifecycle.transactional_bootstrap(db) as conn:
                await conn.execute("SELECT 1")

        tarea = asyncio.create_task(_cuerpo())
        await asyncio.wait_for(compuerta.entrado.wait(), timeout=20.0)
        tarea.cancel()
        compuerta.liberar.set()
        await _esperar_cancelada(tarea)

        assert not compuerta.begin_enviado, f"el BEGIN se emitió pese a la cancelación previa: {compuerta.vistos}"
        assert compuerta.rollbacks == 0, (
            "se intentó revertir una transacción que nunca se abrió (rollback indiscriminado sobre estado ajeno)"
        )
        await _afirmar_conexion_utilizable(db, lifecycle)
    finally:
        monkeypatch.setattr(dl, "async_bootstrap_lock", original_lock)
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-2 — cancelación con el BEGIN ENCOLADO y pendiente de completar
# ---------------------------------------------------------------------------


async def test_f01_2_cancelacion_con_begin_encolado_no_deja_transaccion_abierta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 2 + 6: el BEGIN estaba encolado; al completarse, se revierte.

    Este es el caso que la auditoría midió: ``rollbacks: 0`` con la transacción
    abierta sobre la conexión compartida.
    """
    db = tmp_path / "f01_2.db"
    lifecycle = DatabaseLifecycleManager()
    compuerta = _Compuerta()

    try:
        await lifecycle.get_connection(db)
        _contar_rollbacks(monkeypatch, compuerta)
        _instrumentar_begin(monkeypatch, compuerta, modo="diferida")

        async def _cuerpo() -> None:
            async with lifecycle.transactional_bootstrap(db) as conn:
                await conn.execute("SELECT 1")

        tarea = asyncio.create_task(_cuerpo())
        await asyncio.wait_for(compuerta.entrado.wait(), timeout=20.0)
        tarea.cancel()
        compuerta.liberar.set()
        await _esperar_cancelada(tarea)

        assert compuerta.begin_enviado, "el escenario no llegó a emitir el BEGIN"
        # El trabajo estaba ENCOLADO antes de la cancelación: el worker lo
        # ejecuta igual. Se espera esa ejecución para observar el estado REAL,
        # no el que dejó la cancelación del await.
        assert await asyncio.to_thread(compuerta.trabajo_ejecutado.wait, 20.0), (
            "el BEGIN encolado nunca se ejecutó: el escenario no reprodujo la ventana"
        )
        assert compuerta.transaccion_tras_begin is True, (
            "el BEGIN encolado se ejecutó y NO abrió transacción: el escenario no "
            "reproduce el estado que la auditoría midió"
        )
        assert compuerta.rollbacks >= 1, (
            "la cancelación durante el BEGIN no revirtió: la transacción quedó "
            "abierta sobre la conexión COMPARTIDA (defecto medido por la auditoría)"
        )
        await _afirmar_conexion_utilizable(db, lifecycle)
    finally:
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-3 — el BEGIN YA completó cuando llega la cancelación
# ---------------------------------------------------------------------------


async def test_f01_3_begin_completado_y_cancelacion_posterior_revierte(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 3: transacción DEFINITIVAMENTE abierta, llamador cancelado."""
    db = tmp_path / "f01_3.db"
    lifecycle = DatabaseLifecycleManager()
    compuerta = _Compuerta()

    try:
        await lifecycle.get_connection(db)
        _contar_rollbacks(monkeypatch, compuerta)
        _instrumentar_begin(monkeypatch, compuerta, modo="despues")

        async def _cuerpo() -> None:
            async with lifecycle.transactional_bootstrap(db) as conn:
                await conn.execute("SELECT 1")

        tarea = asyncio.create_task(_cuerpo())
        await asyncio.wait_for(compuerta.entrado.wait(), timeout=20.0)
        # En este punto el BEGIN ya se ejecutó: la transacción está ABIERTA.
        conn = await lifecycle.get_connection(db)
        assert _transaccion_abierta(conn), "el escenario no abrió la transacción antes de cancelar"
        tarea.cancel()
        compuerta.liberar.set()
        await _esperar_cancelada(tarea)

        assert compuerta.rollbacks >= 1, "no se revirtió una transacción que estaba abierta de verdad"
        await _afirmar_conexion_utilizable(db, lifecycle)
    finally:
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-4 — FALLO REAL del BEGIN, sin transacción abierta
# ---------------------------------------------------------------------------


async def test_f01_4_fallo_real_de_begin_no_revierte_ni_cuarentena(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 4 + 8: el BEGIN falla ⇒ SQLite no abrió transacción ⇒ no se revierte.

    Revertir acá sería el error simétrico al defecto: un ``rollback`` sobre una
    conexión sin transacción devuelve "cannot rollback - no transaction is
    active", que el mecanismo interpretaría como rollback NO confirmado y
    cuarentenaría una conexión sana.
    """
    db = tmp_path / "f01_4.db"
    lifecycle = DatabaseLifecycleManager()
    compuerta = _Compuerta()

    try:
        await lifecycle.get_connection(db)
        _contar_rollbacks(monkeypatch, compuerta)
        _instrumentar_begin(monkeypatch, compuerta, modo="antes_falla")
        compuerta.liberar.set()

        with pytest.raises(sqlite3.OperationalError, match="fallo inyectado: BEGIN"):
            async with lifecycle.transactional_bootstrap(db) as conn:
                await conn.execute("SELECT 1")

        assert compuerta.rollbacks == 0, "se revirtió pese a que el BEGIN falló: no había transacción que revertir"
        # La conexión sigue siendo sana: el fallo del BEGIN no la condena.
        await _afirmar_conexion_utilizable(db, lifecycle)
        # Y el boundary vuelve a servir para un trabajo nuevo. Se desactiva la
        # instrumentación ANTES: el escenario ya ocurrió y el contrato que se
        # mide ahora es que un fallo de BEGIN no deja el boundary inservible.
        _desactivar_instrumentacion(monkeypatch, compuerta)
        async with lifecycle.transactional_bootstrap(db) as conn:
            await conn.execute("CREATE TABLE IF NOT EXISTS f01_4 (id INTEGER)")
    finally:
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-5 — cancelación REPETIDA durante la finalización
# ---------------------------------------------------------------------------


async def test_f01_5_cancelacion_repetida_durante_la_finalizacion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 5: dos ``cancel()`` no abortan la reversión a mitad de camino.

    ``asyncio.shield`` sólo absorbe la primera cancelación; la política del
    lifecycle (``_await_db_operation``) insiste hasta que la operación interna
    termina. Si la reversión quedara a medias, la transacción seguiría abierta.
    """
    db = tmp_path / "f01_5.db"
    lifecycle = DatabaseLifecycleManager()
    compuerta = _Compuerta()

    try:
        await lifecycle.get_connection(db)
        _contar_rollbacks(monkeypatch, compuerta)
        _instrumentar_begin(monkeypatch, compuerta, modo="diferida")

        async def _cuerpo() -> None:
            async with lifecycle.transactional_bootstrap(db) as conn:
                await conn.execute("SELECT 1")

        tarea = asyncio.create_task(_cuerpo())
        await asyncio.wait_for(compuerta.entrado.wait(), timeout=20.0)
        tarea.cancel()
        await asyncio.sleep(0)
        tarea.cancel()
        compuerta.liberar.set()
        await _esperar_cancelada(tarea)

        assert await asyncio.to_thread(compuerta.trabajo_ejecutado.wait, 20.0)
        assert compuerta.rollbacks >= 1, "la cancelación repetida abortó la reversión"
        await _afirmar_conexion_utilizable(db, lifecycle)
    finally:
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-6 — ninguna conexión compartida se publica con transacción residual
# ---------------------------------------------------------------------------


async def test_f01_6_ningun_path_del_registro_queda_con_transaccion_residual(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 6, medido sobre TODO el registro, no sobre el path del test.

    Un arreglo que sólo cubriera el caso feliz dejaría residuales en los otros
    paths abiertos por el mismo manager. Se censa el registro completo.
    """
    db_a = tmp_path / "f01_6_a.db"
    db_b = tmp_path / "f01_6_b.db"
    lifecycle = DatabaseLifecycleManager()
    compuerta = _Compuerta()

    try:
        await lifecycle.get_connection(db_a)
        await lifecycle.get_connection(db_b)
        _contar_rollbacks(monkeypatch, compuerta)
        _instrumentar_begin(monkeypatch, compuerta, modo="diferida")

        async def _cuerpo() -> None:
            async with lifecycle.transactional_bootstrap(db_a) as conn:
                await conn.execute("SELECT 1")

        tarea = asyncio.create_task(_cuerpo())
        await asyncio.wait_for(compuerta.entrado.wait(), timeout=20.0)
        tarea.cancel()
        compuerta.liberar.set()
        await _esperar_cancelada(tarea)
        assert await asyncio.to_thread(compuerta.trabajo_ejecutado.wait, 20.0)

        residuales = {
            ruta: bool(conn.in_transaction)
            for ruta, conn in lifecycle._connections.items()
            if bool(conn.in_transaction)
        }
        assert not residuales, f"paths con transacción residual publicada: {residuales}"
        assert lifecycle.managed_paths, "el manager perdió el ownership de todas sus conexiones"
    finally:
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-7 — identidad de la cancelación y cadena causal
# ---------------------------------------------------------------------------


async def test_f01_7_cancelacion_y_fallo_de_begin_conservan_identidad_y_causa(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 7: cancelación externa + fallo del BEGIN, sin perder ninguno.

    El llamador pidió cancelar Y el BEGIN falló. Descartar la cancelación
    convierte una cancelación en un error; descartar el error deja un fallo de
    SQLite invisible. Se exige: la excepción ES una cancelación y su causa es
    el error de SQLite.
    """
    db = tmp_path / "f01_7.db"
    lifecycle = DatabaseLifecycleManager()
    compuerta = _Compuerta()

    try:
        await lifecycle.get_connection(db)
        _contar_rollbacks(monkeypatch, compuerta)
        _instrumentar_begin(monkeypatch, compuerta, modo="antes_falla")

        # La excepción se captura DENTRO de la corrutina, antes de que la
        # maquinaria de ``Task`` la reescriba: cuando una tarea se cancela con
        # ``task.cancel()``, ``await tarea`` levanta un CancelledError NUEVO y
        # pierde ``__cause__``. Medir la cadena desde afuera sería medir el
        # artefacto del harness, no el contrato del código.
        capturada: list[BaseException] = []

        async def _cuerpo() -> None:
            try:
                async with lifecycle.transactional_bootstrap(db) as conn:
                    await conn.execute("SELECT 1")
            except BaseException as error:  # noqa: BLE001 - se re-lanza
                capturada.append(error)
                raise

        tarea = asyncio.create_task(_cuerpo())
        await asyncio.wait_for(compuerta.entrado.wait(), timeout=20.0)
        tarea.cancel()
        compuerta.liberar.set()
        await _esperar_cancelada(tarea)

        assert capturada, "la corrutina no observó ninguna excepción"
        error_observado = capturada[0]
        assert isinstance(error_observado, asyncio.CancelledError), (
            f"la cancelación se convirtió en otro desenlace: {error_observado!r}"
        )
        assert isinstance(error_observado.__cause__, sqlite3.OperationalError), (
            f"se perdió la cadena causal: __cause__={error_observado.__cause__!r}"
        )
        assert "fallo inyectado: BEGIN" in str(error_observado.__cause__)
        await _afirmar_conexion_utilizable(db, lifecycle)
    finally:
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-8 — no revertir una transacción AJENA
# ---------------------------------------------------------------------------


async def test_f01_8_transaccion_preexistente_no_se_revierte_ni_se_adopta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 8: una transacción que el boundary NO abrió no se toca.

    Se abre una transacción sobre la conexión compartida —simulando el residuo
    de otro dueño o de un defecto previo— y se entra al boundary. El contrato
    prohíbe revertirla "por las dudas": eso destruiría trabajo ajeno y borraría
    la evidencia del defecto anterior. Se falla cerrado y se deja el estado
    como estaba, para que el dueño lo resuelva.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseTransactionAlreadyOpenError

    db = tmp_path / "f01_8.db"
    lifecycle = DatabaseLifecycleManager()
    compuerta = _Compuerta()

    try:
        conn = await lifecycle.get_connection(db)
        _contar_rollbacks(monkeypatch, compuerta)
        await conn.execute("BEGIN IMMEDIATE")
        assert _transaccion_abierta(conn), "el escenario no abrió la transacción ajena"

        with pytest.raises(DatabaseTransactionAlreadyOpenError):
            async with lifecycle.transactional_bootstrap(db) as _conn:
                pass

        assert compuerta.rollbacks == 0, (
            "se revirtió una transacción que el boundary no abrió: rollback indiscriminado sobre estado ajeno"
        )
        assert _transaccion_abierta(conn), "la transacción ajena desapareció: el estado se limpió en vez de reportarse"
    finally:
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ===========================================================================
# F01 — CONSUMIDORES DEL BOUNDARY: DLQ y DatabaseAgent
# ===========================================================================
#
# §1 exige verificar los consumidores del boundary, no sólo el boundary. Un
# arreglo que sólo cubriera el caso directo dejaría a los consumidores con la
# conducta previa: es la clase de defecto dominante del repo ("arreglar un
# hermano y no al otro"). Los dos consumidores productivos del boundary son
# ``DLQManager._ensure_schema`` y ``DatabaseAgent._init_db_con_lock``; el
# tercero, ``OperationJournal.open``, se cubre en su propio archivo.


async def test_f01_9_consumidor_dlq_cancelado_en_begin_no_deja_residuo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``DLQManager._ensure_schema`` cancelado durante el BEGIN.

    Contrato: la conexión compartida no queda con transacción residual y el
    schema NO se marca como asegurado, así que un reintento lo crea de verdad.
    """
    db = tmp_path / "f01_9.db"
    lifecycle = DatabaseLifecycleManager()
    gestor = _gestor(db, lifecycle)
    compuerta = _Compuerta()

    try:
        await lifecycle.get_connection(db)
        _contar_rollbacks(monkeypatch, compuerta)
        _instrumentar_begin(monkeypatch, compuerta, modo="diferida")

        tarea = asyncio.create_task(gestor._ensure_schema())
        await asyncio.wait_for(compuerta.entrado.wait(), timeout=20.0)
        tarea.cancel()
        compuerta.liberar.set()
        await _esperar_cancelada(tarea)
        assert await asyncio.to_thread(compuerta.trabajo_ejecutado.wait, 20.0)
        assert compuerta.transaccion_tras_begin is True, (
            "el escenario no abrió la transacción en el BEGIN del consumidor"
        )

        assert not gestor._schema_ensured, (
            "el DLQ marcó el schema como asegurado pese a que la cancelación "
            "interrumpió el bootstrap: el reintento no volvería a intentarlo"
        )
        conn = await lifecycle.get_connection(db)
        assert not _transaccion_abierta(conn), (
            "el consumidor DLQ dejó una transacción residual en la conexión compartida"
        )

        # Reintento real: el schema se crea y queda usable.
        _desactivar_instrumentacion(monkeypatch, compuerta)
        await gestor._ensure_schema()
        assert gestor._schema_ensured
        cursor = await conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='dead_letter_events'")
        try:
            assert await cursor.fetchone() is not None, "el schema no se creó en el reintento"
        finally:
            await cursor.close()
    finally:
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


async def test_f01_10_consumidor_database_agent_cancelado_en_begin_no_deja_residuo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``DatabaseAgent.init_db`` cancelado durante el BEGIN.

    Contrato: ninguna conexión del lifecycle retenido queda con transacción
    residual, y el agente no se declara inicializado.
    """
    from sky_claw.app.core.database import DatabaseAgent

    db = tmp_path / "f01_10.db"
    agente = DatabaseAgent(str(db))
    compuerta = _Compuerta()

    try:
        _contar_rollbacks(monkeypatch, compuerta)
        _instrumentar_begin(monkeypatch, compuerta, modo="diferida")

        tarea = asyncio.create_task(agente.init_db())
        await asyncio.wait_for(compuerta.entrado.wait(), timeout=20.0)
        tarea.cancel()
        compuerta.liberar.set()
        await _esperar_cancelada(tarea)
        assert await asyncio.to_thread(compuerta.trabajo_ejecutado.wait, 20.0)
        assert compuerta.transaccion_tras_begin is True, (
            "el escenario no abrió la transacción en el BEGIN del DatabaseAgent"
        )

        assert not agente._initialized, "el agente se declaró inicializado tras la cancelación"
        conexiones = dict(agente._lifecycle._connections) if agente._lifecycle else {}
        residuales = {ruta: True for ruta, conn in conexiones.items() if bool(conn.in_transaction)}
        assert not residuales, f"el DatabaseAgent dejó transacciones residuales: {residuales}"
    finally:
        with contextlib.suppress(BaseException):
            await agente.close()
