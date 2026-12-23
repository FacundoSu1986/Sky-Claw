"""R-A: el barrido de TX PENDING viejas no terminaliza la TX de un dueño vivo.

Con D-01 el ``journal.db`` es compartido por todos los procesos Sky-Claw de la
cuenta. El barrido de arranque (``OperationJournal.open`` →
``sweep_stale_pending``) era por antigüedad pura: el arranque de CUALQUIER
proceso marcaba ROLLED_BACK la TX de más de 24 h de OTRO proceso que seguía
vivo. La propiedad que se ancla:

    *una TX PENDING sólo es huérfana si su proceso dueño ya no existe*.

El barrido sólo protege si TODO productor de TX registra su dueño: el censo de
``INSERT INTO transactions`` de abajo lo congela.
"""

from __future__ import annotations

import ast
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import time

import psutil
import pytest

from sky_claw.app.db import journal as modulo_journal
from sky_claw.app.db.journal import OperationJournal, TransactionStatus

_RAIZ_REPO = pathlib.Path(__file__).resolve().parents[1]


async def _envejecer(journal: OperationJournal, tx_id: int, **dueno: object) -> None:
    """Lleva la TX a 48 h de antigüedad y, opcionalmente, reescribe su dueño."""
    sets = ["created_at = datetime('now', '-48 hours')"] + [f"{col} = ?" for col in dueno]
    assert journal._db is not None
    await journal._db.execute(
        f"UPDATE transactions SET {', '.join(sets)} WHERE transaction_id = ?",  # noqa: S608 - columnas fijas del test
        (*dueno.values(), tx_id),
    )
    await journal._db.commit()


@pytest.fixture
async def journal(tmp_path: pathlib.Path):
    j = OperationJournal(tmp_path / "journal.db")
    await j.open()
    yield j
    await j.close()


# ---------------------------------------------------------------------------
# Comportamiento en un proceso
# ---------------------------------------------------------------------------


async def test_la_tx_registra_el_pid_y_el_create_time_de_su_dueno(journal: OperationJournal) -> None:
    tx = await journal.begin_transaction("con dueño")

    assert journal._db is not None
    cursor = await journal._db.execute(
        "SELECT owner_pid, owner_create_time FROM transactions WHERE transaction_id = ?", (tx,)
    )
    pid, create_time = await cursor.fetchone()

    assert pid == os.getpid()
    assert create_time == psutil.Process(os.getpid()).create_time()


async def test_una_tx_vieja_de_dueno_vivo_no_se_barre(journal: OperationJournal) -> None:
    tx = await journal.begin_transaction("viva y vieja")
    await _envejecer(journal, tx)

    barridas = await journal.sweep_stale_pending(max_age_hours=24.0)

    assert barridas == 0
    assert (await journal.get_transaction(tx)).status is TransactionStatus.PENDING


def _create_time_anterior_al_dueño_vivo() -> float:
    """Un timestamp válido y distinto, como el de un PID reciclado."""
    return psutil.Process(os.getpid()).create_time() - 60


async def test_una_tx_vieja_de_dueno_muerto_se_barre(journal: OperationJournal) -> None:
    """PID reciclado: el ``create_time`` registrado no coincide ⇒ el dueño original murió."""
    tx = await journal.begin_transaction("huérfana")
    await _envejecer(journal, tx, owner_create_time=_create_time_anterior_al_dueño_vivo())

    barridas = await journal.sweep_stale_pending(max_age_hours=24.0)

    assert barridas == 1
    assert (await journal.get_transaction(tx)).status is TransactionStatus.ROLLED_BACK


async def test_timestamp_de_dueño_inválido_no_acredita_que_el_pid_se_recicló(journal: OperationJournal) -> None:
    tx = await journal.begin_transaction("identidad inválida")
    await _envejecer(journal, tx, owner_create_time=-1.0)

    assert await journal.sweep_stale_pending(max_age_hours=24.0) == 0
    assert (await journal.get_transaction(tx)).status is TransactionStatus.PENDING


async def test_una_tx_reciente_de_dueno_muerto_no_se_barre(journal: OperationJournal) -> None:
    """La guarda de antigüedad sigue vigente: dueño muerto no alcanza solo."""
    tx = await journal.begin_transaction("reciente")
    assert journal._db is not None
    await journal._db.execute(
        "UPDATE transactions SET owner_create_time = ? WHERE transaction_id = ?",
        (_create_time_anterior_al_dueño_vivo(), tx),
    )
    await journal._db.commit()

    assert await journal.sweep_stale_pending(max_age_hours=24.0) == 0


async def test_dueno_no_verificable_se_trata_como_vivo(
    journal: OperationJournal, monkeypatch: pytest.MonkeyPatch
) -> None:
    tx = await journal.begin_transaction("no verificable")
    await _envejecer(journal, tx, owner_create_time=_create_time_anterior_al_dueño_vivo())

    def _sin_permiso(_pid: int) -> psutil.Process:
        raise psutil.AccessDenied(_pid)

    monkeypatch.setattr("sky_claw.app.core.vida_de_proceso.psutil.Process", _sin_permiso)

    assert await journal.sweep_stale_pending(max_age_hours=24.0) == 0
    assert (await journal.get_transaction(tx)).status is TransactionStatus.PENDING


async def test_tx_legada_sin_dueno_conserva_el_barrido_por_antiguedad(journal: OperationJournal) -> None:
    """Decisión: una fila escrita antes de R-A (sin ``owner_pid``) se barre como antes.

    Sólo un proceso con código previo a R-A escribe filas sin dueño, y no se
    soporta correr versiones mezcladas sobre la misma base. Tratarlas como vivas
    las dejaría PENDING para siempre.
    """
    tx = await journal.begin_transaction("legada")
    await _envejecer(journal, tx, owner_pid=None, owner_create_time=None)

    assert await journal.sweep_stale_pending(max_age_hours=24.0) == 1


async def test_la_migracion_agrega_las_columnas_a_un_journal_previo(tmp_path: pathlib.Path) -> None:
    """Un ``journal.db`` creado antes de R-A gana las columnas al abrirse y su TX vieja se barre."""
    db = tmp_path / "previo.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE transactions (
            transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
            mod_id INTEGER,
            description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            committed_at TEXT,
            rolled_back_at TEXT
        );
        INSERT INTO transactions (description, status, created_at)
        VALUES ('previa', 'pending', datetime('now', '-48 hours'));
        """
    )
    conn.commit()
    conn.close()

    j = OperationJournal(db)
    await j.open()
    try:
        assert j._db is not None
        cursor = await j._db.execute("SELECT name FROM pragma_table_info('transactions')")
        columnas = {fila[0] async for fila in cursor}
        assert {"owner_pid", "owner_create_time"} <= columnas
        assert (await j.get_transaction(1)).status is TransactionStatus.ROLLED_BACK
    finally:
        await j.close()


# ---------------------------------------------------------------------------
# Ancla: todo productor de TX registra su dueño
# ---------------------------------------------------------------------------


def test_todo_insert_de_transacciones_registra_el_dueno() -> None:
    """Censo de ``INSERT INTO transactions`` en ``sky_claw/``, ``scripts/`` y ``local_scripts/``.

    Mismos tres árboles que el ancla de conversión WAL; congelado por igualdad.

    Un productor nuevo que no registre ``owner_pid`` dejaría filas que el barrido
    trata como legadas y terminaliza por antigüedad aunque su dueño viva.
    """
    hallados: dict[str, int] = {}
    archivos = sorted(
        archivo for base in ("sky_claw", "scripts", "local_scripts") for archivo in (_RAIZ_REPO / base).rglob("*.py")
    )
    assert archivos, "el censo no encontró fuentes: revisar las raíces"
    for archivo in archivos:
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str):
                texto = " ".join(nodo.value.split()).upper()
                if "INSERT INTO TRANSACTIONS" in texto:
                    clave = f"{archivo.relative_to(_RAIZ_REPO).as_posix()}"
                    hallados[clave] = hallados.get(clave, 0) + 1
                    assert "OWNER_PID" in texto and "OWNER_CREATE_TIME" in texto, (
                        f"{clave}: INSERT INTO transactions sin dueño"
                    )
    assert hallados == {"sky_claw/app/db/journal.py": 1}
    assert "owner_pid" in modulo_journal._INSERT_TRANSACCION_SQL


# ---------------------------------------------------------------------------
# Dos procesos OS reales sobre la base compartida (D-01)
# ---------------------------------------------------------------------------

_GUION = r"""
import asyncio, json, pathlib, sqlite3, sys, time
sys.path.insert(0, {raiz!r})
from sky_claw.app.orchestrator.supervisor import _base_de_coordinacion
from sky_claw.app.db.journal import OperationJournal

salida = pathlib.Path(sys.argv[1])
rol = sys.argv[2]
senales = pathlib.Path(sys.argv[3])

async def main():
    base = _base_de_coordinacion()
    base.mkdir(parents=True, exist_ok=True)
    journal = OperationJournal(db_path=base / "journal.db")
    await journal.open()
    if rol == "A":
        tx = await journal.begin_transaction("TX viva y vieja de A")
        conn = sqlite3.connect(base / "journal.db")
        conn.execute("UPDATE transactions SET created_at = datetime('now', '-48 hours') WHERE transaction_id = ?", (tx,))
        conn.commit()
        conn.close()
        salida.write_text(json.dumps({{"tx": tx, "base": str(base)}}), encoding="utf-8")
        (senales / "a_lista").write_text("ok", encoding="utf-8")
        while not (senales / "b_termino").exists():
            await asyncio.sleep(0.02)
    await journal.close()
    if rol != "A":
        salida.write_text(json.dumps({{"base": str(base)}}), encoding="utf-8")
        if rol == "B":
            (senales / "b_termino").write_text("ok", encoding="utf-8")

if rol == "B":
    while not (senales / "a_lista").exists():
        time.sleep(0.02)
asyncio.run(main())
"""


def _lanzar(guion: pathlib.Path, rol: str, tmp_path: pathlib.Path, entorno: dict[str, str]) -> subprocess.Popen[bytes]:
    cwd = tmp_path / f"cwd_{rol}"
    cwd.mkdir()
    return subprocess.Popen(  # noqa: S603 - argv fijo
        [sys.executable, str(guion), str(tmp_path / f"{rol}.json"), rol, str(tmp_path / "senales")],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=entorno,
        cwd=str(cwd),
    )


def _cosechar(proceso: subprocess.Popen[bytes]) -> None:
    try:
        _, err = proceso.communicate(timeout=90)
    except subprocess.TimeoutExpired:
        proceso.kill()
        proceso.communicate()
        raise
    assert proceso.returncode == 0, err.decode("utf-8", errors="replace")


def _estado(base: str, tx: int) -> tuple[str, int]:
    conn = sqlite3.connect(pathlib.Path(base) / "journal.db")
    try:
        estado = conn.execute("SELECT status FROM transactions WHERE transaction_id = ?", (tx,)).fetchone()[0]
        recibos = conn.execute("SELECT count(*) FROM stale_pending_sweep_receipts").fetchone()[0]
    finally:
        conn.close()
    return estado, recibos


def test_el_arranque_de_otro_proceso_no_barre_la_tx_vieja_de_un_dueno_vivo(tmp_path: pathlib.Path) -> None:
    """A abre una TX y la envejece 48 h sin cerrarla; B arranca (barrido) con A vivo; C arranca con A muerto.

    Antes de R-A, el arranque de B terminalizaba la TX de A. Ahora la conserva, y
    C (que arranca cuando A ya no existe) la barre como huérfana.
    """
    guion = tmp_path / "guion.py"
    guion.write_text(_GUION.format(raiz=str(_RAIZ_REPO)), encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "senales").mkdir()
    entorno = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "SKYCLAW_ISOLATED": "1"}

    proceso_a = _lanzar(guion, "A", tmp_path, entorno)
    proceso_b = _lanzar(guion, "B", tmp_path, entorno)
    try:
        _cosechar(proceso_b)
        a = json.loads((tmp_path / "A.json").read_text(encoding="utf-8"))
        assert proceso_a.poll() is None or proceso_a.returncode == 0
        estado, recibos = _estado(a["base"], a["tx"])
        assert estado == "pending", "el arranque de B terminalizó la TX de A, que seguía viva"
        assert recibos == 0
    finally:
        _cosechar(proceso_a)

    deadline = time.monotonic() + 10
    while psutil.pid_exists(proceso_a.pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    _cosechar(_lanzar(guion, "C", tmp_path, entorno))

    estado, recibos = _estado(a["base"], a["tx"])
    assert estado == "rolled_back", "con A muerto, el arranque de C debía barrer su TX huérfana"
    assert recibos == 1


# ---------------------------------------------------------------------------
# Umbral por defecto (decisión del propietario, 2026-12-04)
# ---------------------------------------------------------------------------


def test_el_umbral_por_defecto_del_sweep_es_6_horas() -> None:
    """Ninguna operación real dura más de ~6 h (DynDOLOD con listas enormes: 3-4 h).

    El umbral sólo decide cuándo una PENDING de dueño muerto (o legada, sin
    dueño) se declara huérfana: la de dueño vivo nunca se barre.
    """
    assert modulo_journal.UMBRAL_PENDING_HUERFANA_HORAS == 6.0


async def test_open_barre_la_pending_de_dueno_muerto_de_7_horas(tmp_path: pathlib.Path) -> None:
    """El arranque (``open()`` con el default) barre una huérfana de 7 h y no una de 5 h."""
    ruta = tmp_path / "journal.db"
    j = OperationJournal(ruta)
    await j.open()
    vieja = await j.begin_transaction("muerta 7 h")
    nueva = await j.begin_transaction("muerta 5 h")
    assert j._db is not None
    for tx, horas in ((vieja, 7), (nueva, 5)):
        await j._db.execute(
            "UPDATE transactions SET created_at = datetime('now', ?), owner_create_time = ? WHERE transaction_id = ?",
            (f"-{horas} hours", _create_time_anterior_al_dueño_vivo(), tx),
        )
    await j._db.commit()
    await j.close()

    j2 = OperationJournal(ruta)
    await j2.open()
    try:
        assert j2.swept_pending_transaction_ids_this_open == {vieja}
    finally:
        await j2.close()


async def test_un_sweep_cancelado_no_deja_un_rolled_back_sin_receipt(
    journal: OperationJournal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rama standalone: si el sweep se cancela entre el UPDATE y el receipt, la
    conexión hace rollback. Si no, el próximo commit de otro escritor
    confirmaría un ROLLED_BACK sin su receipt (la rama lifecycle ya lo cubre)."""
    import asyncio

    tx = await journal.begin_transaction("muerta")
    await _envejecer(journal, tx, owner_create_time=_create_time_anterior_al_dueño_vivo())

    async def _cancelar(*_a: object, **_k: object) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(journal, "_escribir_receipts_de_sweep", _cancelar)
    with pytest.raises(asyncio.CancelledError):
        await journal.sweep_stale_pending()
    monkeypatch.undo()

    await journal.begin_transaction("otro escritor")  # commitea en la misma conexión
    assert journal._db is not None
    cursor = await journal._db.execute("SELECT status FROM transactions WHERE transaction_id = ?", (tx,))
    assert (await cursor.fetchone())[0] == TransactionStatus.PENDING.value
