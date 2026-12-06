"""REV-02/D — integración de la familia SQLite completa.

Qué se prueba acá y por qué así
===============================

El Paquete C integró ``async_bootstrap_lock`` en los caminos standalone de
``DistributedLockManager.initialize()`` y ``OperationJournal.open()``. El Paquete
D cierra lo que quedó pendiente: el cierre de la conexión propia cuando el
bootstrap falla (D0.1), la integración de los hermanos restantes (D2) y el
invariante global (D3).

D0.1 — el defecto que este archivo ataca primero
------------------------------------------------
``locks.py`` cerraba la conexión propia en el ``except`` que envuelve al
``async with`` de la exclusión. Para cuando ese ``except`` corre, el contexto YA
SALIÓ y la exclusión YA SE LIBERÓ: queda una ventana en la que otro proceso
puede adquirir el lock y empezar su propio bootstrap mientras esta instancia
todavía tiene el archivo abierto — exactamente la carrera que la exclusión
existe para impedir. El mismo defecto que C-R1-02 cerró en ``journal.py``.

La regla que se exige acá, y que el código debe cumplir:

* **Fallo INTERNO** (WAL, DDL, cancelación durante el bootstrap): el cierre de
  la conexión propia se COMPLETA antes de liberar la exclusión.
* **Fallo al SALIR del contexto** (la liberación misma falla): el cierre ocurre
  después —ya no hay nada que proteger— y la conexión NO se publica.
* **Fallo de la LIMPIEZA**: no se reporta como cierre exitoso. La excepción
  primaria sigue gobernando, pero el fallo queda observable (nota + log).

Instrumentación: por qué trazas ORDENADAS
-----------------------------------------
Un contador suelto no distingue "se cerró antes de liberar" de "se cerró
después": hace falta el ORDEN. Se usa un contador global compartido por todas
las trazas del test y ``id(conn)`` como rótulo estable, porque
``time.monotonic()`` en Windows tiene granularidad de ~15 ms y desordena
eventos que ocurrieron en microsegundos.

Se instrumenta ``aiosqlite.Connection.close`` —la conexión FÍSICA— y no el
método del consumidor: un consumidor que nunca llame a ``close()`` parecería
limpio. Y se distinguen ``close`` (iniciado) de ``close_fin`` (completado): un
cierre que arranca y no termina deja el descriptor abierto igual.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import pathlib
import sqlite3
import threading
import time
from typing import Any

import aiosqlite
import pytest

from sky_claw.app.core import bootstrap_lock as bl
from sky_claw.app.db import locks as locks_mod
from sky_claw.app.db.locks import (
    DistributedLockManager,
)

#: Orden GLOBAL de eventos: compartido por todas las trazas del mismo test.
_ORDEN_GLOBAL = itertools.count()


def _siguiente_orden() -> int:
    return next(_ORDEN_GLOBAL)


class Traza:
    """Traza ordenada de eventos de SQLite y del mecanismo de exclusión."""

    def __init__(self) -> None:
        self.eventos: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._rotulos: dict[int, str] = {}
        #: Conexiones abiertas por el código bajo prueba, para que el test pueda
        #: hacer limpieza de ARNÉS cuando el cierre productivo falla a propósito.
        self.conexiones: list[Any] = []
        self.close_original: Any = None

    def rotulo(self, conn: object) -> str:
        clave = id(conn)
        with self._lock:
            if clave not in self._rotulos:
                self._rotulos[clave] = f"conn#{len(self._rotulos) + 1}"
            return self._rotulos[clave]

    def registrar(self, evento: str, **datos: Any) -> None:
        with self._lock:
            self.eventos.append({"seq": _siguiente_orden(), "evento": evento, "t": time.monotonic(), **datos})

    def nombres(self) -> list[str]:
        return [e["evento"] for e in self.eventos]

    def primero(self, nombre: str) -> int | None:
        for e in self.eventos:
            if e["evento"] == nombre:
                return e["seq"]
        return None

    def contar(self, nombre: str) -> int:
        return sum(1 for e in self.eventos if e["evento"] == nombre)

    def profundidad_maxima_de_exclusion(self) -> int:
        """Máxima cantidad de exclusiones de bootstrap SIMULTÁNEAS.

        Una adquisición anidada sobre el mismo recurso es un deadlock del
        ``threading.Lock`` intraproceso del mecanismo (no es reentrante): este
        número tiene que quedarse en 1. Se calcula sobre ``seq``, no sobre ``t``.
        """
        profundidad = 0
        maxima = 0
        for evento in sorted(self.eventos, key=lambda e: e["seq"]):
            if evento["evento"] == "lock:adquirido":
                profundidad += 1
                maxima = max(maxima, profundidad)
            elif evento["evento"] == "lock:liberado":
                profundidad -= 1
        return maxima

    def ventanas_de_exclusion(self) -> list[tuple[int, int]]:
        """Intervalos ``(adquirido_seq, liberado_seq)`` en orden de aparición."""
        abiertas: list[int] = []
        ventanas: list[tuple[int, int]] = []
        for evento in sorted(self.eventos, key=lambda e: e["seq"]):
            if evento["evento"] == "lock:adquirido":
                abiertas.append(evento["seq"])
            elif evento["evento"] == "lock:liberado" and abiertas:
                ventanas.append((abiertas.pop(0), evento["seq"]))
        return ventanas


@pytest.fixture
def traza(monkeypatch: pytest.MonkeyPatch) -> Traza:
    """Instrumenta la conexión FÍSICA y el observador del mecanismo."""
    t = Traza()
    original_close = aiosqlite.Connection.close
    original_connect = aiosqlite.connect
    # El observador previo NO se captura: ``monkeypatch.setattr`` restaura el
    # atributo original al desmontar la fixture, así que una copia manual sería
    # un campo sólo-escrito (decoración) sin nadie que la lea.

    def connect_instrumentado(*args: Any, **kwargs: Any) -> Any:
        conn = original_connect(*args, **kwargs)
        # El rótulo se asigna al objeto ``Connection`` (el resultado de
        # ``aiosqlite.connect`` puede ser el propio objeto o un contexto
        # diferido —ver ``_ConexionDiferida``—): se rotula lo que el producto
        # devuelve, que es lo que el llamador va a usar como conexión.
        t.registrar("connect", destino=str(args[0]) if args else "", rotulo=t.rotulo(conn))
        t.conexiones.append(conn)
        return conn

    async def close_instrumentado(self: Any) -> Any:
        t.registrar("close", conn=t.rotulo(self))
        try:
            resultado = await original_close(self)
        except BaseException as exc:
            t.registrar("close_error", conn=t.rotulo(self), error=type(exc).__name__)
            raise
        t.registrar("close_fin", conn=t.rotulo(self))
        return resultado

    def observador(nombre: str, meta: dict[str, Any]) -> None:
        # El mecanismo emite nombres crudos (``adquirido``, ``liberado``…); se
        # prefijan para que la traza distinga los eventos del lock de los de SQLite.
        t.registrar(f"lock:{nombre}", **meta)

    original_executescript = aiosqlite.Connection.executescript

    async def executescript_instrumentado(self: Any, sql: Any, *a: Any, **k: Any) -> Any:
        t.registrar("ddl_inicio", conn=t.rotulo(self))
        try:
            resultado = await original_executescript(self, sql, *a, **k)
        except BaseException as exc:
            t.registrar("ddl_error", conn=t.rotulo(self), error=type(exc).__name__)
            raise
        t.registrar("ddl_fin", conn=t.rotulo(self))
        return resultado

    # NOTA: ``aiosqlite.Connection.execute`` NO es una corrutina —devuelve un
    # ``Result`` que es awaitable Y context manager—, así que NO se instrumenta:
    # envolverlo con ``async def`` rompe ``async with conn.execute(...)``. El DDL
    # emitido con ``execute`` (DLQ) se verifica con marcas alrededor de la
    # llamada, no con un evento por sentencia.
    monkeypatch.setattr(aiosqlite, "connect", connect_instrumentado)
    monkeypatch.setattr(aiosqlite.Connection, "close", close_instrumentado)
    monkeypatch.setattr(aiosqlite.Connection, "executescript", executescript_instrumentado)
    monkeypatch.setattr(bl, "_observador", observador)
    t.close_original = original_close
    return t


def _db(tmp_path: pathlib.Path) -> pathlib.Path:
    return tmp_path / "locks.db"


def _tablas(db: pathlib.Path) -> set[str]:
    conn = sqlite3.connect(db)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# D0.1 — fallo INTERNO: el cierre se completa ANTES de liberar la exclusión
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("punto", ["wal", "ddl"])
async def test_d0_1_fallo_interno_cierra_antes_de_liberar(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch, punto: str
) -> None:
    """WAL o DDL fallan con la exclusión TOMADA: el descriptor se cierra ahí mismo.

    Si el cierre ocurriera después de ``lock:liberado``, otro proceso podría
    adquirir la exclusión y bootstrapear la misma base mientras esta instancia
    todavía tiene el archivo abierto.
    """
    db = _db(tmp_path)

    if punto == "wal":

        async def falla_wal(*_a: Any, **_k: Any) -> None:
            raise sqlite3.OperationalError("fallo inyectado en WAL")

        monkeypatch.setattr(locks_mod, "convertir_a_wal", falla_wal)
    else:
        original = aiosqlite.Connection.executescript

        async def falla_ddl(self: Any, sql: Any, *a: Any, **k: Any) -> Any:
            raise sqlite3.OperationalError("fallo inyectado en DDL")

        monkeypatch.setattr(aiosqlite.Connection, "executescript", falla_ddl)
        del original

    manager = DistributedLockManager(db)
    with pytest.raises((sqlite3.OperationalError, Exception)):
        await manager.initialize()

    cierre = traza.primero("close_fin")
    liberado = traza.primero("lock:liberado")
    assert cierre is not None, f"[{punto}] no se cerró la conexión propia: {traza.nombres()}"
    assert liberado is not None, f"[{punto}] no se liberó la exclusión: {traza.nombres()}"
    assert cierre < liberado, f"[{punto}] la conexión se cerró DESPUÉS de liberar la exclusión: {traza.nombres()}"
    # Y no se publicó nada.
    assert manager._conn is None, f"[{punto}] quedó publicada una conexión fallida"
    assert manager._owns_conn is False, f"[{punto}] ownership inconsistente tras el fallo"


async def test_d0_1_fallo_interno_no_publica_y_permite_reintento_real(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tras el fallo, el reintento ejecuta un bootstrap REAL (no un no-op)."""
    db = _db(tmp_path)
    original_wal = locks_mod.convertir_a_wal
    fallos = {"n": 1}

    async def falla_una_vez(conn: Any, **kwargs: Any) -> None:
        if fallos["n"] > 0:
            fallos["n"] -= 1
            raise sqlite3.OperationalError("fallo inyectado en WAL")
        await original_wal(conn, **kwargs)

    monkeypatch.setattr(locks_mod, "convertir_a_wal", falla_una_vez)
    manager = DistributedLockManager(db)
    # Se afirma el TIPO que el mecanismo PROPAGA, medido en
    # ``locks.py:434-452``: el ``except`` interno cierra la conexión y hace
    # ``raise`` del ORIGINAL, así que el fallo llega como
    # ``sqlite3.OperationalError`` — no envuelto en ``LockBootstrapError``
    # (esa clase cubre el fallo de ADQUISICIÓN de la exclusión, otro camino).
    # ``pytest.raises(Exception)`` aceptaría también un ``AttributeError`` por
    # un typo y el test pasaría sin haber ejercitado la salida fallida.
    with pytest.raises(sqlite3.OperationalError):
        await manager.initialize()
    assert manager._conn is None

    await manager.initialize()
    try:
        assert manager._conn is not None, "el reintento no publicó la conexión"
        assert manager._owns_conn is True
        assert "resource_locks" in _tablas(db), "el reintento no ejecutó el DDL"
        assert traza.contar("connect") == 2, f"aperturas: {traza.contar('connect')}"
    finally:
        await manager.close()


# ---------------------------------------------------------------------------
# D0.1 — cancelación
# ---------------------------------------------------------------------------


async def test_d0_1_cancelacion_durante_bootstrap_cierra_antes_de_liberar(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelación con la exclusión tomada: se cierra y se libera, en ese orden."""
    db = _db(tmp_path)

    async def cancela(*_a: Any, **_k: Any) -> None:
        raise asyncio.CancelledError("cancelación inyectada durante el bootstrap")

    monkeypatch.setattr(locks_mod, "convertir_a_wal", cancela)
    manager = DistributedLockManager(db)
    with pytest.raises(asyncio.CancelledError):
        await manager.initialize()

    cierre = traza.primero("close_fin")
    liberado = traza.primero("lock:liberado")
    assert cierre is not None and liberado is not None, traza.nombres()
    assert cierre < liberado, f"cierre posterior a la liberación: {traza.nombres()}"
    assert manager._conn is None


async def test_d0_1_cancelacion_durante_limpieza_termina_el_cierre(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si cancelan MIENTRAS se cierra, el cierre igual se completa antes de liberar.

    Un cierre interrumpido deja el descriptor abierto: es indistinguible de no
    haber cerrado. Por eso la cancelación del llamador no puede abortarlo.
    """
    db = _db(tmp_path)

    async def falla_wal(*_a: Any, **_k: Any) -> None:
        raise sqlite3.OperationalError("fallo inyectado en WAL")

    monkeypatch.setattr(locks_mod, "convertir_a_wal", falla_wal)

    empezo = asyncio.Event()

    # ``traza`` ya parcheó ``close``; se envuelve SU versión para conservar la
    # traza y además hacerlo lento, de modo que la cancelación caiga EN VUELO.
    traza_close = aiosqlite.Connection.close

    async def close_lento_con_traza(self: Any) -> Any:
        empezo.set()
        await asyncio.sleep(0.15)
        return await traza_close(self)

    monkeypatch.setattr(aiosqlite.Connection, "close", close_lento_con_traza)

    manager = DistributedLockManager(db)
    tarea = asyncio.ensure_future(manager.initialize())
    await asyncio.wait_for(empezo.wait(), timeout=10.0)
    tarea.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await tarea

    assert traza.contar("close_fin") == 1, f"el cierre no se completó: {traza.nombres()}"
    cierre = traza.primero("close_fin")
    liberado = traza.primero("lock:liberado")
    assert cierre is not None and liberado is not None, traza.nombres()
    assert cierre < liberado, f"la exclusión se liberó con el cierre a medias: {traza.nombres()}"
    assert manager._conn is None


# ---------------------------------------------------------------------------
# D0.1 — fallo al SALIR del contexto y fallo de la limpieza
# ---------------------------------------------------------------------------


class _SalidaQueFalla:
    """Envuelve el contexto real y falla al SALIR (no al entrar)."""

    def __init__(self, interno: Any) -> None:
        self._interno = interno

    async def __aenter__(self) -> Any:
        return await self._interno.__aenter__()

    async def __aexit__(self, *exc: Any) -> Any:
        await self._interno.__aexit__(*exc)
        raise OSError("fallo inyectado al salir de la exclusión de bootstrap")


async def test_d0_1_fallo_al_salir_cierra_despues_y_no_publica(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si falla la LIBERACIÓN, el cierre ocurre después y la conexión no se publica.

    No hay nada que proteger: la exclusión ya se soltó (o se intentó). Lo que no
    puede pasar es publicar una conexión cuyo bootstrap no terminó de forma
    satisfactoria.
    """
    db = _db(tmp_path)
    real = locks_mod.async_bootstrap_lock

    def envuelto(destino: Any, **kwargs: Any) -> Any:
        return _SalidaQueFalla(real(destino, **kwargs))

    monkeypatch.setattr(locks_mod, "async_bootstrap_lock", envuelto)
    manager = DistributedLockManager(db)
    with pytest.raises(OSError):
        await manager.initialize()

    assert traza.contar("close_fin") == 1, f"no se cerró la conexión propia: {traza.nombres()}"
    liberado = traza.primero("lock:liberado")
    cierre = traza.primero("close_fin")
    assert liberado is not None, f"la exclusión no se liberó: {traza.nombres()}"
    assert cierre is not None and liberado < cierre, (
        f"en el fallo de SALIDA el cierre va después de la liberación: {traza.nombres()}"
    )
    assert manager._conn is None
    assert manager._owns_conn is False


async def test_d0_1_fallo_de_limpieza_no_se_reporta_como_cierre_exitoso(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si el cierre falla, la excepción primaria gobierna pero el fallo es observable.

    Declarar éxito de limpieza sin haber cerrado es exactamente el falso verde
    que este contrato prohíbe: la conexión seguiría abierta y nadie lo sabría.
    """
    db = _db(tmp_path)

    async def falla_wal(*_a: Any, **_k: Any) -> None:
        raise sqlite3.OperationalError("primaria: fallo en WAL")

    monkeypatch.setattr(locks_mod, "convertir_a_wal", falla_wal)

    async def close_que_falla(self: Any) -> Any:
        traza.registrar("close", conn=traza.rotulo(self))
        raise OSError("secundaria: el cierre falló")

    monkeypatch.setattr(aiosqlite.Connection, "close", close_que_falla)

    manager = DistributedLockManager(db)
    with pytest.raises(sqlite3.OperationalError) as info:
        await manager.initialize()

    # La PRIMARIA gobierna: el fallo de limpieza no la reemplaza.
    assert "primaria" in str(info.value), f"la excepción primaria se perdió: {info.value!r}"
    # Y el fallo de limpieza quedó observable, no silenciado como éxito.
    notas = getattr(info.value, "__notes__", [])
    assert any("cierre" in n.lower() for n in notas), (
        f"el fallo de limpieza se ocultó: notas={notas}, traza={traza.nombres()}"
    )
    assert manager._conn is None

    # Limpieza de ARNÉS —no cuenta como cierre productivo—: el cierre del
    # consumidor falló a propósito y la conexión quedó abierta. Sin cerrarla, el
    # worker de aiosqlite sobrevive y el guard de lifecycle tumba la sesión (con
    # razón: es el contrato de "ningún worker non-daemon abandonado").
    for conn in traza.conexiones:
        with contextlib.suppress(BaseException):
            await traza.close_original(conn)


# ---------------------------------------------------------------------------
# D0.1 — la rama con lifecycle NO se toca
# ---------------------------------------------------------------------------


async def test_d0_1_no_cierra_conexion_propiedad_del_lifecycle(tmp_path: pathlib.Path, traza: Traza) -> None:
    """Con lifecycle inyectado, la conexión es del manager externo: no se cierra."""
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = _db(tmp_path)
    lifecycle = DatabaseLifecycleManager()
    manager = DistributedLockManager(db, lifecycle=lifecycle)
    await manager.initialize()
    try:
        assert manager._conn is not None
        assert manager._owns_conn is False, "el manager reclamó ownership de una conexión ajena"
        assert traza.contar("close_fin") == 0, f"cerró una conexión del lifecycle: {traza.nombres()}"
        async with lifecycle.operation(db) as conn:
            cursor = await conn.execute("SELECT 1")
            try:
                assert tuple(await cursor.fetchone()) == (1,)
            finally:
                await cursor.close()
    finally:
        await manager.close()
        await lifecycle.shutdown_all()


# ===========================================================================
# D1 — DatabaseLifecycleManager: el bootstrap de un path corre bajo exclusión
# ===========================================================================
#
# El manager abre cada base en ``_init_single``: ``aiosqlite.connect`` →
# ``PRAGMA busy_timeout`` → ``convertir_a_wal`` → pragmas → registro. La
# conversión a WAL cambia el modo de journal del ARCHIVO, así que dos PROCESOS
# que inicialicen la misma base a la vez compiten por estado a nivel de archivo:
# el perdedor puede quedar con ``SQLITE_READONLY`` o con el WAL a medio convertir.
# El ``_init_lock`` del manager es un ``asyncio.Lock``: serializa dentro de este
# intérprete y no dice nada sobre otro proceso.
#
# El orden que se exige, y que NO se puede invertir:
#
#     transition → path (write lock) → init_lock → bootstrap
#
# ``operation()``/``init_all()`` ya toman el path ANTES de llegar a
# ``_init_single``, así que el bootstrap es el eslabón más interno. Invertirlo
# (bootstrap → path) crearía un ciclo con cualquier consumidor que sostenga el
# path y espere el bootstrap.


async def test_d1_init_single_toma_la_exclusion_antes_de_connect(tmp_path: pathlib.Path, traza: Traza) -> None:
    """``_init_single`` adquiere ANTES de ``aiosqlite.connect`` y libera al final."""
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "lifecycle.db"
    lifecycle = DatabaseLifecycleManager()
    try:
        await asyncio.wait_for(lifecycle.get_connection(db), timeout=20.0)
        adquirido = traza.primero("lock:adquirido")
        conectado = traza.primero("connect")
        liberado = traza.primero("lock:liberado")
        assert adquirido is not None, f"no se tomó la exclusión: {traza.nombres()}"
        assert conectado is not None and liberado is not None, traza.nombres()
        assert adquirido < conectado, f"connect ocurrió ANTES de la exclusión: {traza.nombres()}"
        assert conectado < liberado, f"la exclusión se liberó durante el bootstrap: {traza.nombres()}"
    finally:
        await lifecycle.shutdown_all()


async def test_d1_la_conversion_a_wal_corre_dentro_de_la_exclusion(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La ventana crítica (``convertir_a_wal``) está DENTRO de la exclusión.

    No alcanza con que el lock se tome en algún momento de la apertura: la
    conversión de journal mode es lo que corrompe el archivo si dos procesos la
    hacen a la vez.
    """
    from sky_claw.app.core import db_lifecycle as dl

    db = tmp_path / "lifecycle.db"
    original = dl.convertir_a_wal

    async def wal_instrumentado(conn: Any, **kwargs: Any) -> None:
        traza.registrar("wal_inicio")
        try:
            await original(conn, **kwargs)
        finally:
            traza.registrar("wal_fin")

    monkeypatch.setattr(dl, "convertir_a_wal", wal_instrumentado)
    lifecycle = dl.DatabaseLifecycleManager()
    try:
        await asyncio.wait_for(lifecycle.get_connection(db), timeout=20.0)
        adquirido = traza.primero("lock:adquirido")
        wal_ini = traza.primero("wal_inicio")
        wal_fin = traza.primero("wal_fin")
        liberado = traza.primero("lock:liberado")
        assert None not in (adquirido, wal_ini, wal_fin, liberado), traza.nombres()
        assert adquirido < wal_ini, f"WAL empezó antes de la exclusión: {traza.nombres()}"
        assert wal_fin < liberado, f"la exclusión se soltó durante la conversión: {traza.nombres()}"
    finally:
        await lifecycle.shutdown_all()


async def test_d1_sin_adquisicion_anidada(tmp_path: pathlib.Path, traza: Traza) -> None:
    """Nunca hay dos exclusiones de bootstrap vivas a la vez.

    ``async_bootstrap_lock`` usa un ``threading.Lock`` intraproceso que NO es
    reentrante: una adquisición anidada sobre el mismo recurso no espera, se
    cuelga. La profundidad tiene que quedarse en 1 en todos los caminos.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    lifecycle = DatabaseLifecycleManager()
    try:
        for nombre in ("a.db", "b.db", "a.db"):
            db = tmp_path / nombre
            await asyncio.wait_for(lifecycle.get_connection(db), timeout=20.0)
            async with lifecycle.operation(db) as conn:
                cursor = await conn.execute("SELECT 1")
                try:
                    await cursor.fetchone()
                finally:
                    await cursor.close()
        assert traza.profundidad_maxima_de_exclusion() == 1, f"adquisición anidada del bootstrap: {traza.nombres()}"
    finally:
        await lifecycle.shutdown_all()


async def test_d1_bootstrap_operation_protege_el_ddl_del_consumidor(tmp_path: pathlib.Path, traza: Traza) -> None:
    """El DDL de un consumidor delegado corre bajo la MISMA exclusión.

    ``operation()`` protege la conexión compartida, pero su lock es por proceso:
    el DDL de un consumidor (crear el schema de Locks, de Journal, del registry…)
    seguía compitiendo cross-process. El dueño del boundary es el lifecycle.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "consumidor.db"
    lifecycle = DatabaseLifecycleManager()
    try:
        async with lifecycle.bootstrap_operation(db) as conn:
            await conn.executescript("CREATE TABLE IF NOT EXISTS consumidor (x INTEGER)")
        adquirido = traza.primero("lock:adquirido")
        ddl_ini = traza.primero("ddl_inicio")
        ddl_fin = traza.primero("ddl_fin")
        assert None not in (adquirido, ddl_ini, ddl_fin), traza.nombres()
        # El DDL tiene que caer dentro de ALGUNA ventana de exclusión. No se exige
        # que sea la PRIMERA: en la primera apertura ``_init_single`` toma y
        # suelta su propia exclusión, y el boundary del consumidor toma la suya
        # después (secuencial, no anidada). Exigir "la primera" sería exigir
        # exactamente el anidamiento que el contrato prohíbe.
        ventanas = traza.ventanas_de_exclusion()
        dentro = [v for v in ventanas if v[0] < ddl_ini and ddl_fin < v[1]]
        assert dentro, f"el DDL corrió fuera de toda exclusión: ventanas={ventanas}, {traza.nombres()}"
        assert traza.profundidad_maxima_de_exclusion() == 1, traza.nombres()
        assert "consumidor" in _tablas(db)
    finally:
        await lifecycle.shutdown_all()


async def test_d1_shutdown_concurrente_espera_al_ddl(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un ``shutdown_all()`` concurrente no cierra la conexión debajo del DDL.

    Es el contrato que ``operation()`` ya cumplía para las operaciones normales:
    el boundary de bootstrap tiene que heredarlo.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "shutdown.db"
    lifecycle = DatabaseLifecycleManager()
    original = aiosqlite.Connection.executescript
    entro = asyncio.Event()

    async def ddl_lento(self: Any, sql: Any, *a: Any, **k: Any) -> Any:
        entro.set()
        await asyncio.sleep(0.15)
        return await original(self, sql, *a, **k)

    monkeypatch.setattr(aiosqlite.Connection, "executescript", ddl_lento)
    try:
        await lifecycle.get_connection(db)

        async def consumidor() -> None:
            async with lifecycle.bootstrap_operation(db) as conn:
                await conn.executescript("CREATE TABLE IF NOT EXISTS t (x INTEGER)")

        tarea = asyncio.ensure_future(consumidor())
        await asyncio.wait_for(entro.wait(), timeout=10.0)
        cierre = asyncio.ensure_future(lifecycle.shutdown_all())
        # El shutdown NO debe completarse mientras el DDL está en vuelo.
        await asyncio.sleep(0.02)
        assert not cierre.done(), "shutdown_all() terminó con el DDL en vuelo"
        await asyncio.wait_for(tarea, timeout=10.0)
        await asyncio.wait_for(cierre, timeout=10.0)
        assert "t" in _tablas(db), "el DDL no llegó a persistir"
    finally:
        await lifecycle.shutdown_all()


async def test_d1_ningun_camino_se_cuelga_con_deadline_externo(tmp_path: pathlib.Path, traza: Traza) -> None:
    """Todos los caminos instrumentados terminan dentro de un plazo externo.

    Un deadlock por inversión de locks no falla: cuelga. El deadline es lo que
    lo convierte en un fallo visible en vez de un timeout de CI.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "deadline.db"
    lifecycle = DatabaseLifecycleManager()

    async def caminos() -> None:
        await lifecycle.init_all()
        await lifecycle.get_connection(db)
        async with lifecycle.operation(db) as conn:
            await conn.execute("SELECT 1")
        async with lifecycle.bootstrap_operation(db) as conn:
            await conn.executescript("CREATE TABLE IF NOT EXISTS d (x INTEGER)")
        async with lifecycle.transaction(db):
            pass
        await lifecycle.shutdown_all()
        await lifecycle.init_all()

    try:
        await asyncio.wait_for(caminos(), timeout=30.0)
        assert traza.profundidad_maxima_de_exclusion() == 1, traza.nombres()
    finally:
        await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# D2 — el DDL de cada HERMANO corre bajo la exclusión cross-process
# ---------------------------------------------------------------------------


def _todo_ddl_bajo_una_ventana(traza: Traza) -> None:
    """Exige que CADA ``executescript`` caiga dentro de una ventana de exclusión.

    No se exige que sea la PRIMERA ventana: en la primera apertura
    ``_init_single`` toma y suelta la suya, y el boundary del consumidor toma la
    suya después (secuencial, no anidada). Exigir "la primera" sería exigir el
    anidamiento que el contrato prohíbe.
    """
    ventanas = traza.ventanas_de_exclusion()
    inicios = [e["seq"] for e in traza.eventos if e["evento"] == "ddl_inicio"]
    fines = [e["seq"] for e in traza.eventos if e["evento"] == "ddl_fin"]
    assert inicios, f"no se ejecutó ningún DDL: {traza.nombres()}"
    assert len(inicios) == len(fines), f"DDL sin cierre: {traza.nombres()}"
    for inicio, fin in zip(inicios, fines, strict=True):
        dentro = [v for v in ventanas if v[0] < inicio and fin < v[1]]
        assert dentro, (
            f"un DDL corrió FUERA de toda exclusión: ventanas={ventanas}, "
            f"ddl=({inicio},{fin}), eventos={traza.nombres()}"
        )
    assert traza.profundidad_maxima_de_exclusion() == 1, (
        f"adquisición anidada (deadlock del lock intraproceso): {traza.nombres()}"
    )


async def test_d2_router_protege_su_ddl(tmp_path: pathlib.Path, traza: Traza) -> None:
    """``LLMRouter.open()`` emitía su schema con sólo el lock del path."""
    from sky_claw.app.agent.router import LLMRouter
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    lifecycle = DatabaseLifecycleManager()
    try:
        router = LLMRouter(
            provider=object(),
            db_path=str(tmp_path / "hist.db"),
            registry_db=str(tmp_path / "mod_registry.db"),
            lifecycle=lifecycle,
        )
        await router.open()
        _todo_ddl_bajo_una_ventana(traza)
    finally:
        await lifecycle.shutdown_all()


async def test_d2_async_registry_protege_su_ddl(tmp_path: pathlib.Path, traza: Traza) -> None:
    """``AsyncModRegistry._abrir`` emitía el schema con ``operation()``."""
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager
    from sky_claw.app.db.async_registry import AsyncModRegistry

    lifecycle = DatabaseLifecycleManager()
    try:
        reg = AsyncModRegistry(tmp_path / "reg.db", lifecycle=lifecycle)
        await reg.open()
        _todo_ddl_bajo_una_ventana(traza)
    finally:
        await lifecycle.shutdown_all()


async def test_d2_dlq_protege_su_schema(tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch) -> None:
    """``DLQManager._ensure_schema`` creaba la tabla bajo ``transaction()``.

    El schema de la DLQ se emite con ``execute`` (no ``executescript``), así que
    no se puede anclar a un evento de DDL. Se prueban dos cosas:

    1. una ventana de exclusión se abre y se cierra DENTRO del schema;
    2. DISCRIMINANTE: con la conexión ya abierta (para que ``_init_single`` no
       intervenga), si el bootstrap no se puede adquirir el schema NO se crea.
       Antes de D2 la DLQ sólo usaba ``transaction()``: forzar el fallo del
       bootstrap no la afectaba y la tabla se creaba igual.
    """
    from sky_claw.app.core import db_lifecycle as dl_mod
    from sky_claw.app.core.bootstrap_lock import BootstrapLockError
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager
    from sky_claw.app.core.dlq_manager import DLQManager

    lifecycle = DatabaseLifecycleManager()
    try:
        dlq = DLQManager(tmp_path / "dlq.db", lambda _n: None, lifecycle=lifecycle)
        traza.registrar("marca_inicio")
        await dlq._ensure_schema()
        traza.registrar("marca_fin")
        inicio = traza.primero("marca_inicio")
        fin = traza.primero("marca_fin")
        assert None not in (inicio, fin), traza.nombres()
        ventanas = traza.ventanas_de_exclusion()
        assert [v for v in ventanas if inicio < v[0] and v[1] < fin], (
            f"el schema de la DLQ no tuvo ventana propia: {ventanas}, {traza.nombres()}"
        )
        assert traza.profundidad_maxima_de_exclusion() == 1, traza.nombres()

        # Discriminante: la conexión ya está abierta ⇒ el único que puede fallar
        # es la adquisición del boundary del schema.
        otra_db = tmp_path / "dlq_sin_bootstrap.db"
        otra = DLQManager(otra_db, lambda _n: None, lifecycle=lifecycle)
        await lifecycle.get_connection(otra_db)

        def falla(*_a: Any, **_k: Any) -> Any:
            raise BootstrapLockError("forzado por el test")

        monkeypatch.setattr(dl_mod, "async_bootstrap_lock", falla)
        with pytest.raises(BootstrapLockError):
            await otra._ensure_schema()
        assert not otra._schema_ensured, "el schema se marcó como creado pese al fallo del bootstrap"
    finally:
        await lifecycle.shutdown_all()


async def test_d2_mod_registry_protege_su_apertura(tmp_path: pathlib.Path, traza: Traza) -> None:
    """``ModRegistry.open`` no tiene lifecycle: la exclusión va directa y se suelta.

    Se verifica además que la exclusión NO se sostiene durante la vida de la
    conexión: tras ``open()`` no queda ninguna ventana abierta.
    """
    from sky_claw.app.db.registry import ModRegistry

    reg = ModRegistry(tmp_path / "mods.db")
    try:
        await reg.open()
        _todo_ddl_bajo_una_ventana(traza)
        abiertas = len(traza.ventanas_de_exclusion())
        assert traza.contar("lock:adquirido") == abiertas, f"la exclusión quedó TOMADA tras open(): {traza.nombres()}"
    finally:
        await reg.close()


async def test_d2_vault_protege_la_conversion_wal(tmp_path: pathlib.Path, traza: Traza) -> None:
    """``_SQLitePool._create_connection`` convertía a WAL sin exclusión.

    La exclusión cubre SÓLO la conversión: no se sostiene durante la vida de la
    conexión ni durante las operaciones normales del pool.
    """
    from sky_claw.app.security.credential_vault import _SQLitePool

    pool = _SQLitePool(str(tmp_path / "vault.db"))
    conn = await pool._create_connection()
    try:
        assert traza.contar("lock:adquirido") >= 1, traza.nombres()
        assert traza.contar("lock:adquirido") == len(traza.ventanas_de_exclusion()), (
            f"la exclusión quedó TOMADA tras crear la conexión: {traza.nombres()}"
        )
        assert traza.profundidad_maxima_de_exclusion() == 1, traza.nombres()
    finally:
        await conn.close()


async def test_d2_locks_lifecycle_protege_su_ddl(tmp_path: pathlib.Path, traza: Traza) -> None:
    """La rama LIFECYCLE de ``DistributedLockManager.initialize`` usaba ``operation()``."""
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    lifecycle = DatabaseLifecycleManager()
    try:
        manager = DistributedLockManager(tmp_path / "locks.db", lifecycle=lifecycle)
        await manager.initialize()
        _todo_ddl_bajo_una_ventana(traza)
    finally:
        await lifecycle.shutdown_all()


async def test_d2_journal_lifecycle_protege_su_ddl(tmp_path: pathlib.Path, traza: Traza) -> None:
    """La rama LIFECYCLE de ``OperationJournal.open`` tenía el boundary en ``nullcontext``."""
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager
    from sky_claw.app.db.journal import OperationJournal

    lifecycle = DatabaseLifecycleManager()
    try:
        journal = OperationJournal(tmp_path / "journal.db", lifecycle=lifecycle)
        await journal.open()
        _todo_ddl_bajo_una_ventana(traza)
    finally:
        await lifecycle.shutdown_all()


# ===========================================================================
# D-R1-01 — salida FALLIDA del contexto de exclusión: qué se publica
# ===========================================================================
#
# El punto ciego que R1 encontró
# ------------------------------
# Todos los sitios integrados publicaban la conexión como ÚLTIMO statement del
# cuerpo del ``async with`` de la exclusión::
#
#     async with <boundary> as conn:
#         await conn.executescript(SCHEMA)
#         self._conn = conn          # ← publicación como última línea
#
# Ese orden mezcla dos cosas que el contrato separa:
#
#   (a) "el DDL se confirmó" — propiedad del CUERPO, y el único hecho que
#       autoriza a publicar;
#   (b) "la exclusión se liberó bien" — propiedad de la SALIDA.
#
# ``async_bootstrap_lock`` puede lanzar DESDE SU ``finally`` cuando la
# liberación falla y no hay excepción primaria (``posee=True`` + error de
# ``_desbloquear``). En ese caso la publicación ya ocurrió: el consumidor queda
# con ``self._conn`` seteado y ``initialize()``/``open()`` LANZA. El llamador
# concluye "no abrí nada", pero el reintento entra por el early-return
# (``if self._conn is not None: return``) y devuelve como si hubiera abierto:
# la base SÍ quedó publicada, con lo que el cierre que el llamador cree deber
# nunca se dispara desde su expectativa. El estado y la excepción se contradicen.
#
# Lo que NO es un defecto (se exige conservarlo)
# ----------------------------------------------
# En el fallo de SALIDA *con* primaria (el cuerpo falló y ADEMÁS falló la
# limpieza), la primaria manda por R1-02: la conexión se cierra y NO se
# publica. Cerrar y no publicar ahí es correcto, y los tests D0.1 de arriba ya
# lo fijan. Cambiar la publicación de sitio no puede degradar ese camino: la
# conexión cerrada nunca queda publicada en ninguno de los dos regímenes.
#
# Por qué el discriminante es "el estado publicado", no "la excepción"
# -------------------------------------------------------------------
# En los dos órdenes la excepción que sale es la MISMA (la primaria, o el
# ``BootstrapLockError`` de liberación). Lo único que cambia es si el objeto
# queda publicado y utilizable. Por eso cada caso verifica, después del fallo:
#
#   1. el estado publicado (``_conn``/``_owns_conn``) — el hecho observable;
#   2. que un reintento NO sea un no-op mentiroso;
#   3. que el cierre posterior no toque conexiones ajenas;
#   4. cuarentena y shutdown concurrentes intactos.


class _SalidaQueFallaGestor:
    """Gestor que delega en el real y falla al SALIR, igual que el del D0.1.

    Existe como gestor (no como ``asynccontextmanager``) para reutilizar el
    mismo objeto en varios sitios: ``async_bootstrap_lock`` es un
    ``@asynccontextmanager``, así que cada llamada devuelve un gestor nuevo.
    """

    def __init__(self, interno: Any, fallo: BaseException) -> None:
        self._interno = interno
        self._fallo = fallo

    async def __aenter__(self) -> Any:
        return await self._interno.__aenter__()

    async def __aexit__(self, *exc: Any) -> Any:
        await self._interno.__aexit__(*exc)
        raise self._fallo


def _boundary_real(lifecycle: Any) -> Any:
    """Boundary de bootstrap REAL, ligado a *lifecycle*, inmune al parche posterior.

    Se resuelve desde la CLASE. Leerlo como atributo de instancia después de
    ``monkeypatch.setattr(lifecycle, ...)`` devolvería el gestor que falla, y el
    reintento "real" sería el mismo fallo: el test pasaría por la razón
    equivocada.
    """
    return type(lifecycle).bootstrap_operation.__get__(lifecycle)


def _conexion_utilizable(manager: Any) -> bool:
    """¿La conexión publicada (si existe) sirve para hablar con la base?"""
    conn = getattr(manager, "_conn", None)
    return conn is not None


async def _cerrar_arnes(traza: Traza) -> None:
    """Cierra lo que el productivo dejó abierto a propósito.

    Cuenta como cierre de ARNÉS: los casos que fuerzan un fallo de liberación
    publican una conexión viva a propósito, y sin cerrarla el worker de
    aiosqlite sobrevive y tumba el guard de "ningún worker non-daemon".
    """
    for conn in traza.conexiones:
        with contextlib.suppress(BaseException):
            await traza.close_original(conn)


def _fallo_de_liberacion() -> BaseException:
    return OSError("fallo inyectado al LIBERAR la exclusión")


# ---------------------------------------------------------------------------
# D-R1-01 — DistributedLockManager.initialize, rama lifecycle
# ---------------------------------------------------------------------------


async def test_d_r1_01_locks_lifecycle_salida_fallida_no_publica(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Liberación fallida ⇒ excepción Y ninguna conexión publicada.

    El contrato que la corrección establece, en una sola dirección
    ==============================================================
    ``async_bootstrap_lock`` puede lanzar desde su ``finally``. Cuando eso
    ocurre, la publicación NO ocurrió y no puede haber ocurrido: el boundary
    es un ``asynccontextmanager``, y una excepción en su ``__aexit__`` hace
    salir el ``async with`` CON esa excepción — el statement que la sigue en el
    flujo normal nunca corre.

    El defecto que R1 señaló no se veía en el estado final (la conexión queda
    publicada y utilizable, el schema está en disco), sino en la CONTRADICCIÓN
    con la que el llamador queda: ``initialize()`` lanza, y sin embargo la base
    quedó abierta y publicada. Un llamador que capture la excepción y reintente
    ``close()`` deja la conexión abierta para siempre, porque nunca supo que
    había algo que cerrar.

    Por eso la aserción es una sola y directa: si lanzó, ``_conn`` es ``None``.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "locks_salida.db"
    lifecycle = DatabaseLifecycleManager()
    real = _boundary_real(lifecycle)

    def boundary(destino: Any) -> Any:
        return _SalidaQueFallaGestor(real(destino), _fallo_de_liberacion())

    monkeypatch.setattr(lifecycle, "bootstrap_operation", boundary)

    manager = DistributedLockManager(db, lifecycle=lifecycle)
    try:
        with pytest.raises(OSError) as info:
            await manager.initialize()
        assert "LIBERAR" in str(info.value), f"se esperaba la excepción de liberación: {info.value!r}"

        assert manager._conn is None, (
            "initialize() lanzó y aun así la conexión quedó PUBLICADA: el llamador no "
            f"tiene forma de saber que debe cerrarla — {traza.nombres()}"
        )
        assert manager._owns_conn is False, "ownership sin decidir tras una salida fallida"
        assert traza.contar("close_fin") == 0, f"cerró una conexión que es propiedad del lifecycle: {traza.nombres()}"

        # El DDL sí se confirmó: un reintento con el boundary real NO vuelve a
        # emitirlo (la base ya tiene el schema). Es lo que distingue "no
        # publicar por la salida" de "el bootstrap no se completó".
        assert "resource_locks" in _tablas(db), "el DDL no llegó a persistir"

        monkeypatch.setattr(lifecycle, "bootstrap_operation", real)
        await manager.initialize()
        assert manager._conn is not None, "el reintento no publicó la conexión"
        assert manager._owns_conn is False, "reclamó ownership de una conexión del lifecycle"
    finally:
        await _cerrar_arnes(traza)
        await manager.close()
        await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# D-R1-01 — LLMRouter.open, rama lifecycle
# ---------------------------------------------------------------------------


async def test_d_r1_01_router_lifecycle_salida_fallida_no_publica(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``LLMRouter.open``: liberación fallida ⇒ excepción Y nada publicado.

    El defecto original era peor acá que en ``locks.py``: ``_owns_conn`` se
    asignaba ANTES del bloque y ``_conn`` como última línea del cuerpo. Una
    salida fallida dejaba la conexión publicada con ``_owns_conn`` ya en
    ``False`` — correcto por casualidad — pero ``open()`` lanzando. El llamador
    sólo ve la excepción; ``close()``, si llega a correr, no tocaría la conexión
    (cree que es del lifecycle) y la del lifecycle quedaría abierta hasta el
    shutdown. El contrato: si lanzó, no hay nada publicado.
    """
    from sky_claw.app.agent.router import LLMRouter
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "hist_salida.db"
    lifecycle = DatabaseLifecycleManager()
    real = _boundary_real(lifecycle)

    def boundary(destino: Any) -> Any:
        return _SalidaQueFallaGestor(real(destino), _fallo_de_liberacion())

    monkeypatch.setattr(lifecycle, "bootstrap_operation", boundary)

    router = LLMRouter(
        provider=object(),
        db_path=str(db),
        registry_db=str(tmp_path / "mod_registry_salida.db"),
        lifecycle=lifecycle,
    )
    try:
        with pytest.raises(OSError) as info:
            await router.open()
        assert "LIBERAR" in str(info.value), f"se esperaba la excepción de liberación: {info.value!r}"

        assert router._conn is None, f"open() lanzó y aun así publicó la conexión — {traza.nombres()}"
        assert router._owns_conn is False
        assert traza.contar("close_fin") == 0, f"cerró una conexión ajena: {traza.nombres()}"
        assert "chat_history" in _tablas(db), "el DDL no llegó a persistir"

        monkeypatch.setattr(lifecycle, "bootstrap_operation", real)
        await router.open()
        assert router._conn is not None, "el reintento no publicó la conexión"
        assert router._owns_conn is False
    finally:
        await _cerrar_arnes(traza)
        await router.close()
        await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# D-R1-01 — ModRegistry.open (standalone)
# ---------------------------------------------------------------------------


async def test_d_r1_01_mod_registry_salida_fallida_no_publica(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ModRegistry.open``: liberación fallida ⇒ excepción Y nada publicado.

    ``ModRegistry`` es dueño de su conexión. Publicarla y lanzar deja al
    llamador creyendo que no abrió nada mientras la conexión —con schema— vive
    en ``self._conn``: nadie llama a ``close()`` porque ``open()`` falló, con lo
    que la conexión queda abierta para siempre y el worker de aiosqlite
    sobrevive.
    """
    import sky_claw.app.db.registry as registry_mod
    from sky_claw.app.db.registry import ModRegistry

    db = tmp_path / "mods_salida.db"
    real = registry_mod.async_bootstrap_lock

    def envuelto(destino: Any, **kwargs: Any) -> Any:
        return _SalidaQueFallaGestor(real(destino, **kwargs), _fallo_de_liberacion())

    monkeypatch.setattr(registry_mod, "async_bootstrap_lock", envuelto)

    reg = ModRegistry(db)
    try:
        with pytest.raises(OSError) as info:
            await reg.open()
        assert "LIBERAR" in str(info.value), f"se esperaba la excepción de liberación: {info.value!r}"

        assert reg._conn is None, f"open() lanzó y aun así publicó la conexión — {traza.nombres()}"
        assert "mods" in _tablas(db), "el DDL no llegó a persistir"
        # F01: la limpieza de emergencia del arnés NO puede tapar una fuga.
        # Antes de reintentar o limpiar, la conexión propia ya debe haberse
        # cerrado efectivamente y su hilo worker de aiosqlite debe estar muerto.
        assert traza.contar("close_fin") == 1, (
            f"F01: ModRegistry.open() fugó la conexión tras fallo de liberación: {traza.nombres()}"
        )
        assert traza.conexiones, "la traza no registró la conexión real de aiosqlite"
        assert not _handle_o_worker_activo(traza.conexiones[0]), (
            "F01: el handle o su hilo worker de aiosqlite permaneció vivo tras el fallo de liberación"
        )

        monkeypatch.setattr(registry_mod, "async_bootstrap_lock", real)
        await reg.open()
        assert reg._conn is not None, "el reintento no publicó la conexión"
    finally:
        await reg.close()
        await _cerrar_arnes(traza)


# ---------------------------------------------------------------------------
# D-R1-01 — DatabaseLifecycleManager._init_single
# ---------------------------------------------------------------------------


async def test_d_r1_01_init_single_salida_fallida_no_deja_entrada_fantasma(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_init_single``: liberación fallida ⇒ excepción, path NO registrado, conexión CERRADA.

    ``_init_single`` publica con ``self._connections[path] = conn``, que es el
    REGISTRO del pool del lifecycle. Si la liberación de la exclusión falla
    después de esa línea, la entrada queda y ``get_connection`` la devuelve
    para siempre: la base figura inicializada aunque el proceso que la
    inicializó nunca recibió confirmación. El contrato es el mismo que en los
    demás sitios — si la operación lanzó, no hay estado publicado.

    REV-02 / D R2 (§2). Este test afirmaba sólo "no hay entrada fantasma" y
    reconocía en un comentario que la conexión quedaba abandonada, delegando su
    cierre al arnés (``_cerrar_arnes``). Eso es inadmisible como GREEN: el
    mandato prohíbe declarar cerrado un contrato cuyo test reconoce la fuga y la
    limpia artificialmente. Ahora exige el CIERRE PRODUCTIVO y confirmado antes
    de cualquier limpieza de emergencia, y ya no hay ``_cerrar_arnes`` que tape
    nada. La matriz completa de F01 (cierre confirmado, cierre no confirmado con
    ownership retenido, cancelación, ausencia de reapertura) vive en
    ``test_rev02_package_d_r2_f01.py``; acá queda el contrato de integración.
    """
    import aiosqlite

    from sky_claw.app.core import db_lifecycle as dl_mod
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "init_single_salida.db"
    real = dl_mod.async_bootstrap_lock

    def envuelto(destino: Any, **kwargs: Any) -> Any:
        return _SalidaQueFallaGestor(real(destino, **kwargs), _fallo_de_liberacion())

    monkeypatch.setattr(dl_mod, "async_bootstrap_lock", envuelto)

    # Se observa el cierre REAL de la conexión que abrirá ``_init_single``.
    abiertas: list[Any] = []
    cerradas: list[Any] = []
    original_connect = aiosqlite.connect
    original_close = aiosqlite.Connection.close

    def connect_observado(*args: Any, **kwargs: Any) -> Any:
        conn = original_connect(*args, **kwargs)
        abiertas.append(conn)
        return conn

    async def close_observado(conn_self: Any) -> Any:
        resultado = await original_close(conn_self)
        cerradas.append(conn_self)
        return resultado

    monkeypatch.setattr(aiosqlite, "connect", connect_observado)
    monkeypatch.setattr(aiosqlite.Connection, "close", close_observado)

    lifecycle = DatabaseLifecycleManager()
    clave = str(db.resolve())
    try:
        with pytest.raises(OSError) as info:
            await lifecycle.get_connection(db)
        assert "LIBERAR" in str(info.value), f"se esperaba la excepción de liberación: {info.value!r}"

        assert clave not in lifecycle._connections, (
            "el path quedó REGISTRADO pese a que el bootstrap lanzó: get_connection() "
            f"devolvería una entrada que nunca se confirmó — {traza.nombres()}"
        )
        # Cierre PRODUCTIVO, sin ayuda del arnés: es la aserción que el test
        # anterior no hacía y que el defecto F01 violaba.
        sin_cerrar = [c for c in abiertas if c not in cerradas]
        assert abiertas, "no se observó ninguna conexión abierta: el test no mide nada"
        assert not sin_cerrar, (
            f"la producción abandonó {len(sin_cerrar)} de {len(abiertas)} conexión(es) tras el "
            f"fallo de salida; su cierre no puede quedar a cargo del arnés — {traza.nombres()}"
        )

        # El reintento tiene que hacer un bootstrap REAL y registrar el path.
        monkeypatch.setattr(dl_mod, "async_bootstrap_lock", real)
        conn = await lifecycle.get_connection(db)
        assert conn is not None and clave in lifecycle._connections
        cursor = await conn.execute("PRAGMA journal_mode")
        fila = await cursor.fetchone()
        await cursor.close()
        assert fila is not None and str(fila[0]).lower() == "wal", f"reintento sin WAL: {fila}"
    finally:
        await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# D-R1-01 — invariantes que la reubicación NO puede romper
# ---------------------------------------------------------------------------


async def test_d_r1_01_publicacion_tardia_conserva_la_cuarentena(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un path cuarentenado sigue rechazando aunque la publicación se mueva.

    La cuarentena se consulta en ``_resolve_connection`` ANTES de ``_init_single``.
    Mover la asignación fuera del ``async with`` de ``_init_single`` no puede
    abrir un atajo que la esquive.
    """
    from sky_claw.app.core.db_lifecycle import (
        DatabaseConnectionQuarantinedError,
        DatabaseLifecycleManager,
    )

    db = tmp_path / "cuarentena.db"
    lifecycle = DatabaseLifecycleManager()
    try:
        await lifecycle.get_connection(db)
        lifecycle._quarantined_paths.add(str(db.resolve()))
        with pytest.raises(DatabaseConnectionQuarantinedError):
            await lifecycle.get_connection(db)
        with pytest.raises(DatabaseConnectionQuarantinedError):
            async with lifecycle.bootstrap_operation(db):
                pass
    finally:
        await lifecycle.shutdown_all()


async def test_d_r1_01_salida_fallida_no_impide_el_shutdown(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tras una salida fallida con primaria, el shutdown sigue siendo completo.

    Es el contrato de "shutdown concurrente intacto": el estado que deja una
    salida fallida no puede volver el shutdown un no-op ni hacerlo lanzar. Un
    ``_owns_conn`` a medio decidir o un ``_conn`` fantasma lo romperían.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "shutdown_salida.db"
    lifecycle = DatabaseLifecycleManager()
    real = _boundary_real(lifecycle)

    def boundary(destino: Any) -> Any:
        return _SalidaQueFallaGestor(real(destino), _fallo_de_liberacion())

    monkeypatch.setattr(lifecycle, "bootstrap_operation", boundary)
    router = None
    try:
        from sky_claw.app.agent.router import LLMRouter

        router = LLMRouter(
            provider=object(),
            db_path=str(db),
            registry_db=str(tmp_path / "reg_shutdown_salida.db"),
            lifecycle=lifecycle,
        )
        # Se afirma el TIPO del fallo inyectado por ``_fallo_de_liberacion()``:
        # ``pytest.raises(Exception)`` aceptaría también un ``AttributeError``
        # por un typo y el test pasaría sin haber ejercitado la salida fallida.
        with pytest.raises(OSError):
            await router.open()
        monkeypatch.setattr(lifecycle, "bootstrap_operation", real)
        # El shutdown tiene que completarse y cerrar lo que el lifecycle abrió.
        await asyncio.wait_for(lifecycle.shutdown_all(), timeout=20.0)
        assert not lifecycle._connections, f"quedaron conexiones tras el shutdown: {lifecycle._connections}"
    finally:
        if router is not None:
            await router.close()
        await _cerrar_arnes(traza)
        await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# D-R1-02 — ``DatabaseAgent._init_db_con_lock`` es un CONSUMIDOR DELEGADO
# ---------------------------------------------------------------------------
#
# ``DatabaseAgent`` no abre ninguna conexión: la pide al lifecycle
# (``init_all`` + ``get_connection``) y emite su schema sobre esa conexión
# compartida. Lo que faltaba no era "coordinar la apertura" —ya lo está— sino
# que la CREACIÓN DEL SCHEMA, que es DDL, corriera bajo la exclusión
# cross-process. ``transaction()`` sólo aporta admisión + ``L_path``
# (``asyncio.Lock``: intraproceso); el DDL de ``CREATE TABLE IF NOT EXISTS``
# competía entre procesos igual que el de los demás hermanos.
#
# El contrato que el test fija, en una sola dirección:
#     si el schema se creó, se creó DENTRO de una ventana de exclusión.
# No se exige que sea la primera ventana (``_init_single`` toma y suelta la
# suya antes), ni se inspecciona el orden de las asignaciones internas: lo que
# se exige es que NINGÚN DDL del schema quede fuera de toda ventana.


class _TrazaSQL:
    """Instrumenta ``Connection.execute``, ``commit`` y ``rollback``.

    ``aiosqlite.Connection.execute`` es un ``def`` que devuelve un ``Cursor``
    awaitable/context-manager. Envolverlo con ``async def`` rompería
    ``async with conn.execute(...)``, así que el wrapper es SINCRÓNICO:
    registra el evento y devuelve el objeto original intacto.

    ``commit``/``rollback`` son corrutinas y se registran por separado: el
    contrato de ``transaction()`` los usa como MÉTODOS, no como SQL, así que
    buscar ``COMMIT`` en el texto de las sentencias no los vería.
    """

    def __init__(self, traza: Traza) -> None:
        self.traza = traza
        self.original: Any = None
        self.original_commit: Any = None
        self.original_rollback: Any = None

    def __enter__(self) -> _TrazaSQL:
        import aiosqlite as _aio

        traza = self.traza
        self.original = _aio.Connection.execute
        self.original_commit = _aio.Connection.commit
        self.original_rollback = _aio.Connection.rollback
        original = self.original
        original_commit = self.original_commit
        original_rollback = self.original_rollback

        def execute_instrumentado(self: Any, sql: str, parameters: Any = None) -> Any:
            palabras = sql.strip().split()
            verbo = palabras[0].upper() if palabras else ""
            traza.registrar("sql", conn=traza.rotulo(self), verbo=verbo, inicio=sql.strip()[:24])
            return original(self, sql, parameters)

        async def commit_instrumentado(self: Any) -> Any:
            traza.registrar("commit", conn=traza.rotulo(self))
            return await original_commit(self)

        async def rollback_instrumentado(self: Any) -> Any:
            traza.registrar("rollback", conn=traza.rotulo(self))
            return await original_rollback(self)

        _aio.Connection.execute = execute_instrumentado  # type: ignore[method-assign]
        _aio.Connection.commit = commit_instrumentado  # type: ignore[method-assign]
        _aio.Connection.rollback = rollback_instrumentado  # type: ignore[method-assign]
        return self

    def __exit__(self, *exc: Any) -> None:
        import aiosqlite as _aio

        _aio.Connection.execute = self.original  # type: ignore[method-assign]
        _aio.Connection.commit = self.original_commit  # type: ignore[method-assign]
        _aio.Connection.rollback = self.original_rollback  # type: ignore[method-assign]


def _indices_de(evento: str, traza: Traza, *, verbo: str | None = None) -> list[int]:
    return [e["seq"] for e in traza.eventos if e["evento"] == evento and (verbo is None or e.get("verbo") == verbo)]


def _dentro_de_alguna_ventana(seq: int, ventanas: list[tuple[int, int]]) -> bool:
    return any(inicio < seq < fin for inicio, fin in ventanas)


async def test_d_r1_02_database_agent_crea_su_schema_bajo_la_exclusion(tmp_path: pathlib.Path, traza: Traza) -> None:
    """El DDL de schema de ``DatabaseAgent`` corre bajo la exclusión cross-process.

    ``init_db()`` pedía la conexión al lifecycle —correcto— pero emitía el
    schema con ``conn.execute("CREATE TABLE ...")`` dentro de
    ``lifecycle.transaction()``, que sólo serializa intraproceso. Dos procesos
    inicializando la misma base podían ejecutar el DDL a la vez.

    El contrato: **cada** ``CREATE TABLE`` del schema cae dentro de una ventana
    de exclusión. Si alguno queda afuera, la coordinación no cubre la creación
    del schema y el defecto sigue abierto.
    """
    from sky_claw.app.core.database import DatabaseAgent

    db = tmp_path / "agent_state.db"
    agent = DatabaseAgent(db_path=str(db))
    try:
        with _TrazaSQL(traza):
            await agent.init_db()

        ventanas = traza.ventanas_de_exclusion()
        assert ventanas, f"no hubo ninguna exclusión de bootstrap: {traza.nombres()}"

        creaciones = [e["seq"] for e in traza.eventos if e["evento"] == "sql" and e.get("verbo") == "CREATE"]
        assert creaciones, f"no se registró ningún CREATE TABLE: {traza.nombres()}"

        fuera = [s for s in creaciones if not _dentro_de_alguna_ventana(s, ventanas)]
        assert not fuera, (
            "el schema de DatabaseAgent se creó FUERA de toda exclusión: "
            f"creaciones={creaciones}, ventanas={ventanas}, eventos={traza.nombres()}"
        )
        assert traza.profundidad_maxima_de_exclusion() == 1, f"adquisición anidada de la exclusión: {traza.nombres()}"

        # El esquema tiene que estar COMPLETO: coordinar y no crear no es un fix.
        tablas = _tablas(db)
        for esperada in ("scraper_state", "agent_memory", "mods", "conflicts", "activity_log"):
            assert esperada in tablas, f"falta la tabla {esperada}: {sorted(tablas)}"
    finally:
        await agent.close()
        await _cerrar_arnes(traza)


async def test_d_r1_02_database_agent_conserva_begin_immediate_y_commit(tmp_path: pathlib.Path, traza: Traza) -> None:
    """La exclusión se SUMA a la transacción: no la reemplaza.

    ``BEGIN IMMEDIATE`` toma el lock RESERVED del archivo —protección real
    cross-process sobre las escrituras— y el ``commit`` cierra la unidad. Si la
    integración los hubiera perdido, el DDL quedaría en autocommit y un fallo a
    mitad del schema dejaría tablas sueltas sin forma de deshacer.

    Dirección única: si el schema se creó, se emitió ``BEGIN IMMEDIATE`` y hubo
    ``COMMIT``; y el ``BEGIN`` cayó dentro de la ventana, no después de ella.
    """
    from sky_claw.app.core.database import DatabaseAgent

    db = tmp_path / "agent_tx.db"
    agent = DatabaseAgent(db_path=str(db))
    try:
        with _TrazaSQL(traza):
            await agent.init_db()

        ventanas = traza.ventanas_de_exclusion()
        begins = [
            e["seq"]
            for e in traza.eventos
            if e["evento"] == "sql" and "BEGIN IMMEDIATE" in str(e.get("inicio", "")).upper()
        ]
        commits = _indices_de("commit", traza)
        assert begins, f"se perdió BEGIN IMMEDIATE: {traza.nombres()}"
        assert commits, f"se perdió el commit: {traza.nombres()}"
        for b in begins:
            assert _dentro_de_alguna_ventana(b, ventanas), (
                f"BEGIN IMMEDIATE fuera de la exclusión: seq={b}, ventanas={ventanas}"
            )
        # El commit tiene que caer DENTRO de la misma ventana que el BEGIN: si la
        # exclusión se soltara antes del commit, la unidad no sería atómica frente
        # a otro proceso.
        for c in commits:
            assert _dentro_de_alguna_ventana(c, ventanas), (
                f"el commit quedó fuera de la exclusión: seq={c}, ventanas={ventanas}"
            )

        # Y la base sigue usable después del commit (no quedó transacción abierta).
        conn = await agent._get_conn()
        cursor = await conn.execute("SELECT COUNT(*) FROM mods")
        fila = await cursor.fetchone()
        await cursor.close()
        assert fila is not None and fila[0] == 0
    finally:
        await agent.close()
        await _cerrar_arnes(traza)


async def test_d_r1_02_database_agent_fallo_de_schema_no_publica(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un fallo al crear el schema no deja al agente "inicializado".

    ``init_db()`` publica ``_lifecycle``/``_conn``/``_initialized`` recién al
    final. Si el DDL falla dentro de la exclusión, el error tiene que propagarse
    y el agente quedar con ``_initialized is False``: lo contrario expondría una
    conexión "lista" sobre un schema a medio crear.

    El fallo se inyecta en el DDL REAL (``CREATE TABLE``), no reemplazando
    ``_init_db_con_lock``: si se reemplaza el método entero, la publicación la
    decide el sustituto y el test no dice nada sobre el camino de error del
    producto.
    """
    from sky_claw.app.core.database import DatabaseAgent

    db = tmp_path / "agent_fallo.db"
    agent = DatabaseAgent(db_path=str(db))

    import aiosqlite as _aio

    original_execute = _aio.Connection.execute

    def execute_que_falla(self: Any, sql: str, parameters: Any = None) -> Any:
        if sql.strip().upper().startswith("CREATE TABLE"):
            raise sqlite3.OperationalError("fallo inyectado al crear el schema")
        return original_execute(self, sql, parameters)

    monkeypatch.setattr(_aio.Connection, "execute", execute_que_falla)
    try:
        with pytest.raises(sqlite3.OperationalError, match="fallo inyectado"):
            await agent.init_db()
        assert agent._initialized is False, "quedó marcado como inicializado pese al fallo"
        assert agent._conn is None, "quedó una conexión publicada pese al fallo"
        assert agent._lifecycle is None, "quedó un lifecycle retenido sin motivo"
    finally:
        monkeypatch.setattr(_aio.Connection, "execute", original_execute)
        await agent.close()
        await _cerrar_arnes(traza)


async def test_d_r1_02_database_agent_es_idempotente_tras_el_exito(tmp_path: pathlib.Path, traza: Traza) -> None:
    """La coordinación no rompe la idempotencia de ``init_db()``.

    Una segunda llamada consecutiva es un no-op que conserva el mismo manager y
    la misma conexión. Si la integración tomar la exclusión como "ya
    inicializado", el segundo ``init_db()`` abriría otra ventana o crearía otro
    manager.
    """
    from sky_claw.app.core.database import DatabaseAgent

    db = tmp_path / "agent_idem.db"
    agent = DatabaseAgent(db_path=str(db))
    try:
        with _TrazaSQL(traza):
            await agent.init_db()
            manager_1 = agent._lifecycle
            conn_1 = agent._conn
            ventanas_1 = len(traza.ventanas_de_exclusion())

            await agent.init_db()

        assert agent._lifecycle is manager_1, "el segundo init_db() reemplazó el manager"
        assert agent._conn is conn_1, "el segundo init_db() reemplazó la conexión"
        assert len(traza.ventanas_de_exclusion()) == ventanas_1, (
            "el segundo init_db() abrió una ventana de exclusión nueva: no fue no-op"
        )
    finally:
        await agent.close()
        await _cerrar_arnes(traza)


# ===========================================================================
# D-R1-03 — la exclusión cubre la CREACIÓN, no sólo la conversión
# ===========================================================================
#
# Vault: ``_create_connection`` abría ``aiosqlite.connect`` FUERA del lock y
# tomaba la exclusión sólo para ``convertir_a_wal``. El schema inicial
# (``CREATE TABLE sky_vault`` + commit) vivía en ``initialize()``, fuera de todo
# lock. Con esa forma, dos procesos podían crear la bóveda a la vez.
#
# El test NO se conforma con "hubo una ventana": exige que el ``connect`` —el
# acto que CREA el archivo— caiga DENTRO de una ventana de exclusión. Una
# ventana abierta después del connect no coordina la creación de nada.


def _dentro_de_ventana(traza: Traza, seq: int) -> bool:
    return any(ini < seq < fin for ini, fin in traza.ventanas_de_exclusion())


async def test_d_r1_03_vault_la_exclusion_cubre_el_connect(tmp_path: pathlib.Path, traza: Traza) -> None:
    """El ``connect`` de la bóveda ocurre DENTRO de la exclusión.

    Antes de D-R1-03 el orden era ``connect → lock → convertir_a_wal``: el
    evento ``connect`` quedaba fuera de toda ventana. Ahora es
    ``lock → connect → convertir_a_wal → schema → liberar``.
    """
    from sky_claw.app.security.credential_vault import _SQLitePool

    pool = _SQLitePool(str(tmp_path / "vault_connect.db"))
    conn = await pool._create_connection()
    try:
        seq_connect = traza.primero("connect")
        assert seq_connect is not None, traza.nombres()
        ventanas = traza.ventanas_de_exclusion()
        assert ventanas, f"no hubo ninguna exclusión: {traza.nombres()}"
        assert _dentro_de_ventana(traza, seq_connect), (
            f"el connect de la bóveda quedó FUERA de la exclusión: seq={seq_connect}, ventanas={ventanas}"
        )
        assert traza.profundidad_maxima_de_exclusion() == 1, traza.nombres()
    finally:
        await conn.close()


async def test_d_r1_03_vault_el_schema_inicial_se_crea_dentro_de_la_exclusion(
    tmp_path: pathlib.Path, traza: Traza
) -> None:
    """El schema de la bóveda existe al volver, creado con la exclusión TOMADA.

    Se verifica por estado observable: el ``connect`` cae dentro de una ventana,
    la exclusión ya se soltó al terminar (no se sostiene durante la vida de la
    conexión) y la tabla está presente.
    """
    from sky_claw.app.security.credential_vault import _SQLitePool

    db = tmp_path / "vault_schema.db"
    pool = _SQLitePool(str(db))
    conn = await pool._create_connection()
    try:
        seq_connect = traza.primero("connect")
        assert seq_connect is not None and _dentro_de_ventana(traza, seq_connect), (
            f"el schema se creó sin exclusión sobre el connect: {traza.nombres()}"
        )
        assert traza.contar("lock:adquirido") == len(traza.ventanas_de_exclusion()), (
            f"la exclusión quedó TOMADA tras crear la conexión: {traza.nombres()}"
        )
        assert _tablas(db) >= {"sky_vault"}, f"la tabla no existe: {_tablas(db)}"
    finally:
        await conn.close()


async def test_d_r1_03_vault_sin_bootstrap_no_crea_la_boveda(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DISCRIMINANTE: si la exclusión no se puede adquirir, la bóveda NO se crea.

    Es la prueba de que la creación depende del mecanismo: con el lock forzado a
    fallar, ``_create_connection`` propaga el error y no deja un archivo con
    schema a medias.
    """
    from sky_claw.app.core.bootstrap_lock import BootstrapLockError
    from sky_claw.app.security import credential_vault as cv

    def falla(*_a: Any, **_k: Any) -> Any:
        raise BootstrapLockError("forzado por el test")

    monkeypatch.setattr(cv, "async_bootstrap_lock", falla)
    db = tmp_path / "vault_sin_lock.db"
    pool = cv._SQLitePool(str(db))
    with pytest.raises(BootstrapLockError):
        await pool._create_connection()
    existentes = _tablas(db) if db.exists() else set()
    assert "sky_vault" not in existentes, f"la bóveda se creó pese a que la exclusión falló: {existentes}"


async def test_d_r1_03_async_registry_standalone_cubre_connect_y_schema(tmp_path: pathlib.Path, traza: Traza) -> None:
    """El camino STANDALONE de ``AsyncModRegistry`` coordina su creación.

    Sin lifecycle no hay ``bootstrap_operation``, así que la exclusión se toma
    directa con ``async_bootstrap_lock`` y tiene que cubrir el ``connect``, la
    conversión a WAL, el ``quick_check`` y el ``CREATE`` del schema.

    Antes de D-R1-03 ese camino no tomaba NINGUNA exclusión: ``connect`` y
    ``executescript`` quedaban fuera de toda ventana.
    """
    from sky_claw.app.db.async_registry import AsyncModRegistry

    db = tmp_path / "async_registry_standalone.db"
    registro = AsyncModRegistry(db, lifecycle=None)
    try:
        await registro._abrir()
        seq_connect = traza.primero("connect")
        assert seq_connect is not None, traza.nombres()
        ventanas = traza.ventanas_de_exclusion()
        assert ventanas, f"el camino standalone no tomó ninguna exclusión: {traza.nombres()}"
        assert _dentro_de_ventana(traza, seq_connect), (
            f"el connect de AsyncModRegistry quedó FUERA de la exclusión: seq={seq_connect}, ventanas={ventanas}"
        )
        # El schema (executescript) también dentro.
        seq_ddl = traza.primero("ddl_inicio")
        assert seq_ddl is not None and _dentro_de_ventana(traza, seq_ddl), (
            f"el schema de AsyncModRegistry quedó fuera: seq={seq_ddl}, ventanas={ventanas}"
        )
        # No quedó sostenida tras abrir.
        assert traza.contar("lock:adquirido") == len(traza.ventanas_de_exclusion()), (
            f"la exclusión quedó TOMADA tras _abrir(): {traza.nombres()}"
        )
        assert traza.profundidad_maxima_de_exclusion() == 1, (
            f"hubo adquisición anidada (deadlock del threading.Lock): {traza.nombres()}"
        )
    finally:
        await registro.close()


async def test_d_r1_03_async_registry_standalone_sin_bootstrap_no_abre(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DISCRIMINANTE: sin exclusión disponible, el standalone no abre nada."""
    from sky_claw.app.core.bootstrap_lock import BootstrapLockError
    from sky_claw.app.db import async_registry as ar

    def falla(*_a: Any, **_k: Any) -> Any:
        raise BootstrapLockError("forzado por el test")

    monkeypatch.setattr(ar, "async_bootstrap_lock", falla)
    db = tmp_path / "async_registry_sin_lock.db"
    registro = ar.AsyncModRegistry(db, lifecycle=None)
    with pytest.raises(BootstrapLockError):
        await registro._abrir()
    assert registro._conn is None, "quedó una conexión publicada pese al fallo de la exclusión"
    existentes = _tablas(db) if db.exists() else set()
    assert not (existentes & {"mods", "mod_files", "conflicts"}), (
        f"se creó schema pese a que la exclusión falló: {existentes}"
    )


async def test_d_r1_03_router_standalone_cubre_connect_y_schema(tmp_path: pathlib.Path, traza: Traza) -> None:
    """El camino STANDALONE de ``LLMRouter.open`` coordina su creación.

    Sin lifecycle no hay ``bootstrap_operation``: la exclusión se toma directa y
    cubre ``connect``, conversión a WAL y el ``executescript`` del schema.
    """
    from sky_claw.app.agent.router import LLMRouter

    db = tmp_path / "router_standalone.db"
    router = LLMRouter.__new__(LLMRouter)
    import asyncio as _asyncio

    router._db_path = db
    router._conn = None
    router._owns_conn = False
    router._conn_lock = _asyncio.Lock()
    router._lifecycle = None
    try:
        await router.open()
        seq_connect = traza.primero("connect")
        assert seq_connect is not None, traza.nombres()
        ventanas = traza.ventanas_de_exclusion()
        assert ventanas, f"el router standalone no tomó exclusión: {traza.nombres()}"
        assert _dentro_de_ventana(traza, seq_connect), (
            f"el connect del router quedó FUERA: seq={seq_connect}, ventanas={ventanas}"
        )
        seq_ddl = traza.primero("ddl_inicio")
        assert seq_ddl is not None and _dentro_de_ventana(traza, seq_ddl), (
            f"el schema del router quedó fuera: seq={seq_ddl}, ventanas={ventanas}"
        )
        assert traza.contar("lock:adquirido") == len(traza.ventanas_de_exclusion()), (
            f"la exclusión quedó TOMADA tras open(): {traza.nombres()}"
        )
        assert traza.profundidad_maxima_de_exclusion() == 1, traza.nombres()
    finally:
        await router.close()


async def test_d_r1_03_router_standalone_sin_bootstrap_no_publica(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DISCRIMINANTE: sin exclusión disponible, el router standalone no publica."""
    import asyncio as _asyncio

    from sky_claw.app.agent import router as rm
    from sky_claw.app.core.bootstrap_lock import BootstrapLockError

    def falla(*_a: Any, **_k: Any) -> Any:
        raise BootstrapLockError("forzado por el test")

    monkeypatch.setattr(rm, "async_bootstrap_lock", falla)
    router = rm.LLMRouter.__new__(rm.LLMRouter)
    router._db_path = tmp_path / "router_sin_lock.db"
    router._conn = None
    router._owns_conn = False
    router._conn_lock = _asyncio.Lock()
    router._lifecycle = None
    with pytest.raises(BootstrapLockError):
        await router.open()
    assert router._conn is None, "quedó conexión publicada pese al fallo de la exclusión"


# ===========================================================================
# D-R1-04 — boundaries de recovery: la adquisición NO es recursiva
# ===========================================================================
#
# §7 rechaza el argumento "ya sostiene el path": el ``asyncio.Lock`` por path no
# dice nada sobre el ``threading.Lock`` intraproceso de ``async_bootstrap_lock``.
# Lo que hay que demostrar es que el bootstrap NO está tomado cuando la
# reapertura lo pide.
#
# La cadena es: ``reabrir()`` → ``_operation_under_recovery`` → ``_resolve_connection``
# → ``_init_single``, que toma y SUELTA su propia exclusión. Dos adquisiciones
# SECUENCIALES. Si alguien envolvieran la ventana entera en
# ``async_bootstrap_lock`` —el arreglo "obvio" y equivocado—, la de
# ``_init_single`` sería anidada y el ``threading.Lock`` no reentrante colgaría.
#
# CÓMO SE MIDE (y qué mediciones NO sirven). Un primer intento contaba ventanas
# e ``profundidad_maxima_de_exclusion()``; ambas son CIEGAS al caso real: un
# envoltorio que abre y cierra su exclusión ANTES de ceder el control deja las
# dos adquisiciones —la del envoltorio y la de ``_init_single``— en secuencia,
# con profundidad 1, y el defecto pasa inadvertido. Lo que sí distingue es
# **qué conexión física se abrió bajo qué exclusión**: la reapertura tiene que
# abrir su conexión bajo SU PROPIA ventana, no heredar la del envoltorio. Esa
# relación se lee del evento ``lock:adquirido(stage="anuncio")`` del mecanismo,
# que publica la identidad del recurso mientras la exclusión está tomada.


def _recurso_canonico(db_path: pathlib.Path | str) -> str:
    """Identidad con la que el mecanismo rotula el recurso (``meta["recurso"]``).

    Se toma de la MISMA función productiva, no se recalcula: una copia del
    algoritmo en el test dejaría de ver una divergencia de identidad.
    """
    norma, _ = bl._identidad(db_path)
    return norma


def _ventanas_con_recurso(traza: Traza) -> list[tuple[int, int, str]]:
    """Ventanas de exclusión anotadas con el recurso que el mecanismo anunció."""
    anuncios: dict[int, str] = {}
    pendientes: list[int] = []
    ventanas: list[tuple[int, int, str]] = []
    for evento in sorted(traza.eventos, key=lambda e: e["seq"]):
        if evento["evento"] == "lock:adquirido":
            pendientes.append(evento["seq"])
            if evento.get("recurso"):
                anuncios[evento["seq"]] = str(evento["recurso"])
        elif evento["evento"] == "lock:liberado" and pendientes:
            ini = pendientes.pop(0)
            ventanas.append((ini, evento["seq"], anuncios.get(ini, "")))
    return ventanas


def _seq_connect_de(traza: Traza, rotulo: str) -> int | None:
    for evento in sorted(traza.eventos, key=lambda e: e["seq"]):
        if evento["evento"] == "connect" and evento.get("rotulo") == rotulo:
            return int(evento["seq"])
    return None


async def test_d_r1_04_la_reapertura_abre_bajo_su_propia_exclusion(tmp_path: pathlib.Path, traza: Traza) -> None:
    """La conexión nueva se abre bajo una exclusión PROPIA, no heredada.

    Es el discriminante que la profundidad no da. Si la ventana de recovery se
    envolviera en un ``async_bootstrap_lock`` que abarca también ``reabrir()``,
    el ``connect`` de la reconstrucción caería dentro de la ventana del
    ENVOLTORIO y no de la que ``_init_single`` toma para sí — que es
    exactamente la adquisición anidada sobre el mismo recurso que el
    ``threading.Lock`` no reentrante no soporta.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    recurso = _recurso_canonico(tmp_path / "recovery_propia.db")
    db = tmp_path / "recovery_propia.db"
    mgr = DatabaseLifecycleManager(db_paths=[db])
    try:
        await mgr.init_all()
        conn_vieja = await mgr.get_connection(db)
        traza.registrar("marca_inicio")
        async with mgr.recover_connection(db, conn_vieja) as reabrir, reabrir() as nueva:
            await nueva.execute("CREATE TABLE IF NOT EXISTS t_propia (x INTEGER)")
        traza.registrar("marca_fin")
        rotulo_nueva = traza.rotulo(nueva)

        inicio = traza.primero("marca_inicio")
        fin = traza.primero("marca_fin")
        assert inicio is not None and fin is not None, traza.nombres()

        seq_connect = _seq_connect_de(traza, rotulo_nueva)
        assert seq_connect is not None, (
            f"no se observó el connect de la conexión reconstruida {rotulo_nueva}: {traza.nombres()}"
        )

        ventanas = _ventanas_con_recurso(traza)
        propias = [(ini, f) for ini, f, rec in ventanas if ini < seq_connect < f and rec == recurso]
        assert len(propias) == 1, (
            "el connect de la reconstrucción debe caer en EXACTAMENTE una "
            f"exclusión sobre su propio recurso; ventanas={ventanas}, "
            f"seq_connect={seq_connect}, recurso={recurso!r}"
        )
        # La ventana propia tiene que ser la que ``_init_single`` abre y cierra
        # DENTRO de la reapertura —no una heredada que ya estaba abierta antes.
        assert propias[0][0] > inicio, (
            f"la exclusión que cubre la reapertura ya estaba abierta antes de la recovery: {propias}"
        )

        # Ninguna ventana puede ABRIRSE dentro de otra: eso es anidamiento.
        for (a_ini, a_fin, _), (b_ini, b_fin, _) in zip(ventanas, ventanas[1:], strict=False):
            assert b_ini > a_fin, (
                "una exclusión se abrió DENTRO de otra: "
                f"[{a_ini},{a_fin}] y [{b_ini},{b_fin}] — anidamiento, no secuencia"
            )
    finally:
        await mgr.shutdown_all()


async def test_d_r1_04_la_sonda_detecta_el_envoltorio(tmp_path: pathlib.Path, traza: Traza) -> None:
    """Contraprueba: la sonda SÍ ve el anidamiento cuando existe.

    ``profundidad_maxima_de_exclusion()`` y "ventanas solapadas" son CIEGAS al
    envoltorio que cierra antes de ceder el control (medido: da 1 y ninguna
    solapada). Este test demuestra que ``_ventanas_con_recurso`` distingue de
    verdad, envolviendo una reapertura REAL con una exclusión sobre OTRO
    recurso. Se usa otro recurso a propósito: el ``threading.Lock`` del
    mecanismo NO es reentrante, y envolver con el MISMO recurso no produce una
    traza observada sino un ``BootstrapLockError`` por timeout intraproceso
    —que es exactamente el deadlock que el diseño evita—. Lo que esta
    contraprueba tiene que demostrar es que la sonda lee el anidamiento, no
    matar el proceso.
    """
    from sky_claw.app.core.bootstrap_lock import async_bootstrap_lock
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "recovery_envoltorio.db"
    testigo = tmp_path / "recurso_testigo.marca"
    mgr = DatabaseLifecycleManager(db_paths=[db])
    try:
        await mgr.init_all()
        conn_vieja = await mgr.get_connection(db)
        async with (
            mgr.recover_connection(db, conn_vieja) as reabrir,
            async_bootstrap_lock(_recurso_canonico(testigo), timeout=30.0),
            reabrir() as nueva,
        ):
            await nueva.execute("CREATE TABLE IF NOT EXISTS t_env (x INTEGER)")
        rotulo_nueva = traza.rotulo(nueva)
        seq_connect = _seq_connect_de(traza, rotulo_nueva)
        assert seq_connect is not None, traza.nombres()

        ventanas = _ventanas_con_recurso(traza)
        anidadas = [
            (a_ini, a_fin, b_ini, b_fin)
            for (a_ini, a_fin, _), (b_ini, b_fin, _) in zip(ventanas, ventanas[1:], strict=False)
            if b_ini < a_fin
        ]
        assert anidadas, f"la sonda NO distingue el envoltorio: no detectó anidamiento. ventanas={ventanas}"
        # Firma del defecto: el connect cae en la ventana EXTERNA, que ya estaba
        # abierta, en vez de en una que se abre dentro de la reapertura.
        cubren = [(ini, f) for ini, f, _ in ventanas if ini < seq_connect < f]
        assert cubren, f"el connect no cayó en ninguna ventana: {ventanas}"
    finally:
        await mgr.shutdown_all()


async def test_d_r1_04_recovery_deja_el_path_utilizable(tmp_path: pathlib.Path, traza: Traza) -> None:
    """Tras la recovery el path vuelve a servicio con la conexión NUEVA.

    Complementa el ancla de profundidad: demuestra que la secuencia no sólo no
    cuelga, sino que efectivamente reconstruye y publica.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "recovery_usable.db"
    mgr = DatabaseLifecycleManager(db_paths=[db])
    try:
        await mgr.init_all()
        conn_vieja = await mgr.get_connection(db)
        async with mgr.recover_connection(db, conn_vieja) as reabrir, reabrir() as nueva:
            await nueva.execute("CREATE TABLE IF NOT EXISTS t_usable (x INTEGER)")
            await nueva.commit()

        conn_nueva = await mgr.get_connection(db)
        assert conn_nueva is not conn_vieja, "la recovery no reemplazó la conexión"
        async with conn_nueva.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='t_usable'") as cur:
            filas = await cur.fetchall()
        assert filas, "el schema creado durante la recovery no sobrevivió"
    finally:
        await mgr.shutdown_all()


# ===========================================================================
# REV-02 / F01 — ModRegistry y LLMRouter (standalone): cierre, custodia y
# preservación de excepción/cancelación ante fallo de cuerpo, salida o cierre
# ===========================================================================


def _handle_o_worker_activo(conn: Any, *, esperar_s: float = 0.2) -> bool:
    """True si el handle SQLite sigue abierto o su worker ``aiosqlite`` sigue vivo."""
    hilo = getattr(conn, "_thread", None)
    if hilo is not None and not getattr(conn, "_running", False) and esperar_s > 0:
        hilo.join(timeout=esperar_s)
    worker_vivo = bool(hilo is not None and hilo.is_alive())
    return bool(getattr(conn, "_running", False)) or getattr(conn, "_connection", None) is not None or worker_vivo


def _crear_router_standalone(db: pathlib.Path) -> Any:
    """Construye ``LLMRouter`` en modo standalone (``lifecycle=None``)."""
    from sky_claw.app.agent.router import LLMRouter

    router = LLMRouter.__new__(LLMRouter)
    router._db_path = db
    router._conn = None
    router._owns_conn = False
    router._conn_lock = asyncio.Lock()
    router._lifecycle = None
    router._conexion_en_custodia = None
    return router


@pytest.mark.parametrize("objetivo", ["registry", "router"])
async def test_f01_standalone_fallo_de_liberacion_cierra_handle_y_worker(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch, objetivo: str
) -> None:
    """Fallo en ``__aexit__`` tras WAL+schema cierra handle real y termina worker.

    No permite que la limpieza de emergencia del arnés convierta un RED en GREEN:
    se comprueba el estado real del handle y del worker ANTES de ``finally``.
    """
    import sky_claw.app.agent.router as router_mod
    import sky_claw.app.db.registry as registry_mod
    from sky_claw.app.db.registry import ModRegistry

    db = tmp_path / f"f01_salida_{objetivo}.db"
    error_liberacion = _fallo_de_liberacion()
    modulo = registry_mod if objetivo == "registry" else router_mod
    real = modulo.async_bootstrap_lock

    def envuelto(destino: Any, **kwargs: Any) -> Any:
        return _SalidaQueFallaGestor(real(destino, **kwargs), error_liberacion)

    monkeypatch.setattr(modulo, "async_bootstrap_lock", envuelto)
    consumidor: Any = ModRegistry(db) if objetivo == "registry" else _crear_router_standalone(db)

    try:
        with pytest.raises(OSError) as info:
            await consumidor.open()

        assert info.value is error_liberacion, f"se perdió identidad de la excepción primaria: {info.value!r}"
        assert consumidor._conn is None, f"se publicó una conexión inválida tras fallo de salida: {traza.nombres()}"
        assert getattr(consumidor, "_conexion_en_custodia", None) is None, (
            "un cierre confirmado no debe retener custodia"
        )
        tabla_esperada = "mods" if objetivo == "registry" else "chat_history"
        assert tabla_esperada in _tablas(db), "el fallo no ocurrió después de completar WAL y esquema"
        assert traza.contar("close_fin") == 1, f"no se confirmó el cierre efectivo del handle: {traza.nombres()}"
        assert len(traza.conexiones) == 1
        assert not _handle_o_worker_activo(traza.conexiones[0]), (
            "el worker de aiosqlite permaneció vivo tras fallo de liberación"
        )

        # Evitar doble cierre confirmado al llamar close() después del fallo.
        await consumidor.close()
        assert traza.contar("close") == 1, f"se ejecutó un doble cierre tras cierre confirmado: {traza.nombres()}"

        # Reapertura segura tras restaurar la exclusión.
        monkeypatch.setattr(modulo, "async_bootstrap_lock", real)
        await consumidor.open()
        assert consumidor._conn is not None, "la reapertura segura falló tras cierre confirmado"
        assert _handle_o_worker_activo(consumidor._conn, esperar_s=0.0), "la nueva conexión publicada no está viva"
    finally:
        with contextlib.suppress(BaseException):
            await consumidor.close()
        await _cerrar_arnes(traza)


@pytest.mark.parametrize("objetivo", ["registry", "router"])
@pytest.mark.parametrize("punto", ["wal", "ddl"])
async def test_f01_standalone_fallo_en_cuerpo_cierra_antes_de_liberar(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch, objetivo: str, punto: str
) -> None:
    """Fallo dentro del cuerpo (WAL o DDL) cierra antes de liberar la exclusión."""
    import sky_claw.app.agent.router as router_mod
    import sky_claw.app.db.registry as registry_mod
    from sky_claw.app.db.registry import ModRegistry

    db = tmp_path / f"f01_cuerpo_{objetivo}_{punto}.db"
    modulo = registry_mod if objetivo == "registry" else router_mod
    error_inyectado = sqlite3.OperationalError(f"fallo inyectado en {punto}")

    if punto == "wal":

        async def falla_wal(*_a: Any, **_k: Any) -> None:
            raise error_inyectado

        monkeypatch.setattr(modulo, "convertir_a_wal", falla_wal)
    else:

        async def falla_ddl(_self: Any, _sql: Any, *_a: Any, **_k: Any) -> Any:
            raise error_inyectado

        monkeypatch.setattr(aiosqlite.Connection, "executescript", falla_ddl)

    consumidor: Any = ModRegistry(db) if objetivo == "registry" else _crear_router_standalone(db)
    try:
        with pytest.raises(sqlite3.OperationalError) as info:
            await consumidor.open()

        assert info.value is error_inyectado, "no se preservó la excepción primaria del cuerpo"
        assert consumidor._conn is None, "se publicó una conexión fallida"
        assert traza.contar("close_fin") == 1, f"no se cerró la conexión propia: {traza.nombres()}"
        cierre = traza.primero("close_fin")
        liberado = traza.primero("lock:liberado")
        assert cierre is not None and liberado is not None and cierre < liberado, (
            f"el cierre no se completó antes de liberar la exclusión: {traza.nombres()}"
        )
        assert not _handle_o_worker_activo(traza.conexiones[0]), "el worker quedó vivo tras fallo interno"
    finally:
        with contextlib.suppress(BaseException):
            await consumidor.close()
        await _cerrar_arnes(traza)


@pytest.mark.parametrize("objetivo", ["registry", "router"])
@pytest.mark.parametrize("fase", ["cuerpo", "salida"])
async def test_f01_standalone_fallo_de_cierre_retiene_custodia_y_permite_recuperacion(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch, objetivo: str, fase: str
) -> None:
    """Si ``close()`` falla, conserva custodia recuperable, falla cerrado y preserva primaria."""
    import sky_claw.app.agent.router as router_mod
    import sky_claw.app.db.registry as registry_mod
    from sky_claw.app.db.registry import ModRegistry

    db = tmp_path / f"f01_close_fail_{objetivo}_{fase}.db"
    modulo = registry_mod if objetivo == "registry" else router_mod
    real_lock = modulo.async_bootstrap_lock
    close_instrumentado = aiosqlite.Connection.close

    if fase == "salida":
        error_primario: Exception = _fallo_de_liberacion()

        def envuelto(destino: Any, **kwargs: Any) -> Any:
            return _SalidaQueFallaGestor(real_lock(destino, **kwargs), error_primario)

        monkeypatch.setattr(modulo, "async_bootstrap_lock", envuelto)
    else:
        error_primario = sqlite3.OperationalError("fallo inyectado en DDL")

        async def falla_ddl(_self: Any, _sql: Any, *_a: Any, **_k: Any) -> Any:
            raise error_primario

        monkeypatch.setattr(aiosqlite.Connection, "executescript", falla_ddl)

    async def close_que_falla(self_conn: Any) -> Any:
        traza.registrar("close_error_inyectado", conn=traza.rotulo(self_conn))
        raise OSError("fallo inyectado al cerrar handle")

    monkeypatch.setattr(aiosqlite.Connection, "close", close_que_falla)

    consumidor: Any = ModRegistry(db) if objetivo == "registry" else _crear_router_standalone(db)
    try:
        with pytest.raises(type(error_primario)) as info:
            await consumidor.open()

        assert info.value is error_primario, f"el fallo de cierre desplazó la primaria: {info.value!r}"
        notas = " ".join(getattr(info.value, "__notes__", ()))
        assert "fallo inyectado al cerrar handle" in notas, f"faltó nota diagnóstica de cierre: {notas!r}"
        assert consumidor._conn is None, "se publicó una conexión cuyo cierre no se confirmó"
        assert len(traza.conexiones) == 1
        conn_viva = traza.conexiones[0]
        assert _handle_o_worker_activo(conn_viva, esperar_s=0.0), (
            "la prueba exige que el handle siga vivo cuando close() falla"
        )
        assert getattr(consumidor, "_conexion_en_custodia", None) is conn_viva, (
            "se abandonó la conexión viva sin custodia recuperable"
        )

        # Restaurar lock/DDL pero NO cerrar aún: reabrir DEBE fallar cerrado.
        monkeypatch.setattr(modulo, "async_bootstrap_lock", real_lock)
        with pytest.raises(RuntimeError, match="custodia"):
            await consumidor.open()
        assert consumidor._conn is None, "open() entregó conexión pese a custodia pendiente"
        assert len(traza.conexiones) == 1, "open() abrió una segunda conexión sin cerrar la custodiada"

        # Recuperación explícita vía close() cuando el cierre vuelve a funcionar.
        monkeypatch.setattr(aiosqlite.Connection, "close", close_instrumentado)
        await consumidor.close()
        assert getattr(consumidor, "_conexion_en_custodia", None) is None, "la custodia no se liberó tras cierre real"
        assert not _handle_o_worker_activo(conn_viva), "close() no cerró realmente el handle bajo custodia"

        # Ahora sí es seguro reabrir.
        monkeypatch.undo()
        await consumidor.open()
        assert consumidor._conn is not None, "no se pudo reabrir tras recuperar la custodia"
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "close", close_instrumentado)
        with contextlib.suppress(BaseException):
            await consumidor.close()
        await _cerrar_arnes(traza)


@pytest.mark.parametrize("objetivo", ["registry", "router"])
async def test_f01_standalone_cancelacion_en_cuerpo_y_durante_cierre_completa_limpieza(
    tmp_path: pathlib.Path, traza: Traza, monkeypatch: pytest.MonkeyPatch, objetivo: str
) -> None:
    """Cancelación durante el cuerpo y repetida durante el cierre completa el cierre."""
    import sky_claw.app.agent.router as router_mod
    import sky_claw.app.db.registry as registry_mod
    from sky_claw.app.db.registry import ModRegistry

    db = tmp_path / f"f01_cancel_{objetivo}.db"
    modulo = registry_mod if objetivo == "registry" else router_mod
    en_wal = asyncio.Event()
    en_close = asyncio.Event()
    liberar_close = asyncio.Event()
    close_instrumentado = aiosqlite.Connection.close

    async def wal_bloqueado(*_a: Any, **_k: Any) -> None:
        en_wal.set()
        await asyncio.sleep(60)

    async def close_lento(self_conn: Any) -> Any:
        en_close.set()
        await liberar_close.wait()
        return await close_instrumentado(self_conn)

    monkeypatch.setattr(modulo, "convertir_a_wal", wal_bloqueado)
    monkeypatch.setattr(aiosqlite.Connection, "close", close_lento)

    consumidor: Any = ModRegistry(db) if objetivo == "registry" else _crear_router_standalone(db)
    tarea = asyncio.create_task(consumidor.open())
    try:
        await asyncio.wait_for(en_wal.wait(), timeout=10.0)
        tarea.cancel()
        await asyncio.wait_for(en_close.wait(), timeout=10.0)
        # Segunda cancelación mientras close() está en vuelo: no debe abortarlo.
        tarea.cancel()
        await asyncio.sleep(0.01)
        liberar_close.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(tarea, timeout=10.0)

        assert consumidor._conn is None, "se publicó conexión tras cancelación"
        assert getattr(consumidor, "_conexion_en_custodia", None) is None
        assert traza.contar("close_fin") == 1, f"la cancelación abortó el cierre: {traza.nombres()}"
        cierre = traza.primero("close_fin")
        liberado = traza.primero("lock:liberado")
        assert cierre is not None and liberado is not None and cierre < liberado, (
            f"el cierre tras cancelación no terminó antes de liberar: {traza.nombres()}"
        )
        assert not _handle_o_worker_activo(traza.conexiones[0]), "el worker quedó vivo tras cancelación"
    finally:
        liberar_close.set()
        monkeypatch.setattr(aiosqlite.Connection, "close", close_instrumentado)
        with contextlib.suppress(BaseException):
            await consumidor.close()
        await _cerrar_arnes(traza)
