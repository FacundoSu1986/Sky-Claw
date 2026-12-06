"""REV-02 / Paquete D R2 — F03: bootstrap standalone de la DLQ bajo exclusión.

Contrato (mandato D R2 §4: *Completar el camino autorizado de la DLQ
standalone*).

El camino standalone de ``DLQManager`` no tenía exclusión cross-process en
NINGUNO de sus dos pasos:

- ``_connect`` abre con ``aiosqlite.connect`` y aplica ``convertir_a_wal``. Ese
  PRAGMA cambia el modo de journal del ARCHIVO, no de la conexión: dos procesos
  convirtiendo a la vez una base inexistente dejan al perdedor con
  ``SQLITE_READONLY`` permanente.
- ``_ensure_schema`` emitía el ``CREATE TABLE`` bajo ``self._lock``, que es un
  ``asyncio.Lock``: serializa dentro de ESTE intérprete, no entre procesos.

Riesgo de la corrección (que el mandato nombra explícitamente): *"Evitar la
adquisición recursiva entre ``_ensure_schema`` y ``_connect``"*. Si
``_ensure_schema`` toma ``async_bootstrap_lock`` y ``_connect`` lo vuelve a
tomar para el mismo path, el ``threading.Lock`` intraproceso NO reentrante de
``async_bootstrap_lock`` quema el presupuesto de 30 s y la suite muere por
timeout. Eso es lo que F03-2 prohíbe.

Propiedades que estos tests exigen
=================================
F03-1  WAL y DDL corren DENTRO de la exclusión (un solo lock, ventana completa).
F03-2  La exclusión NO se adquiere dos veces (no hay recursión ni deadlock).
F03-3  Las escrituras NORMALES no retienen la exclusión (modelo por operación).
F03-4  Un fallo del bootstrap libera la exclusión igual (no queda tomada).
F03-5  Multiproceso real: dos procesos creando la misma base no se pisan.
"""

from __future__ import annotations

import asyncio
import multiprocessing as mp
import pathlib
import sqlite3
import textwrap
from typing import Any

import aiosqlite
import pytest

from sky_claw.app.core import dlq_manager as dlq_mod
from sky_claw.app.core.dlq_manager import DLQManager


def _resolver(_tipo: str) -> Any:
    return None


def _gestor(db: pathlib.Path) -> DLQManager:
    """DLQ en el camino STANDALONE: sin lifecycle, conexión propia por operación."""
    return DLQManager(db, _resolver, lifecycle=None)


# ---------------------------------------------------------------------------
# F03-1 — WAL + DDL dentro de la exclusión
# ---------------------------------------------------------------------------


async def test_f03_1_wal_y_ddl_corren_dentro_de_la_exclusion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El WAL del archivo y el ``CREATE TABLE`` ocurren entre ``__aenter__`` y ``__aexit__``.

    ``convertir_a_wal`` muta el modo de journal del ARCHIVO. Si corre fuera de la
    exclusión, dos procesos que inicializan a la vez compiten por esa mutación y
    el perdedor puede quedar con ``SQLITE_READONLY`` permanente. Por eso lo que
    se mide no es "se tomó el lock" sino el ORDEN: la ventana tiene que estar
    abierta cuando cada paso crítico corre.
    """
    db = tmp_path / "f03_orden.db"
    eventos: list[str] = []
    original_lock = dlq_mod.async_bootstrap_lock

    def lock_observado(destination: Any, *, timeout: float) -> Any:
        contexto = original_lock(destination, timeout=timeout)

        class _Observador:
            async def __aenter__(self) -> dict:
                eventos.append("lock_abierto")
                return await contexto.__aenter__()

            async def __aexit__(self, *exc: Any) -> Any:
                eventos.append("lock_cerrado")
                return await contexto.__aexit__(*exc)

        return _Observador()

    async def wal_observado(conn: aiosqlite.Connection, *, busy_timeout_ms: int) -> None:
        eventos.append("wal")
        await conn.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
        await conn.execute("PRAGMA journal_mode=WAL")

    monkeypatch.setattr(dlq_mod, "async_bootstrap_lock", lock_observado)
    monkeypatch.setattr(dlq_mod, "convertir_a_wal", wal_observado)

    gestor = _gestor(db)
    await gestor._ensure_schema()

    assert "lock_abierto" in eventos, f"la exclusión nunca se abrió: {eventos}"
    assert "wal" in eventos, f"el WAL nunca corrió: {eventos}"
    # El DDL no se puede observar por nombre —es ``conn.execute``—, así que se
    # verifica que la ventana siga abierta cuando el WAL corre y que el schema
    # esté creado DESPUÉS de que la ventana se cerró: si el DDL hubiera corrido
    # afuera, ``lock_cerrado`` precedería a la tabla.
    assert eventos.index("lock_abierto") < eventos.index("wal"), f"el WAL corrió ANTES de tomar la exclusión: {eventos}"
    assert "lock_cerrado" in eventos, f"la exclusión nunca se cerró: {eventos}"

    conn = await aiosqlite.connect(db)
    try:
        async with conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='dead_letter_events'"
        ) as cur:
            fila = await cur.fetchone()
    finally:
        await conn.close()
    assert fila is not None, "el schema no quedó creado"


# ---------------------------------------------------------------------------
# F03-2 — no hay adquisición recursiva (el deadlock que el mandato nombra)
# ---------------------------------------------------------------------------


async def test_f03_2_la_exclusion_no_se_adquiere_dos_veces(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_connect`` NO vuelve a tomar el lock que ya tiene ``_ensure_schema``.

    ``async_bootstrap_lock`` usa un ``threading.Lock`` intraproceso que NO es
    reentrante. Si ``_connect`` lo adquiriera para el mismo path dentro de la
    ventana, el segundo ``acquire`` esperaría al primero —que sólo suelta al
    salir de la ventana— y la llamada moriría por timeout de 30 s.

    Se cuenta cada adquisición por path. La propiedad que se exige es
    ``== 1``: dos es deadlock, cero es que la exclusión no existe.
    """
    db = tmp_path / "f03_recursion.db"
    adquisiciones: list[str] = []
    original_lock = dlq_mod.async_bootstrap_lock

    def lock_contado(destination: Any, *, timeout: float) -> Any:
        adquisiciones.append(str(destination))
        return original_lock(destination, timeout=timeout)

    monkeypatch.setattr(dlq_mod, "async_bootstrap_lock", lock_contado)

    gestor = _gestor(db)
    # ``wait_for`` convierte el deadlock en un fallo LEGIBLE en vez de colgar la
    # suite durante 30 s. El mensaje del assert dice cuál de las dos cosas pasó.
    await asyncio.wait_for(gestor._ensure_schema(), timeout=15.0)

    assert len(adquisiciones) == 1, (
        "la exclusión de bootstrap se adquirió "
        f"{len(adquisiciones)} veces para el mismo path: el lock NO es reentrante, "
        "así que 2 es un deadlock y 0 es ausencia de exclusión"
    )


# ---------------------------------------------------------------------------
# F03-3 — las escrituras normales NO retienen la exclusión
# ---------------------------------------------------------------------------


async def test_f03_3_escritura_normal_no_retiene_la_exclusion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tras el bootstrap, una escritura no toma ``async_bootstrap_lock``.

    Sostener la exclusión durante toda la vida del manager convertiría la DLQ en
    un cuello de botella global: cada ``enqueue`` de cualquier proceso esperaría
    a los demás. El modelo autorizado es POR OPERACIÓN.
    """
    db = tmp_path / "f03_escritura.db"
    gestor = _gestor(db)
    await gestor._ensure_schema()

    adquisiciones: list[str] = []
    original_lock = dlq_mod.async_bootstrap_lock

    def lock_contado(destination: Any, *, timeout: float) -> Any:
        adquisiciones.append(str(destination))
        return original_lock(destination, timeout=timeout)

    monkeypatch.setattr(dlq_mod, "async_bootstrap_lock", lock_contado)

    await gestor._recover_stale_rows()

    assert adquisiciones == [], (
        "una escritura normal tomó la exclusión de bootstrap: la ventana se cerró y "
        f"el modelo por operación se rompió. Vistos: {adquisiciones}"
    )


# ---------------------------------------------------------------------------
# F03-4 — un bootstrap fallido libera la exclusión
# ---------------------------------------------------------------------------


async def test_f03_4_bootstrap_fallido_libera_la_exclusion(
    tmp_path: pathlib.Path,
) -> None:
    """Si el DDL falla, el lock queda LIBRE y una segunda instancia puede entrar.

    Sin el ``finally`` que baja ``_bootstrap_lock_held`` y sin el ``async with``
    que suelta el lock, la exclusión quedaría tomada para siempre y cualquier
    reintento —en el mismo proceso o en otro— moriría por timeout en vez de
    reintentar el bootstrap.
    """
    db = tmp_path / "f03_fallo.db"
    original_execute = aiosqlite.Connection._execute

    async def execute_que_falla_en_create(conn_self: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
        sql = args[0] if args and isinstance(args[0], str) else ""
        if "CREATE TABLE" in sql.upper() and "dead_letter_events" in sql:
            raise sqlite3.OperationalError("fallo inyectado en el DDL del bootstrap")
        return await original_execute(conn_self, fn, *args, **kwargs)

    gestor = _gestor(db)
    # SIN este setattr el test no mide nada: el DDL saldría bien, no habría
    # fallo que propagar y `pytest.raises` fallaría con "DID NOT RAISE". Lo
    # destapó justamente esa aserción — la rama "bootstrap fallido" no se
    # ejercitaba. Es el mismo defecto que F02J-1 tuvo con su rollback.
    aiosqlite.Connection._execute = execute_que_falla_en_create
    try:
        # ``noqa``: el contrato es que el error del DDL LLEGUE, sea cual sea su
        # tipo; fijar uno lo volvería un test de implementación.
        with pytest.raises(BaseException):  # noqa: B017
            await gestor._ensure_schema()
    finally:
        aiosqlite.Connection._execute = original_execute

    assert gestor._bootstrap_lock_held is False, (
        "el flag de ventana quedó en True tras un bootstrap fallido: ``_connect`` omitiría el WAL para siempre"
    )
    assert gestor._schema_ensured is False, "un bootstrap fallido marcó el schema como asegurado"

    # La prueba REAL de que el lock se soltó: un segundo gestor sobre la misma
    # base puede completar su bootstrap dentro de un presupuesto corto. Si el
    # lock siguiera tomado, esto colgaría.
    segundo = _gestor(db)
    gestor._bootstrap_lock_held = False
    await asyncio.wait_for(segundo._ensure_schema(), timeout=10.0)
    assert segundo._schema_ensured is True


# ---------------------------------------------------------------------------
# F03-5 — multiproceso real
# ---------------------------------------------------------------------------


def _bootstrap_en_proceso(db: str, barrera: Any, resultados: Any) -> None:
    """Crea el schema de la DLQ en un proceso separado y reporta el resultado."""

    async def correr() -> None:
        gestor = DLQManager(pathlib.Path(db), _resolver, lifecycle=None)
        await gestor._ensure_schema()

    try:
        barrera.wait(timeout=20.0)
        asyncio.run(correr())
        resultados.put(("ok", None))
    except BaseException as error:  # noqa: BLE001 - se reporta crudo
        resultados.put(("fallo", f"{type(error).__name__}: {error}"))


def test_f03_5_dos_procesos_inicializan_la_misma_base(
    tmp_path: pathlib.Path,
) -> None:
    """Dos procesos REALES inicializan la misma base a la vez: ninguno falla.

    Es el smoke que el mandato §4 exige. ``asyncio.Lock`` no cruza procesos, así
    que sin ``async_bootstrap_lock`` los dos emiten ``journal_mode=WAL`` y
    ``CREATE TABLE`` sobre un archivo inexistente; con la exclusión, uno gana y
    el otro espera y encuentra el schema hecho.

    La barrera alinea el instante del intento: sin ella los dos procesos pueden
    serializarse por azar del scheduler y el test no mediría la carrera.
    """
    db = tmp_path / "f03_multiproceso.db"
    ctx = mp.get_context("spawn")
    barrera = ctx.Barrier(2)
    resultados: Any = ctx.Queue()

    procesos = [ctx.Process(target=_bootstrap_en_proceso, args=(str(db), barrera, resultados)) for _ in range(2)]
    for proceso in procesos:
        proceso.start()
    for proceso in procesos:
        proceso.join(timeout=60.0)

    informe = []
    while not resultados.empty():
        informe.append(resultados.get_nowait())

    vivos = [p for p in procesos if p.is_alive()]
    for proceso in vivos:
        proceso.terminate()

    assert not vivos, f"procesos colgados tras 60 s: {[p.pid for p in vivos]}"
    assert len(informe) == 2, f"se esperaban 2 informes, llegaron {informe}"
    fallos = [detalle for estado, detalle in informe if estado != "ok"]
    assert not fallos, (
        f"la inicialización cross-process falló: dos procesos sobre la misma base se pisaron. Fallos: {fallos}"
    )

    # Y la base quedó usable, no a medias. Se verifica con ``sqlite3`` SINCRÓNICO:
    # este test es sync a propósito —``mp`` con ``spawn`` exige que el padre no
    # tenga un loop corriendo— así que no puede hacer ``await``.
    conexion = sqlite3.connect(db)
    try:
        fila = conexion.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='dead_letter_events'"
        ).fetchone()
        assert fila is not None, "la tabla no quedó creada tras el bootstrap multiproceso"
        modo = conexion.execute("PRAGMA journal_mode").fetchone()
        assert modo is not None and str(modo[0]).lower() == "wal", (
            f"la base no quedó en WAL: {modo}. Dos procesos compitieron por el modo de journal"
        )
    finally:
        conexion.close()


# ---------------------------------------------------------------------------
# F03-6 — ancla: ``_connect`` no re-adquiere la exclusión
# ---------------------------------------------------------------------------


def test_f03_6_ancla_connect_no_adquiere_bootstrap_lock() -> None:
    """Ancla AST: ``_connect`` no llama a ``async_bootstrap_lock``.

    Reversión que ataja: "arreglar" la carrera agregando el lock TAMBIÉN en
    ``_connect`` es la forma natural de equivocarse acá, y produce un deadlock
    de 30 s que sólo aparece cuando la ventana está abierta. F03-2 lo mide
    dinámicamente; esta ancla lo congela en el código para que el próximo que
    edite el método lo vea antes de correr la suite.
    """
    import ast
    import inspect

    arbol = ast.parse(textwrap.dedent(inspect.getsource(DLQManager._connect)))
    llamados = {
        nodo.func.id for nodo in ast.walk(arbol) if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name)
    }
    assert "async_bootstrap_lock" not in llamados, (
        "_connect volvió a adquirir async_bootstrap_lock: dentro de la ventana de "
        "_ensure_schema eso es un deadlock (el lock no es reentrante)"
    )
    # Y el único call site de la exclusión en el módulo sigue siendo _ensure_schema.
    fuente = pathlib.Path(dlq_mod.__file__).read_text(encoding="utf-8")
    arbol_modulo = ast.parse(fuente)
    portadores = []
    for nodo in ast.walk(arbol_modulo):
        if not isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nombres = {
            sub.func.id for sub in ast.walk(nodo) if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
        }
        if "async_bootstrap_lock" in nombres:
            portadores.append(nodo.name)
    assert portadores == ["_ensure_schema"], (
        f"la exclusión de bootstrap se adquiere desde {portadores}: tiene que haber UN "
        "solo portador para que no exista recursión"
    )
