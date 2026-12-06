"""REV-02 / Paquete D R2 — F02, tercer sitio: la migración standalone del journal.

Contrato (mandato D R2 §3: "*Aplicar a DLQ, DatabaseAgent, Journal migration*").

El auditor condenó ``DLQManager._ensure_schema`` por dos cosas: el ``commit()``
fuera del bloque que protegía el rollback, y el rollback envuelto en un
``suppress``. ``DatabaseAgent`` tenía una copia idéntica. ``OperationJournal``
tenía la TERCERA: en la rama sin lifecycle de ``open()`` el patrón era::

    commit_exitoso = False
    try:
        await conn.execute("BEGIN IMMEDIATE")
        await _migrar_...
        await conn.commit()
        commit_exitoso = True
    finally:
        if not commit_exitoso:
            with contextlib.suppress(sqlite3.Error):
                await conn.rollback()

Dos defectos, y el segundo es el que importa acá:

- Un ``commit`` que falló deja ``commit_exitoso`` en False, así que el
  ``finally`` SÍ intenta el rollback — pero si ese rollback también falla, el
  ``suppress`` lo traga. La transacción queda abierta sobre una conexión que el
  journal publica como ``self._db`` y que ``sweep_stale_pending`` y cada
  operación reusan: el estado sucio se hereda.
- El ``finally`` corre con la tarea ya cancelada, así que el ``await
  conn.rollback()`` puede abortarse en el primer ``await`` interno y no
  ejecutarse nunca. "Rollback intentado" no es "rollback ocurrido".

Lo que estos tests prohíben
===========================
"No declarar que un rollback ocurrió sólo porque se intentó."

Cada test mira el estado REAL de la conexión (``in_transaction``) y, cuando
inyecta un rollback fallido, exige que ESE fallo sea observable por alguna vía
legítima: viaja en la excepción, o la conexión se descarta. Nunca "se llamó a
rollback, entonces se revirtió".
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

from sky_claw.app.db import journal as journal_mod
from sky_claw.app.db.journal import OperationJournal


def _transaccion_abierta(conn: aiosqlite.Connection) -> bool:
    """Estado REAL del handle: ``True`` entre ``BEGIN`` y commit/rollback."""
    return bool(conn.in_transaction)


def _journal(db: pathlib.Path) -> OperationJournal:
    """Journal en la rama STANDALONE (``lifecycle=None``): conexión propia."""
    return OperationJournal(db, lifecycle=None)


# ---------------------------------------------------------------------------
# F02J-1 — el rollback fallido NO puede desaparecer
# ---------------------------------------------------------------------------


async def test_f02j_1_rollback_fallido_no_se_traga_en_la_migracion_standalone(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DDL falla Y el rollback falla ⇒ el fallo del rollback es observable.

    Con el ``contextlib.suppress(sqlite3.Error)`` original, el rollback fallido
    desaparecía: el llamador sólo veía el error del DDL y creía que la DB había
    quedado intacta, mientras la transacción seguía abierta sobre la conexión
    que el journal iba a publicar.
    """
    db = tmp_path / "f02j_rollback.db"
    original_execute = aiosqlite.Connection._execute
    original_rollback = aiosqlite.Connection.rollback

    async def execute_que_falla_en_migracion(conn_self: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
        sql = args[0] if args and isinstance(args[0], str) else ""
        if "ALTER TABLE artifact_evidence_resolutions" in sql:
            raise sqlite3.OperationalError("fallo inyectado en el DDL de la migración")
        return await original_execute(conn_self, fn, *args, **kwargs)

    async def rollback_que_falla(conn_self: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: el rollback no se pudo completar")

    monkeypatch.setattr(aiosqlite.Connection, "_execute", execute_que_falla_en_migracion)
    # SIN este setattr el test no mide nada: el rollback saldría bien y el
    # finalizador no tendría ningún fallo que tragarse. Era el defecto del
    # propio test —la rama "rollback fallido" nunca se ejercitaba— y lo detectó
    # la aserción, que exigía ver el mensaje del rollback en la cadena.
    monkeypatch.setattr(aiosqlite.Connection, "rollback", rollback_que_falla)
    # La migración #655 sólo corre si la tabla existe con la forma histórica.
    await _sembrar_tabla_historica(db)

    journal = _journal(db)
    try:
        with pytest.raises(BaseException) as info:
            await journal.open()
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "_execute", original_execute)
        monkeypatch.setattr(aiosqlite.Connection, "rollback", original_rollback)

    huella = _huella(info.value)
    assert "inyectado: el rollback" in huella or "rollback" in huella.lower(), (
        "el rollback falló y su fallo no aparece en la excepción propagada: el "
        f"llamador cree que la DB quedó intacta. Cadena: {huella}"
    )


# ---------------------------------------------------------------------------
# F02J-2 — fallo de BEGIN: no hay nada que revertir, y no se revierte de más
# ---------------------------------------------------------------------------


async def test_f02j_2_fallo_de_begin_propaga_sin_tocar_rollback(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``BEGIN IMMEDIATE`` falla ⇒ el error se propaga y NO se intenta rollback.

    Es la mitad complementaria: un finalizador que revierte ante un BEGIN
    fallido enmascara el error real con un ``cannot rollback - no transaction is
    active`` y borra la causa.
    """
    db = tmp_path / "f02j_begin.db"
    await _sembrar_tabla_historica(db)

    original_execute = aiosqlite.Connection._execute
    original_rollback = aiosqlite.Connection.rollback
    rollbacks: list[str] = []

    async def execute_que_falla_en_begin(conn_self: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
        sql = args[0] if args and isinstance(args[0], str) else ""
        if sql.strip().upper().startswith("BEGIN"):
            raise sqlite3.OperationalError("fallo inyectado: no se pudo abrir la transacción")
        return await original_execute(conn_self, fn, *args, **kwargs)

    async def rollback_espia(conn_self: Any) -> Any:
        rollbacks.append("rollback")
        return await original_rollback(conn_self)

    monkeypatch.setattr(aiosqlite.Connection, "_execute", execute_que_falla_en_begin)
    monkeypatch.setattr(aiosqlite.Connection, "rollback", rollback_espia)

    journal = _journal(db)
    try:
        with pytest.raises(BaseException) as info:
            await journal.open()
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "_execute", original_execute)
        monkeypatch.setattr(aiosqlite.Connection, "rollback", original_rollback)

    assert "no se pudo abrir la transacción" in _huella(info.value), (
        "el error del BEGIN se perdió: la causa real tiene que llegar al llamador"
    )
    # La aserción que GOBIERNA: ningún rollback debe intentarse. Antes de
    # agregarla el test no medía nada —un mutante que revertía siempre sobre un
    # BEGIN fallido lo dejaba en verde—, porque el `suppress` del mutante
    # tragaba el "cannot rollback - no transaction is active" y el mensaje del
    # BEGIN seguía llegando intacto al llamador. Lo que distingue el finalizador
    # correcto no es el texto de la excepción, es NO tocar la conexión.
    assert rollbacks == [], (
        "se intentó revertir una transacción que nunca se abrió: el rollback sobre una "
        f"conexión sin BEGIN es un no-op ruidoso que reemplaza la causa real. Vistos: {rollbacks}"
    )


# ---------------------------------------------------------------------------
# F02J-3 — cancelación repetida durante la finalización
# ---------------------------------------------------------------------------


async def test_f02j_3_cancelacion_repetida_no_abandona_la_finalizacion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelan dos veces mientras corre el commit: NO se revierte un commit en vuelo.

    La propiedad que se mide no es "el commit termina" —eso lo logra cualquier
    ``shield``— sino el ORDEN: el ``rollback`` no puede ejecutarse sobre una
    conexión cuyo ``commit`` todavía está corriendo. Ese intercalado es el que
    la rama standalone tenía abierto: ``asyncio.shield`` levanta
    ``CancelledError`` en el llamador al segundo ``cancel()`` y el ``finally``
    revertía mientras el commit seguía en vuelo sobre la MISMA conexión.

    Se registra el instante de cada evento (commit fin / rollback inicio) y se
    exige que ningún rollback haya empezado antes de que terminara el commit.
    """
    db = tmp_path / "f02j_cancel.db"
    await _sembrar_tabla_historica(db)

    original_commit = aiosqlite.Connection.commit
    original_rollback = aiosqlite.Connection.rollback
    commit_en_vuelo = asyncio.Event()
    eventos: list[tuple[str, bool]] = []

    async def commit_lento(conn_self: Any) -> Any:
        commit_en_vuelo.set()
        await asyncio.sleep(0.2)
        resultado = await original_commit(conn_self)
        eventos.append(("commit_fin", _transaccion_abierta(conn_self)))
        return resultado

    async def rollback_observado(conn_self: Any) -> Any:
        eventos.append(("rollback_inicio", _transaccion_abierta(conn_self)))
        return await original_rollback(conn_self)

    monkeypatch.setattr(aiosqlite.Connection, "commit", commit_lento)
    monkeypatch.setattr(aiosqlite.Connection, "rollback", rollback_observado)

    journal = _journal(db)
    tarea = asyncio.create_task(journal.open())
    try:
        await asyncio.wait_for(commit_en_vuelo.wait(), timeout=10.0)
        tarea.cancel()
        await asyncio.sleep(0.01)
        tarea.cancel()
        with contextlib.suppress(BaseException):
            await tarea

        nombres = [nombre for nombre, _ in eventos]
        assert "commit_fin" in nombres, "el commit nunca se completó: la finalización fue abandonada por la cancelación"
        primer_commit = nombres.index("commit_fin")
        revertidos_antes = [n for n in nombres[:primer_commit] if n == "rollback_inicio"]
        assert not revertidos_antes, (
            "se revirtió ANTES de que el commit terminara: el rollback se intercaló con "
            f"la transacción que estaba cerrando. Eventos: {nombres}"
        )
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "commit", original_commit)
        monkeypatch.setattr(aiosqlite.Connection, "rollback", original_rollback)
        with contextlib.suppress(BaseException):
            await journal.close()
        with contextlib.suppress(BaseException):
            await journal.close()


# ---------------------------------------------------------------------------
# F02J-6 — fallo de COMMIT: la transacción NO puede quedar abierta
# ---------------------------------------------------------------------------


async def test_f02j_6_fallo_de_commit_revierte_de_verdad(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El ``commit`` falla (no cancelación) ⇒ se revierte y ``in_transaction`` es False.

    Es el caso que el patrón original NO cubría: ``commit()`` levantaba, así que
    ``commit_exitoso`` quedaba en False y el ``finally`` intentaba el rollback
    bajo ``suppress``. Si ese rollback salía bien, la transacción se cerraba
    *de casualidad*; si fallaba, se cerraba en falso.

    Acá el rollback NO se toca (corre el real) y se mide la ÚNICA cosa que no se
    puede falsear: el estado del handle. "Se llamó a rollback" no es "se
    revirtió" (§3: *No declarar que un rollback ocurrió sólo porque se intentó*).
    """
    db = tmp_path / "f02j_commit.db"
    await _sembrar_tabla_historica(db)

    original_commit = aiosqlite.Connection.commit
    rollbacks: list[bool] = []
    estados_tras_rollback: list[bool] = []
    original_rollback = aiosqlite.Connection.rollback

    async def commit_que_falla(conn_self: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: el commit no se pudo completar")

    async def rollback_espia(conn_self: Any) -> Any:
        # Se registra el estado ANTES de revertir: si ya estaba cerrada, este
        # rollback sería un no-op y el test no probaría nada.
        rollbacks.append(_transaccion_abierta(conn_self))
        resultado = await original_rollback(conn_self)
        estados_tras_rollback.append(_transaccion_abierta(conn_self))
        return resultado

    monkeypatch.setattr(aiosqlite.Connection, "commit", commit_que_falla)
    monkeypatch.setattr(aiosqlite.Connection, "rollback", rollback_espia)

    journal = _journal(db)
    try:
        with pytest.raises(BaseException) as info:
            await journal.open()
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "commit", original_commit)
        monkeypatch.setattr(aiosqlite.Connection, "rollback", original_rollback)

    assert "el commit no se pudo completar" in _huella(info.value), (
        f"el fallo del commit no llegó al llamador: la apertura parecería exitosa. Cadena: {_huella(info.value)}"
    )
    assert rollbacks, (
        "no se intentó revertir tras un commit fallido: la transacción queda abierta y "
        "esa conexión es la que el journal publica como self._db"
    )
    assert all(rollbacks), (
        "se intentó revertir una conexión que ya no tenía transacción abierta: el rollback "
        f"fue decorativo, no restauró nada. Estados observados: {rollbacks}"
    )
    assert estados_tras_rollback == [False], (
        f"el rollback se ejecutó pero la transacción siguió abierta. Estados observados: {estados_tras_rollback}"
    )
    assert journal._db is None, (
        "la apertura fallida dejó publicada una conexión con la transacción sin finalizar: "
        "sweep_stale_pending y cada operación posterior heredarían el estado sucio"
    )


# ---------------------------------------------------------------------------
# F02J-7 — fallo de DDL con rollback SANO: la transacción se cierra de verdad
# ---------------------------------------------------------------------------


async def test_f02j_7_fallo_de_ddl_con_rollback_sano_cierra_la_transaccion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El DDL falla y el rollback funciona ⇒ ``in_transaction`` es False sobre la conexión viva.

    Control complementario de F02J-1. Allí el rollback TAMBIÉN falla y el
    requisito es que ese fallo sea observable; acá sólo falla el DDL, y el
    requisito es el opuesto: que la producción no confunda un rollback sano con
    un fallo, ni deje la transacción abierta.

    Sin este control, un finalizador que siempre declara "rollback no
    confirmado" y descarta la conexión pasaría F02J-1 sin revertir nada.
    """
    db = tmp_path / "f02j_ddl.db"
    original_execute = aiosqlite.Connection._execute
    original_rollback = aiosqlite.Connection.rollback
    estados_tras_rollback: list[bool] = []

    async def execute_que_falla_en_migracion(conn_self: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
        sql = args[0] if args and isinstance(args[0], str) else ""
        if "ALTER TABLE artifact_evidence_resolutions" in sql:
            raise sqlite3.OperationalError("fallo inyectado en el DDL de la migración")
        return await original_execute(conn_self, fn, *args, **kwargs)

    async def rollback_observado(conn_self: Any) -> Any:
        resultado = await original_rollback(conn_self)
        estados_tras_rollback.append(_transaccion_abierta(conn_self))
        return resultado

    monkeypatch.setattr(aiosqlite.Connection, "_execute", execute_que_falla_en_migracion)
    monkeypatch.setattr(aiosqlite.Connection, "rollback", rollback_observado)
    await _sembrar_tabla_historica(db)

    journal = _journal(db)
    try:
        with pytest.raises(BaseException) as info:
            await journal.open()
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "_execute", original_execute)
        monkeypatch.setattr(aiosqlite.Connection, "rollback", original_rollback)

    assert "fallo inyectado en el DDL de la migración" in _huella(info.value), (
        f"el error del DDL no llegó al llamador. Cadena: {_huella(info.value)}"
    )
    assert estados_tras_rollback == [False], (
        "el rollback sano no cerró la transacción: se ejecutó y no revirtió. "
        f"Estados observados: {estados_tras_rollback}"
    )
    assert journal._db is None, "la apertura fallida dejó la conexión publicada"


# ---------------------------------------------------------------------------
# F02J-4 — el camino feliz sigue funcionando (control negativo)
# ---------------------------------------------------------------------------


async def test_f02j_4_migracion_standalone_completa_sin_transaccion_abierta(
    tmp_path: pathlib.Path,
) -> None:
    """Control: sin fallos inyectados, la migración commitea y cierra su transacción.

    Sin este control, un finalizador que revierte SIEMPRE (y mata la migración
    buena) pasaría los tres tests anteriores.
    """
    db = tmp_path / "f02j_feliz.db"
    await _sembrar_tabla_historica(db)

    journal = _journal(db)
    try:
        await journal.open()
        assert journal._db is not None, "la apertura no publicó conexión"
        assert not _transaccion_abierta(journal._db), "la apertura dejó una transacción abierta"

        async with journal._db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='artifact_evidence_resolutions'"
        ) as cur:
            fila = await cur.fetchone()
        assert fila is not None, "la tabla no existe tras la apertura"
        assert "restored_byte_exact" in str(fila[0]), "la migración #655 no se aplicó"
    finally:
        with contextlib.suppress(BaseException):
            await journal.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _sembrar_tabla_historica(db: pathlib.Path) -> None:
    """Crea la DB con la forma HISTÓRICA de ``artifact_evidence_resolutions``.

    Es la precondición de la migración #655: una tabla con los 3 kinds
    históricos (sin ``restored_byte_exact``). Con la tabla vigente el helper
    sale por el no-op y el test no mediría nada.
    """
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(db)
    try:
        await conn.executescript(
            """
            CREATE TABLE artifact_evidence_resolutions (
                resolution_id INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id INTEGER NOT NULL,
                artifact_path TEXT NOT NULL,
                resolution_kind TEXT NOT NULL CHECK (resolution_kind IN (
                    'restored',
                    'no_artifact_demonstrated',
                    'absorbed_by_handoff'
                )),
                handoff_id INTEGER,
                resolved_at TEXT NOT NULL,
                UNIQUE(transaction_id, artifact_path)
            );
            CREATE TABLE orphan_evidence_absorptions (
                absorption_id INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id INTEGER NOT NULL,
                artifact_path TEXT NOT NULL,
                handoff_id INTEGER,
                absorbed_at TEXT NOT NULL,
                UNIQUE(transaction_id, artifact_path)
            );
            """
        )
        await conn.commit()
    finally:
        await conn.close()


def _huella(error: BaseException) -> str:
    """Cadena de tipos y mensajes de ``error``, siguiendo causas Y contextos.

    Se recorren LAS DOS aristas: ``raise X from Y`` deja ``Y`` en ``__cause__``,
    pero un ``raise`` dentro de un ``except`` deja el previo en ``__context__``.
    ``_encadenar_excepciones`` usa la segunda forma, y quedarse sólo con
    ``__cause__`` reportaba una cadena más corta que la real — que es
    exactamente el modo de falla que este test existe para NO tener.
    """
    partes: list[str] = []
    vistos: set[int] = set()

    def _recorrer(actual: BaseException | None) -> None:
        if actual is None or id(actual) in vistos or len(partes) >= 12:
            return
        vistos.add(id(actual))
        partes.append(f"{type(actual).__name__}: {actual}")
        # PROFUNDIDAD sobre ``__cause__`` antes de mirar ``__context__``: la
        # cadena declarada es la que gobierna. Un recorrido por niveles dejaba
        # el ``__context__`` del mismo nodo antes que su propia causa y, con el
        # tope de 12, empujaba el eslabón profundo (p. ej. el del rollback)
        # fuera del informe.
        _recorrer(actual.__cause__)
        _recorrer(actual.__context__)

    _recorrer(error)
    return " | ".join(partes)


def test_f02j_5_el_driver_de_migracion_es_el_que_usa_open() -> None:
    """Ancla: ``open()`` invoca el driver y NO re-escribe la finalización a mano.

    Reversión que ataja: volver al patrón ``commit_exitoso`` /
    ``contextlib.suppress(sqlite3.Error)`` dentro de ``open()`` dejaría los tests
    dinámicos de arriba en verde si el driver siguiera existiendo sin usarse.
    """
    import ast
    import inspect

    arbol_clase = ast.parse(inspect.getsource(journal_mod.OperationJournal))
    metodo_open = next(
        nodo for nodo in ast.walk(arbol_clase) if isinstance(nodo, ast.AsyncFunctionDef) and nodo.name == "open"
    )
    llamados = {
        nodo.func.id for nodo in ast.walk(metodo_open) if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name)
    }
    assert "_ejecutar_migraciones_en_transaccion_propia" in llamados, (
        "open() dejó de usar el driver transaccional: la finalización volvió a escribirse a mano"
    )

    codigo_open = ast.unparse(metodo_open)
    assert "commit_exitoso" not in codigo_open, (
        "open() volvió al patrón 'commit_exitoso' (el finally que revierte sólo si no commiteó)"
    )


# ---------------------------------------------------------------------------
# F02J-8 — cancelación durante el BEGIN de la migración standalone
# ---------------------------------------------------------------------------


async def test_f02j_8_cancelacion_durante_begin_standalone_no_publica_conexion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Contrato de cierre de Journal ante cancelación en el ``BEGIN``.

    §1 de D R3 lo pide explícitamente: "Examina también el ``BEGIN`` de la
    migración standalone de Journal y demuestra su contrato de cierre ante
    cancelación."

    La rama standalone NO puede prometer un rollback confirmado —la conexión se
    descarta y el ``close()`` hace un rollback implícito que nadie observa—. Lo
    que SÍ promete, y es lo que se mide acá, es más fuerte que un rollback:
    la conexión **no se publica** y el cierre se declara salida de emergencia en
    vez de fingir una reversión. Un consumidor no puede heredar la transacción
    porque nunca ve la conexión.

    La ventana es real, no simulada: ``aiosqlite.Connection._execute`` encola el
    trabajo (``_tx.put_nowait``) ANTES de ``await future``, y el hilo worker
    ejecuta ``function()`` aunque el ``await`` haya muerto. Se replica ese
    encolado sobre la cola real.
    """
    db = tmp_path / "f02j_8.db"
    await _sembrar_tabla_historica(db)

    original_execute = aiosqlite.Connection._execute
    entrado = asyncio.Event()
    liberar = asyncio.Event()
    ejecutado = threading.Event()
    transaccion_tras_begin: list[bool] = []

    async def execute_diferido(conn_self: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
        sql = args[0] if args and isinstance(args[0], str) else ""
        if sql.strip().upper().startswith("BEGIN"):

            def _trabajo() -> Any:
                try:
                    resultado = fn(*args, **kwargs)
                    transaccion_tras_begin.append(bool(conn_self.in_transaction))
                    return resultado
                finally:
                    ejecutado.set()

            future = asyncio.get_running_loop().create_future()
            conn_self._tx.put_nowait((future, _trabajo))
            entrado.set()
            await liberar.wait()
            return await future
        return await original_execute(conn_self, fn, *args, **kwargs)

    monkeypatch.setattr(aiosqlite.Connection, "_execute", execute_diferido)

    journal = _journal(db)
    try:
        tarea = asyncio.create_task(journal.open())
        await asyncio.wait_for(entrado.wait(), timeout=20.0)
        tarea.cancel()
        liberar.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(tarea, timeout=20.0)
        assert await asyncio.to_thread(ejecutado.wait, 20.0)
        assert transaccion_tras_begin == [True], (
            f"el escenario no abrió la transacción antes de cancelar: {transaccion_tras_begin}"
        )

        # El contrato: la conexión NO se publica. Esto es lo que impide que la
        # transacción residual se herede — es más fuerte que revertir.
        assert journal._db is None, (
            "se publicó una conexión tras una apertura cancelada: el consumidor "
            "heredaría la transacción que el BEGIN dejó abierta"
        )
        # Y no se finge una reversión: se declara salida de emergencia.
        assert "salida de emergencia, no una reversión confirmada" in caplog.text, (
            f"el cierre se presentó como reversión confirmada cuando nadie la observó. Log capturado: {caplog.text!r}"
        )
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "_execute", original_execute)
        with contextlib.suppress(BaseException):
            await journal.close()
