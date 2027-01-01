"""REV-02/C4 — integración productiva de ``async_bootstrap_lock`` en Locks y Journal.

Qué se prueba acá y por qué así
===============================

``DistributedLockManager.initialize()`` y ``OperationJournal.open()`` tenían, en
su camino standalone, una ventana de bootstrap cross-process sin exclusión.
``self._conn_lock``/``self._lock`` son ``asyncio.Lock`` POR PROCESO: serializan
dentro del intérprete y no dicen nada sobre un segundo proceso que abra la
misma base a la vez. En esa ventana ``convertir_a_wal`` cambia el modo de
journal del ARCHIVO y el DDL del schema compite con el del otro proceso; el
perdedor puede quedar con ``SQLITE_READONLY`` permanente o un schema a medias.

Estas pruebas fijan el CONTRATO de la integración, no la implementación:

1. la exclusión se toma ANTES de ``connect``;
2. DDL y commit ocurren DENTRO de la exclusión;
3. la conexión NO se publica si el bootstrap falla;
4. una cancelación tras abrir y antes de publicar cierra la conexión propia;
5. el cierre físico es PRODUCTIVO (se instrumenta ``aiosqlite.Connection.close``,
   no el método del consumidor, que podría no llamarlo);
6. no quedan workers non-daemon abandonados;
7. la exclusión se libera tras cualquier fallo terminal, y un tercero puede
   adquirirla después;
8. ``SQLITE_READONLY`` legítimo sigue siendo terminal: no se reabre ni se
   reintenta;
9. ``BUSY``/``LOCKED`` conservan su tratamiento;
10. los contratos de D-01 no se alteran;
11. la rama con lifecycle no cambia de comportamiento (queda pendiente para el
    Paquete D, sin regresión).

Instrumentación: por qué ``aiosqlite.Connection.close``
------------------------------------------------------
Instrumentar ``OperationJournal.close()`` mediría el método del CONSUMIDOR: un
consumidor que nunca lo llame parecería limpio. Lo que hay que demostrar es que
el descriptor físico se cerró. Por eso se parchea
``aiosqlite.Connection.close`` (el método de la clase, visto por todas las
instancias) y se cuenta cada invocación real.

Los contadores se llevan con trazas ORDENADAS y con identidad de objeto, no con
un entero suelto: un contador no distingue "se cerró la conexión A" de "se cerró
la conexión A y se reutilizó su descriptor para B". La traza conserva
``id(conn)`` para separar esas dos historias.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import pathlib
import sqlite3
import threading
import time
from typing import Any

import aiosqlite
import pytest

from sky_claw.app.core import bootstrap_lock as bl
from sky_claw.app.db.journal import (
    JournalBootstrapError,
    JournalConnectionError,
    OperationJournal,
)
from sky_claw.app.db.locks import (
    DistributedLockManager,
    LockBootstrapError,
)

# =============================================================================
# Instrumentación: traza ordenada de aperturas, SQL y cierres
# =============================================================================

#: Contador ORDENADO compartido por TODAS las ``TrazaSQLite`` de un mismo test.

#: Raíz del PERFIL REAL. Ningún test de este módulo puede escribir ahí.
_PERFIL_REAL = pathlib.Path.home() / ".sky_claw" / "state"


def _esta_debajo(ruta: pathlib.Path, raiz: pathlib.Path) -> bool:
    """¿``ruta`` está dentro de ``raiz``? Comparación por partes resueltas."""
    try:
        ruta.resolve().relative_to(raiz.resolve())
    except (ValueError, OSError):
        return False
    return True


def _lockfiles_del_perfil_real() -> set[str]:
    """Nombres de los ``.lock`` que hay HOY en el perfil real del usuario.

    Se usa como CONTROL de contaminación: se toma antes y después de una
    operación y se exige que el conjunto no crezca. Es más fuerte que asumir
    que el fixture de aislamiento funciona, porque mide el efecto observable
    sobre el perfil real.
    """
    carpeta = _PERFIL_REAL / "bootstrap_locks"
    if not carpeta.exists():
        return set()
    return {p.name for p in carpeta.glob("*.lock")}


#: El aislamiento de ``runtime_state_dir`` NO se define acá.
#:
#: ``tests/conftest.py`` ya lo hace con ``_aislar_estado_durable_de_runtime``
#: (autouse, function-scoped, vía ``monkeypatch``). Duplicarlo en este módulo
#: fue un error propio: un fixture de módulo asigna la clase ANTES de que el de
#: conftest la sustituya por test, y al restaurar deja el valor equivocado. La
#: forma correcta es CONSUMIR el aislamiento existente y verificarlo, no
#: reimplementarlo.


#: Un contador por instancia no permitiría afirmar orden entre dos trazas
#: distintas (la de SQLite y la del mecanismo de exclusión): cada una arrancaría
#: en 1 y comparar ``seq`` mezclaría historias ajenas. El orden real lo da una
#: fuente ÚNICA. Se reinicia en cada test desde el fixture ``traza``.
_ORDEN_GLOBAL = 0


def _siguiente_orden() -> int:
    global _ORDEN_GLOBAL
    _ORDEN_GLOBAL += 1
    return _ORDEN_GLOBAL


class TrazaSQLite:
    """Traza ORDENADA de las operaciones SQLite reales de un test.

    El número de orden sale de :data:`_ORDEN_GLOBAL`, compartido entre todas las
    trazas del mismo test: es lo que permite afirmar orden *entre* la traza del
    mecanismo de exclusión y la de SQLite ("el lock se tomó antes del connect"),
    no sólo presencia.

    ``_rotulos`` mapea ``id(conn)`` a un rótulo estable por objeto: dos
    conexiones distintas con descriptores reciclados por el SO tienen ``id``
    distintos mientras vivan, así que sirve para distinguir historias.
    """

    def __init__(self) -> None:
        self.eventos: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._rotulos: dict[int, str] = {}

    def _rotulo(self, conn: object) -> str:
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

    def todos(self, nombre: str) -> list[dict[str, Any]]:
        return [e for e in self.eventos if e["evento"] == nombre]

    def contar(self, nombre: str) -> int:
        return len(self.todos(nombre))

    def cierres_de(self, conn: object) -> int:
        rotulo = self._rotulos.get(id(conn))
        if rotulo is None:
            return 0
        return sum(1 for e in self.todos("close") if e.get("conn") == rotulo)


def secuencia_combinada(*trazas: TrazaSQLite) -> list[str]:
    """Nombres de evento de todas las trazas, ordenados por el contador GLOBAL.

    Es la única lectura válida del orden entre trazas: se ordena por ``seq``, no
    por ``t`` (``time.monotonic()`` en Windows tiene granularidad de ~15 ms, así
    que dos eventos consecutivos comparten marca y el sort por tiempo es
    inestable).
    """
    eventos = [e for t in trazas for e in t.eventos]
    eventos.sort(key=lambda e: e["seq"])
    return [e["evento"] for e in eventos]


@pytest.fixture()
def traza(monkeypatch: pytest.MonkeyPatch) -> TrazaSQLite:
    """Parchea ``aiosqlite.Connection.close`` y ``connect`` para trazar de verdad.

    Se parchea el método de la CLASE: ``open()`` instancia conexiones nuevas y
    no hay otro punto donde interceptar el cierre físico. El patch restaura el
    original al terminar el test (monkeypatch), así que no contamina a otros
    módulos ni a otras pruebas.
    """
    global _ORDEN_GLOBAL
    _ORDEN_GLOBAL = 0
    t = TrazaSQLite()

    close_original = aiosqlite.Connection.close
    connect_original = aiosqlite.connect

    async def close_trazado(self: aiosqlite.Connection) -> None:
        rotulo = t._rotulo(self)
        t.registrar("close", conn=rotulo)
        try:
            await close_original(self)
        finally:
            t.registrar("close_fin", conn=rotulo)

    def connect_trazado(*args: Any, **kwargs: Any) -> Any:
        t.registrar("connect", destino=str(args[0]) if args else None)
        return connect_original(*args, **kwargs)

    monkeypatch.setattr(aiosqlite.Connection, "close", close_trazado)
    monkeypatch.setattr(aiosqlite, "connect", connect_trazado)
    return t


@pytest.fixture()
def traza_lock(monkeypatch: pytest.MonkeyPatch) -> TrazaSQLite:
    """Traza el mecanismo de exclusión inyectando un observador.

    ``bootstrap_lock`` expone ``_observador`` como seam privada de diagnóstico
    (no contrato público). Se usa acá para obtener el orden real de
    ``intento``/``adquirido``/``liberado`` sin tener que instrumentar bytes.
    """
    t = TrazaSQLite()
    anterior = bl._observador

    def observador(nombre: str, meta: dict[str, Any]) -> None:
        t.registrar(f"lock:{nombre}", **{k: v for k, v in meta.items() if k in ("recurso", "clave")})

    bl._observador = observador
    try:
        yield t
    finally:
        bl._observador = anterior


# =============================================================================
# Utilidades de base
# =============================================================================


def _tablas(db: pathlib.Path) -> set[str]:
    with contextlib.closing(sqlite3.connect(str(db))) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _journal_mode(db: pathlib.Path) -> str:
    with contextlib.closing(sqlite3.connect(str(db))) as conn:
        return str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()


def _workers_non_daemon() -> list[str]:
    """Nombres de hilos vivos non-daemon, salvo el principal.

    Un worker ``aiosqlite`` abandonado bloquea la salida del proceso (el defecto
    que documenta el propio módulo). ``non_daemon`` cuenta como abandono porque
    el worker NO debería sobrevivir a un ``close()`` productivo.
    """
    return [h.name for h in threading.enumerate() if not h.daemon and h is not threading.main_thread()]


def _workers_por_ident() -> dict[int | None, str]:
    """Hilos non-daemon identificados por ``ident``, no por nombre.

    El nombre no identifica: dos workers distintos se llaman igual. Para afirmar
    "no quedó ninguno NUEVO" hace falta la identidad del hilo.
    """
    return {h.ident: h.name for h in threading.enumerate() if not h.daemon and h is not threading.main_thread()}


def _esperar_sin_workers_nuevos(previos: set[int | None], limite_s: float = 5.0) -> dict[int | None, str]:
    """Espera ACOTADA a que los workers non-daemon vuelvan al baseline.

    ``aiosqlite.Connection.close()`` señala al worker y éste termina en un
    instante posterior: afirmar "no quedó ninguno" en el mismo tick sería una
    carrera del arnés, no un defecto del producto. Se espera hasta ``limite_s``
    y se devuelve lo que siga vivo — si algo sobrevive al límite, es abandono
    real y el test falla con el nombre del hilo.
    """
    fin = time.monotonic() + limite_s
    while True:
        nuevos = {i: n for i, n in _workers_por_ident().items() if i not in previos}
        if not nuevos or time.monotonic() >= fin:
            return nuevos
        time.sleep(0.01)


# =============================================================================
# C2.1 — aislamiento del perfil real (el lockfile NO va al perfil)
# =============================================================================


@pytest.mark.asyncio
async def test_c2_1_el_lockfile_de_bootstrap_cae_en_el_estado_aislado(tmp_path: pathlib.Path) -> None:
    """``initialize()`` escribe su lockfile BAJO el estado aislado, no en el perfil.

    ``async_bootstrap_lock`` deriva el directorio de ``runtime_state_dir()``, NO
    de la ruta de la base: redirigir la base a ``tmp_path`` **no** redirige el
    lockfile. Sin el aislamiento de ``conftest.py``, cada ``initialize()``
    standalone dejaría un ``.lock`` de 0 bytes en ``~/.sky_claw/state``.

    El control es doble: (a) el lockfile aparece bajo el estado redirigido, y
    (b) el conjunto de ``.lock`` del perfil real NO crece. (b) es el que importa
    — mide el efecto observable, no la intención del fixture.
    """
    from sky_claw.config import SystemPaths

    estado = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
    assert not _esta_debajo(estado, _PERFIL_REAL), (
        f"runtime_state_dir apunta al perfil real: {estado} — falta el aislamiento de conftest"
    )

    antes = _lockfiles_del_perfil_real()
    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)
    try:
        await manager.initialize()
    finally:
        await manager.close()

    lockfiles = sorted((estado / "bootstrap_locks").glob("*.lock"))
    assert lockfiles, f"no se creó ningún lockfile bajo el estado aislado ({estado / 'bootstrap_locks'})"

    despues = _lockfiles_del_perfil_real()
    nuevos = despues - antes
    assert not nuevos, f"la corrida contaminó el perfil real con lockfiles nuevos: {sorted(nuevos)}"


def test_c2_1_el_estado_aislado_no_es_el_perfil_real() -> None:
    """Control negativo: ``runtime_state_dir`` NO apunta al perfil del usuario.

    Si el aislamiento de ``conftest.py`` no estuviera activo, este assert falla
    y delata que todo el módulo escribiría en el HOME del desarrollador.
    """
    from sky_claw.config import SystemPaths

    efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
    assert not _esta_debajo(efectivo, _PERFIL_REAL), f"runtime_state_dir apunta al perfil real: {efectivo}"
    # D-01 cuelga de la misma raíz: se demuestra, no se supone.
    for nombre, obtenido in (
        ("lock_state_dir", SystemPaths.lock_state_dir()),
        ("cutover_declaration_dir", SystemPaths.cutover_declaration_dir()),
    ):
        ruta = pathlib.Path(str(obtenido)).resolve()
        assert _esta_debajo(ruta, efectivo), f"{nombre} no cuelga del estado redirigido: {ruta}"
        assert not _esta_debajo(ruta, _PERFIL_REAL), f"{nombre} apunta al perfil real: {ruta}"


# =============================================================================
# C4.1 — exclusión efectiva ANTES de connect
# =============================================================================


@pytest.mark.asyncio
async def test_locks_adquiere_exclusion_antes_de_connect(
    tmp_path: pathlib.Path, traza: TrazaSQLite, traza_lock: TrazaSQLite
) -> None:
    """``initialize()`` toma el lock ANTES de abrir el descriptor.

    Es el requisito central de C3: si el ``connect`` ocurriera primero, el
    proceso ya estaría tocando el archivo cuando otro hace lo mismo — y
    ``convertir_a_wal`` opera sobre el archivo, no sobre la conexión.
    """
    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)
    try:
        await manager.initialize()
    finally:
        await manager.close()

    # El orden se lee por el contador GLOBAL compartido, no por ``t``: en
    # Windows ``time.monotonic()`` tiene granularidad de ~15 ms y dos eventos
    # consecutivos comparten marca (sort inestable ⇒ falso rojo).
    nombres = secuencia_combinada(traza, traza_lock)

    assert "lock:adquirido" in nombres, "no se observó la adquisición de la exclusión"
    assert "connect" in nombres, "no se observó la apertura de la conexión"
    assert nombres.index("lock:adquirido") < nombres.index("connect"), (
        f"la exclusión se adquirió DESPUÉS del connect: {nombres}"
    )


@pytest.mark.asyncio
async def test_journal_adquiere_exclusion_antes_de_connect(
    tmp_path: pathlib.Path, traza: TrazaSQLite, traza_lock: TrazaSQLite
) -> None:
    """``open()`` del journal: misma garantía que el manager de locks."""
    db = tmp_path / "journal.db"
    journal = OperationJournal(db)
    try:
        await journal.open()
    finally:
        await journal.close()

    nombres = secuencia_combinada(traza, traza_lock)

    assert "lock:adquirido" in nombres
    assert "connect" in nombres
    assert nombres.index("lock:adquirido") < nombres.index("connect"), (
        f"la exclusión se adquirió DESPUÉS del connect: {nombres}"
    )


# =============================================================================
# C4.2 — DDL y commit DENTRO de la exclusión
# =============================================================================


@pytest.mark.asyncio
async def test_locks_ddl_corre_dentro_de_la_exclusion(
    tmp_path: pathlib.Path, traza: TrazaSQLite, traza_lock: TrazaSQLite
) -> None:
    """El ``executescript`` del schema ocurre con la exclusión tomada.

    ``executescript`` emite un COMMIT implícito. Si corriera fuera de la
    exclusión, otro proceso podría estar escribiendo el mismo esquema en ese
    instante exacto.
    """
    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)
    try:
        await manager.initialize()
        # Verificación REAL: el schema existe y la tabla es consultable.
        conn = manager._ensure_conn()
        async with conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='resource_locks'") as cur:
            filas = [r async for r in cur]
        assert filas, "resource_locks no existe tras initialize()"
    finally:
        await manager.close()

    nombres = secuencia_combinada(traza, traza_lock)

    adq = nombres.index("lock:adquirido")
    lib = nombres.index("lock:liberado")
    # El DDL no deja un evento propio en la traza SQLite (executescript no pasa
    # por Connection.execute), así que se acota por la ventana del lock: el
    # connect debe caer dentro y la liberación después del trabajo.
    assert adq < nombres.index("connect") < lib, f"el connect/DDL no quedó dentro de la ventana de exclusión: {nombres}"


@pytest.mark.asyncio
async def test_journal_ddl_y_commit_corren_dentro_de_la_exclusion(
    tmp_path: pathlib.Path, traza: TrazaSQLite, traza_lock: TrazaSQLite
) -> None:
    """El journal sostiene la exclusión hasta el commit de la migración.

    El journal hace más trabajo durante el bootstrap que el manager de locks:
    schema + migración ``BEGIN IMMEDIATE``/commit. Todo eso debe quedar dentro
    de la exclusión, porque la migración ejecuta DDL (ALTER/CREATE/DROP).
    """
    db = tmp_path / "journal.db"
    journal = OperationJournal(db)
    try:
        await journal.open()
        assert journal._db is not None, "open() no publicó la conexión"
        assert "transactions" in _tablas(db), "el schema no se creó"
    finally:
        await journal.close()

    nombres = secuencia_combinada(traza, traza_lock)

    assert "lock:adquirido" in nombres and "lock:liberado" in nombres
    adq = nombres.index("lock:adquirido")
    lib = nombres.index("lock:liberado")
    assert adq < nombres.index("connect") < lib, f"el connect no quedó dentro de la ventana de exclusión: {nombres}"


# =============================================================================
# C4.3 — la conexión NO se publica si el bootstrap falla
# =============================================================================


@pytest.mark.asyncio
async def test_locks_no_publica_conexion_si_falla_el_ddl(tmp_path: pathlib.Path) -> None:
    """Un fallo del DDL deja ``_conn is None`` y la conexión cerrada.

    Publicar una conexión sin schema convertiría el reintento en un no-op sobre
    una base inútil (defecto #473/#474). Con la exclusión de por medio el
    requisito no cambia: el fallo debe ser limpio igual.

    **El parche va en un ``pytest.MonkeyPatch.context()`` propio, no en el
    fixture ``monkeypatch``.** El fixture es ÚNICO por test, así que
    ``monkeypatch.undo()`` revertiría también el aislamiento de
    ``runtime_state_dir`` que aplica ``conftest.py`` — y el reintento de abajo
    escribiría en el perfil real del usuario. Ya ocurrió: tres lockfiles
    aparecieron en ``~/.sky_claw/state/bootstrap_locks`` por exactamente esto.
    El contexto restaura SÓLO lo que él mismo parcheó.
    """
    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)

    async def executescript_que_falla(conn: Any, sql: str, *a: Any, **k: Any) -> None:
        raise sqlite3.OperationalError("fallo inyectado en el DDL")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(aiosqlite.Connection, "executescript", executescript_que_falla)
        with pytest.raises(sqlite3.OperationalError):
            await manager.initialize()

    assert manager._conn is None, "se publicó una conexión tras un bootstrap fallido"
    # Un reintento debe volver a intentar de verdad (no un no-op silencioso).
    # El parche ya está revertido por el contexto: no se usa ``undo()``.
    await manager.initialize()
    try:
        assert manager._conn is not None, "el reintento no reabrió la base"
        assert "resource_locks" in _tablas(db)
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_journal_no_publica_conexion_si_falla_la_migracion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El journal tampoco publica ``_db`` si la migración falla."""
    db = tmp_path / "journal.db"
    journal = OperationJournal(db)

    import sky_claw.app.db.journal as journal_mod

    async def migracion_que_falla(conn: Any) -> None:
        raise journal_mod.JournalTransactionError("migración inyectada como fallo")

    monkeypatch.setattr(journal_mod, "_migrar_resoluciones_legacy_en_conn", migracion_que_falla)

    with pytest.raises(JournalConnectionError):
        await journal.open()

    assert journal._db is None, "se publicó una conexión tras una migración fallida"


# =============================================================================
# C4.4/C4.5 — cancelación tras abrir y antes de publicar; cierre productivo
# =============================================================================


@pytest.mark.asyncio
async def test_locks_cancelacion_tras_connect_cierra_la_conexion_propia(
    tmp_path: pathlib.Path, traza: TrazaSQLite
) -> None:
    """Cancelar entre ``connect`` y la publicación cierra el descriptor físico.

    La cancelación se inyecta en el punto exacto: ``executescript`` espera a
    que la tarea sea cancelada. Sin el ``except BaseException`` de la rama
    standalone, la conexión quedaría abierta y sin dueño (worker non-daemon
    vivo bloqueando la salida del proceso).
    """
    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)
    conectado = asyncio.Event()

    async def executescript_cancelable(conn: Any, sql: str, *a: Any, **k: Any) -> None:
        conectado.set()
        await asyncio.sleep(3600)  # se cancela acá

    original = aiosqlite.Connection.executescript
    aiosqlite.Connection.executescript = executescript_cancelable  # type: ignore[method-assign]
    try:
        tarea = asyncio.create_task(manager.initialize())
        await asyncio.wait_for(conectado.wait(), timeout=30)
        tarea.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tarea
    finally:
        aiosqlite.Connection.executescript = original  # type: ignore[method-assign]

    assert manager._conn is None, "la cancelación publicó la conexión"
    assert traza.contar("connect") == 1, "se abrió más de una conexión"
    assert traza.contar("close") >= 1, f"la cancelación no cerró la conexión físicamente; eventos={traza.nombres()}"


@pytest.mark.asyncio
async def test_journal_cancelacion_tras_connect_cierra_la_conexion_propia(
    tmp_path: pathlib.Path, traza: TrazaSQLite
) -> None:
    """Mismo requisito para el journal, en su punto equivalente."""
    db = tmp_path / "journal.db"
    journal = OperationJournal(db)
    conectado = asyncio.Event()

    async def executescript_cancelable(conn: Any, sql: str, *a: Any, **k: Any) -> None:
        conectado.set()
        await asyncio.sleep(3600)

    original = aiosqlite.Connection.executescript
    aiosqlite.Connection.executescript = executescript_cancelable  # type: ignore[method-assign]
    try:
        tarea = asyncio.create_task(journal.open())
        await asyncio.wait_for(conectado.wait(), timeout=30)
        tarea.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tarea
    finally:
        aiosqlite.Connection.executescript = original  # type: ignore[method-assign]

    assert journal._db is None, "la cancelación publicó la conexión"
    assert traza.contar("close") >= 1, f"la cancelación no cerró la conexión físicamente; eventos={traza.nombres()}"


# =============================================================================
# C4.6 — sin workers non-daemon abandonados
# =============================================================================


@pytest.mark.asyncio
async def test_locks_no_deja_workers_non_daemon_tras_el_ciclo(tmp_path: pathlib.Path) -> None:
    """``initialize()`` + ``close()`` no dejan hilos que bloqueen la salida."""
    antes = set(_workers_non_daemon())
    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)
    await manager.initialize()
    await manager.close()
    # El cierre de aiosqlite es asíncrono en el hilo del worker: se le da un
    # margen acotado sin dormir en bucle.
    for _ in range(200):
        if set(_workers_non_daemon()) <= antes:
            break
        await asyncio.sleep(0.01)
    assert set(_workers_non_daemon()) <= antes, f"quedaron workers non-daemon: {set(_workers_non_daemon()) - antes}"


@pytest.mark.asyncio
async def test_journal_no_deja_workers_non_daemon_tras_el_ciclo(tmp_path: pathlib.Path) -> None:
    """Misma garantía para el journal."""
    antes = set(_workers_non_daemon())
    db = tmp_path / "journal.db"
    journal = OperationJournal(db)
    await journal.open()
    await journal.close()
    for _ in range(200):
        if set(_workers_non_daemon()) <= antes:
            break
        await asyncio.sleep(0.01)
    assert set(_workers_non_daemon()) <= antes, f"quedaron workers non-daemon: {set(_workers_non_daemon()) - antes}"


# =============================================================================
# C4.7 — liberación tras fallo terminal; un tercero puede adquirir después
# =============================================================================


@pytest.mark.asyncio
async def test_locks_libera_la_exclusion_tras_un_fallo_terminal(tmp_path: pathlib.Path) -> None:
    """Tras un fallo del bootstrap, OTRO actor puede tomar la exclusión.

    Es la prueba de que el ``finally`` del context manager hace su trabajo: si
    el cerrojo intraproceso quedara tomado, la siguiente adquisición moriría
    por timeout y el producto quedaría inutilizable hasta reiniciar.

    El parche vive en su propio ``pytest.MonkeyPatch.context()``: ``undo()``
    sobre el fixture compartido revertiría además el aislamiento de
    ``runtime_state_dir`` de ``conftest.py`` y el reintento escribiría en el
    perfil real.
    """
    db = tmp_path / "locks.db"

    async def executescript_que_falla(conn: Any, sql: str, *a: Any, **k: Any) -> None:
        raise sqlite3.OperationalError("fallo inyectado")

    manager = DistributedLockManager(db)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(aiosqlite.Connection, "executescript", executescript_que_falla)
        with pytest.raises(sqlite3.OperationalError):
            await manager.initialize()

    # Un tercero (acá: un manager nuevo sobre la MISMA base) debe poder entrar.
    tercero = DistributedLockManager(db)
    try:
        await asyncio.wait_for(tercero.initialize(), timeout=60)
        assert tercero._conn is not None
        assert "resource_locks" in _tablas(db)
    finally:
        await tercero.close()


@pytest.mark.asyncio
async def test_journal_libera_la_exclusion_tras_un_fallo_terminal(tmp_path: pathlib.Path) -> None:
    """Idem para el journal: el lockfile no queda tomado tras un fallo."""
    db = tmp_path / "journal.db"

    import sky_claw.app.db.journal as journal_mod

    async def migracion_que_falla(conn: Any) -> None:
        raise journal_mod.JournalTransactionError("fallo inyectado en la migración")

    journal = OperationJournal(db)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(journal_mod, "_migrar_resoluciones_legacy_en_conn", migracion_que_falla)
        with pytest.raises(JournalConnectionError):
            await journal.open()

    tercero = OperationJournal(db)
    try:
        await asyncio.wait_for(tercero.open(), timeout=60)
        assert tercero._db is not None
        assert "transactions" in _tablas(db)
    finally:
        await tercero.close()


# =============================================================================
# C4.8 — SQLITE_READONLY legítimo: terminal, sin reapertura ni reintento
# =============================================================================


@pytest.mark.asyncio
async def test_locks_readonly_legitimo_es_terminal_sin_reapertura(
    tmp_path: pathlib.Path, traza: TrazaSQLite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un ``READONLY`` real no se convierte en reintento ni en reapertura.

    Es la trampa clásica: "como falló, lo reintento". Un ``SQLITE_READONLY``
    significa que el archivo no admite escritura (permisos, volumen de sólo
    lectura, atributo): reintentar no lo arregla y esconde la causa. Con la
    exclusión de por medio el riesgo aumenta — un lock liberado y readquirido
    en bucle convertiría un error terminal en un cuelgue.
    """
    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)

    async def converter_que_da_readonly(conn: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("attempt to write a readonly database")

    import sky_claw.app.db.locks as locks_mod

    monkeypatch.setattr(locks_mod, "convertir_a_wal", converter_que_da_readonly)

    with pytest.raises(sqlite3.OperationalError) as excinfo:
        await manager.initialize()

    assert "readonly" in str(excinfo.value).lower()
    assert manager._conn is None
    # Exactamente UN connect y UN cierre: no hubo reapertura.
    assert traza.contar("connect") == 1, f"hubo reapertura tras READONLY: {traza.nombres()}"
    assert traza.contar("close") == 1, f"la conexión no se cerró exactamente una vez: {traza.nombres()}"


@pytest.mark.asyncio
async def test_journal_readonly_legitimo_es_terminal_sin_reapertura(
    tmp_path: pathlib.Path, traza: TrazaSQLite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Idem para el journal: ``READONLY`` no se reintenta."""
    db = tmp_path / "journal.db"
    journal = OperationJournal(db)

    async def converter_que_da_readonly(conn: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("attempt to write a readonly database")

    import sky_claw.app.db.journal as journal_mod

    monkeypatch.setattr(journal_mod, "convertir_a_wal", converter_que_da_readonly)

    with pytest.raises(JournalConnectionError) as excinfo:
        await journal.open()

    # La cadena causal conserva el error SQLite original.
    actual: BaseException | None = excinfo.value
    texto = []
    while actual is not None:
        texto.append(str(actual))
        actual = actual.__cause__
    assert any("readonly" in t.lower() for t in texto), f"se perdió la causa READONLY: {texto}"
    assert journal._db is None
    assert traza.contar("connect") == 1, f"hubo reapertura tras READONLY: {traza.nombres()}"
    assert traza.contar("close") == 1, f"la conexión no se cerró exactamente una vez: {traza.nombres()}"


# =============================================================================
# C4.9 — BUSY / LOCKED conservan su tratamiento
# =============================================================================


@pytest.mark.asyncio
async def test_locks_busy_no_se_confunde_con_readonly(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``SQLITE_BUSY`` no se reclasifica: la excepción sube con su código.

    La distinción importa porque ``busy_timeout`` es un parámetro legítimo de
    reintento interno de SQLite, mientras ``READONLY`` es terminal. Si la
    integración tradujera todo a un único error, se perdería esa distinción.
    """
    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)

    async def converter_que_da_busy(conn: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    import sky_claw.app.db.locks as locks_mod

    monkeypatch.setattr(locks_mod, "convertir_a_wal", converter_que_da_busy)

    with pytest.raises(sqlite3.OperationalError) as excinfo:
        await manager.initialize()

    assert "locked" in str(excinfo.value).lower()
    assert "readonly" not in str(excinfo.value).lower()
    assert manager._conn is None


# =============================================================================
# C4.10 — contratos de D-01 preservados
# =============================================================================


def test_d01_lock_state_dir_sigue_colgando_de_runtime_state_dir() -> None:
    """La integración NO crea una base de coordinación alternativa.

    ``async_bootstrap_lock`` escribe en ``runtime_state_dir()/bootstrap_locks``,
    hermano de ``lock_state_dir()`` (``runtime_state_dir()/locks``). Ninguna de
    las dos rutas se toca acá; la prueba fija la relación para que un cambio
    futuro no la mueva en silencio.
    """
    from sky_claw.config import SystemPaths

    runtime = pathlib.Path(str(SystemPaths.runtime_state_dir()))
    locks = pathlib.Path(str(SystemPaths.lock_state_dir()))
    declaracion = pathlib.Path(str(SystemPaths.cutover_declaration_dir()))

    assert locks.parent == runtime, f"lock_state_dir dejó de colgar de runtime_state_dir: {locks}"
    assert declaracion.parent == runtime, f"cutover_declaration_dir dejó de colgar de runtime_state_dir: {declaracion}"
    assert locks != declaracion


def test_d01_la_exclusion_de_bootstrap_no_escribe_en_lock_state_dir(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El lockfile de bootstrap vive en ``bootstrap_locks``, no en ``locks/``.

    Confundir ambas carpetas significaría que REV-02 está usando la base de
    coordinación de D-01 como si fuera suya.

    ``_ruta_lock`` resuelve la raíz vía ``SystemPaths.runtime_state_dir()``, que
    apunta al PERFIL REAL. Si el test no lo redirige, ``bootstrap_locks`` se
    crearía de verdad en ``~/.sky_claw/state`` — exactamente lo que el mandato
    prohíbe. Por eso se parchea ``runtime_state_dir`` a nivel de clase y se
    demuestra que la ruta obtenida cae bajo ``tmp_path``.
    """
    from sky_claw.app.core import bootstrap_lock as bl_mod
    from sky_claw.config import SystemPaths

    autorizada = (tmp_path / "state").resolve()
    autorizada.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: autorizada))

    # Se DEMUESTRA que el redireccionamiento tomó efecto: si no, el test estaría
    # escribiendo en el perfil real sin saberlo.
    efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
    assert efectivo == autorizada, f"runtime_state_dir no quedó redirigido: {efectivo}"

    destino = tmp_path / "algo.db"
    _, clave = bl_mod._identidad(destino)
    ruta = bl_mod._ruta_lock(destino)

    assert ruta.name == f"{clave}.lock"
    assert ruta.parent.name == "bootstrap_locks", f"el lockfile fue a parar a {ruta.parent}"
    assert ruta.parent.parent.name == "state", f"la raíz no es state/: {ruta}"
    # Y la carpeta D-01 de coordinación NO es la de bootstrap.
    assert ruta.parent != pathlib.Path(str(SystemPaths.lock_state_dir())).resolve()


# =============================================================================
# C4.11 — la rama con lifecycle toma la exclusión de bootstrap (contrato D1/D2)
# =============================================================================


@pytest.mark.asyncio
async def test_locks_con_lifecycle_toma_exclusion_de_bootstrap_secuencial(
    tmp_path: pathlib.Path, traza_lock: TrazaSQLite
) -> None:
    """La rama lifecycle ADQUIERE el bootstrap, dos veces y SIN anidar.

    CAMBIO DE EXPECTATIVA — viene del Paquete D1/D2, no de C3
    ---------------------------------------------------------
    Esta prueba afirmaba ``lock:adquirido == 0``: que la rama lifecycle *no*
    tomaba la exclusión y que ese hermano cross-process "era alcance del Paquete
    D". Paquete D lo implementó: ``initialize()`` con lifecycle entra por
    ``DatabaseLifecycleManager.bootstrap_operation`` (``locks.py``), que compone
    ``path → conexión → bootstrap``. Se actualiza la expectativa al contrato D;
    no hay regresión de producción detrás de este cambio.

    Qué se exige ahora, y por qué cada cosa
    ---------------------------------------
    1. **Dos adquisiciones, no cero ni una.** ``bootstrap_operation`` resuelve la
       conexión con ``_resolve_connection`` ANTES de tomar su propio bootstrap; en
       la primera apertura eso entra a ``_init_single``, que toma y **suelta** su
       exclusión. Son dos adquisiciones secuenciales, no una reentrada.
    2. **Secuenciales, no anidadas.** La primera se libera ANTES de que empiece la
       segunda. Si se anidaran, el ``threading.Lock`` intraproceso —que NO es
       reentrante— agotaría el timeout; pero además una liberación fuera de orden
       dejaría un proceso externo creyendo tenerla. Se afirma el orden sobre
       ``intento``, que marca el arranque de cada adquisición.
    3. **Sobre el MISMO recurso.** Dos locks de paths distintos "adquiridos" no
       protegen nada compartido.
    4. **Balanceadas.** Cada ``adquirido`` tiene su ``liberado``: una fuga
       intraproceso bloquearía al siguiente llamador durante 30 s.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "locks_lifecycle.db"
    lifecycle = DatabaseLifecycleManager()
    manager = DistributedLockManager(db, lifecycle=lifecycle)
    try:
        await manager.initialize()
        assert manager._conn is not None
        assert "resource_locks" in _tablas(db)
    finally:
        await manager.close()
        await lifecycle.shutdown_all()

    intentos = traza_lock.todos("lock:intento")
    adquiridos = traza_lock.todos("lock:adquirido")
    liberados = traza_lock.todos("lock:liberado")

    assert len(adquiridos) == 2, (
        "la rama lifecycle debe adquirir la exclusión una vez por _init_single y "
        f"otra por bootstrap_operation (D1/D2): {traza_lock.nombres()}"
    )
    assert len(liberados) == len(adquiridos), f"adquisiciones sin liberar (fuga): {traza_lock.nombres()}"

    # (2) El arranque de la segunda adquisición ocurre DESPUÉS de la liberación
    # de la primera. ``intento`` marca el arranque: si se anidara, el segundo
    # ``intento`` precedería al primer ``liberado``.
    assert len(intentos) == 2, f"se esperaba un ``intento`` por adquisición: {traza_lock.nombres()}"
    primero_liberado = liberados[0]["seq"]
    segundo_intento = intentos[1]["seq"]
    assert primero_liberado < segundo_intento, (
        "las dos adquisiciones se solapan (anidadas): el ``threading.Lock`` "
        f"intraproceso no es reentrante. Orden: {traza_lock.nombres()}"
    )

    # (3) Ambas sobre el recurso canónico de la base, no sobre dos distintas.
    recurso_real = os.path.normcase(os.path.abspath(str(db)))
    assert len({os.path.normcase(a["recurso"]) for a in adquiridos}) == 1, (
        f"las adquisiciones fueron sobre recursos distintos: {[a['recurso'] for a in adquiridos]}"
    )
    assert os.path.normcase(adquiridos[0]["recurso"]) == recurso_real, (
        f"la exclusión se tomó sobre {adquiridos[0]['recurso']}, no sobre {recurso_real}"
    )


# =============================================================================
# C4 extras — propagación distinguible y contrato de error
# =============================================================================


@pytest.mark.asyncio
async def test_locks_timeout_de_bootstrap_es_un_error_propio(tmp_path: pathlib.Path) -> None:
    """Agotar el presupuesto de exclusión produce ``LockBootstrapError``.

    Se retiene la exclusión desde otra tarea del mismo proceso (cerrojo
    intraproceso) y se pide un ``timeout`` diminuto. El llamador debe recibir un
    error que diga "no pude bootstrapear", no un ``SQLITE_*`` ni un
    ``LockAcquisitionError`` (que describe leases de negocio).
    """
    db = tmp_path / "locks.db"

    sostenida = asyncio.Event()
    liberar = asyncio.Event()

    async def retener() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30):
            sostenida.set()
            await liberar.wait()

    retenedor = asyncio.create_task(retener())
    await asyncio.wait_for(sostenida.wait(), timeout=30)
    try:
        manager = DistributedLockManager(db)
        with pytest.raises(LockBootstrapError) as excinfo:
            await bl_timeout_init(manager, timeout=0.05)
        assert manager._conn is None, "se publicó una conexión pese al timeout de bootstrap"
        assert isinstance(excinfo.value.__cause__, bl.BootstrapLockError), (
            f"la causa debería ser BootstrapLockError: {excinfo.value.__cause__!r}"
        )
        # La firma promete un ``Path``, igual que ``JournalBootstrapError``.
        assert excinfo.value.db_path == db
    finally:
        liberar.set()
        await asyncio.wait_for(retenedor, timeout=30)


async def bl_timeout_init(manager: DistributedLockManager, *, timeout: float) -> None:
    """Inicializa forzando un presupuesto de exclusión diminuto.

    ``_TIMEOUT_BOOTSTRAP_S`` es una constante del módulo; para probar el camino
    de timeout sin esperar 30s se sustituye temporalmente y se restaura.
    """
    import sky_claw.app.db.locks as locks_mod

    original = locks_mod._TIMEOUT_BOOTSTRAP_S
    locks_mod._TIMEOUT_BOOTSTRAP_S = timeout
    try:
        await manager.initialize()
    finally:
        locks_mod._TIMEOUT_BOOTSTRAP_S = original


@pytest.mark.asyncio
async def test_journal_timeout_de_bootstrap_es_un_error_propio(tmp_path: pathlib.Path) -> None:
    """Idem para el journal: ``JournalBootstrapError``, subclase de connection error."""
    db = tmp_path / "journal.db"

    sostenida = asyncio.Event()
    liberar = asyncio.Event()

    async def retener() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30):
            sostenida.set()
            await liberar.wait()

    retenedor = asyncio.create_task(retener())
    await asyncio.wait_for(sostenida.wait(), timeout=30)
    try:
        journal = OperationJournal(db)
        import sky_claw.app.db.journal as journal_mod

        original = journal_mod._TIMEOUT_BOOTSTRAP_S
        journal_mod._TIMEOUT_BOOTSTRAP_S = 0.05
        try:
            with pytest.raises(JournalBootstrapError) as excinfo:
                await journal.open()
        finally:
            journal_mod._TIMEOUT_BOOTSTRAP_S = original

        assert journal._db is None
        # Sigue siendo un JournalConnectionError: los llamadores existentes que
        # capturan esa base no se rompen.
        assert isinstance(excinfo.value, JournalConnectionError)
        assert isinstance(excinfo.value.__cause__, bl.BootstrapLockError)
        assert excinfo.value.db_path == db
    finally:
        liberar.set()
        await asyncio.wait_for(retenedor, timeout=30)


# =============================================================================
# C4 — cierre productivo: el descriptor NO queda abierto tras el ciclo normal
# =============================================================================


@pytest.mark.asyncio
async def test_locks_cierre_productivo_del_propio_descriptor(tmp_path: pathlib.Path, traza: TrazaSQLite) -> None:
    """``close()`` cierra la conexión realmente, y sólo una vez por objeto."""
    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)
    await manager.initialize()
    conn = manager._conn
    assert conn is not None
    await manager.close()

    assert manager._conn is None
    assert traza.cierres_de(conn) == 1, f"la conexión propia no se cerró exactamente una vez: {traza.nombres()}"


@pytest.mark.asyncio
async def test_journal_cierre_productivo_del_propio_descriptor(tmp_path: pathlib.Path, traza: TrazaSQLite) -> None:
    """Idem para el journal."""
    db = tmp_path / "journal.db"
    journal = OperationJournal(db)
    await journal.open()
    conn = journal._db
    assert conn is not None
    await journal.close()

    assert journal._db is None
    assert traza.cierres_de(conn) == 1, f"la conexión propia no se cerró exactamente una vez: {traza.nombres()}"


# =============================================================================
# C4 — la conexión sigue abierta y usable DESPUÉS del bootstrap
# =============================================================================


@pytest.mark.asyncio
async def test_locks_la_conexion_sigue_utilizable_tras_liberar_la_exclusion(tmp_path: pathlib.Path) -> None:
    """Liberar la exclusión no cierra nada: la conexión queda operativa.

    El lock protege el bootstrap, no la vida de la conexión. Tras
    ``initialize()`` se debe poder ejecutar SQL de negocio.
    """
    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)
    try:
        await manager.initialize()
        assert _journal_mode(db) == "wal", "el journal_mode del archivo no quedó en WAL"
        # Operación real de negocio: adquirir y soltar una lease.
        await manager.acquire_lock("recurso-de-prueba", "agente-1")
        await manager.release_lock("recurso-de-prueba", "agente-1")
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_journal_la_conexion_sigue_utilizable_tras_liberar_la_exclusion(tmp_path: pathlib.Path) -> None:
    """Idem para el journal: tras ``open()`` se puede escribir una transacción."""
    db = tmp_path / "journal.db"
    journal = OperationJournal(db)
    try:
        await journal.open()
        tx = await journal.begin_transaction("prueba-c4")
        assert tx > 0
        await journal.commit_transaction(tx)
    finally:
        await journal.close()


# =============================================================================
# C-R1-01 — PUBLICACIÓN ATÓMICA: si falla la SALIDA de la exclusión, no se publica
# =============================================================================
#
# El defecto que estos tests fijan: ``initialize()`` publicaba ``self._conn``
# DENTRO del ``async with`` de la exclusión. Si el contexto fallaba al SALIR
# —después de un bootstrap SQLite exitoso—, el método levantaba
# ``LockBootstrapError`` pero dejaba ``self._conn`` publicado. El reintento
# entraba por el atajo ``if self._conn is not None: return`` y devolvía éxito
# SIN inicializar nada: una instancia que se declara lista sobre una conexión
# cuyo estado de propiedad es inconsistente.
#
# La corrección es de ORDEN, no de mecanismo:
#   conexión local → bootstrap protegido → salida satisfactoria → publicación.
# Si la salida falla, se cierra la conexión propia, se conserva la excepción
# primaria y el sentinel queda sin publicar.


class _ExclusionConSalidaFallida:
    """Exclusión real que libera de verdad y DESPUÉS falla al salir.

    Es la inyección controlada que pide C-R1-01. Se delega la liberación al
    contexto real para que la exclusión quede efectivamente suelta —el
    reintento tiene que poder adquirirla— y recién entonces se levanta el error
    inyectado. ``observar_salida`` corre con la exclusión AÚN tomada y antes de
    liberarla: es el punto exacto donde se detecta una publicación prematura.
    """

    def __init__(self, interno: Any, observar_salida: Any = None) -> None:
        self._interno = interno
        self._observar_salida = observar_salida

    async def __aenter__(self) -> Any:
        return await self._interno.__aenter__()

    async def __aexit__(self, *exc: Any) -> Any:
        if self._observar_salida is not None:
            self._observar_salida()
        # La salida del contexto SÍ ocurre (permite liberar la exclusión) y después
        # se lanza: así el fallo es de la SALIDA, no de la sección protegida.
        await self._interno.__aexit__(*exc)
        raise OSError("fallo inyectado al salir de la exclusión de bootstrap")


@pytest.mark.asyncio
async def test_cr1_01_no_publica_la_conexion_si_falla_la_salida_de_la_exclusion(
    tmp_path: pathlib.Path, traza: TrazaSQLite, traza_lock: TrazaSQLite
) -> None:
    """Fallo al SALIR del contexto ⇒ ``_conn`` None, conexión cerrada, sin workers.

    Demuestra las cuatro cosas que el mandato exige: sentinel sin publicar,
    ownership consistente, cierre efectivo y ausencia de workers non-daemon
    abandonados. El control de publicación prematura se toma DENTRO del
    ``__aexit__``, con la exclusión todavía tomada: ahí ``_conn`` ya debe ser
    ``None``.
    """
    import sky_claw.app.db.locks as locks_mod

    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)
    real = locks_mod.async_bootstrap_lock
    publicaciones_al_salir: list[Any] = []
    hilos_antes = set(_workers_por_ident())

    conectadas: list[Any] = []
    connect_previo = aiosqlite.connect

    def connect_contado(*args: Any, **kwargs: Any) -> Any:
        conn = connect_previo(*args, **kwargs)
        conectadas.append(conn)
        return conn

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            locks_mod,
            "async_bootstrap_lock",
            lambda *a, **k: _ExclusionConSalidaFallida(
                real(*a, **k), observar_salida=lambda: publicaciones_al_salir.append(manager._conn)
            ),
        )
        mp.setattr(aiosqlite, "connect", connect_contado)
        with pytest.raises(OSError, match="fallo inyectado"):
            await manager.initialize()

    # 1. Control negativo de PUBLICACIÓN PREMATURA: al salir del contexto, con la
    #    exclusión tomada, la conexión NO estaba publicada.
    assert publicaciones_al_salir == [None], f"la conexión se publicó DENTRO de la exclusión: {publicaciones_al_salir}"
    # 2. Sentinel sin publicar y ownership consistente.
    assert manager._conn is None, "quedó publicada una conexión de un bootstrap que falló al salir"
    assert manager._owns_conn is False, "el ownership quedó marcado pese al fallo de salida"
    # 3. Cierre EFECTIVO de la conexión propia (una sola apertura, un solo cierre).
    assert len(conectadas) == 1, f"aperturas inesperadas: {len(conectadas)}"
    assert traza.cierres_de(conectadas[0]) == 1, "la conexión propia no se cerró al fallar la salida"
    # 4. Ningún worker non-daemon abandonado (espera acotada: el worker de
    #    aiosqlite termina en un instante posterior al close, no en el mismo tick).
    sobrantes = _esperar_sin_workers_nuevos(hilos_antes)
    assert not sobrantes, f"quedaron workers non-daemon abandonados: {sobrantes}"

    # 5. El reintento hace una inicialización REAL, no un no-op sobre el sentinel.
    #    El conteo de aperturas sale de la TRAZA (sobrevive al contexto de
    #    parcheo); el contador local se desinstala con el ``mp.context()``.
    await manager.initialize()
    try:
        assert manager._conn is not None, "el reintento no publicó la conexión"
        assert manager._owns_conn is True, "el reintento no marcó ownership"
        assert traza.contar("connect") == 2, "el reintento no volvió a conectar: fue un no-op"
        assert "resource_locks" in _tablas(db), "el reintento no ejecutó el DDL del schema"
        assert _journal_mode(db) == "wal", "el reintento no dejó el archivo en WAL"
    finally:
        await manager.close()
    assert manager._conn is None


@pytest.mark.asyncio
async def test_cr1_01_el_fallo_de_salida_no_impide_que_un_tercero_adquiera(
    tmp_path: pathlib.Path,
) -> None:
    """La excepción primaria se conserva y la exclusión queda realmente suelta.

    Si la salida fallida dejara el byte-lock tomado, el reintento (o un tercero)
    no podría adquirirlo y el error sería otro. Se verifica con una adquisición
    independiente sobre el MISMO recurso y con un presupuesto corto.
    """
    import sky_claw.app.db.locks as locks_mod
    from sky_claw.app.core.bootstrap_lock import async_bootstrap_lock

    db = tmp_path / "locks.db"
    manager = DistributedLockManager(db)
    real = locks_mod.async_bootstrap_lock

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(locks_mod, "async_bootstrap_lock", lambda *a, **k: _ExclusionConSalidaFallida(real(*a, **k)))
        with pytest.raises(OSError, match="fallo inyectado"):
            await manager.initialize()

    # Un tercero adquiere el MISMO recurso: la exclusión quedó suelta.
    async with async_bootstrap_lock(db, timeout=5.0):
        pass


# =============================================================================
# C-R1-02 — DESCARGA DE JOURNAL DENTRO DE LA EXCLUSIÓN
# =============================================================================
#
# El defecto que estos tests fijan: ante un fallo INTERNO del bootstrap,
# ``open()`` salía del ``async with`` de la exclusión y recién después corría
# ``_descartar_apertura_fallida(conn)``. Entre liberar y cerrar, otro proceso
# podía adquirir la exclusión y observar el archivo todavía abierto por esta
# instancia en un estado a medio construir.
#
# La corrección es de ORDEN: la conexión propia fallida se descarta ANTES de
# liberar. El cierre físico se mide con ``aiosqlite.Connection.close`` y el
# orden contra la liberación con el contador GLOBAL compartido: ``close_fin``
# tiene que ocurrir antes de ``lock:liberado``.

#: Excepción que debe salir del contrato público para cada inyección.
_EXCEPCION_ESPERADA: dict[str, type[BaseException]] = {
    "wal": JournalConnectionError,
    "ddl": JournalConnectionError,
    "migracion": JournalConnectionError,
    "cancelacion": asyncio.CancelledError,
}


@contextlib.contextmanager
def _fallo_inyectado(caso: str) -> Any:
    """Inyecta UN fallo interno del bootstrap, sin tocar producción.

    Cada caso rompe una etapa DISTINTA para que el test discrimine de verdad:
    un solo punto de inyección no probaría que la descarga cubre todas las
    etapas. La cancelación usa ``CancelledError`` porque es la que tiene
    precedencia propia y no puede quedar enmascarada por la limpieza.
    """
    import sky_claw.app.db.journal as jmod

    with pytest.MonkeyPatch.context() as mp:

        async def falla_wal(*_a: Any, **_k: Any) -> None:
            raise sqlite3.OperationalError("fallo inyectado en WAL")

        async def falla_migracion(*_a: Any, **_k: Any) -> None:
            raise sqlite3.OperationalError("fallo inyectado en migración")

        async def falla_cancelacion(*_a: Any, **_k: Any) -> None:
            raise asyncio.CancelledError()

        if caso == "wal":
            mp.setattr(jmod, "convertir_a_wal", falla_wal)
        elif caso == "migracion":
            mp.setattr(jmod, "_migrar_esquema_resoluciones_655_en_conn", falla_migracion)
        elif caso == "cancelacion":
            mp.setattr(jmod, "convertir_a_wal", falla_cancelacion)
        elif caso == "ddl":

            async def falla_ddl(self: Any, sql: Any, *a: Any, **k: Any) -> Any:
                raise sqlite3.OperationalError("fallo inyectado en DDL")

            mp.setattr(aiosqlite.Connection, "executescript", falla_ddl)
        else:  # pragma: no cover - guarda del propio arnés
            raise AssertionError(f"caso de inyección desconocido: {caso}")
        yield


@pytest.mark.parametrize("caso", ["wal", "ddl", "migracion", "cancelacion"])
@pytest.mark.asyncio
async def test_cr1_02_descarta_la_conexion_antes_de_liberar_la_exclusion(
    caso: str, tmp_path: pathlib.Path, traza: TrazaSQLite, traza_lock: TrazaSQLite
) -> None:
    """Fallo en WAL, DDL, migración o cancelación ⇒ descarga ANTES de liberar.

    Se exige el cierre COMPLETADO (``close_fin``), no sólo iniciado: un
    ``close`` que arranca y no termina dejaría el descriptor abierto igual.
    """
    db = tmp_path / f"journal_{caso}.db"
    diario = OperationJournal(db)

    with _fallo_inyectado(caso), pytest.raises(_EXCEPCION_ESPERADA[caso]):
        await diario.open()

    # Sin publicación parcial.
    assert diario._db is None, f"[{caso}] quedó publicada una conexión fallida"
    assert diario._owns_conn is False, f"[{caso}] el ownership quedó marcado"

    secuencia = secuencia_combinada(traza, traza_lock)
    assert "close" in secuencia, f"[{caso}] no se inició el cierre de la conexión propia"
    assert "close_fin" in secuencia, f"[{caso}] el cierre no llegó a completarse"
    assert "lock:liberado" in secuencia, f"[{caso}] la exclusión no se liberó (¿fuga de lock?)"
    assert secuencia.index("close_fin") < secuencia.index("lock:liberado"), (
        f"[{caso}] la conexión se descartó DESPUÉS de liberar la exclusión: {secuencia}"
    )


@pytest.mark.asyncio
async def test_cr1_02_fallo_al_salir_de_la_exclusion_tambien_descarta(
    tmp_path: pathlib.Path, traza: TrazaSQLite, traza_lock: TrazaSQLite
) -> None:
    """Si lo que falla es la SALIDA del contexto, la conexión se descarta igual.

    Acá el orden ``cierre → liberación`` es imposible de invertir por
    definición: la liberación ES lo que falla. Lo que sí se exige es que la
    conexión propia se cierre y que el sentinel no quede publicado — el mismo
    contrato que C-R1-01 fija para Locks.
    """
    import sky_claw.app.db.journal as jmod

    db = tmp_path / "journal_salida.db"
    diario = OperationJournal(db)
    real = jmod.async_bootstrap_lock

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(jmod, "async_bootstrap_lock", lambda *a, **k: _ExclusionConSalidaFallida(real(*a, **k)))
        with pytest.raises(OSError, match="fallo inyectado"):
            await diario.open()

    assert diario._db is None, "quedó publicada una conexión de un bootstrap que falló al salir"
    assert diario._owns_conn is False
    secuencia = secuencia_combinada(traza, traza_lock)
    assert "close_fin" in secuencia, f"la conexión propia no se cerró: {secuencia}"


@pytest.mark.asyncio
async def test_cr1_02_no_cierra_la_conexion_del_lifecycle(tmp_path: pathlib.Path, traza: TrazaSQLite) -> None:
    """Un fallo en la rama lifecycle NO cierra una conexión ajena.

    ``_descartar_apertura_fallida`` sólo cierra si ``_owns_conn``. Con lifecycle
    el ownership es del manager común: cerrarla acá rompería a todos los demás
    consumidores de esa conexión singleton.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

    db = tmp_path / "journal_lifecycle.db"
    lifecycle = DatabaseLifecycleManager()
    diario = OperationJournal(db, lifecycle=lifecycle)

    async def falla_ddl(self: Any, sql: Any, *a: Any, **k: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado en DDL")

    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(aiosqlite.Connection, "executescript", falla_ddl)
            with pytest.raises(JournalConnectionError):
                await diario.open()

        assert diario._db is None
        assert diario._owns_conn is False, "la rama lifecycle no debe adoptar ownership"

        # La conexión del manager sigue VIVA y usable: no se cerró por detrás.
        async with lifecycle.operation(db) as conn:
            cursor = await conn.execute("SELECT 1")
            try:
                fila = await cursor.fetchone()
            finally:
                await cursor.close()
            # ``row_factory`` es ``sqlite3.Row``: se compara por contenido.
            assert fila is not None and tuple(fila) == (1,)
    finally:
        await lifecycle.shutdown_all()


# =============================================================================
# C-R1-03 — el oráculo de la campaña rechaza lo que debe rechazar
# =============================================================================


def test_cr1_03_el_oraculo_rechaza_los_controles_negativos() -> None:
    """El MISMO oráculo de la campaña real rechaza cada fallo fabricado.

    Sin este control, un oráculo que acepta todo declararía limpias las 80
    carreras sin distinguir nada. Cada caso muta UN aspecto del caso válido y
    exige su código de rechazo: cierre prematuro, contención no demostrada,
    solapamiento protegido, error terminal, exit no exitoso, esquema incorrecto,
    evidencia incompleta y artefacto preexistente.
    """
    import importlib.util

    ruta = pathlib.Path(__file__).resolve().parent / "carreras_rev02_package_c" / "carrera_padre.py"
    spec = importlib.util.spec_from_file_location("carrera_padre_cr1", ruta)
    assert spec is not None and spec.loader is not None
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)

    resultado = modulo.controles_negativos()
    fallidos = [c for c in resultado["casos"] if not c["correcto"]]
    assert resultado["todos_correctos"], f"el oráculo no rechazó: {fallidos}"
    assert len(resultado["casos"]) >= 8, f"faltan controles negativos: {len(resultado['casos'])}"
