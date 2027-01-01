"""
Sistema de Journaling para operaciones de archivos.
Implementación asíncrona usando aiosqlite.

Este módulo proporciona un registro durable de todas las operaciones
de archivos realizadas, permitiendo rollback completo de transacciones.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import pathlib
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

import aiosqlite

from sky_claw.app.core.bootstrap_lock import BootstrapLockError, async_bootstrap_lock
from sky_claw.app.core.db_lifecycle import (
    BUSY_TIMEOUT_POR_DEFECTO_MS,
    DatabaseConnectionQuarantinedError,
    DatabaseLifecycleManager,
    DatabaseLifecycleShuttingDownError,
    DatabaseWalRecoveryError,
    convertir_a_wal,
)
from sky_claw.app.core.vida_de_proceso import identidad_del_proceso_actual, proceso_dueno_sigue_vivo
from sky_claw.app.db.handoffs import (
    _INSERT_HANDOFF_SQL,
    _SELECT_HANDOFF_ACTIVO_SQL,
    ARTIFACT_RESOLUTIONS_INDEX_DDL,
    ARTIFACT_RESOLUTIONS_INDEX_NAME,
    ARTIFACT_RESOLUTIONS_SCHEMA_SQL,
    ARTIFACT_RESOLUTIONS_TABLE_DDL,
    HANDOFFS_SCHEMA_SQL,
    ORPHAN_ABSORPTIONS_SCHEMA_SQL,
    SWEEP_RECEIPTS_SCHEMA_SQL,
    ArtifactResolutionKind,
    DeploymentHandoff,
    HandoffState,
    SweepReceiptState,
    clave_de_artifact,
    fila_de_registro,
    handoff_desde_fila,
)

logger = logging.getLogger(__name__)

#: REV-02/C3: presupuesto del bootstrap exclusivo de la base. Cubre SÓLO la
#: ventana connect + WAL + PRAGMAs + DDL + migración, no la vida de la conexión.
#: Es deliberadamente distinto del TTL de negocio del ``DistributedLockManager``:
#: agotarlo significa que otro proceso lleva demasiado tiempo abriendo la base,
#: no contención normal de operaciones.
_TIMEOUT_BOOTSTRAP_S: float = 30.0


# =============================================================================
# IDENTIDAD FÍSICA ÚNICA (F-002, patch 0006) y SQL de receipts
# =============================================================================
#
# El ownership del handoff y el oracle de orphans comparan con la MISMA
# función — ``clave_de_artifact`` (resolve + normcase) — para el target
# configurado y para cada string histórico del ActionManifest (que se
# canonicaliza al LEERSE; la historia almacenada no se toca). Una
# normalización hermana que NO resolvía links hizo que un MO2 configurado vía
# symlink/junction diera hit en el lookup y miss en el oracle (false green).


def _canonica_y_prefijo(objetivo: str) -> tuple[str, str]:
    """Identidad física del objetivo + su prefijo para el matching por subtree."""
    canonica = clave_de_artifact(pathlib.Path(objetivo))
    return canonica, canonica + ("\\" if "\\" in canonica else "/")


def _nombra_objetivo(ruta: object, objetivo_fisico: str, prefijo: str) -> bool:
    """¿Este string del manifest (sin resolver) nombra el objetivo físico?

    El entry se canonicaliza al leerse con la MISMA identidad física; nunca se
    modifica la historia almacenada.
    """
    canonica = clave_de_artifact(pathlib.Path(str(ruta)))
    return canonica == objetivo_fisico or canonica.startswith(prefijo)


def _rutas_de_metadata(metadata: object) -> tuple[str, ...]:
    """Rutas de ``files_touched`` de una metadata durable, a prueba de corrupción.

    LA única interpretación de ``metadata`` para el oracle
    (:func:`_candidatas_orphan_en_conn`) y la obsoletización de receipts
    (:func:`_obsoletar_receipts_de_artifact`) — ambos la comparten para que no
    puedan divergir. Devuelve ``()`` —la fila no demuestra evidencia de
    artifact— ante CUALQUIER forma que no sea un objeto JSON con
    ``files_touched`` lista de strings:

    - JSON no-objeto (``[]`` / ``"str"`` / ``42`` / ``null``);
    - metadata no-str (la columna SQLite es de tipo dinámico) o JSON inválido.
      F1 INVALID_UTF8_BLOB: los bytes NO se decodifican — todos los productores
      sanos persisten ``json.dumps(...)``/``json_set`` TEXT (``begin_operation``,
      ``fail_operation``, rollback details), así que un BLOB es corrupción
      durable y se ignora sin intentar rescatarlo: ``json.loads(b"\xff")``
      lanza ``UnicodeDecodeError``, que ni siquiera es ``JSONDecodeError``;
    - ``files_touched`` ausente o no-lista (string, int, dict): JAMÁS se itera
      carácter por carácter ni por claves;
    - elementos no-string dentro de la lista: se descartan sin coerción.

    Nunca lanza por la FORMA de los datos: un dato corrupto no puede escapar del
    boundary de recovery (``AttributeError``/``TypeError`` que crasheaba el
    oracle) ni convertirse en evidencia por coerción. Los productores sanos
    (``ActionManifest`` / ``FlightReport``, ambos ``files_touched: list[str]``)
    conservan su comportamiento; el resto es corrupción durable y se ignora.
    """
    if not isinstance(metadata, str):
        return ()
    try:
        decoded = json.loads(metadata)
    except json.JSONDecodeError:
        return ()
    if not isinstance(decoded, dict):
        return ()
    files = decoded.get("files_touched")
    if not isinstance(files, list):
        return ()
    return tuple(ruta for ruta in files if isinstance(ruta, str))


async def _candidatas_orphan_en_conn(
    conn: aiosqlite.Connection,
    *,
    objetivo_fisico: str,
    prefijo: str,
) -> set[int]:
    """LA definición de candidata orphan para un artifact físico — operable
    dentro de una conexión existente.

    Semántica Issue #506 (D4):

    - TX PENDING cuyo ActionManifest nombra el objetivo, O
    - TX ROLLED_BACK con sweep receipt existente que lo nombra (causalidad de stale sweep);
    - MINUS las que ya tienen resolución vigente en ``artifact_evidence_resolutions``
      para ESTE objetivo físico (exclusión per-artifact).

    Corre sobre el ``conn`` del caller SIN commitear ni abrir boundaries:
    dentro del boundary de reemplazo ve las escrituras aún no confirmadas de
    esa misma conexión (p. ej. la TX actual ya marcada COMMITTED deja de ser
    candidata), que es exactamente la propiedad que necesita la resolución
    atómica.
    """
    sql = """
        SELECT je.transaction_id, t.status, je.metadata, r.receipt_id
        FROM journal_entries je
        JOIN transactions t ON t.transaction_id = je.transaction_id
        LEFT JOIN stale_pending_sweep_receipts r ON r.transaction_id = je.transaction_id
        WHERE je.metadata IS NOT NULL AND t.status IN ('pending', 'rolled_back')
    """
    sql_resueltas = "SELECT transaction_id FROM artifact_evidence_resolutions WHERE artifact_path = ?"
    async with conn.execute(sql) as cursor:
        filas = [tuple(fila) async for fila in cursor]
    async with conn.execute(sql_resueltas, (objetivo_fisico,)) as cursor:
        resueltas = {int(fila[0]) async for fila in cursor}

    coincidencias: set[int] = set()
    for tx_id, status, metadata, receipt_id in filas:
        if status == TransactionStatus.PENDING.value or (
            status == TransactionStatus.ROLLED_BACK.value and receipt_id is not None
        ):
            es_candidata_causal = True
        else:
            es_candidata_causal = False

        if not es_candidata_causal:
            continue

        for ruta in _rutas_de_metadata(metadata):
            if _nombra_objetivo(ruta, objetivo_fisico, prefijo):
                coincidencias.add(int(tx_id))
                break
    return coincidencias - resueltas


async def _filtrar_resolubles_historicas_en_conn(
    conn: aiosqlite.Connection,
    transaction_ids: Iterable[int],
) -> set[int]:
    """Conserva sólo evidencia histórica apta para resolución terminal.

    F-05 (#506): una TX PENDING viva pertenece al oracle, pero RUN1 y
    NO_ARTIFACT no pueden terminalizarla. Sóo una TX actualmente ROLLED_BACK
    cuya causalidad de stale sweep está demostrada por la EXISTENCIA de un
    receipt puede recibir esas resoluciones terminales. El estado del receipt
    no participa: sigue siendo causalidad global, nunca autoridad per-artifact.

    ASUME el boundary del caller para que la revalidación durable y la escritura
    de la resolución ocurran en la misma operación DB.
    """
    ids = sorted({int(tx_id) for tx_id in transaction_ids})
    if not ids:
        return set()

    sql = """
        SELECT t.transaction_id
        FROM transactions t
        WHERE t.status = ?
          AND t.transaction_id IN (
              SELECT CAST(value AS INTEGER)
              FROM json_each(?)
          )
          AND EXISTS (
              SELECT 1
              FROM stale_pending_sweep_receipts r
              WHERE r.transaction_id = t.transaction_id
          )
    """
    async with conn.execute(
        sql,
        (TransactionStatus.ROLLED_BACK.value, json.dumps(ids)),
    ) as cursor:
        return {int(fila[0]) async for fila in cursor}


#: INSERT del receipt durable de stale sweep (F-001, patch 0006).
#: R-A: INSERT único de ``transactions`` para los dos caminos de
#: ``begin_transaction`` (lifecycle y standalone). Registra el proceso dueño
#: (PID + ``create_time``) para que el barrido de PENDING viejas no
#: terminalice la TX de un proceso que sigue vivo sobre el journal compartido.
#: Ancla: ``tests/test_journal_sweep_dueno_vivo.py`` (censo de INSERT).
_INSERT_TRANSACCION_SQL = (
    "INSERT INTO transactions (mod_id, description, status, owner_pid, owner_create_time) VALUES (?, ?, ?, ?, ?)"
)

#: R-A: columnas del dueño, agregadas por migración a un journal previo.
_COLUMNAS_DUENO_DE_TRANSACCION = (("owner_pid", "INTEGER"), ("owner_create_time", "REAL"))


async def _migrar_dueno_de_transacciones_en_conn(conn: aiosqlite.Connection) -> None:
    """Agrega ``owner_pid``/``owner_create_time`` a ``transactions`` si faltan (idempotente).

    Corre dentro del boundary de migración de ``open()``. Las filas previas quedan
    con dueño ``NULL`` y el barrido las trata como legadas (por antigüedad).
    """
    cursor = await conn.execute("SELECT name FROM pragma_table_info('transactions')")
    existentes = {fila[0] async for fila in cursor}
    for nombre, tipo in _COLUMNAS_DUENO_DE_TRANSACCION:
        if nombre not in existentes:
            await conn.execute(f"ALTER TABLE transactions ADD COLUMN {nombre} {tipo}")


#: Antigüedad (horas) a partir de la cual una TX PENDING de dueño muerto, o
#: legada sin dueño, se considera huérfana. Decisión del propietario
#: (2026-12-04): ninguna operación real dura más de ~6 h (DynDOLOD con listas
#: enormes: 3-4 h). La TX de dueño vivo nunca se barre, sea cual sea su edad.
UMBRAL_PENDING_HUERFANA_HORAS: float = 6.0

_INSERT_SWEEP_RECEIPT_SQL = "INSERT INTO stale_pending_sweep_receipts (transaction_id, state) VALUES (?, 'unresolved')"

#: INSERT de absorción legacy (compatibilidad).
_INSERT_ABSORCION_EVIDENCIA_SQL = (
    "INSERT INTO orphan_evidence_absorptions (transaction_id, artifact_path, handoff_id) VALUES (?, ?, ?)"
)

#: INSERT de la resolución durable de evidencia per-artifact (D4, Issue #506).
#: F-03 (#506): el arbitraje de exclusividad lo hace el UNIQUE
#: ``(transaction_id, artifact_path)`` de SQLite vía ``ON CONFLICT DO NOTHING``,
#: NO un pre-check SELECT→INSERT en Python (ventana TOCTOU entre dos
#: conexiones: ambas leen "ausente", ambas insertan, y el duplicado exacto —
#: idempotente por contrato — muere en IntegrityError). Jamás usar
#: INSERT OR REPLACE / INSERT OR IGNORE / REPLACE: nunca se sobrescribe una
#: resolución existente.
_INSERT_RESOLUCION_EVIDENCIA_SQL = (
    "INSERT INTO artifact_evidence_resolutions (transaction_id, artifact_path, resolution_kind, handoff_id) "
    "VALUES (?, ?, ?, ?) "
    "ON CONFLICT(transaction_id, artifact_path) DO NOTHING"
)


async def _registrar_resoluciones_de_artifact_en_conn(
    conn: aiosqlite.Connection,
    *,
    transaction_ids: Iterable[int],
    artifact_path: str,
    resolution_kind: ArtifactResolutionKind | str,
    handoff_id: int | None = None,
) -> None:
    """Registra resoluciones durables per-artifact en ``artifact_evidence_resolutions``.
    Garantiza idempotencia ante reintentos exactos y falla cerrado
    (``JournalTransactionError``) ante conflictos de provenance semántica.
    ASUME el boundary del caller.

    F-03 (#506): atómica bajo concurrencia. El INSERT canónico usa
    ``ON CONFLICT DO NOTHING`` (el UNIQUE de SQLite arbitra, no Python) y
    DESPUÉS se lee SIEMPRE la fila autoritativa para clasificar el resultado:
    idéntica → éxito idempotente; distinta → ``JournalTransactionError``.
    """
    ids = sorted({int(tx_id) for tx_id in transaction_ids})
    if not ids:
        return
    objetivo_fisico, _ = _canonica_y_prefijo(artifact_path)
    kind_str = str(resolution_kind)

    for tx_id in ids:
        await conn.execute(
            _INSERT_RESOLUCION_EVIDENCIA_SQL,
            (tx_id, objetivo_fisico, kind_str, handoff_id),
        )

        # Leer SIEMPRE la fila autoritativa post-INSERT (haya insertado esta
        # conexión o haya ganado otra): la clasificación exacto/conflicto se
        # hace contra el estado durable, nunca contra el pre-check.
        async with conn.execute(
            "SELECT resolution_kind, handoff_id FROM artifact_evidence_resolutions "
            "WHERE transaction_id = ? AND artifact_path = ?",
            (tx_id, objetivo_fisico),
        ) as cur:
            fila = await cur.fetchone()

        if fila is None:
            # Inalcanzable con el contrato vigente (UNIQUE + NOT NULL): si un
            # schema futuro lo rompe, falla cerrado en vez de reportar éxito.
            raise JournalTransactionError(
                f"Resolución ausente tras INSERT para TX {tx_id} en '{objetivo_fisico}'",
                transaction_id=tx_id,
            )
        exist_kind, exist_handoff = str(fila[0]), (int(fila[1]) if fila[1] is not None else None)
        if exist_kind == kind_str and exist_handoff == handoff_id:
            continue  # Idempotente exacto
        raise JournalTransactionError(
            f"Conflicto de resolución para TX {tx_id} en '{objetivo_fisico}': "
            f"existente=({exist_kind}, {exist_handoff}), nueva=({kind_str}, {handoff_id})",
            transaction_id=tx_id,
        )


async def _sellar_evidencia_de_artifact(
    conn: aiosqlite.Connection,
    *,
    objetivo_fisico: str,
    prefijo: str,
    handoff_id: int | None = None,
    resolution_kind: ArtifactResolutionKind | str = ArtifactResolutionKind.ABSORBED_BY_HANDOFF,
    excluir: int | None = None,
    solo_historicas: bool = False,
) -> None:
    """Sella la evidencia orphan vigente de un artifact: la resuelve en
    ``artifact_evidence_resolutions``. ASUME el boundary del caller.
    """
    candidatas = await _candidatas_orphan_en_conn(conn, objetivo_fisico=objetivo_fisico, prefijo=prefijo)
    if excluir is not None:
        candidatas.discard(excluir)
    if solo_historicas:
        candidatas = await _filtrar_resolubles_historicas_en_conn(
            conn,
            candidatas,
        )
    if candidatas:
        await _registrar_resoluciones_de_artifact_en_conn(
            conn,
            transaction_ids=candidatas,
            artifact_path=objetivo_fisico,
            resolution_kind=resolution_kind,
            handoff_id=handoff_id,
        )


async def _obsoletar_receipts_de_artifact(
    conn: aiosqlite.Connection,
    *,
    objetivo_fisico: str,
    prefijo: str,
) -> None:
    """F-001 (patch 0006): una provenance autorizada para este artifact deja
    SUPERSEDED todo receipt UNRESOLVED cuyo TX lo nombra — el receipt viejo no
    intoxica el futuro. ASUME el boundary del caller: si algo falla después,
    la obsoletización tampoco queda afirmada.
    """
    cursor_r = await conn.execute(
        "SELECT r.transaction_id, je.metadata "
        "FROM stale_pending_sweep_receipts r "
        "JOIN journal_entries je ON je.transaction_id = r.transaction_id "
        "WHERE r.state = 'unresolved' AND je.metadata IS NOT NULL"
    )
    ids_obsoletos: list[int] = []
    async for tx_id, metadata in cursor_r:
        if any(_nombra_objetivo(ruta, objetivo_fisico, prefijo) for ruta in _rutas_de_metadata(metadata)):
            ids_obsoletos.append(int(tx_id))
    if ids_obsoletos:
        await conn.executemany(
            "UPDATE stale_pending_sweep_receipts SET state = ?, resolved_at = datetime('now') "
            "WHERE transaction_id = ? AND state = 'unresolved'",
            [(SweepReceiptState.SUPERSEDED.value, tx_id) for tx_id in ids_obsoletos],
        )


async def _migrar_resoluciones_legacy_en_conn(conn: aiosqlite.Connection) -> None:
    """Migra filas históricas de ``orphan_evidence_absorptions`` a
    ``artifact_evidence_resolutions`` de forma idempotente y con validación
    exacta fail-closed (Issue #506 D4).
    """
    # 1. Backfill idempotente: ON CONFLICT DO NOTHING
    sql_backfill = """
        INSERT INTO artifact_evidence_resolutions (
            transaction_id,
            artifact_path,
            resolution_kind,
            handoff_id,
            resolved_at
        )
        SELECT
            transaction_id,
            artifact_path,
            'absorbed_by_handoff',
            handoff_id,
            absorbed_at
        FROM orphan_evidence_absorptions
        WHERE true
        ON CONFLICT(transaction_id, artifact_path) DO NOTHING
    """
    await conn.execute(sql_backfill)

    # 2. Validación posterior exacta fail-closed.
    # F-04 (#506): la comparación incluye TAMBIÉN el timestamp histórico — el
    # backfill copia o.absorbed_at → r.resolved_at, así que una fila D4
    # preexistente con la misma (kind, handoff) pero distinto resolved_at NO es
    # una migración equivalente y debe fallar cerrado. Ambos timestamps son
    # NOT NULL en este contrato (comparación textual exacta válida); se usa
    # ``IS NOT`` para que un NULL inesperado también dispare el fail-closed.
    sql_validar = """
        SELECT o.transaction_id, o.artifact_path, o.handoff_id, r.resolution_kind, r.handoff_id
        FROM orphan_evidence_absorptions o
        JOIN artifact_evidence_resolutions r
          ON r.transaction_id = o.transaction_id AND r.artifact_path = o.artifact_path
        WHERE r.resolution_kind != 'absorbed_by_handoff'
           OR r.handoff_id != o.handoff_id
           OR r.resolved_at IS NOT o.absorbed_at
    """
    async with conn.execute(sql_validar) as cursor:
        discrepancias = [tuple(row) async for row in cursor]
    if discrepancias:
        raise JournalTransactionError(
            f"Corrupción detectada durante backfill de resoluciones: discrepancia en {discrepancias}"
        )


# =============================================================================
# MIGRACIÓN DE ESQUEMA #655 — artifact_evidence_resolutions 3 kinds → 4 kinds
# =============================================================================
#
# ``CREATE TABLE IF NOT EXISTS`` NO altera una tabla existente (demostrado por
# test_d1_create_if_not_exists_no_altera_tabla_existente): una DB creada por el
# schema inmediatamente anterior a este PR tiene la tabla con la CHECK
# histórica de 3 kinds y el writer de ``restored_byte_exact`` falla cerrado
# (IntegrityError → JournalTransactionError). Funciona, pero deja al usuario de
# upgrade con el bug #655 activo: la evidencia restaurada sigue viva y sigue
# fabricando INDETERMINATE falso.
#
# Esta migración reconstruye la tabla dentro del boundary del caller
# (transaccional: el DDL de SQLite es transaccional y cualquier fallo —copia,
# validación, swap— deja el rollback al boundary, que restaura la DB a su
# estado pre-open). Idempotente: si el DDL vigente ya admite
# ``restored_byte_exact`` es un no-op, así que el close/reopen posterior no la
# re-ejecuta.

#: Nombre temporal de la tabla histórica durante el swap.
_MIG655_TABLA_LEGACY = "artifact_evidence_resolutions_legacy_655"

#: Forma estructural esperada de la tabla histórica —
#: ``(nombre, tipo, notnull, pk)`` por columna, en orden. Cubre las dos
#: variantes históricas conocidas (con o sin FK/provenance en ``handoff_id``):
#: ambas comparten esta forma.
_MIG655_COLUMNAS_ESPERADAS: tuple[tuple[str, str, int, int], ...] = (
    ("resolution_id", "INTEGER", 0, 1),
    ("transaction_id", "INTEGER", 1, 0),
    ("artifact_path", "TEXT", 1, 0),
    ("resolution_kind", "TEXT", 1, 0),
    ("handoff_id", "INTEGER", 0, 0),
    ("resolved_at", "TEXT", 1, 0),
)


async def _leer_conteo(cur: aiosqlite.Cursor) -> int:
    """El valor de un ``SELECT COUNT(*)``, que siempre trae una fila; sin ella, la migración se revierte."""
    fila = await cur.fetchone()
    if fila is None:
        raise JournalTransactionError("Un SELECT COUNT(*) de la migración #655 no devolvió filas")
    return int(fila[0])


async def _migrar_esquema_resoluciones_655_en_conn(conn: aiosqlite.Connection) -> None:
    """Migra el esquema de ``artifact_evidence_resolutions`` al DDL vigente
    (que admite ``restored_byte_exact``) de forma transaccional e idempotente
    (Issue #655, H2 de #592).

    ASUME el boundary del caller (transacción ya abierta; el caller commitea
    o revierte TODO el DDL). Reglas:

    - tabla inexistente o DDL vigente que ya admite el kind nuevo → no-op;
    - tabla con la forma estructural histórica y la CHECK de 3 kinds →
      reconstrucción: ``RENAME`` a ``_MIG655_TABLA_LEGACY``, crear la tabla
      nueva con el DDL de PRODUCCIÓN mismo (:data:`ARTIFACT_RESOLUTIONS_TABLE_DDL`
      + :data:`ARTIFACT_RESOLUTIONS_INDEX_DDL` — una sola fuente de verdad),
      copiar CADA fila preservando ``resolution_id``, ``transaction_id``,
      ``artifact_path``, ``resolution_kind``, ``handoff_id`` y ``resolved_at``,
      validar equivalencia (conteo + fila a fila, con ``IS`` para el NULL de
      ``handoff_id``) y recién entonces ``DROP`` de la histórica;
    - forma estructural desconocida (ni histórica ni vigente) →
      ``JournalTransactionError``: fallar cerrado sobre un schema que no se
      puede razonar es lo seguro — jamás reconstruir encima de lo desconocido.

    La copia corre con ``foreign_keys=ON`` (pragma del journal), así que una
    fila histórica con referencia colgada (corrupción) aborta la copia y el
    rollback deja la DB intacta: la migración no "repara" nada que la CHECK/FK
    no pueda demostrar. El AUTOINCREMENT sigue de donde quedó: la copia con
    ``resolution_id`` explícitos actualiza ``sqlite_sequence`` y el próximo
    INSERT continúa monótono sin colisionar.
    """
    async with conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'artifact_evidence_resolutions'"
    ) as cur:
        fila = await cur.fetchone()
    if fila is None:
        return  # DB nueva: el executescript del open ya creó la tabla vigente
    ddl_vigente = str(fila[0])
    if "restored_byte_exact" in ddl_vigente:
        return  # ya vigente: no-op idempotente (reopen, second open concurrente)

    async with conn.execute("PRAGMA table_info(artifact_evidence_resolutions)") as cur:
        columnas = await cur.fetchall()
    forma = tuple((str(c[1]), str(c[2]), int(c[3]), int(c[5])) for c in columnas)
    if forma != _MIG655_COLUMNAS_ESPERADAS:
        raise JournalTransactionError(
            f"artifact_evidence_resolutions con forma estructural desconocida "
            f"({forma}): migración #655 falla cerrado (no se reconstruye sobre un "
            "schema que no se puede razonar)"
        )
    if "no_artifact_demonstrated" not in ddl_vigente:
        raise JournalTransactionError(
            "artifact_evidence_resolutions sin la CHECK histórica de kinds: "
            "no es una variante migrable conocida — migración #655 falla cerrado"
        )

    # 1. El DDL es transaccional: todo lo que sigue se revierte junto si
    #    cualquier paso posterior (copia, validación, drop) falla.
    await conn.execute(f"ALTER TABLE artifact_evidence_resolutions RENAME TO {_MIG655_TABLA_LEGACY}")
    # El índice histórico VIAJA con el RENAME: si no se retira, ocupa el
    # nombre y el ``CREATE INDEX IF NOT EXISTS`` de la tabla nueva hace nada,
    # dejando la tabla nueva SIN índice tras el DROP de la histórica.
    await conn.execute(f"DROP INDEX IF EXISTS {ARTIFACT_RESOLUTIONS_INDEX_NAME}")
    await conn.execute(ARTIFACT_RESOLUTIONS_TABLE_DDL)
    await conn.execute(ARTIFACT_RESOLUTIONS_INDEX_DDL)

    # 2. Copia completa, columna a columna (resolución_id y resolved_at incluidos).
    #    Las tres sentencias SQL de esta migración interpolan ÚNICAMENTE
    #    ``_MIG655_TABLA_LEGACY``: constante de módulo (allowlist cerrada de
    #    literales, sin input en runtime) — ``# nosec B608`` localizado,
    #    mismo criterio que el SET parametrizado de transición de handoffs.
    await conn.execute(
        "INSERT INTO artifact_evidence_resolutions "
        "(resolution_id, transaction_id, artifact_path, resolution_kind, handoff_id, resolved_at) "
        "SELECT resolution_id, transaction_id, artifact_path, resolution_kind, handoff_id, resolved_at "
        f"FROM {_MIG655_TABLA_LEGACY}"  # nosec B608 — constante de módulo
    )

    # 3. Validación de equivalencia ANTES de considerar el swap exitoso.
    async with conn.execute(
        f"SELECT COUNT(*) FROM {_MIG655_TABLA_LEGACY}"  # nosec B608 — constante de módulo
    ) as cur:
        antes = await _leer_conteo(cur)
    async with conn.execute("SELECT COUNT(*) FROM artifact_evidence_resolutions") as cur:
        despues = await _leer_conteo(cur)
    if antes != despues:
        raise JournalTransactionError(
            f"Copia de la migración #655 no equivalente: {antes} filas históricas vs {despues} copiadas"
        )
    # La comparación es columna a columna entre la tabla legacy y la nueva.
    # (Concatenado de literales para que el fragmento interpolado —única
    # constante de módulo, allowlist cerrada— lleve su nosec B608 localizado.)
    async with conn.execute(
        "SELECT COUNT(*)\n"
        f"FROM {_MIG655_TABLA_LEGACY} o\n"  # nosec B608 — constante de módulo
        "WHERE NOT EXISTS (\n"
        "    SELECT 1\n"
        "    FROM artifact_evidence_resolutions n\n"
        "    WHERE n.resolution_id = o.resolution_id\n"
        "      AND n.transaction_id = o.transaction_id\n"
        "      AND n.artifact_path = o.artifact_path\n"
        "      AND n.resolution_kind = o.resolution_kind\n"
        "      AND n.handoff_id IS o.handoff_id\n"
        "      AND n.resolved_at = o.resolved_at\n"
        ")\n"
    ) as cur:
        discrepancias = await _leer_conteo(cur)
    if discrepancias:
        raise JournalTransactionError(
            f"Copia de la migración #655 no equivalente: {discrepancias} fila(s) histórica(s) "
            "sin réplica exacta en la tabla nueva"
        )

    # 4. Swap irreversible dentro de la transacción: la histórica se retira.
    await conn.execute(f"DROP TABLE {_MIG655_TABLA_LEGACY}")


async def _ejecutar_migraciones_en_transaccion_propia(
    conn: aiosqlite.Connection,
    *,
    completar: Callable[[Awaitable[object]], Awaitable[None]],
    cancelacion: asyncio.CancelledError | None,
    migraciones_extra: Sequence[Callable[[aiosqlite.Connection], Awaitable[None]]] = (),
) -> BaseException | None:
    """Corre la migración COMPLETA y su finalización; devuelve el error real.

    F02 (D R2). Es la rama sin lifecycle de ``OperationJournal.open()``: la
    conexión es propia y también es ``self._db``, así que una transacción que
    quede a medio finalizar no se descarta al cerrar — se hereda.

    El defecto que esto reemplaza: ``BEGIN IMMEDIATE`` + migración + ``commit``
    dentro de un ``try`` cuyo ``finally`` revertía sólo "si no se commiteó", con
    el rollback bajo ``contextlib.suppress(sqlite3.Error)``. Un rollback fallido
    desaparecía sin dejar rastro y un commit abandonado por cancelación dejaba
    la transacción abierta; en los dos casos el llamador creía haber terminado.

    Reglas, en orden:

    1. ``BEGIN IMMEDIATE`` FUERA del bloque de reversión: si falla, no hay
       transacción que revertir y el error se devuelve tal cual.
    2. Si el cuerpo falla, el rollback se EJECUTA hasta el final pese a la
       cancelación (``completar`` lo blinda) y su error se ENCADENA al del
       cuerpo, nunca se descarta.
    3. Si el commit falla, se revierte; si también falla el rollback, el error
       del rollback viaja encadenado y la conexión se descarta.
    4. Un commit CANCELADO por el llamador NO es un commit fallido: la
       transacción se completa y después se restaura la cancelación con su
       identidad. Revertir ahí sería destruir trabajo que ya se había escrito.

    Por qué ``completar`` no alcanza con ``asyncio.shield``: shield protege a la
    tarea interna del primer ``cancel()``, pero levanta ``CancelledError`` en el
    llamador y, si éste vuelve a ser cancelado, vuelve a levantarla. Tratar esa
    excepción como fallo de la operación hacía que se llamara ``rollback()``
    sobre una conexión cuyo ``commit`` SEGUÍA en vuelo — el intercalado exacto
    que este módulo existe para impedir. Por eso el completado se repite hasta
    que la tarea interna termina, que es lo que ``completar`` encapsula: el
    llamador decide cuántas veces insistir, y en producción ``_completar_blindado``
    lo hace con ``asyncio.shield`` en bucle.

    ``migraciones_extra`` (E R1, integración): migraciones que ``origin/main``
    corre en su propio ``BEGIN IMMEDIATE`` manual y que acá deben entrar en el
    de este helper. Abrir un segundo ``BEGIN`` sobre la misma conexión aborta;
    correrlas después del ``commit`` dejaría publicada una tabla sin la columna
    que el lector ya espera. Se ejecutan ANTES de las de #655, igual que en main.
    """
    try:
        await completar(conn.execute("BEGIN IMMEDIATE"))
    except asyncio.CancelledError as error:
        return error
    except BaseException as error:
        return error

    error_primario: BaseException | None = None
    try:
        # E R1 (integración): ``migraciones_extra`` corre DENTRO de este mismo
        # ``BEGIN IMMEDIATE`` y ANTES de las de #655, que es el orden de
        # ``origin/main``. Un segundo BEGIN sobre la misma conexión no es una
        # alternativa: aborta (``cannot start a transaction within a
        # transaction``) y, si se hiciera después del commit, dejaría una
        # ventana en la que el bootstrap ya publicó esquema sin dueño.
        for migracion_extra in migraciones_extra:
            await migracion_extra(conn)
        await _migrar_esquema_resoluciones_655_en_conn(conn)
        await _migrar_resoluciones_legacy_en_conn(conn)
    except BaseException as error:  # noqa: BLE001 - se re-propaga o se devuelve tipada
        error_primario = error
        if isinstance(error, asyncio.CancelledError) and cancelacion is None:
            cancelacion = error

    error_rollback: BaseException | None = None

    # F02 (D R2), hueco medido: si la CANCELACIÓN llega mientras ``commit()``
    # está en vuelo, ``completar`` la absorbe y el commit TERMINA —persiste la
    # migración— pero devuelve la cancelación del llamador. Tratarla como
    # "no se completó" disparaba un ``rollback()`` sobre una transacción ya
    # cerrada: un no-op silencioso que además dejaba al llamador creyendo que
    # nada se había aplicado. El estado real del handle es lo que decide:
    # ``in_transaction`` False ⇒ la transacción se cerró y no hay nada que
    # revertir. Mismo criterio que ``_finalizar_sin_confundir_cancelacion``,
    # aplicado también a la rama en la que la cancelación se originó en el
    # cuerpo y ganó el ``commit``.
    if error_primario is not None and _observar_transaccion_activa(conn) is not True:
        # Rollback ya no aplicable (transacción cerrada o conexión cerrada por el driver).
        # ``error_primario`` puede ser la cancelación misma: se conserva tal cual.
        pass
    elif error_primario is not None:
        try:
            await completar(conn.rollback())
        except asyncio.CancelledError as error:
            if cancelacion is None:
                cancelacion = error
            if _observar_transaccion_activa(conn) is True:
                error_rollback = error
        except BaseException as error:  # noqa: BLE001 - diagnóstico, no silencio
            error_rollback = error
    else:
        # F02 (D R2), DEFECTO REAL medido con la sonda: este ``else`` sólo
        # contemplaba el camino "el commit se completó y la cancelación se
        # restaura". ``_finalizar_sin_confundir_cancelacion`` RELANZA cuando el
        # commit falló de verdad (``in_transaction`` sigue en True), y esa
        # excepción salía del driver SIN que nadie revirtiera: ``error_primario``
        # seguía en None, ``error_rollback`` también, y el ``return`` final
        # devolvía ``None``... o, peor, el relayo bruto escapaba y la transacción
        # quedaba abierta sobre la conexión que el journal publica como
        # ``self._db``. Era exactamente el defecto original, escondido en una
        # rama que ningún test alcanzaba.
        #
        # Ahora el fallo real del commit entra al MISMO camino de reversión que
        # el fallo del cuerpo: se revierte, y si el rollback falla se encadena.
        try:
            cancelacion_commit = await _finalizar_sin_confundir_cancelacion(
                conn,
                completar=completar,
            )
        except BaseException as error:  # noqa: BLE001 - se revierte y se propaga tipado
            error_primario = error
            try:
                await completar(conn.rollback())
            except asyncio.CancelledError as error_rb:
                if cancelacion is None:
                    cancelacion = error_rb
                if _observar_transaccion_activa(conn) is True:
                    error_rollback = error_rb
            except BaseException as error_rb:  # noqa: BLE001 - diagnóstico, no silencio
                error_rollback = error_rb
        else:
            if cancelacion_commit is not None:
                # Regla 4: el commit se completó; sólo resta restaurar la
                # cancelación. Ojo: ``completar`` en producción ya la devuelve
                # como ``CancelledError`` normal, y acá se la trata como
                # RESTAURACIÓN, no como fallo.
                if cancelacion is None:
                    cancelacion = cancelacion_commit
            else:
                error_primario = None

    if error_rollback is not None:
        # El rollback NO se confirmó: la transacción puede seguir abierta sobre
        # la conexión propia. El descarte de la conexión es responsabilidad
        # exclusiva de ``OperationJournal._descartar_apertura_fallida`` para
        # preservar el único dueño, evitar doble cierre y permitir que ``open()``
        # observe ``in_transaction`` sin recibir ``ValueError``.
        if cancelacion is not None:
            causa = _encadenar_excepciones(error_primario or error_rollback, error_rollback)
            raise cancelacion from causa
        raise _encadenar_excepciones(error_primario or error_rollback, error_rollback)

    if error_primario is not None:
        if cancelacion is not None:
            if cancelacion is error_primario:
                return cancelacion
            return _encadenar_excepciones(cancelacion, error_primario)
        return error_primario

    return cancelacion


async def _completar_blindado(awaitable: Awaitable[object]) -> None:
    """Completa ``awaitable`` aunque el llamador reciba cancelaciones repetidas.

    ``asyncio.shield`` sólo absorbe la PRIMERA: al segundo ``cancel()`` vuelve a
    levantar ``CancelledError``. Envuelto en un bucle, la operación interna
    termina siempre y la cancelación se restaura al final con su identidad — que
    es lo que hace ``_await_db_operation`` en el lifecycle, aplicado acá al
    camino standalone.

    Sin esto, un ``cancel()`` durante el ``commit`` de la migración abortaba el
    ``await`` y el ``finally`` revertía mientras el commit seguía en vuelo sobre
    la MISMA conexión: intercalado de una transacción con su propio cierre.
    """
    tarea = asyncio.ensure_future(awaitable)
    cancelacion: asyncio.CancelledError | None = None
    actual = asyncio.current_task()

    while not tarea.done():
        try:
            await asyncio.shield(tarea)
        except asyncio.CancelledError as error:
            # Sólo se conserva la cancelación EXTERNA (pedida sobre esta tarea).
            if cancelacion is None and actual is not None and actual.cancelling() > 0:
                cancelacion = error
        except BaseException:
            if tarea.done():
                break
            raise

    tarea.result()
    if cancelacion is not None:
        raise cancelacion


async def _finalizar_sin_confundir_cancelacion(
    conn: aiosqlite.Connection,
    *,
    completar: Callable[[Awaitable[object]], Awaitable[None]],
) -> asyncio.CancelledError | None:
    """Commitea; devuelve la cancelación del llamador, o ``None``.

    Devuelve ``None`` cuando el commit se completó limpio. Si el commit falló de
    verdad, lo RELANZA: el llamador decide qué revertir. La distinción entre
    "commit falló" y "me cancelaron mientras commiteaba" se hace por el estado
    real de la conexión (``in_transaction``), no por el tipo de la excepción:
    tras un commit exitoso la transacción está cerrada, tras un fallo sigue
    abierta. Es la única observación que no se puede falsear.
    """
    try:
        await completar(conn.commit())
    except asyncio.CancelledError as error:
        if _observar_transaccion_activa(conn) is True:
            # El commit NO se completó: es un fallo real y hay que revertir.
            raise
        return error
    return None


def _observar_transaccion_activa(conn: aiosqlite.Connection) -> bool | None:
    """Observa ``conn.in_transaction`` sin reemplazar la excepción primaria si la conexión cerró."""
    try:
        return bool(conn.in_transaction)
    except (ValueError, sqlite3.ProgrammingError):
        return None


def _encadenar_excepciones(primario: BaseException, causa: BaseException) -> BaseException:
    """Devuelve ``primario`` con ``causa`` encadenada, sin perder el tipo."""
    if primario is causa:
        return primario
    try:
        raise primario from causa
    except BaseException as encadenado:
        return encadenado


# =============================================================================
# EXCEPCIONES JERÁRQUICAS
# =============================================================================


class JournalError(Exception):
    """Excepción base para errores del journal."""

    def __init__(self, message: str, operation_id: int | None = None) -> None:
        super().__init__(message)
        self.operation_id = operation_id


class JournalConnectionError(JournalError):
    """Error de conexión a la base de datos del journal."""

    pass


class JournalBootstrapError(JournalConnectionError):
    """No se pudo adquirir la exclusión de bootstrap de la base del journal.

    REV-02/C3. ``open()`` toma ``async_bootstrap_lock`` antes de ``connect`` en
    el camino standalone: si el presupuesto se agota porque otro proceso lleva
    demasiado tiempo inicializando la misma base —o si el recurso no se puede
    canonizar— no se abre conexión alguna y se falla acá.

    Hereda de :class:`JournalConnectionError` porque el efecto para el llamador
    es el mismo (no hay base abierta), pero se distingue del fallo SQLite para
    no confundir "otra instancia está inicializando" con corrupción, y para que
    un ``SQLITE_READONLY`` legítimo siga siendo terminal en vez de reintentarse.
    ``self._db`` queda en ``None``: el reintento rehace el bootstrap completo.
    """

    def __init__(self, db_path: pathlib.Path, causa: BootstrapLockError) -> None:
        super().__init__(f"no se pudo adquirir la exclusión de bootstrap de '{db_path}': {causa}")
        self.db_path = db_path
        self.causa = causa


class JournalTransactionError(JournalError):
    """Error en operaciones de transacción."""

    def __init__(
        self,
        message: str,
        transaction_id: int | None = None,
        operation_id: int | None = None,
    ) -> None:
        super().__init__(message, operation_id)
        self.transaction_id = transaction_id


class JournalSnapshotError(JournalError):
    """Error en operaciones de snapshot."""

    pass


class JournalRollbackError(JournalError):
    """Error durante operaciones de rollback."""

    def __init__(
        self,
        message: str,
        transaction_id: int | None = None,
        partial_success: bool = False,
    ) -> None:
        super().__init__(message)
        self.transaction_id = transaction_id
        self.partial_success = partial_success


# Fallos SECUNDARIOS que un cleanup del journal absorbe (loguea) sin reemplazar
# la excepción PRIMARIA que lo disparó.
#
# Enunciado como propiedad del mecanismo, no como lista a recordar: el cleanup
# absorbe **todo rechazo de admisión del lifecycle**, y hoy
# ``lifecycle.transaction().__aenter__`` rechaza por exactamente tres motivos —
# shutdown (``_admit``), cuarentena (``_resolve_connection``) y recovery del WAL
# fallido (``_recover_orphaned_wal``, al reabrir). Un cuarto motivo que se
# agregue allá entra ACÁ, en un solo lugar, y por eso cubre de una vez a
# los dos sitios de cleanup del journal en vez de arreglar uno y dejar al gemelo.
# Esa desalineación es justo lo que produjo este bug: #475 enumeró el único
# rechazo que existía y #483 agregó el segundo sin tocar la enumeración.
#
# ``sqlite3.Error`` está por simetría OBSERVABLE entre los dos sitios:
# ``rollback_transaction`` ya envuelve los errores SQLite en
# ``JournalTransactionError``, pero ``mark_transaction_rolled_back`` no, así que
# sin él ``log_operation`` seguiría enmascarando la primaria donde
# ``transaction()`` no lo hace. El journal ya clasifica ese par como cleanup
# best-effort en el sweep de arranque (``except (JournalError, sqlite3.Error)``).
#
# Lo que deliberadamente NO está: ``BaseException``. Una cancelación NUEVA
# durante el cleanup debe seguir propagando con su identidad intacta.
_FALLOS_DE_CLEANUP_ABSORBIBLES: tuple[type[BaseException], ...] = (
    JournalError,
    sqlite3.Error,
    DatabaseLifecycleShuttingDownError,
    DatabaseConnectionQuarantinedError,
    DatabaseWalRecoveryError,
)


# =============================================================================
# ENUMS
# =============================================================================


class OperationType(StrEnum):
    """Tipos de operaciones journalizables."""

    MOD_INSTALL = "mod_install"
    MOD_UNINSTALL = "mod_uninstall"
    MOD_UPDATE = "mod_update"
    PLUGIN_CLEAN = "plugin_clean"
    FILE_CREATE = "file_create"
    FILE_MODIFY = "file_modify"
    FILE_DELETE = "file_delete"
    FILE_RENAME = "file_rename"


class OperationStatus(StrEnum):
    """Estados de una operación en el journal."""

    STARTED = "started"
    COMPLETED = "completed"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"


class TransactionStatus(StrEnum):
    """Estados de una transacción."""

    PENDING = "pending"
    COMMITTED = "committed"
    ROLLED_BACK = "rolled_back"


# =============================================================================
# DATA CLASSES
# =============================================================================


@dataclass(frozen=True, slots=True)
class JournalEntry:
    """Entrada individual en el journal de operaciones."""

    id: int
    timestamp: datetime
    agent_id: str
    operation_type: OperationType
    target_path: str
    status: OperationStatus
    snapshot_path: str | None = None
    checksum: str | None = None
    metadata: dict[str, Any] | None = None


def _bajo(ruta: str, raiz: pathlib.Path) -> bool:
    """¿``ruta`` está bajo ``raiz``? Por componentes y sin distinguir mayúsculas en Windows.

    Una ruta relativa no cuenta (fail-closed): resolverla contra el cwd actual
    haría depender la respuesta de desde dónde se consulta.
    """
    try:
        if not os.path.isabs(ruta):
            return False
        candidata = pathlib.Path(os.path.normcase(os.path.normpath(ruta)))
        base = pathlib.Path(os.path.normcase(os.path.abspath(raiz)))
    except (OSError, ValueError):
        return False
    return candidata == base or base in candidata.parents


def _toco_algo_bajo(entry: JournalEntry, raiz: pathlib.Path) -> bool:
    """``target_path`` o algún ``metadata.files_touched`` de la entrada vive bajo ``raiz``."""
    rutas: list[str] = [entry.target_path]
    # Metadata legacy puede ser un JSON no-objeto (lista, string): no aporta
    # rutas, pero tampoco puede romper el recorrido (cuenta sólo target_path).
    tocados = entry.metadata.get("files_touched") if isinstance(entry.metadata, dict) else None
    if isinstance(tocados, list):
        rutas.extend(r for r in tocados if isinstance(r, str))
    return any(_bajo(r, raiz) for r in rutas)


@dataclass(frozen=True, slots=True)
class Transaction:
    """Transacción agrupadora de operaciones."""

    transaction_id: int
    mod_id: int | None
    description: str
    status: TransactionStatus
    created_at: datetime
    committed_at: datetime | None = None
    rolled_back_at: datetime | None = None


@dataclass
class TransactionResult:
    """Resultado de una transacción de journal."""

    success: bool
    transaction_id: int | None
    entries_count: int = 0
    message: str = ""


@dataclass
class RollbackResult:
    """Resultado de una operación de rollback."""

    success: bool
    transaction_id: int
    files_restored: int = 0
    files_deleted: int = 0
    errors: list[str] = field(default_factory=list)
    dry_run: bool = False


# =============================================================================
# ALLOWLIST DE COLUMNAS DE TRANSICIÓN DE HANDOFF (D2, post-push 0009)
# =============================================================================
#
# ``transicionar_handoff`` compone un UPDATE dinámico a partir de kwargs. La
# composición NUNCA interpola una clave arbitraria: cada campo se resuelve por
# LOOKUP contra esta allowlist cerrada — ``campo → fragmento SQL literal`` — y
# cualquier clave ajena se rechaza con ``JournalTransactionError`` ANTES de
# construir o ejecutar SQL. Con eso, los fragmentos estructurales del statement
# salen exclusivamente de literales de este módulo y los valores viajan
# parametrizados por posición (el ``# nosec B608`` localizado de abajo es
# honesto). Un campo nuevo rompe el ancla de
# ``tests/test_handoff_sql_hardening.py`` hasta que se autorice acá.
_CAMPOS_TRANSICION_HANDOFF: dict[str, str] = {
    "expected_digest": "expected_digest = ?",
    "expected_files": "expected_files = ?",
    "expected_bytes": "expected_bytes = ?",
    "observed_digest": "observed_digest = ?",
    "observed_files": "observed_files = ?",
    "observed_bytes": "observed_bytes = ?",
}


# =============================================================================
# OPERATION JOURNAL
# =============================================================================


class OperationJournal:
    """
    Journal de operaciones de archivos para rollback.

    Implementación asíncrona usando aiosqlite para mejor rendimiento
    y manejo concurrente de operaciones.

    Usage:
        journal = OperationJournal(db_path)
        await journal.open()

        try:
            tx_id = await journal.begin_transaction("install_mod", mod_id=123)
            entry_id = await journal.log_operation(
                tx_id, OperationType.FILE_CREATE, "/path/to/file"
            )
            await journal.commit_transaction(tx_id)
        finally:
            await journal.close()
    """

    _SCHEMA_SQL = (
        """
    CREATE TABLE IF NOT EXISTS transactions (
        transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
        mod_id INTEGER,
        description TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        committed_at TEXT,
        rolled_back_at TEXT
    );

    CREATE TABLE IF NOT EXISTS journal_entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        transaction_id INTEGER NOT NULL REFERENCES transactions(transaction_id) ON DELETE CASCADE,
        timestamp TEXT NOT NULL DEFAULT (datetime('now')),
        agent_id TEXT NOT NULL,
        operation_type TEXT NOT NULL,
        target_path TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'started',
        snapshot_path TEXT,
        checksum TEXT,
        metadata TEXT,
        rolled_back INTEGER DEFAULT 0
    );

    CREATE INDEX IF NOT EXISTS idx_journal_transaction ON journal_entries(transaction_id);
    CREATE INDEX IF NOT EXISTS idx_journal_agent ON journal_entries(agent_id);
    CREATE INDEX IF NOT EXISTS idx_journal_status ON journal_entries(status);
    CREATE INDEX IF NOT EXISTS idx_journal_timestamp ON journal_entries(timestamp);
    CREATE INDEX IF NOT EXISTS idx_journal_path ON journal_entries(target_path);
    """
        + HANDOFFS_SCHEMA_SQL
        + SWEEP_RECEIPTS_SCHEMA_SQL
        + ORPHAN_ABSORPTIONS_SCHEMA_SQL
        + ARTIFACT_RESOLUTIONS_SCHEMA_SQL
    )

    def __init__(
        self,
        db_path: pathlib.Path | None = None,
        *,
        lifecycle: DatabaseLifecycleManager | None = None,
    ) -> None:
        """
        Inicializa el journal.

        Args:
            db_path: Path al archivo de base de datos SQLite.
                     Si es None, usa un path por defecto.
            lifecycle: DatabaseLifecycleManager opcional (M-01 DI). Si es None,
                       se crea uno interno (backwards-compat).
        """
        raw_path = str(db_path or ".skyclaw_journal.db")
        from sky_claw.app.core.validators.path import PathTraversalValidator

        validator = PathTraversalValidator(allow_absolute=True)
        result = validator.validate(raw_path)
        if not result.is_valid:
            raise ValueError(f"Path traversal detected in journal path '{raw_path}': {result.error_message}")

        self._db_path = pathlib.Path(raw_path)
        self._lifecycle = lifecycle
        self._owns_conn: bool = False  # True when we opened the connection directly (no lifecycle)
        self._db: aiosqlite.Connection | None = None
        self._conn_lock = asyncio.Lock()
        self._conexion_en_custodia: aiosqlite.Connection | None = None
        # Lock local, provisional: si hay lifecycle, ``open()`` lo reemplaza por
        # el lock compartido por path de ese manager. En el camino standalone
        # (``lifecycle=None``, conexión propia) este es el definitivo, y debe
        # seguir siendo independiente por instancia.
        self._lock = asyncio.Lock()
        self._current_transaction: int | None = None
        # F-002b (PR #493): IDs EXACTOS de TX PENDING que ``sweep_stale_pending``
        # convirtió a ROLLED_BACK en ESTE open. Se resetea al iniciar cada
        # open/sweep. Es la única ventana que le da al reconciler de arranque
        # acceso a evidencia ROLLED_BACK — la que acaba de convertir ÉL — sin
        # reintroducir historia arbitraria.
        self._swept_pending_transaction_ids_this_open: set[int] = set()

    @property
    def swept_pending_transaction_ids_this_open(self) -> frozenset[int]:
        """IDs exactos de PENDING barridas → ROLLED_BACK en el open actual.

        Read-only: la mutación es exclusiva de :meth:`sweep_stale_pending` (y el
        reset de ``open()``), que es el único actor que convierte esos estados.
        """
        return frozenset(self._swept_pending_transaction_ids_this_open)

    async def open(self) -> None:
        """Abre la conexión a la base de datos y crea el schema si es necesario.

        M-01: If a DatabaseLifecycleManager was injected, the connection is
        requested from it (WAL recovery + hardened pragmas already applied).
        Otherwise falls back to a direct ``aiosqlite.connect`` with manual
        pragmas (pre-M-01 behaviour), which avoids spawning a lifecycle that
        creates non-daemon aiosqlite worker threads — those block process exit
        on CPython 3.11 when callers omit ``close()`` (CI 20-minute timeout).

        **Invariante del lock de escritura.** Con lifecycle, el journal adopta
        acá el lock compartido por path de ese manager: *el lock acompaña a la
        conexión, no a la instancia*. Es la misma propiedad que ya sostiene
        ``AsyncModRegistry`` y la razón por la que ``get_write_lock`` cachea bajo
        la clave de path resuelto. Sin lifecycle la conexión es propia y el lock
        local se conserva, que es lo correcto: no hay nada que compartir.

        La inicialización del schema **corre adquiriendo** ese lock, no solo
        teniéndolo asignado: ``executescript`` commitea implícitamente lo que
        haya pendiente en la conexión compartida. El lock se suelta antes del
        sweep de arranque, que lo toma por su cuenta.

        **REV-02/C3 — exclusión de bootstrap cross-process (sólo standalone).**
        ``self._conn_lock`` y ``self._lock`` son ``asyncio.Lock`` POR PROCESO: no
        excluyen a un segundo proceso que abra la misma base al mismo tiempo.
        ``convertir_a_wal`` cambia el modo de journal del ARCHIVO —no de la
        conexión— y el DDL del schema compite con el de ese otro proceso; el
        perdedor puede quedar con ``SQLITE_READONLY`` permanente o un schema a
        medias. Por eso la rama standalone toma ``async_bootstrap_lock`` ANTES de
        ``connect`` y lo sostiene durante connect + WAL + PRAGMAs + DDL + la
        migración con su ``BEGIN IMMEDIATE``/commit.

        La exclusión se suelta **antes** del sweep de arranque y **antes** de
        publicar ``self._db``: el sweep abre su PROPIO boundary
        (``lifecycle.transaction()`` o ``self._lock``) y no es reentrante —
        sostenerla durante el sweep sería un deadlock garantizado. Publicar se
        hace DESPUÉS de las dos cosas: si el sweep falla de forma controlada, el
        sweep es best-effort y la conexión se publica igual, como siempre.

        La rama con lifecycle NO se envuelve. El manager común ya serializa por
        path dentro del proceso y su conexión es singleton; falta el hermano
        cross-process de ESA rama, que requiere tocar el manager común y queda
        **pendiente para el Paquete D** (ver ``REMAINING_SIBLINGS.md``).
        """
        async with self._conn_lock:
            if self._conexion_en_custodia is not None:
                raise JournalConnectionError(
                    f"OperationJournal({self._db_path}) conserva una conexión propia sin cierre "
                    "confirmado bajo custodia; ejecutar close() antes de reabrir"
                )
            if self._db is not None:
                return

            conn: aiosqlite.Connection | None = None
            # F02 (D R2): estado de la transacción de la migración leído con el
            # handle AÚN VIVO. Lo escribe el ``finally`` del bloque de migración
            # standalone y lo lee el ``except BaseException`` de abajo, porque el
            # handler cierra la conexión y el cierre oculta el estado. Se liga
            # acá arriba para que el handler pueda leerlo sin ``UnboundLocalError``
            # cuando el fallo ocurre antes de llegar a la migración.
            marca_transaccion_viva: dict[str, bool] = {"viva": False}
            try:
                if self._lifecycle is not None:
                    # ----------------------------------------------------------
                    # M-01 DI path — lifecycle owns and manages the connection
                    # ----------------------------------------------------------
                    self._owns_conn = False
                    # El lock viaja con la conexión, no con la instancia. Las
                    # conexiones del lifecycle son singleton por path resuelto, así
                    # que dos `OperationJournal` sobre la misma DB comparten
                    # conexión — y con un `asyncio.Lock` propio cada uno, sus
                    # transacciones se intercalan sobre esa conexión compartida:
                    # uno abre, el otro commitea lo que el primero llevaba a medias.
                    # `get_write_lock` devuelve el lock cacheado bajo la MISMA clave
                    # de path resuelto que la conexión, que es la propiedad que hace
                    # falta; su docstring ya lo dice para `AsyncModRegistry`
                    # ("a per-wrapper lock would leave the transaction-interleaving
                    # race open") y acá aplica igual.
                    #
                    # Un solo rebind alcanza: los `async with self._lock` del módulo
                    # leen el atributo en el momento de entrar, y todos resuelven la
                    # conexión con `_ensure_connected()` —que llama a `open()`—
                    # antes de tomarlo. Va acá, sin `await` de por medio, para que
                    # ningún SQL posterior (empezando por el `executescript` del
                    # schema y el sweep de arranque) corra bajo el lock equivocado.
                    # Que el lock esté ASIGNADO no alcanza: el schema de abajo
                    # además corre bajo el boundary del path.
                    self._lock = self._lifecycle.get_write_lock(self._db_path)
                    # D2: UNA sola ventana que compone path → bootstrap.
                    # Antes eran ``operation()`` (sólo el lock del path, que es un
                    # ``asyncio.Lock``: intraproceso) más un ``nullcontext()`` que
                    # dejaba el hermano cross-process SIN conectar. El
                    # ``executescript`` del schema corre en autocommit —cada
                    # sentencia suelta, sin atomicidad entre ellas—, así que dos
                    # procesos dejaban el schema a medias o al perdedor en
                    # SQLITE_READONLY.
                    #
                    # La MIGRACIÓN de abajo sigue fuera de esta ventana a
                    # propósito: abre ``BEGIN IMMEDIATE``, que toma el lock
                    # RESERVED del archivo y por tanto YA serializa cross-process y
                    # es atómica; envolverla además en el bootstrap exigiría anidar
                    # el lock del path (``transaction()`` lo vuelve a tomar) y el
                    # ``asyncio.Lock`` no es reentrante.
                    schema_boundary: Any = self._lifecycle.bootstrap_operation(self._db_path)
                    bootstrap_boundary: Any = contextlib.nullcontext()
                else:
                    # ----------------------------------------------------------
                    # Backwards-compat path — direct aiosqlite.connect (pre-M-01)
                    # ----------------------------------------------------------
                    # Does NOT create a DatabaseLifecycleManager internally.
                    # Lifecycle managers spawn non-daemon aiosqlite worker threads;
                    # on CPython 3.11 those threads block process exit when callers
                    # omit close(), causing observed CI 20-minute timeouts.
                    #
                    # REV-02/C3: ``async_bootstrap_lock`` se toma ANTES de
                    # ``connect`` — es la exclusión cross-process del bootstrap
                    # (``self._conn_lock`` sólo serializa dentro de este
                    # proceso). El ``async with`` de abajo lo SOSTIENE durante
                    # connect + WAL + PRAGMAs y lo suelta al terminar el DDL y
                    # la migración, antes del sweep y antes de publicar.
                    #
                    # La conexión se abre DENTRO del ``async with`` de abajo, no
                    # acá: "adquirir antes de connect" es literal. ``_owns_conn``
                    # es estado local sin acceso a la base, así que puede quedar
                    # fuera sin romper la exclusión.
                    #
                    # ``schema_boundary`` NO se construye acá. Antes se hacía
                    # ``contextlib.nullcontext(conn)`` en este punto, cuando
                    # ``conn`` todavía es ``None``: ``nullcontext`` CONGELA el
                    # valor recibido, así que el ``async with`` entregaba ``None``
                    # y el ``executescript`` del schema moría con ``AttributeError``
                    # en TODA apertura standalone. Se construye abajo, sobre la
                    # conexión ya abierta — un ``nullcontext`` que envuelve el
                    # valor correcto sigue siendo la forma de no duplicar el
                    # ``executescript`` en las dos ramas.
                    bootstrap_boundary = async_bootstrap_lock(self._db_path, timeout=_TIMEOUT_BOOTSTRAP_S)
                    self._owns_conn = True

                # Schema is the same regardless of path — pero el boundary no.
                #
                # `executescript` emite un COMMIT implícito de cualquier transacción
                # pendiente (documentado en `sqlite3`), así que un `open()` tardío
                # sobre la conexión compartida commiteaba el trabajo a medias de otro
                # journal que SÍ estaba sosteniendo el lock — y su `rollback()`
                # posterior ya no lo podía deshacer. PR-1b2b: el schema corre dentro
                # de `operation()`, que sostiene el boundary del path durante TODO el
                # DDL y además resuelve la conexión vigente.
                #
                # El boundary es solo el `executescript`, **no** todo `open()`:
                # `sweep_stale_pending()` obtiene su PROPIO `transaction()` más abajo
                # y `asyncio.Lock` no es reentrante, así que sostener el boundary
                # hasta el final de `open()` sería un deadlock garantizado en el
                # arranque.
                #
                # En el camino standalone la conexión es propia de esta instancia: no
                # hay un tercero que pueda commitear encima, así que no hace falta
                # boundary. Se usa `nullcontext` en vez de duplicar el
                # `executescript` en las dos ramas — dos call sites del mismo SQL son
                # exactamente el hermano desalineado que este repo colecciona.
                #
                # REV-02/C3: este bloque va DENTRO de ``bootstrap_boundary``. El
                # schema y la migración son la ventana que un segundo proceso
                # puede corromper (DDL concurrente sobre la misma base ⇒
                # ``SQLITE_READONLY`` o schema a medias), así que quedan los dos
                # bajo la exclusión. D2: en la rama lifecycle la exclusión
                # cross-process la aporta ``schema_boundary``
                # (``bootstrap_operation`` compone path → bootstrap) y este
                # ``bootstrap_boundary`` queda como no-op para no anidar el mismo
                # lock de path; en la rama standalone la aporta este último.
                async with bootstrap_boundary:
                    try:
                        # REV-02/C3: connect + WAL + PRAGMAs corren DENTRO de la
                        # exclusión. ``convertir_a_wal`` cambia el modo de journal del
                        # ARCHIVO, no de la conexión: si dos procesos lo hacen a la
                        # vez sobre una base inexistente, el perdedor puede quedar con
                        # ``SQLITE_READONLY`` permanente. ``busy_timeout`` se fija
                        # antes de cualquier DDL para que la contención se resuelva
                        # esperando, no fallando.
                        #
                        # El ``schema_boundary`` standalone se construye ACÁ, sobre la
                        # conexión ya abierta: ``nullcontext`` congela el valor que
                        # recibe, así que crearlo antes del ``connect`` entregaba
                        # ``None`` al ``async with`` de abajo.
                        if self._lifecycle is None:
                            conn = await aiosqlite.connect(self._db_path)
                            await convertir_a_wal(conn, busy_timeout_ms=BUSY_TIMEOUT_POR_DEFECTO_MS)
                            await conn.execute("PRAGMA foreign_keys=ON")
                            await conn.execute("PRAGMA synchronous=NORMAL")
                            schema_boundary = contextlib.nullcontext(conn)

                        async with schema_boundary as db:
                            if self._lifecycle is not None:
                                conn = db
                            await db.executescript(self._SCHEMA_SQL)

                        # Phase 2 (F-02): Migration/backfill boundary con commit durable propio.
                        # No depende del commit del sweep posterior: la migración validada queda
                        # persistida y confirmada antes de iniciar el mantenimiento best-effort.
                        #
                        # #655: la migración de ESQUEMA (3→4 kinds de
                        # artifact_evidence_resolutions) corre PRIMERO dentro del MISMO
                        # boundary: si el backfill legacy falla, el rollback revierte también
                        # la reconstrucción de esquema — la DB queda en su estado pre-open
                        # (upgrade fallido = sin upgrade, nunca a medias). Con el esquema
                        # vigente el backfill se valida contra la tabla final.
                        #
                        # ``BEGIN IMMEDIATE`` EXPLÍCITO en los dos paths: el modo legacy de
                        # Python sqlite3 auto-BEGINA solo ante DML, y el DDL de la
                        # migración (ALTER/CREATE/DROP) correría en autocommit — cada
                        # statement commitado a mitad de camino, con la DB "a medias" si la
                        # copia o la validación fallan. Con el BEGIN explícito TODO el
                        # boundary (DDL + backfill) es una transacción atómica real;
                        # IMMEDIATE además fija el punto de serialización de la escritura
                        # (un segundo open concurrente espera el commit del primero y luego
                        # detecta el esquema vigente → no-op). El boundary lo abre cuando
                        # no hay transacción pendiente (post-executescript, que commitea),
                        # así que el BEGIN no puede colisionar.
                        # F02 (D R2): la rama con lifecycle ya delegaba la
                        # finalización en ``transaction()`` (sin commit suelto),
                        # pero la rama standalone la escribía A MANO con el
                        # mismo patrón que el auditor condenó en
                        # ``dlq_manager._ensure_schema``: commit dentro de un
                        # ``try`` cuyo ``finally`` sólo revertía "si no se
                        # commiteó", y el rollback envuelto en
                        # ``contextlib.suppress(sqlite3.Error)``. Un rollback
                        # fallido desaparecía sin dejar rastro: la transacción
                        # quedaba abierta y el llamador creía haber revertido.
                        #
                        # La rama standalone comparte la conexión con
                        # ``sweep_stale_pending`` y con cada operación del
                        # journal (``self._db``), así que una transacción
                        # abierta a medio hacer no se descarta al cerrar: se
                        # hereda. Por eso acá la finalización también es
                        # explícita y observable —``_ejecutar_migraciones_en_transaccion_propia``
                        # devuelve el error REAL del commit/rollback y descarta la
                        # conexión cuando el rollback no se confirma—, en vez del
                        # ``suppress`` que la escondía.
                        #
                        # E R1 (integración): ``origin/main`` agregó la migración de
                        # PROPIEDAD (``owner_pid`` / ``owner_create_time``) como un
                        # paso propio del bootstrap y la corre dentro de SU
                        # ``BEGIN IMMEDIATE`` manual, en los dos paths. Acá los dos
                        # paths siguen siendo los del candidato —``transactional_bootstrap``
                        # (que abre el BEGIN en ``_begin_immediate``) y
                        # ``_ejecutar_migraciones_en_transaccion_propia`` (que abre el
                        # suyo)— y la migración de propiedad entra DENTRO de esas
                        # mismas transacciones, ANTES de las de #655: es el orden de
                        # main y la única forma de no abrir un segundo BEGIN sobre la
                        # misma conexión (``cannot start a transaction within a
                        # transaction``) ni dejar una ventana entre las dos.
                        if self._lifecycle is not None:
                            async with self._lifecycle.transactional_bootstrap(self._db_path) as tx_conn:
                                await _migrar_dueno_de_transacciones_en_conn(tx_conn)
                                await _migrar_esquema_resoluciones_655_en_conn(tx_conn)
                                await _migrar_resoluciones_legacy_en_conn(tx_conn)
                        else:
                            assert conn is not None
                            # ``shield``: un commit/rollback abandonado a mitad deja
                            # la transacción viva sobre ESTA conexión, que es la que
                            # publica ``open()``. La cancelación externa no se pierde
                            # —el helper la devuelve y se re-lanza con el error real
                            # encadenado—.
                            error_migracion: BaseException | None = None
                            try:
                                error_migracion = await _ejecutar_migraciones_en_transaccion_propia(
                                    conn,
                                    completar=_completar_blindado,
                                    cancelacion=None,
                                    migraciones_extra=(_migrar_dueno_de_transacciones_en_conn,),
                                )
                            finally:
                                # F02: observación diagnóstica segura ANTES del
                                # único descarte en ``_descartar_apertura_fallida``.
                                # Si el driver cerró la conexión antes, devuelve
                                # ``None`` sin lanzar ``ValueError`` ni reemplazar
                                # la excepción primaria. Se escribe en
                                # ``marca_transaccion_viva`` aquí mismo para cubrir
                                # tanto retorno de error como propagación directa.
                                marca_transaccion_viva["viva"] = _observar_transaccion_activa(conn) is True
                            if error_migracion is not None:
                                raise error_migracion

                    except BaseException as exc_interno:
                        # C-R1-02 / F02: el bootstrap falló con la exclusión TOMADA.
                        # ``_descartar_apertura_fallida`` es el ÚNICO responsable del
                        # descarte de la conexión propia. ``conn = None`` evita un
                        # segundo intento en los manejadores exteriores.
                        if marca_transaccion_viva["viva"]:
                            logger.error(
                                "Journal: apertura fallida con transacción de migración sin "
                                "finalizar; el cierre de la conexión es una salida de emergencia, "
                                "no una reversión confirmada"
                            )
                        conexion_fallida, conn = conn, None
                        await self._descartar_apertura_fallida(conexion_fallida, primaria=exc_interno)
                        raise
                # REV-02/C3: acá la exclusión de bootstrap YA está suelta —el
                # ``async with`` cerró— y sólo ahora se sigue con el sweep, que
                # toma su PROPIO boundary. Sostenerla hasta el sweep sería un
                # deadlock en el arranque (``asyncio.Lock`` no es reentrante y el
                # sweep toma ``self._lock``/``lifecycle.transaction()``). Publicar
                # también ocurre después: un tercero que entre ahora encuentra el
                # schema y la migración ya commiteados, así que el bootstrap está
                # completo aunque ``self._db`` todavía no esté asignado en ESTA
                # instancia.
                logger.info("Journal database opened", extra={"db_path": str(self._db_path)})

                # Mantenimiento best-effort: transacciones PENDING huérfanas de sesiones
                # anteriores (crash / excepción sin rollback) se barren al arrancar.
                # F-002b: el conjunto de IDs barridos pertenece a ESTE open — se resetea
                # acá y el sweep de abajo lo repuebla con los IDs que realmente convierte.
                # #474: vive dentro del boundary de apertura: si el sweep se cancela u
                # ocurre otra BaseException, se descarta la apertura fallida y se despeja
                # el sentinel self._db.
                self._swept_pending_transaction_ids_this_open = set()
                try:
                    await self.sweep_stale_pending(_conn=conn)
                except (JournalError, sqlite3.Error):
                    # Best-effort: el sweep de arranque es mantenimiento, no crítico.
                    # Se loguea y se continúa publicando la conexión para no abortar
                    # el startup por fallos transitorios de limpieza.
                    logger.warning(
                        "Journal: startup sweep of stale PENDING transactions failed",
                        exc_info=True,
                    )

                # Publicar la conexión recién cuando TODO el setup crítico terminó
                # con éxito (o el sweep best-effort falló de forma controlada).
                self._db = conn

            except BootstrapLockError as e:
                # REV-02/C3: la exclusión de bootstrap no se obtuvo (otro proceso
                # lleva demasiado tiempo inicializando la misma base, o el
                # recurso no se pudo canonizar). ``conn`` puede estar en ``None``
                # —la excepción sale ANTES de ``connect``—, así que
                # ``_descartar_apertura_fallida`` sólo limpia el sentinel.
                # Se traduce a un error propio para no etiquetarlo como fallo
                # SQLite: un ``SQLITE_READONLY`` legítimo sigue siendo terminal y
                # no se confunde con esto.
                await self._descartar_apertura_fallida(conn, primaria=e)
                raise JournalBootstrapError(self._db_path, e) from e
            except (sqlite3.Error, JournalError) as e:
                await self._descartar_apertura_fallida(conn, primaria=e)
                error_apertura = JournalConnectionError(f"Failed to open journal database: {e}")
                if e.__cause__ is None and e.__context__ is not None and e.__context__ is not e:
                    raise error_apertura from _encadenar_excepciones(e, e.__context__)
                raise error_apertura from e
            except BaseException as exc_externo:
                # #474: cualquier otro fallo (OSError, cancelación…) también despeja
                # el sentinel ``self._db`` y cierra la conexión propia; si no, el
                # reintento sería un no-op. Se relanza sin envolver: el contrato
                # ``JournalConnectionError`` sigue siendo exclusivo de errores SQLite.
                await self._descartar_apertura_fallida(conn, primaria=exc_externo)
                raise

    async def _descartar_apertura_fallida(
        self,
        conn: aiosqlite.Connection | None = None,
        *,
        primaria: BaseException | None = None,
    ) -> None:
        """Deshace una apertura a medias: único responsable de cerrar la conexión propia.

        Confirma el cierre bajo blindaje contra cancelación; si el cierre falla,
        conserva custodia recuperable en ``self._conexion_en_custodia`` sin
        desplazar la excepción primaria. Con lifecycle externo, el manager
        conserva ownership y aquí sólo se suelta la referencia.
        """
        target = conn if conn is not None else self._db
        cancelacion_externa: asyncio.CancelledError | None = None
        if target is not None and self._owns_conn:
            tarea = asyncio.ensure_future(target.close())
            actual = asyncio.current_task()
            while not tarea.done():
                try:
                    await asyncio.shield(tarea)
                except asyncio.CancelledError as err:
                    if cancelacion_externa is None and actual is not None and actual.cancelling() > 0:
                        cancelacion_externa = err
                except BaseException:
                    if tarea.done():
                        break
                    raise
            error_cierre = tarea.exception() if not tarea.cancelled() else asyncio.CancelledError()
            if error_cierre is not None:
                self._conexion_en_custodia = target
                nota = (
                    "limpieza incompleta: el cierre de la conexión propia falló con "
                    f"{type(error_cierre).__name__}: {error_cierre}"
                )
                logger.error("OperationJournal: %s", nota, exc_info=error_cierre)
                if primaria is not None:
                    with contextlib.suppress(BaseException):
                        primaria.add_note(nota)
        self._db = None
        self._owns_conn = False
        if self._lifecycle is None:
            self._lock = asyncio.Lock()
        else:
            self._lock = self._lifecycle.get_write_lock(self._db_path)
        self._swept_pending_transaction_ids_this_open = set()
        if cancelacion_externa is not None and not isinstance(primaria, asyncio.CancelledError):
            if primaria is not None:
                raise cancelacion_externa from primaria
            raise cancelacion_externa

    async def close(self) -> None:
        """Cierra la conexión a la base de datos."""
        async with self._conn_lock:
            if self._db is not None:
                if self._owns_conn:
                    # Backwards-compat: we opened the connection directly, we close it.
                    conn = self._db
                    self._db = None
                    self._owns_conn = False
                    self._current_transaction = None
                    try:
                        await conn.close()
                    except BaseException:
                        self._conexion_en_custodia = conn
                        raise
                else:
                    # Si lifecycle es externo, no cerramos la conexión aquí;
                    # el propietario (LifecycleContext) la cierra en shutdown_all().
                    self._db = None
                    self._current_transaction = None
                logger.info("Journal database closed")
            if self._conexion_en_custodia is not None:
                pendiente = self._conexion_en_custodia
                await pendiente.close()
                self._conexion_en_custodia = None

    async def _ensure_connected(self) -> aiosqlite.Connection:
        """Asegura que la conexión está abierta."""
        if self._db is None:
            await self.open()
        if self._db is None:
            raise JournalConnectionError("Database connection not available")
        return self._db

    # =========================================================================
    # TRANSACTION MANAGEMENT
    # =========================================================================

    async def begin_transaction(
        self,
        description: str,
        mod_id: int | None = None,
        agent_id: str = "system",
    ) -> int:
        """
        Inicia una nueva transacción.

        Args:
            description: Descripción de la transacción.
            mod_id: ID del mod asociado (opcional).
            agent_id: ID del agente que inicia la transacción.

        Returns:
            ID de la transacción creada.

        Raises:
            JournalTransactionError: Si falla la creación.
        """
        db = await self._ensure_connected()

        if self._lifecycle is not None:
            # PR-1b2b: el INSERT commitea en el boundary lifecycle. El estado
            # Python (_current_transaction) se actualiza SOLO después de que el
            # commit durable terminó: el código posterior al `async with` no
            # corre si transaction() falla o fue cancelado.
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    cursor = await conn.execute(
                        _INSERT_TRANSACCION_SQL,
                        (mod_id, description, TransactionStatus.PENDING.value, *identidad_del_proceso_actual()),
                    )
                    transaction_id = cursor.lastrowid

                    if transaction_id is None:
                        raise JournalTransactionError("Failed to get transaction ID after insert")

            except sqlite3.Error as e:
                raise JournalTransactionError(f"Failed to begin transaction: {e}") from e

            self._current_transaction = transaction_id

            logger.info(
                "Transaction started",
                extra={
                    "transaction_id": transaction_id,
                    "description": description,
                    "mod_id": mod_id,
                    "agent_id": agent_id,
                },
            )

            return transaction_id

        async with self._lock:
            try:
                cursor = await db.execute(
                    _INSERT_TRANSACCION_SQL,
                    (mod_id, description, TransactionStatus.PENDING.value, *identidad_del_proceso_actual()),
                )
                await db.commit()
                transaction_id = cursor.lastrowid

                if transaction_id is None:
                    raise JournalTransactionError("Failed to get transaction ID after insert")

                self._current_transaction = transaction_id

                logger.info(
                    "Transaction started",
                    extra={
                        "transaction_id": transaction_id,
                        "description": description,
                        "mod_id": mod_id,
                        "agent_id": agent_id,
                    },
                )

                return transaction_id

            except sqlite3.Error as e:
                raise JournalTransactionError(f"Failed to begin transaction: {e}") from e

    async def commit_transaction(self, transaction_id: int) -> None:
        """
        Marca una transacción como committed.

        Args:
            transaction_id: ID de la transacción a confirmar.

        Raises:
            JournalTransactionError: Si la transacción no existe o ya fue procesada.
        """
        db = await self._ensure_connected()

        if self._lifecycle is not None:
            # El chequeo de rowcount va DENTRO del body: si no hay fila PENDING
            # que actualizar, la excepción dispara el rollback del boundary.
            # El estado Python se limpia SOLO después del commit durable.
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    cursor = await conn.execute(
                        """
                        UPDATE transactions
                        SET status = ?, committed_at = datetime('now')
                        WHERE transaction_id = ? AND status = ?
                        """,
                        (
                            TransactionStatus.COMMITTED.value,
                            transaction_id,
                            TransactionStatus.PENDING.value,
                        ),
                    )

                    if cursor.rowcount == 0:
                        raise JournalTransactionError(
                            f"Transaction {transaction_id} not found or not pending",
                            transaction_id=transaction_id,
                        )

            except sqlite3.Error as e:
                raise JournalTransactionError(
                    f"Failed to commit transaction: {e}", transaction_id=transaction_id
                ) from e

            if self._current_transaction == transaction_id:
                self._current_transaction = None

            logger.info("Transaction committed", extra={"transaction_id": transaction_id})

            return

        async with self._lock:
            commit_exitoso = False
            try:
                cursor = await db.execute(
                    """
                    UPDATE transactions
                    SET status = ?, committed_at = datetime('now')
                    WHERE transaction_id = ? AND status = ?
                    """,
                    (
                        TransactionStatus.COMMITTED.value,
                        transaction_id,
                        TransactionStatus.PENDING.value,
                    ),
                )
                await db.commit()
                commit_exitoso = True

                if cursor.rowcount == 0:
                    raise JournalTransactionError(
                        f"Transaction {transaction_id} not found or not pending",
                        transaction_id=transaction_id,
                    )

                if self._current_transaction == transaction_id:
                    self._current_transaction = None

                logger.info("Transaction committed", extra={"transaction_id": transaction_id})

            except sqlite3.Error as e:
                raise JournalTransactionError(
                    f"Failed to commit transaction: {e}", transaction_id=transaction_id
                ) from e
            finally:
                # Ídem crear_handoff_de_deployment: sin esto el UPDATE quedaba en
                # una transacción abierta y esta conexión leía COMMITTED algo que
                # no llegó al disco, así que ``commitear_o_avisar`` no avisaba.
                if not commit_exitoso:
                    with contextlib.suppress(sqlite3.Error):
                        await db.rollback()

    async def rollback_transaction(self, transaction_id: int) -> None:
        """
        Marca una transacción como rolled_back.

        Args:
            transaction_id: ID de la transacción a revertir.

        Raises:
            JournalTransactionError: Si la transacción no existe o ya fue procesada.
        """
        db = await self._ensure_connected()

        if self._lifecycle is not None:
            # PR-1b2b: el journal "rollback" es una MUTACIÓN normal (UPDATE de
            # status + commit); no confundir con el rollback SQLite que el
            # boundary hace ante errores. Estado Python post-commit.
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    cursor = await conn.execute(
                        """
                        UPDATE transactions
                        SET status = ?, rolled_back_at = datetime('now')
                        WHERE transaction_id = ? AND status = ?
                        """,
                        (
                            TransactionStatus.ROLLED_BACK.value,
                            transaction_id,
                            TransactionStatus.PENDING.value,
                        ),
                    )

                    if cursor.rowcount == 0:
                        raise JournalTransactionError(
                            f"Transaction {transaction_id} not found or not pending",
                            transaction_id=transaction_id,
                        )

            except sqlite3.Error as e:
                raise JournalTransactionError(
                    f"Failed to roll back transaction: {e}", transaction_id=transaction_id
                ) from e

            if self._current_transaction == transaction_id:
                self._current_transaction = None

            logger.info("Transaction rolled back", extra={"transaction_id": transaction_id})

            return

        async with self._lock:
            try:
                cursor = await db.execute(
                    """
                    UPDATE transactions
                    SET status = ?, rolled_back_at = datetime('now')
                    WHERE transaction_id = ? AND status = ?
                    """,
                    (
                        TransactionStatus.ROLLED_BACK.value,
                        transaction_id,
                        TransactionStatus.PENDING.value,
                    ),
                )
                await db.commit()

                if cursor.rowcount == 0:
                    raise JournalTransactionError(
                        f"Transaction {transaction_id} not found or not pending",
                        transaction_id=transaction_id,
                    )

                if self._current_transaction == transaction_id:
                    self._current_transaction = None

                logger.info("Transaction rolled back", extra={"transaction_id": transaction_id})

            except sqlite3.Error as e:
                raise JournalTransactionError(
                    f"Failed to roll back transaction: {e}", transaction_id=transaction_id
                ) from e

    @contextlib.asynccontextmanager
    async def transaction(
        self,
        description: str,
        mod_id: int | None = None,
        agent_id: str = "system",
    ) -> AsyncIterator[int]:
        """Context manager transaccional: commit en salida limpia, rollback si no.

        Garantiza que ninguna fila quede PENDING para siempre cuando una
        excepción escapa entre begin y commit (hardening jun-2026).
        """
        transaction_id = await self.begin_transaction(description, mod_id=mod_id, agent_id=agent_id)
        try:
            yield transaction_id
        except BaseException:
            try:
                await self.rollback_transaction(transaction_id)
            except _FALLOS_DE_CLEANUP_ABSORBIBLES:
                # Nunca enmascarar la excepción original del cuerpo. Con el
                # boundary, un shutdown en curso —o un path en cuarentena—
                # rechaza la nueva admisión del rollback (fail-closed): la fila
                # PENDING puede sobrevivir y la barrerá sweep_stale_pending() en
                # el próximo arranque. Lo único inviolable acá es que la
                # excepción original salga por arriba (C2). La tupla no incluye
                # BaseException: una cancelación NUEVA durante el rollback debe
                # seguir propagando.
                logger.error(
                    "Rollback of transaction %d failed during exception handling",
                    transaction_id,
                    exc_info=True,
                )
            raise
        else:
            await self.commit_transaction(transaction_id)

    async def sweep_stale_pending(
        self,
        max_age_hours: float | None = None,
        *,
        _conn: aiosqlite.Connection | None = None,
    ) -> int:
        """Marca ROLLED_BACK las transacciones PENDING más viejas que el umbral.

        El namespace wb315-native- conserva PENDING: ni la antigüedad ni un
        reinicio acreditan terminalidad ni recuperación física del sidecar.

        F-001 (patch 0006): la conversión PENDING→ROLLED_BACK y el INSERT del
        receipt durable de CADA ID barrido ocurren en el MISMO boundary
        SQLite — nunca un ROLLED_BACK durable sin su receipt, nunca un receipt
        sin el UPDATE. El receipt prueba causalidad (esta TX fue stale-swept),
        jamás identidad autorizada, y es la fuente que el oracle usa para
        sobrevivir crash, reconciler omitido o reconciler con excepción.
        ``swept_pending_transaction_ids_this_open`` sigue como telemetría de
        RAM; ya no es la fuente de seguridad.

        Args:
            max_age_hours: Antigüedad mínima (horas) para considerar huérfana;
                ``None`` usa :data:`UMBRAL_PENDING_HUERFANA_HORAS`.
            _conn: Conexión interna opcional (usada durante ``open()`` antes de publicar).

        Returns:
            Cantidad de transacciones barridas.
        """
        if max_age_hours is None:
            max_age_hours = UMBRAL_PENDING_HUERFANA_HORAS
        self._swept_pending_transaction_ids_this_open = set()
        db = _conn if _conn is not None else await self._ensure_connected()

        # Un solo literal SQL para las dos ramas (defecto #1 del repo: dos
        # hermanos del mismo UPDATE terminan desalineados). RETURNING devuelve
        # los IDs realmente actualizados, en el mismo boundary que la mutación.
        #
        # R-A: con D-01 el journal es compartido entre procesos. Una PENDING vieja
        # sólo es huérfana si su proceso dueño ya no existe; se eligen candidatas
        # por antigüedad y se descartan las de dueño vivo (o no verificable). La
        # re-verificación de estado y antigüedad va en el mismo UPDATE.
        sql_candidatas = """
            SELECT transaction_id, owner_pid, owner_create_time FROM transactions
            WHERE status = ? AND created_at < datetime('now', ?)
        """
        params_candidatas = (TransactionStatus.PENDING.value, f"-{max_age_hours} hours")
        sql = """
            UPDATE transactions
            SET status = ?, rolled_back_at = datetime('now')
            WHERE transaction_id = ? AND status = ? AND created_at < datetime('now', ?)
              AND description NOT LIKE 'wb315-native-%'
            RETURNING transaction_id
        """

        async def _barrer(conexion: aiosqlite.Connection) -> set[int]:
            cursor = await conexion.execute(sql_candidatas, params_candidatas)
            huerfanas = [
                int(tx_id)
                async for tx_id, owner_pid, owner_create_time in cursor
                if owner_pid is None or not proceso_dueno_sigue_vivo(int(owner_pid), owner_create_time)
            ]
            barridas: set[int] = set()
            for tx_id in huerfanas:
                cursor = await conexion.execute(
                    sql,
                    (
                        TransactionStatus.ROLLED_BACK.value,
                        tx_id,
                        TransactionStatus.PENDING.value,
                        f"-{max_age_hours} hours",
                    ),
                )
                barridas.update([int(fila[0]) async for fila in cursor])
            return barridas

        ids_barridos: set[int] = set()
        if self._lifecycle is not None:
            # PR-1b2b: un solo boundary lifecycle para la mutación, sin tomar
            # self._lock (es el MISMO lock de path; asyncio.Lock no es reentrante).
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    ids_barridos = await _barrer(conn)
                    if ids_barridos:
                        await self._escribir_receipts_de_sweep(conn, ids_barridos)
            except sqlite3.Error as e:
                raise JournalTransactionError(f"Failed to sweep stale transactions: {e}") from e
        else:
            async with self._lock:
                try:
                    ids_barridos = await _barrer(db)
                    if ids_barridos:
                        await self._escribir_receipts_de_sweep(db, ids_barridos)
                    await db.commit()
                except BaseException as e:
                    # Principio 2: el UPDATE y el INSERT caen JUNTOS — un fallo
                    # del commit/receipt deshace también la conversión, y la
                    # conexión no queda con una transacción a medias. Incluye
                    # la cancelación (como la rama lifecycle): sin rollback, el
                    # próximo commit de otro escritor confirmaría un
                    # ROLLED_BACK sin su receipt.
                    with contextlib.suppress(sqlite3.Error):
                        await db.rollback()
                    if isinstance(e, sqlite3.Error):
                        raise JournalTransactionError(f"Failed to sweep stale transactions: {e}") from e
                    raise

        self._swept_pending_transaction_ids_this_open.update(ids_barridos)
        count = len(ids_barridos)
        if count > 0:
            logger.warning(
                "Journal: %d stale PENDING transaction(s) swept to ROLLED_BACK (older than %.1fh)",
                count,
                max_age_hours,
            )
        return count

    @staticmethod
    async def _escribir_receipts_de_sweep(conn: aiosqlite.Connection, ids_barridos: Iterable[int]) -> None:
        """INSERT de los receipts UNRESOLVED de los IDs barridos; ASUME el
        boundary del caller (Principio 2: receipt y ROLLED_BACK caen juntos)."""
        await conn.executemany(_INSERT_SWEEP_RECEIPT_SQL, [(int(tx_id),) for tx_id in ids_barridos])

    async def resolver_evidencia_como_no_artifact(
        self,
        artifact_path: str,
        tx_ids: Iterable[int],
    ) -> None:
        """Registra resoluciones durables de ausencia demostrada (NO_ARTIFACT)
        para un artifact específico y sus transacciones huérfanas candidatas
        (Issue #506 D4).
        """
        ids = sorted({int(tx_id) for tx_id in tx_ids})
        if not ids:
            return
        objetivo_fisico, _ = _canonica_y_prefijo(artifact_path)
        db = await self._ensure_connected()
        if self._lifecycle is not None:
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    ids_resolubles = await _filtrar_resolubles_historicas_en_conn(
                        conn,
                        ids,
                    )
                    if ids_resolubles:
                        await _registrar_resoluciones_de_artifact_en_conn(
                            conn,
                            transaction_ids=ids_resolubles,
                            artifact_path=objetivo_fisico,
                            resolution_kind=ArtifactResolutionKind.NO_ARTIFACT_DEMONSTRATED,
                            handoff_id=None,
                        )
            except sqlite3.Error as e:
                raise JournalTransactionError(f"Failed to record no_artifact resolutions: {e}") from e
        else:
            async with self._lock:
                commit_exitoso = False
                try:
                    ids_resolubles = await _filtrar_resolubles_historicas_en_conn(
                        db,
                        ids,
                    )
                    if ids_resolubles:
                        await _registrar_resoluciones_de_artifact_en_conn(
                            db,
                            transaction_ids=ids_resolubles,
                            artifact_path=objetivo_fisico,
                            resolution_kind=ArtifactResolutionKind.NO_ARTIFACT_DEMONSTRATED,
                            handoff_id=None,
                        )
                    await db.commit()
                    commit_exitoso = True
                except sqlite3.Error as e:
                    raise JournalTransactionError(f"Failed to record no_artifact resolutions: {e}") from e
                finally:
                    if not commit_exitoso:
                        with contextlib.suppress(sqlite3.Error):
                            await db.rollback()

    async def registrar_resolucion_de_restauracion_de_artifact(
        self,
        *,
        transaction_id: int,
        artifact_path: str,
    ) -> None:
        """Registra la resolución durable ``restored_byte_exact`` para la pareja
        ``(transaction_id, artifact_path)`` (Issue #655, H2 de #592).

        Semántica: la mutación de ESTE artifact de ESTA transacción fue
        restaurada byte-exact por el propio ``DirectoryRollback`` de la
        corrida, con las leases intactas y sin preservación deliberada. El
        caller DEBE tener la prueba de la restauración (``rollback_completed``
        del protector de ese target) y las leases vigentes en el momento de
        la llamada; sin esa prueba no se invoca (fail-closed: lo seguro es
        dejar la evidencia viva, nunca afirmar una restauración que no se
        probó).

        Diferencias deliberadas con ``resolver_evidencia_como_no_artifact``:

        - NO filtra ``_filtrar_resolubles_historicas_en_conn``: esta resolución
          aplica a una TX ``PENDING`` VIVA — el diseño D4 de la relación es
          precisamente no tocar el lifecycle de la TX (live-safe por
          construcción); el oracle deja de readmitir la pareja PARA ESTE
          artifact y la TX sigue existiendo como evidencia de sus demás
          targets;
        - ``handoff_id`` SIEMPRE ``NULL``: la provenance es el rollback del
          pipeline, no un handoff (la CHECK de provenance lo exige);
        - una TX ``COMMITTED``/``ROLLED_BACK`` no es candidata al oracle en
          esta forma, pero el writer no lo valida: escribir sobre una pareja
          inerte es inofensivo (el oracle simplemente no la lee), y validar el
          estado abriría una carrera con el lifecycle.

        Idempotencia y conflicto: delega en
        :func:`_registrar_resoluciones_de_artifact_en_conn` (único helper de
        escritura de la tabla) — reescritura exacta = éxito silencioso;
        provenance distinta = ``JournalTransactionError`` (nunca se
        sobrescribe una resolución existente).

        Args:
            transaction_id: La TX cuya mutación de este artifact se restauró.
            artifact_path: Ruta del artifact (se canonicaliza con
                :func:`_canonica_y_prefijo`, la MISMA identidad física del
                oracle).

        Raises:
            JournalTransactionError: Fallo del boundary SQLite o conflicto de
                provenance semántica sobre la pareja.
        """
        ids = sorted({int(transaction_id)})
        objetivo_fisico, _ = _canonica_y_prefijo(artifact_path)
        db = await self._ensure_connected()
        if self._lifecycle is not None:
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    await _registrar_resoluciones_de_artifact_en_conn(
                        conn,
                        transaction_ids=ids,
                        artifact_path=objetivo_fisico,
                        resolution_kind=ArtifactResolutionKind.RESTORED_BYTE_EXACT,
                        handoff_id=None,
                    )
            except sqlite3.Error as e:
                raise JournalTransactionError(f"Failed to record restored_byte_exact resolution: {e}") from e
        else:
            async with self._lock:
                commit_exitoso = False
                try:
                    await _registrar_resoluciones_de_artifact_en_conn(
                        db,
                        transaction_ids=ids,
                        artifact_path=objetivo_fisico,
                        resolution_kind=ArtifactResolutionKind.RESTORED_BYTE_EXACT,
                        handoff_id=None,
                    )
                    await db.commit()
                    commit_exitoso = True
                except sqlite3.Error as e:
                    raise JournalTransactionError(f"Failed to record restored_byte_exact resolution: {e}") from e
                finally:
                    if not commit_exitoso:
                        with contextlib.suppress(sqlite3.Error):
                            await db.rollback()

    async def cerrar_receipts_como_no_artifact(self, tx_ids: Iterable[int]) -> None:
        """Cierra receipts UNRESOLVED como NO_ARTIFACT (Principio 4).

        Sólo lo invoca la primitive de reconciliación cuando los paths son
        resolubles y el artifact está PROBADAMENTE ausente: no queda mutación
        física preservada que proteger, y el receipt no debe quedar residuo
        eterno. "No puedo encontrarlo" jamás llega acá — si la configuración no
        resuelve, la primitive ni se ejecuta y el receipt sigue UNRESOLVED.
        """
        ids = sorted({int(tx_id) for tx_id in tx_ids})
        if not ids:
            return
        sql = (
            "UPDATE stale_pending_sweep_receipts SET state = ?, resolved_at = datetime('now') "
            "WHERE transaction_id = ? AND state = 'unresolved'"
        )
        params = [(SweepReceiptState.NO_ARTIFACT.value, tx_id) for tx_id in ids]
        db = await self._ensure_connected()
        if self._lifecycle is not None:
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    await conn.executemany(sql, params)
            except sqlite3.Error as e:
                raise JournalTransactionError(f"Failed to close sweep receipts: {e}") from e
        else:
            async with self._lock:
                try:
                    await db.executemany(sql, params)
                    await db.commit()
                except sqlite3.Error as e:
                    with contextlib.suppress(sqlite3.Error):
                        await db.rollback()
                    raise JournalTransactionError(f"Failed to close sweep receipts: {e}") from e

    # =========================================================================
    # HANDOFF DE DEPLOYMENT (D2, PR #493)
    # =========================================================================
    #
    # La invariante que esta sección protege (principio 5) es que el cierre
    # atómico "TX + handoff" pasa SIEMPRE por esta clase: nadie actualiza
    # ``transactions`` en crudo desde otro módulo, y ``_current_transaction``
    # (estado Python) sólo se limpia DESPUÉS del commit durable — igual que
    # ``commit_transaction``. Los tests lo anclan (T-D21).
    #
    # Estructura conforme al ancla PR-1b2b: los escritores públicos toman el
    # boundary DIRECTAMENTE (lifecycle.transaction o self._lock, ambas ramas
    # congeladas en test_pr_1b2b_boundary) y delegan los pasos SQL en helpers
    # que ASUMEN ese boundary (`_HELPERS_QUE_ASUMEN_BOUNDARY`), para no
    # duplicar las secuencias multi-paso en cuatro copias divergibles.

    @staticmethod
    async def _escribir_handoff_de_deployment(
        conn: aiosqlite.Connection,
        *,
        transaction_id: int,
        descripcion: str | None,
        registro: DeploymentHandoff,
        viejo: DeploymentHandoff | None,
    ) -> int:
        """Pasos SQL del cierre RUN 1/supersede; ASUME el boundary del caller.

        POST493_ACTIVE_INDETERMINATE_EVIDENCE_REUSE (follow-up de #493): cuando
        hay ``viejo``, el MISMO boundary que reemplaza el handoff absorbe TODA
        la evidencia histórica vigente PARA ESTE ARTIFACT — candidatas del
        oracle compartido :func:`_candidatas_orphan_en_conn` — referenciando
        ``viejo.handoff_id``. Mientras un owner activo existió, el reconciler
        retornaba ese owner ANTES de materializar evidencia nueva
        (short-circuit de ``reconciliar_orphan_de_artifact``), así que las
        corridas fallidas de esa época quedaban PENDING sin absorción y el
        siguiente resume/startup las re-fabricaba como INDETERMINATE falso.
        La exclusión es per-artifact ``(transaction_id, artifact_path)``,
        sobrevive a SUPERSEDED/COMPLETED, aplica a ambas fuentes del oracle
        (PENDING y ROLLED_BACK+receipt UNRESOLVED) y NO toca
        ``transactions.status`` — una PENDING absorbida puede seguir siendo una
        corrida viva (LIVE_SAFE_BY_CONSTRUCTION); el stale sweep administra el
        lifecycle, la absorción administra la evidencia.

        Orden interno (la posición importa): la enumeración corre DESPUÉS del
        UPDATE que commitea la TX actual (así la generación nueva jamás se
        absorbe a sí misma — la ve COMMITTED su propia conexión) y DESPUÉS del
        INSERT del nuevo handoff, pero ANTES de obsoletar receipts: los
        candidatos ROLLED_BACK+UNRESOLVED deben ser visibles acá, y el bloque
        de receipts de abajo los marca SUPERSEDED en el mismo boundary (nunca
        CONSUMED: no crearon ningún INDETERMINATE).
        """
        cursor = await conn.execute(
            """
            UPDATE transactions
            SET description = COALESCE(?, description),
                status = ?, committed_at = datetime('now')
            WHERE transaction_id = ? AND status = ?
            """,
            (
                descripcion,
                TransactionStatus.COMMITTED.value,
                transaction_id,
                TransactionStatus.PENDING.value,
            ),
        )
        if cursor.rowcount == 0:
            raise JournalTransactionError(
                f"Transaction {transaction_id} not found or not pending",
                transaction_id=transaction_id,
            )
        if viejo is not None:
            cursor_v = await conn.execute(
                """
                UPDATE deployment_handoffs
                SET state = ?, superseded_at = datetime('now'), updated_at = datetime('now')
                WHERE handoff_id = ? AND state IN ('awaiting_deployment','indeterminate','superseding')
                """,
                (HandoffState.SUPERSEDED.value, viejo.handoff_id),
            )
            if cursor_v.rowcount == 0:
                raise JournalTransactionError(
                    f"Handoff {viejo.handoff_id} ya no está activo: no se puede superseder",
                    transaction_id=transaction_id,
                )
        cursor_i = await conn.execute(_INSERT_HANDOFF_SQL, fila_de_registro(registro))
        nuevo_id = cursor_i.lastrowid
        if nuevo_id is None:
            raise JournalTransactionError("Failed to get handoff ID after insert", transaction_id=transaction_id)
        if viejo is not None:
            await conn.execute(
                "UPDATE deployment_handoffs SET superseded_by = ? WHERE handoff_id = ?",
                (nuevo_id, viejo.handoff_id),
            )
        objetivo_fisico, prefijo = _canonica_y_prefijo(registro.artifact_path)
        if viejo is not None:
            # Reemplazo: la propiedad autorizada del artifact se EXTINGUE acá,
            # así que este boundary sella la evidencia que se acumuló bajo ella
            # (``excluir`` congela explícitamente que la TX de esta generación
            # jamás se absorbe a sí misma por el artifact que acaba de
            # producir — hoy ya es imposible porque arriba quedó COMMITTED en
            # esta misma conexión, pero el guard blinda contra reordenamientos
            # futuros del helper).
            await _sellar_evidencia_de_artifact(
                conn,
                objetivo_fisico=objetivo_fisico,
                prefijo=prefijo,
                handoff_id=viejo.handoff_id,
                resolution_kind=ArtifactResolutionKind.ABSORBED_BY_HANDOFF,
                excluir=transaction_id,
            )
        else:
            # RUN 1 (Issue #506 D4): la nueva corrida autorizada resuelve la evidencia
            # previa de este artifact físico (SUPERSEDED_BY_RUN) sin mutar receipts globales.
            await _sellar_evidencia_de_artifact(
                conn,
                objetivo_fisico=objetivo_fisico,
                prefijo=prefijo,
                handoff_id=nuevo_id,
                resolution_kind=ArtifactResolutionKind.SUPERSEDED_BY_RUN,
                excluir=transaction_id,
                solo_historicas=True,
            )
        return nuevo_id

    @staticmethod
    async def _escribir_resume_completado(
        conn: aiosqlite.Connection,
        *,
        transaction_id: int,
        handoff_id: int,
    ) -> None:
        """Pasos SQL del resume exitoso; ASUME el boundary del caller.

        POST493_ACTIVE_INDETERMINATE_EVIDENCE — el hermano del boundary de
        reemplazo. Completar el handoff EXTINGUE la propiedad autorizada del
        artifact igual que reemplazarlo: mientras estuvo activa, el
        short-circuit de ``reconciliar_orphan_de_artifact`` devolvió al owner
        sin materializar la evidencia de las regeneraciones fallidas de esa
        época, que quedaron PENDING sin absorber. Si este boundary no las
        sella, el siguiente startup ya no encuentra owner activo, las vuelve a
        leer con ``transacciones_que_nombran`` y fabrica el INDETERMINATE falso
        que bloquea DynDOLOD sin una corrida nueva — el MISMO defecto que el
        camino de reemplazo arregla, alcanzado por Resume en vez de por regen.

        Es seguro absorber acá porque llegar a este boundary PRUEBA que el
        artifact en disco coincide con la identidad autorizada del handoff: el
        preflight del resume compara ``(digest, files, bytes)`` contra
        ``expected_*`` y corta con ``DigestMismatch`` si difieren. Una corrida
        fallida intermedia no dejó mutación sobreviviente, así que su evidencia
        es genuinamente vieja.

        La provenance es el handoff que se completa y el ``artifact_path`` sale
        de SU fila (no de un parámetro): el sello usa la misma identidad física
        con la que el oracle filtra.

        Este boundary NO obsoleta receipts de stale sweep — antes de este fix
        tampoco lo hacía, y hacerlo perdería la evidencia de los OTROS
        artifacts que la misma TX nombra (el receipt es global por TX; la
        absorción, per-artifact). Completar un resume no emite una provenance
        autorizada nueva: consume la que ya existía.
        """
        cursor = await conn.execute(
            """
            UPDATE transactions
            SET status = ?, committed_at = datetime('now')
            WHERE transaction_id = ? AND status = ?
            """,
            (
                TransactionStatus.COMMITTED.value,
                transaction_id,
                TransactionStatus.PENDING.value,
            ),
        )
        if cursor.rowcount == 0:
            raise JournalTransactionError(
                f"Transaction {transaction_id} not found or not pending",
                transaction_id=transaction_id,
            )
        cursor_h = await conn.execute(
            """
            UPDATE deployment_handoffs
            SET state = ?, completed_at = datetime('now'), updated_at = datetime('now')
            WHERE handoff_id = ? AND state = ?
            """,
            (HandoffState.COMPLETED.value, handoff_id, HandoffState.AWAITING_DEPLOYMENT.value),
        )
        if cursor_h.rowcount == 0:
            raise JournalTransactionError(
                f"Handoff {handoff_id} not found or not awaiting_deployment",
                transaction_id=transaction_id,
            )
        async with conn.execute(
            "SELECT artifact_path FROM deployment_handoffs WHERE handoff_id = ?", (handoff_id,)
        ) as cursor_a:
            fila = await cursor_a.fetchone()
        if fila is None:  # pragma: no cover - el UPDATE de arriba ya probó que existe
            raise JournalTransactionError(
                f"Handoff {handoff_id} disappeared mid-boundary",
                transaction_id=transaction_id,
            )
        objetivo_fisico, prefijo = _canonica_y_prefijo(str(fila[0]))
        # La TX del resume ya quedó COMMITTED arriba (no es candidata), pero se
        # excluye explícitamente por la misma razón que en el reemplazo.
        await _sellar_evidencia_de_artifact(
            conn,
            objetivo_fisico=objetivo_fisico,
            prefijo=prefijo,
            handoff_id=handoff_id,
            excluir=transaction_id,
        )

    @staticmethod
    async def _escribir_transicion_de_handoff(
        conn: aiosqlite.Connection,
        *,
        sql: str,
        valores: tuple[object, ...],
    ) -> int:
        """Ejecuta la transición guardada; ASUME el boundary del caller."""
        cursor = await conn.execute(sql, valores)
        return cursor.rowcount

    @staticmethod
    async def _escribir_handoff_indeterminado(
        conn: aiosqlite.Connection,
        *,
        registro: DeploymentHandoff,
        ids_receipts: Iterable[int] = (),
        ids_absorcion: Iterable[int] | None = None,
    ) -> int | None:
        """INSERT del INDETERMINATE + resolución de evidencia per-artifact en el
        MISMO boundary (Principio 4 e Issue #506 D4); ASUME el boundary del caller.

        Contrato de errores:

        - ``sqlite3.IntegrityError`` si ya hay owner activo del artifact (índice
          único parcial de ``deployment_handoffs``);
        - ``JournalTransactionError`` si una resolución existente para
          ``(transaction_id, artifact_path)`` tiene otra provenance (conflicto
          semántico). Un duplicado EXACTO es un éxito idempotente.

        En ambos casos NADA del bloque queda afirmado: el boundary revierte
        completo. ``ids_receipts`` sólo aporta el conjunto de candidatas cuando
        ``ids_absorcion`` es ``None``; este helper ya no muta receipts.
        """
        cursor = await conn.execute(_INSERT_HANDOFF_SQL, fila_de_registro(registro))
        nuevo_id = int(cursor.lastrowid or 0) or None
        if nuevo_id is not None:
            absorciones = list(ids_absorcion) if ids_absorcion is not None else list(ids_receipts)
            if absorciones:
                objetivo_fisico, _ = _canonica_y_prefijo(registro.artifact_path)
                await _registrar_resoluciones_de_artifact_en_conn(
                    conn,
                    transaction_ids=absorciones,
                    artifact_path=objetivo_fisico,
                    resolution_kind=ArtifactResolutionKind.ABSORBED_BY_HANDOFF,
                    handoff_id=nuevo_id,
                )
        return nuevo_id

    async def consultar_handoff_activo(self, artifact_path: str) -> DeploymentHandoff | None:
        """El handoff ACTIVO del artifact físico canónico, o ``None``.

        El índice único parcial garantiza a lo sumo una fila activa por
        ``artifact_path``; ``LIMIT 1`` es defensa en profundidad, no la garantía.
        """
        db = await self._ensure_connected()
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(_SELECT_HANDOFF_ACTIVO_SQL, (artifact_path,)) as cursor,
            ):
                fila = await cursor.fetchone()
        else:
            async with self._lock, db.execute(_SELECT_HANDOFF_ACTIVO_SQL, (artifact_path,)) as cursor:
                fila = await cursor.fetchone()
        return handoff_desde_fila(fila) if fila is not None else None

    async def crear_handoff_de_deployment(
        self,
        transaction_id: int,
        *,
        descripcion: str | None,
        registro: DeploymentHandoff,
        viejo: DeploymentHandoff | None = None,
    ) -> int:
        """Cierra la TX y crea el handoff en UN boundary SQLite (RUN 1 / supersede).

        Orden interno (principio 9 para el supersede):

        1. ``transactions`` → COMMITTED (con descripción estrechada si se pasó);
        2. si ``viejo``, ``deployment_handoffs`` → SUPERSEDED (sin ``superseded_by``);
        3. INSERT del handoff nuevo;
        4. si ``viejo``, ``viejo.superseded_by = nuevo``;
        5. si ``viejo``, absorción de la evidencia histórica vigente PARA ESTE
           ARTIFACT (oracle compartido, provenance ``viejo.handoff_id``) +
           obsoletización de sus receipts UNRESOLVED — todo en ESTE boundary.

        Cualquier guard que falle revierte el boundary entero (con lifecycle) o
        deja la conexión sin commit (standalone): nunca queda una TX
        COMMITTED sin su handoff, una historia partida, ni evidencia absorbida
        sin el handoff de reemplazo durable detrás. El estado Python
        ``_current_transaction`` se limpia sólo después del commit durable.
        """
        db = await self._ensure_connected()
        if self._lifecycle is not None:
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    nuevo_id = await self._escribir_handoff_de_deployment(
                        conn,
                        transaction_id=transaction_id,
                        descripcion=descripcion,
                        registro=registro,
                        viejo=viejo,
                    )
            except sqlite3.Error as e:
                raise JournalTransactionError(
                    f"Failed to commit transaction with deployment handoff: {e}",
                    transaction_id=transaction_id,
                ) from e
        else:
            async with self._lock:
                commit_exitoso = False
                try:
                    nuevo_id = await self._escribir_handoff_de_deployment(
                        db,
                        transaction_id=transaction_id,
                        descripcion=descripcion,
                        registro=registro,
                        viejo=viejo,
                    )
                    await db.commit()
                    commit_exitoso = True
                except sqlite3.Error as e:
                    raise JournalTransactionError(
                        f"Failed to commit transaction with deployment handoff: {e}",
                        transaction_id=transaction_id,
                    ) from e
                finally:
                    # F-02 (patch 0007) + hardening de atomicidad: CUALQUIER
                    # salida sin commit exitoso —sqlite3.Error, el rechazo
                    # multi-paso del helper (JournalTransactionError), un fallo
                    # INESPERADO del candidate processing, o CancelledError— no
                    # puede dejar la transacción implícita abierta: el siguiente
                    # escritor de la conexión propia committearía el trabajo
                    # parcial de ESTE intento. `finally` revierte y deja que la
                    # excepción original se propague intacta (no la captura),
                    # respetando la cancelación. Paridad con el boundary
                    # lifecycle, que ya revierte ante ``BaseException``.
                    if not commit_exitoso:
                        with contextlib.suppress(sqlite3.Error):
                            await db.rollback()

        if self._current_transaction == transaction_id:
            self._current_transaction = None
        logger.info(
            "Transaction committed with deployment handoff",
            extra={"transaction_id": transaction_id, "handoff_id": nuevo_id},
        )
        return nuevo_id

    async def completar_handoff_de_resume(self, transaction_id: int, handoff_id: int) -> None:
        """Cierra un resume exitoso en UN boundary: TX2 → COMMITTED + handoff → COMPLETED.

        PRECONDICIÓN del caller (principio 10): el filesystem ya está sellado
        (todos los DirectoryRollback del éxito confirmados) ANTES de llamar acá.
        Nunca queda una TX committeada sin su handoff completado, ni al revés.
        """
        db = await self._ensure_connected()
        if self._lifecycle is not None:
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    await self._escribir_resume_completado(conn, transaction_id=transaction_id, handoff_id=handoff_id)
            except sqlite3.Error as e:
                raise JournalTransactionError(
                    f"Failed to complete deployment handoff: {e}", transaction_id=transaction_id
                ) from e
        else:
            async with self._lock:
                commit_exitoso = False
                try:
                    await self._escribir_resume_completado(db, transaction_id=transaction_id, handoff_id=handoff_id)
                    await db.commit()
                    commit_exitoso = True
                except sqlite3.Error as e:
                    raise JournalTransactionError(
                        f"Failed to complete deployment handoff: {e}", transaction_id=transaction_id
                    ) from e
                finally:
                    # F-02 (patch 0007) + hardening: ídem crear_handoff_de_deployment
                    # — cualquier salida sin commit exitoso revierte el trabajo
                    # parcial (incluido un fallo inesperado del candidate
                    # processing del sello y la cancelación), y re-lanza intacto.
                    if not commit_exitoso:
                        with contextlib.suppress(sqlite3.Error):
                            await db.rollback()

        if self._current_transaction == transaction_id:
            self._current_transaction = None
        logger.info(
            "Deployment handoff completed",
            extra={"transaction_id": transaction_id, "handoff_id": handoff_id},
        )

    async def transicionar_handoff(
        self,
        handoff_id: int,
        *,
        desde: HandoffState,
        hacia: HandoffState,
        **campos: object,
    ) -> bool:
        """Transición guardada ``desde → hacia`` con columnas extra opcionales.

        El ``WHERE state = desde`` es la guarda: si el estado real difiere
        (concurrencia, reconciler previo), devuelve ``False`` sin mutar. Los
        ``campos`` se resuelven contra :data:`_CAMPOS_TRANSICION_HANDOFF` — una
        allowlist cerrada de fragmentos SQL estructurales — ANTES de construir
        o ejecutar cualquier SQL: una clave ajena es un error de contrato del
        caller y se rechaza con ``JournalTransactionError``, jamás se interpola
        como identificador. Los valores siguen parametrizados por posición.
        """
        columnas = ["state = ?", "updated_at = datetime('now')"]
        valores: list[object] = [hacia.value]
        for nombre, valor in campos.items():
            fragmento = _CAMPOS_TRANSICION_HANDOFF.get(nombre)
            if fragmento is None:
                raise JournalTransactionError(
                    f"Columna de handoff no permitida en una transición: {nombre!r}",
                    transaction_id=None,
                )
            columnas.append(fragmento)
            valores.append(valor)
        valores.append(handoff_id)
        valores.append(desde.value)
        # nosec B608 — los fragmentos estructurales del SET salen EXCLUSIVAMENTE
        # de _CAMPOS_TRANSICION_HANDOFF (allowlist cerrada de literales del
        # módulo, validada arriba); los valores viajan parametrizados por posición.
        sql = f"UPDATE deployment_handoffs SET {', '.join(columnas)} WHERE handoff_id = ? AND state = ?"  # nosec B608
        db = await self._ensure_connected()
        if self._lifecycle is not None:
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    tocadas = await self._escribir_transicion_de_handoff(conn, sql=sql, valores=tuple(valores))
            except sqlite3.Error as e:
                raise JournalTransactionError(f"Failed to transition handoff: {e}") from e
        else:
            async with self._lock:
                try:
                    tocadas = await self._escribir_transicion_de_handoff(db, sql=sql, valores=tuple(valores))
                    await db.commit()
                except sqlite3.Error as e:
                    # F-02 (patch 0007): ídem los demás escritores standalone.
                    with contextlib.suppress(sqlite3.Error):
                        await db.rollback()
                    raise JournalTransactionError(f"Failed to transition handoff: {e}") from e
        return tocadas == 1

    async def registrar_handoff_indeterminado(
        self,
        *,
        registro: DeploymentHandoff,
        consumir_receipts_de: Iterable[int] = (),
        absorber_evidencia_de: Iterable[int] | None = None,
    ) -> int | None:
        """INSERT de un INDETERMINATE conservador (reconciler de arranque).

        Nunca compite: si ya existe un owner activo del artifact físico, el
        índice único parcial rechaza el INSERT y se devuelve ``None`` en vez de
        pisar a nadie. El registro NO puede traer identidad esperada (CHECK).

        Principio 4 (F-001, patch 0006): los receipts UNRESOLVED de las TX
        usadas como evidencia se CONSUMEN en el MISMO boundary que el INSERT.

        PATCH 0011: ``absorber_evidencia_de`` es el conjunto COMPLETO de
        candidatas cuya evidencia queda consumida PARA EL ARTIFACT del registro
        — identidad ``(transaction_id, artifact_path)`` — en ese mismo boundary.
        No toca ``transactions.status``: una candidata puede ser una corrida
        viva (LIVE_SAFE_BY_CONSTRUCTION). Si se omite, absorbe el mismo conjunto
        de ``consumir_receipts_de`` para que ningún caller que consume evidencia
        pueda dejar de absorberla (un solo concepto: "evidencia consumida aquí").
        """
        ids_receipts = sorted({int(tx_id) for tx_id in consumir_receipts_de})
        ids_absorcion = (
            sorted({int(tx_id) for tx_id in absorber_evidencia_de}) if absorber_evidencia_de is not None else None
        )
        db = await self._ensure_connected()
        if self._lifecycle is not None:
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    return await self._escribir_handoff_indeterminado(
                        conn,
                        registro=registro,
                        ids_receipts=ids_receipts,
                        ids_absorcion=ids_absorcion,
                    )
            except sqlite3.IntegrityError:
                logger.warning(
                    "Handoff INDETERMINATE para '%s' no insertado: ya hay un owner activo",
                    registro.artifact_path,
                )
                return None
            except sqlite3.Error as e:
                raise JournalTransactionError(f"Failed to register indeterminate handoff: {e}") from e
        async with self._lock:
            commit_exitoso = False
            try:
                nuevo_id = await self._escribir_handoff_indeterminado(
                    db,
                    registro=registro,
                    ids_receipts=ids_receipts,
                    ids_absorcion=ids_absorcion,
                )
                await db.commit()
                commit_exitoso = True
                return nuevo_id
            except sqlite3.IntegrityError:
                # El INSERT perdió contra un owner concurrente: el consumo de
                # receipts (ya emitido en la transacción) tampoco debe quedar
                # afirmado — se deshace junto con el INSERT.
                logger.warning(
                    "Handoff INDETERMINATE para '%s' no insertado: ya hay un owner activo",
                    registro.artifact_path,
                )
                return None
            except sqlite3.Error as e:
                raise JournalTransactionError(f"Failed to register indeterminate handoff: {e}") from e
            finally:
                if not commit_exitoso:
                    with contextlib.suppress(sqlite3.Error):
                        await db.rollback()

    async def transacciones_que_nombran(self, objetivo: str) -> list[int]:
        """IDs de transacciones cuya ActionManifest nombra ``objetivo``, acotadas
        a EVIDENCIA VIGENTE Y DURABLE (F-001/F-002, patch 0006).

        Las ÚNICAS fuentes de evidencia del oracle:

        - TX PENDING que nombra el artifact (ventanas vivas: digest/DB failure
          del handoff, cancelación con mutación preservada);
        - TX con receipt UNRESOLVED de stale sweep
          (``stale_pending_sweep_receipts``): la conversión
          PENDING→ROLLED_BACK hecha por el sweep quedó PROBADA en la DB — la
          causalidad sobrevive crash, reconciler omitido (arranque sin config)
          y reconciler con excepción, y la ve tanto el arranque como el hot
          path del resume (misma primitive).

        Cualquier OTRO ROLLED_BACK —historia vieja sin receipt, incluso con un
        COMMITTED posterior— NO es evidencia (control R-002A).

        F-002 (patch 0006): la comparación usa la MISMA identidad física que el
        ownership lookup — ``clave_de_artifact`` (resolve + normcase) — para el
        objetivo Y para cada entry histórico del manifest, que se canonicaliza
        al LEERSE (la historia almacenada no se reescribe). Así un MO2
        configurado vía symlink/junction no puede dar hit en el lookup y miss
        acá (o viceversa).

        Evidencia de reconciliación (F-002): el manifiesto es PRE-mutación, así
        que esta consulta prueba intención, no provenance — el caller sólo puede
        fabricar INDETERMINATE con ella, nunca identidad autorizada.

        PATCH 0011 — absorción durable per-artifact: una candidata con relación
        vigente en ``orphan_evidence_absorptions`` para EL OBJETIVO FÍSICO
        canónico (identidad ``(transaction_id, artifact_path)``) deja de ser
        evidencia — aplica a AMBAS fuentes: PENDING y ROLLED_BACK+receipt
        UNRESOLVED. La exclusión es PER-ARTIFACT: si la TX nombra otro artifact
        sin absorber, ese otro artifact sigue viendo su evidencia. El stale
        sweep queda intacto: puede convertir la TX barrida a ROLLED_BACK+receipt
        UNRESOLVD como siempre; el oracle simplemente ya no la readmite para el
        artifact absorbido.

        El filtro de rutas se hace en Python sobre el JSON de ``metadata``: un
        ``LIKE`` sobre texto JSON sería ciego a los escapes de backslash de las
        rutas Windows. La exclusión de absorciones se precarga con UNA query
        parametrizada por el objetivo canónico — sin N+1 por candidata.

        La semántica vive en :func:`_candidatas_orphan_en_conn` — el MISMO
        helper que ejecuta la absorción del boundary de reemplazo — para que
        oracle y absorción no puedan divergir (una sola definición de
        "candidata").
        """
        db = await self._ensure_connected()
        objetivo_fisico, prefijo = _canonica_y_prefijo(objetivo)
        if self._lifecycle is not None:
            async with self._lifecycle.operation(self._db_path) as conn:
                coincidencias = await _candidatas_orphan_en_conn(conn, objetivo_fisico=objetivo_fisico, prefijo=prefijo)
        else:
            async with self._lock:
                coincidencias = await _candidatas_orphan_en_conn(db, objetivo_fisico=objetivo_fisico, prefijo=prefijo)
        return sorted(coincidencias)

    async def get_transaction(self, transaction_id: int) -> Transaction | None:
        """
        Obtiene una transacción por su ID.

        Args:
            transaction_id: ID de la transacción.

        Returns:
            La transacción o None si no existe.
        """
        db = await self._ensure_connected()

        sql = """
            SELECT transaction_id, mod_id, description, status,
                   created_at, committed_at, rolled_back_at
            FROM transactions
            WHERE transaction_id = ?
            """
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(sql, (transaction_id,)) as cursor,
            ):
                row = await cursor.fetchone()
        else:
            async with self._lock, db.execute(sql, (transaction_id,)) as cursor:
                row = await cursor.fetchone()

        if row is None:
            return None

        return Transaction(
            transaction_id=row[0],
            mod_id=row[1],
            description=row[2],
            status=TransactionStatus(row[3]),
            created_at=datetime.fromisoformat(row[4]),
            committed_at=datetime.fromisoformat(row[5]) if row[5] else None,
            rolled_back_at=datetime.fromisoformat(row[6]) if row[6] else None,
        )

    async def list_recent_transactions(
        self,
        limit: int = 50,
        status: TransactionStatus | None = None,
        mod_id: int | None = None,
    ) -> list[Transaction]:
        """
        Lista transacciones recientes con filtros opcionales.

        Args:
            limit: Máximo número de transacciones a retornar.
            status: Filtrar por estado (opcional).
            mod_id: Filtrar por mod_id (opcional).

        Returns:
            Lista de transacciones.
        """
        db = await self._ensure_connected()

        query = """
            SELECT transaction_id, mod_id, description, status,
                   created_at, committed_at, rolled_back_at
            FROM transactions
        """
        params: list[Any] = []
        conditions: list[str] = []

        if status is not None:
            conditions.append("status = ?")
            params.append(status.value)

        if mod_id is not None:
            conditions.append("mod_id = ?")
            params.append(mod_id)

        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)

        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(query, params) as cursor,
            ):
                rows = await cursor.fetchall()
        else:
            async with self._lock, db.execute(query, params) as cursor:
                rows = await cursor.fetchall()

        transactions: list[Transaction] = []
        for row in rows:
            transactions.append(
                Transaction(
                    transaction_id=row[0],
                    mod_id=row[1],
                    description=row[2],
                    status=TransactionStatus(row[3]),
                    created_at=datetime.fromisoformat(row[4]),
                    committed_at=datetime.fromisoformat(row[5]) if row[5] else None,
                    rolled_back_at=datetime.fromisoformat(row[6]) if row[6] else None,
                )
            )

        return transactions

    # =========================================================================
    # OPERATION LOGGING
    # =========================================================================

    async def begin_operation(
        self,
        agent_id: str,
        operation_type: OperationType,
        target_path: str,
        transaction_id: int | None = None,
        snapshot_path: str | None = None,
        checksum: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        """
        Registrar el inicio de una operación.

        Args:
            agent_id: ID del agente que realiza la operación.
            operation_type: Tipo de operación.
            target_path: Path del archivo afectado.
            transaction_id: ID de transacción (usa la actual si es None).
            snapshot_path: Path al snapshot si existe.
            checksum: Checksum SHA256 del archivo original.
            metadata: Metadatos adicionales.

        Returns:
            ID de la entrada creada.

        Raises:
            JournalTransactionError: Si no hay transacción activa.
        """
        db = await self._ensure_connected()

        tx_id = transaction_id or self._current_transaction
        if tx_id is None:
            raise JournalTransactionError("No active transaction. Call begin_transaction first.")

        if self._lifecycle is not None:
            try:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    cursor = await conn.execute(
                        """
                        INSERT INTO journal_entries
                        (transaction_id, timestamp, agent_id, operation_type,
                         target_path, status, snapshot_path, checksum, metadata)
                        VALUES (?, datetime('now'), ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            tx_id,
                            agent_id,
                            operation_type.value,
                            target_path,
                            OperationStatus.STARTED.value,
                            snapshot_path,
                            checksum,
                            json.dumps(metadata) if metadata else None,
                        ),
                    )
                    entry_id = cursor.lastrowid

                    if entry_id is None:
                        raise JournalTransactionError("Failed to get entry ID after insert")

            except sqlite3.Error as e:
                raise JournalTransactionError(f"Failed to log operation: {e}", transaction_id=tx_id) from e

            logger.debug(
                "Operation started",
                extra={
                    "entry_id": entry_id,
                    "transaction_id": tx_id,
                    "operation_type": operation_type.value,
                    "target_path": target_path,
                    "agent_id": agent_id,
                },
            )

            return entry_id

        async with self._lock:
            try:
                cursor = await db.execute(
                    """
                    INSERT INTO journal_entries
                    (transaction_id, timestamp, agent_id, operation_type,
                     target_path, status, snapshot_path, checksum, metadata)
                    VALUES (?, datetime('now'), ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tx_id,
                        agent_id,
                        operation_type.value,
                        target_path,
                        OperationStatus.STARTED.value,
                        snapshot_path,
                        checksum,
                        json.dumps(metadata) if metadata else None,
                    ),
                )
                await db.commit()
                entry_id = cursor.lastrowid

                if entry_id is None:
                    raise JournalTransactionError("Failed to get entry ID after insert")

                logger.debug(
                    "Operation started",
                    extra={
                        "entry_id": entry_id,
                        "transaction_id": tx_id,
                        "operation_type": operation_type.value,
                        "target_path": target_path,
                        "agent_id": agent_id,
                    },
                )

                return entry_id

            except sqlite3.Error as e:
                raise JournalTransactionError(f"Failed to log operation: {e}", transaction_id=tx_id) from e

    async def complete_operation(self, entry_id: int) -> None:
        """
        Marcar una operación como completada.

        Args:
            entry_id: ID de la entrada a actualizar.
        """
        await self._update_status(entry_id, OperationStatus.COMPLETED)
        logger.debug("Operation completed", extra={"entry_id": entry_id})

    async def persist_action_manifest(
        self,
        manifest: Any,
        *,
        agent_id: str,
        transaction_id: int,
    ) -> int:
        """Persiste un ActionManifest (T-26, ADR 0002) como metadata de una operación.

        La "caja negra de vuelo" exige que el manifiesto de un Ritual mutante
        quede auditable: se guarda su ``model_dump(mode="json")`` en la columna
        ``metadata`` (reusando ``begin_operation``, no una tabla nueva) y se
        recupera con :meth:`get_operations_by_transaction` →
        ``ActionManifest.model_validate(entry.metadata)``.

        Args:
            manifest: Un ``ActionManifest`` (pydantic). Se toma como ``Any`` para
                no acoplar la capa DB al modelo del orquestador.
            agent_id: Agente que emite el manifiesto (el servicio del Ritual).
            transaction_id: Transacción activa del Ritual.

        Returns:
            El id de la entrada del journal donde quedó persistido.
        """
        primary_path = manifest.files_touched[0] if manifest.files_touched else manifest.ritual_id
        op_id = await self.begin_operation(
            agent_id=agent_id,
            operation_type=OperationType.FILE_MODIFY,
            target_path=str(primary_path),
            transaction_id=transaction_id,
            metadata=manifest.model_dump(mode="json"),
        )
        await self.complete_operation(op_id)
        logger.info(
            "ActionManifest persisted",
            extra={"entry_id": op_id, "ritual_id": manifest.ritual_id, "tool": manifest.tool},
        )
        return op_id

    async def persist_flight_report(
        self,
        report: Any,
        *,
        agent_id: str,
        transaction_id: int,
    ) -> int:
        """Persiste un FlightReport (T-28, ADR 0002) como metadata de una operación.

        El informe final de vuelo es la caja negra leída después del vuelo: se
        guarda su ``model_dump(mode="json")`` en la columna ``metadata``
        (reusando ``begin_operation``, igual que el manifiesto de T-26). Su
        clave ``kind="flight_report"`` viaja dentro del metadata y lo distingue
        del op del manifiesto en la misma transacción; el path de lectura es
        ``compose_flight_report_from_journal`` (orchestrator/preview).

        Args:
            report: Un ``FlightReport`` (pydantic). Se toma como ``Any`` para
                no acoplar la capa DB al modelo del orquestador.
            agent_id: Agente que emite el informe (el servicio del Ritual).
            transaction_id: Transacción del Ritual informado (puede estar ya
                committed: el informe se emite post-vuelo).

        Returns:
            El id de la entrada del journal donde quedó persistido.
        """
        # Espejo de persist_action_manifest: el primer files_touched como
        # target_path lo hace ubicable por get_operations_by_path / idx_journal_path
        # y consistente con el op del manifiesto; el informe degradado (sin
        # archivos) cae al ritual_id o a un marcador por transacción.
        primary_path = (
            report.files_touched[0]
            if report.files_touched
            else (report.ritual_id or f"flight-report-tx-{transaction_id}")
        )
        op_id = await self.begin_operation(
            agent_id=agent_id,
            operation_type=OperationType.FILE_MODIFY,
            target_path=str(primary_path),
            transaction_id=transaction_id,
            metadata=report.model_dump(mode="json"),
        )
        await self.complete_operation(op_id)
        logger.info(
            "FlightReport persisted",
            extra={"entry_id": op_id, "ritual_id": report.ritual_id, "tool": report.tool},
        )
        return op_id

    @staticmethod
    def _metadata_previa_fusionable(entry_id: int, crudo: Any) -> dict[str, Any]:
        """La metadata ya presente en la fila, o ``{}`` si no se puede fusionar.

        Es deliberadamente TOTAL: no propaga. Una fila cuya metadata no se puede
        leer no puede impedir que se registre un fallo nuevo — el error que
        :meth:`fail_operation` está intentando persistir tiene prioridad sobre el
        defecto de la metadata vieja. Los tres motivos de descarte:

        - ``json_invalido``: la columna no parsea (fila truncada, texto plano, o
          un tipo que ``json.loads`` no acepta).
        - ``raiz_no_objeto``: parsea, pero la raíz es ``[]`` / ``"texto"`` / un
          número / ``null``. No hay claves que fusionar.
        - ``no_reserializable``: es un objeto, pero no sobrevive a
          ``allow_nan=False``. ``json.loads`` **acepta** los literales
          ``NaN``/``Infinity`` que ``json.dumps`` estricto no emite, así que una
          fila legacy puede llegar acá con un ``float('nan')`` adentro y hacer
          fallar la re-serialización de la fusión.
        - ``limite_de_recursion``: la estructura es demasiado profunda para el
          parser o el serializador. ``RecursionError`` hereda de ``RuntimeError``,
          **no** de ``ValueError``/``TypeError``, así que sin nombrarlo explícito
          se escapaba del clasificador y hundía el reporte del fallo — justo lo
          que este método promete que no pasa. Se nombra en vez de ensanchar el
          ``except``: un ``BaseException`` acá se tragaría la cancelación.

        El WARNING no loguea el contenido descartado: puede traer rutas, nombres
        de perfil de MO2 o nombres de mod. Sale qué fila y por qué.

        La degradación cubre **solo** esta metadata previa. La del argumento se
        mantiene estricta y propaga, igual que en :meth:`begin_operation`: ahí no
        hay dato preexistente que rescatar, y tragarse un argumento inválido
        ocultaría un bug del caller.
        """
        if not crudo:
            return {}

        motivo = "json_invalido"
        try:
            valor = json.loads(crudo)
        except RecursionError:
            motivo = "limite_de_recursion"
        except (ValueError, TypeError):
            pass
        else:
            if not isinstance(valor, dict):
                motivo = "raiz_no_objeto"
            else:
                try:
                    json.dumps(valor, allow_nan=False)
                except RecursionError:
                    motivo = "limite_de_recursion"
                except ValueError:
                    motivo = "no_reserializable"
                else:
                    return valor

        logger.warning(
            "Metadata previa ilegible descartada al registrar el fallo de la operación",
            extra={
                "event": "journal_metadata_previa_descartada",
                "entry_id": entry_id,
                "motivo": motivo,
            },
        )
        return {}

    async def _retirar_conexion_propia(self, db: aiosqlite.Connection) -> None:
        """Saca de circulación la conexión PROPIA que quedó con la transacción abierta.

        Se invoca **solo** cuando el ``rollback`` del camino standalone falló: ahí
        la conexión conserva el estado parcial y cualquier escritor posterior lo
        commitea junto con su propio trabajo. Reproducido: un
        ``complete_operation`` de una operación **no relacionada** dejaba durable
        el ``FAILED`` sin evidencia de la primera.

        Cerrar la conexión aborta la transacción, y soltar la referencia hace que
        el próximo :meth:`_ensure_connected` reabra una limpia. Es best-effort y
        nunca eclipsa el fallo original: el llamador ya está propagando la
        excepción primaria, que es la que el consumidor necesita ver.

        **Lo que no puede saltearse es soltar la referencia**, porque es el paso
        que impide la reutilización. El cierre es un ``await`` y puede no
        completar nunca si hay una cancelación pendiente; si queda a medias el fd
        sobrevive hasta el GC, que es peor que un cierre limpio pero
        incomparablemente mejor que dejar que el siguiente escritor commitee el
        estado parcial.

        Eso está protegido DOS veces, y son redundantes a propósito: la
        referencia se suelta antes del ``await``, y el cierre va bajo
        ``suppress(BaseException)`` para que tampoco importe si se invierte el
        orden. Verificado por mutación: quitar una sola de las dos no rompe nada
        —cada una alcanza—, y quitar ambas tumba
        ``test_cancelacion_durante_el_cierre_igual_suelta_la_referencia``.

        El orden es, además, el inverso al de ``_invalidate_under_boundary`` del
        lifecycle —que cierra y después muta el registro— y las dos elecciones son
        correctas para su dueño: ahí la conexión es COMPARTIDA, retener la entrada
        es lo que permite que ``shutdown_all()`` reintente el cierre, y retirarla
        antes dejaría un fd vivo sin dueño. Acá la conexión es propia y no hay
        nadie que vaya a reintentar.

        **Solo standalone, y a propósito.** Con lifecycle, ``transaction()`` ya
        cierra la conexión y deja el path fail-closed vía
        ``_invalidate_under_boundary`` (cerrar primero, mutar el registro después,
        conservando ownership si el cierre no se confirma); duplicarlo acá
        competiría con esa política. Tampoco se usa ``evict_connection``: está
        congelada sin callers de producción y acá no hay lifecycle al que
        pedírsela — la conexión es nuestra.
        """
        # Guard de identidad: sostenemos el lock, pero no cuesta nada y evita
        # retirar la conexión de otro dueño si esto se llamara desde otro sitio.
        if self._db is db:
            self._db = None
            self._owns_conn = False

        # Best-effort, y DESPUÉS de soltar la referencia. `BaseException` para que
        # una cancelación pendiente no impida el WARNING de abajo; no se absorbe
        # nada que importe: el llamador ya está propagando su excepción y, si la
        # cancelación es para esta tarea, el `raise` del llamador la entrega.
        with contextlib.suppress(BaseException):
            await db.close()

        logger.warning(
            "Conexión propia del journal retirada tras un rollback fallido; se reabrirá en el próximo uso",
            extra={
                "event": "journal_conexion_propia_retirada",
                "db_path": str(self._db_path),
            },
        )

    async def _escribir_fallo(
        self,
        conn: aiosqlite.Connection,
        entry_id: int,
        evidencia: dict[str, Any],
    ) -> None:
        """Emite el estado FAILED y su evidencia. ASUME el boundary sostenido.

        No abre transacción ni commitea: eso es del llamador, y es lo que hace
        que ambos ``UPDATE`` caigan en la MISMA unidad. Un solo cuerpo para las
        dos ramas de :meth:`fail_operation` — dos copias del mismo SQL son
        exactamente el hermano desalineado que este repo colecciona.

        El ``UPDATE`` del estado va acá y **no** delegado en
        :meth:`_update_status`: ese método abre su propio boundary, y
        ``asyncio.Lock`` no es reentrante — anidarlo cuelga la operación para
        siempre en vez de propagar.
        """
        await conn.execute(
            "UPDATE journal_entries SET status = ? WHERE id = ?",
            (OperationStatus.FAILED.value, entry_id),
        )

        if not evidencia:
            return

        # La previa se relee DENTRO del boundary, no antes: leerla afuera
        # reintroduce read → await → stale, y otro escritor podría haber
        # cambiado la columna en el medio.
        async with conn.execute(
            "SELECT metadata FROM journal_entries WHERE id = ?",
            (entry_id,),
        ) as cursor:
            row = await cursor.fetchone()

        if row is None:
            # Entrada inexistente: el UPDATE de arriba tampoco afectó filas.
            return

        previa = self._metadata_previa_fusionable(entry_id, row[0])
        await conn.execute(
            "UPDATE journal_entries SET metadata = ? WHERE id = ?",
            (json.dumps({**previa, **evidencia}, allow_nan=False), entry_id),
        )

    async def fail_operation(self, entry_id: int, error: str = "", metadata: dict[str, Any] | None = None) -> None:
        """
        Marcar una operación como fallida, conservando su evidencia.

        La evidencia final de la fila es::

            metadata_previa + metadata (argumento) + {"error": error} si error != ""

        **Precedencia.** El argumento ``metadata`` pisa las claves homónimas de
        la metadata previa: es información más nueva sobre la misma operación. La
        clave ``error`` es **canónica del parámetro ``error``** y se aplica al
        final, así que un ``metadata={"error": ...}`` no puede sustituirla en
        silencio. Un ``error`` vacío **no** crea la clave: ausencia de mensaje y
        mensaje vacío no son lo mismo.

        La fusión se resuelve en Python y **no** con ``json_patch`` a propósito:
        RFC 7396 borra las claves cuyo valor es ``null``, que sería la misma
        pérdida de evidencia que este método debe evitar.

        **Atomicidad.** Estado y evidencia son UNA transición: un solo boundary,
        un solo commit. Antes eran dos —``_update_status`` commiteaba y recién
        después se tocaba la metadata—, y quedaba una fila ``FAILED`` con la
        evidencia ausente de forma durable si algo caía en el medio.

        **La cancelación, el rollback y la cuarentena NO se manejan acá.** Con
        lifecycle, ``transaction()`` ya completa el rollback aunque cancelen al
        llamador, conserva la identidad de la cancelación, preserva la excepción
        primaria y pone el path en cuarentena si el cierre no se confirma.
        Reimplementar eso en este método competiría con esa política; el camino
        standalone —conexión propia, sin lifecycle que coordine— sí necesita su
        rollback explícito.

        Args:
            entry_id: ID de la entrada a actualizar.
            error: Mensaje de error. Vacío = no se registra la clave ``error``.
            metadata: Metadatos adicionales del error. Se fusionan con la
                metadata previa de la fila.

        Raises:
            sqlite3.Error: Si falla la escritura o el commit. La transacción se
                deshace antes de propagar; no queda estado parcial.
            ValueError: Si ``metadata`` contiene ``NaN``/``Infinity``, y
                ``TypeError`` si contiene un valor que ``json.dumps`` no sabe
                serializar. Mismo criterio estricto que ``begin_operation`` para
                el dato que aporta el caller.
        """
        # La evidencia se compone ANTES de tocar la DB: es cálculo puro y no
        # tiene por qué ocurrir con el boundary tomado.
        evidencia: dict[str, Any] = dict(metadata) if metadata else {}
        if error:
            evidencia["error"] = error

        await self._ensure_connected()

        if self._lifecycle is not None:
            async with self._lifecycle.transaction(self._db_path) as conn:
                await self._escribir_fallo(conn, entry_id, evidencia)
        else:
            await self._escribir_fallo_standalone(entry_id, evidencia)

        logger.error("Operation failed", extra={"entry_id": entry_id, "error": error})

    async def _escribir_fallo_standalone(self, entry_id: int, evidencia: dict[str, Any]) -> None:
        """Rama sin lifecycle: lock local, un commit, y rollback explícito.

        **La conexión se relee DENTRO del lock, y el reintento es load-bearing.**
        Resolverla afuera y usarla adentro reintroduce resolve → await → stale —
        la misma regla que enuncia ``DatabaseLifecycleManager.operation()``—, y
        acá no es teórica: desde que un rollback fallido RETIRA la conexión, un
        ``fail_operation`` concurrente que la hubiera resuelto antes del lock
        entra con una conexión ya cerrada, propaga "no active connection" y deja
        SU operación en ``STARTED`` sin evidencia. Reproducido con dos
        ``fail_operation`` concurrentes.

        Pero ``_ensure_connected()`` **no** puede llamarse con el lock tomado:
        deriva en ``open()``, que termina en ``sweep_stale_pending()``, que pide
        el mismo lock — y ``asyncio.Lock`` no es reentrante. Es el deadlock que el
        docstring de ``open()`` ya advierte. Así que el ciclo es: reabrir AFUERA,
        verificar ADENTRO, y reintentar si la retiraron en el medio. Dos intentos
        alcanzan porque sólo se vuelve a iterar cuando la conexión fue retirada, y
        reabrir la instala; el tope evita convertir un fallo repetido en un bucle.
        """
        for _ in range(2):
            await self._ensure_connected()
            async with self._lock:
                # Lectura fresca bajo el lock: `self._db`, no el valor que
                # devolvió `_ensure_connected()` antes de esperarlo.
                db = self._db
                if db is None:
                    # Retirada entre el reintento y el lock: reabrir y repetir.
                    continue
                try:
                    await self._escribir_fallo(db, entry_id, evidencia)
                    await db.commit()
                except BaseException as fallo_primario:
                    # Soltar el lock con la transacción abierta dejaría que el
                    # siguiente escritor commitee el estado parcial que este
                    # boundary descarta. Hay TRES desenlaces y cada uno tiene su
                    # respuesta; el invariante común es que la conexión no queda
                    # instalada si el rollback no se pudo confirmar.
                    rollback_confirmado = False
                    try:
                        await db.rollback()
                        rollback_confirmado = True
                    except Exception:
                        # Invariante de `app/db/AGENTS.md`: "un rollback fallido
                        # conserva evidencia y no se reporta como éxito". Se
                        # loguea porque el `raise` de abajo propaga la excepción
                        # PRIMARIA —la que el caller necesita— y ésta quedaría
                        # invisible.
                        logger.exception(
                            "El rollback de fail_operation falló; la transacción puede haber quedado sucia",
                            extra={"entry_id": entry_id},
                        )
                    except BaseException as fallo_de_cleanup:
                        # Cancelación NUEVA durante el rollback (o cualquier otra
                        # BaseException). NO se absorbe —conserva su identidad y se
                        # re-lanza— pero tampoco puede saltear la limpieza: sin
                        # esto, la conexión quedaba instalada con la transacción
                        # abierta y el siguiente escritor commiteaba el FAILED
                        # parcial. Reproducido con `complete_operation` de una
                        # operación no relacionada.
                        #
                        # La primaria viaja como `__cause__` y no solo como
                        # `__context__`: es el mismo criterio que
                        # `_rollback_after_failure` del lifecycle, que también
                        # hace `raise final_cancellation from diagnostic_error`.
                        await self._retirar_conexion_propia(db)
                        raise fallo_de_cleanup from fallo_primario
                    if not rollback_confirmado:
                        # Loguear y soltar el lock NO alcanza: la transacción
                        # sigue abierta sobre la conexión y el siguiente escritor
                        # la commitea junto con su trabajo. Se retira.
                        await self._retirar_conexion_propia(db)
                    raise
                return

        raise JournalConnectionError(
            f"La conexión del journal fue retirada dos veces consecutivas al "
            f"registrar el fallo de la operación {entry_id}"
        )

    async def log_operation(
        self,
        agent_id: str,
        operation_type: str,
        file_path: str,
        details: dict[str, Any] | None = None,
    ) -> int:
        """Compatibility method for older clients. Maps a standalone operation to a full transaction."""
        tx_id = await self.begin_transaction(
            description=f"Legacy operation: {operation_type}",
            agent_id=agent_id,
        )

        try:
            try:
                op_enum = OperationType(operation_type)
            except ValueError:
                op_enum = OperationType.FILE_MODIFY

            op_id = await self.begin_operation(
                agent_id=agent_id,
                operation_type=op_enum,
                target_path=file_path,
                transaction_id=tx_id,
                metadata=details,
            )
            await self.complete_operation(op_id)
            await self.commit_transaction(tx_id)
        except Exception:
            try:
                await self.mark_transaction_rolled_back(tx_id)
            except _FALLOS_DE_CLEANUP_ABSORBIBLES:
                # Mismo contrato que transaction(): el cleanup es SECUNDARIO y no
                # puede reemplazar la excepción primaria de la operación. Acá el
                # guard faltaba entero, así que cualquier fallo del marcado —no
                # sólo el de cuarentena— se llevaba puesta la primaria.
                logger.error(
                    "Marking transaction %d as rolled back failed during exception handling",
                    tx_id,
                    exc_info=True,
                )
            raise

        return op_id

    async def mark_rolled_back(self, entry_id: int, details: str | None = None) -> None:
        """
        Marcar una operación como revertida.

        Args:
            entry_id: ID de la entrada a actualizar.
            details: Detalles adicionales del rollback.
        """
        db = await self._ensure_connected()

        if self._lifecycle is not None:
            # PR-1b2b: UNA sola transaction() conteniendo ambos UPDATE.
            async with self._lifecycle.transaction(self._db_path) as conn:
                await conn.execute(
                    """
                    UPDATE journal_entries
                    SET status = ?, rolled_back = 1
                    WHERE id = ?
                    """,
                    (OperationStatus.ROLLED_BACK.value, entry_id),
                )

                if details:
                    await conn.execute(
                        """
                        UPDATE journal_entries
                        SET metadata = json_set(COALESCE(metadata, '{}'), '$.rollback_details', ?)
                        WHERE id = ?
                        """,
                        (details, entry_id),
                    )

            logger.info("Operation rolled back", extra={"entry_id": entry_id, "details": details})

            return

        async with self._lock:
            await db.execute(
                """
                UPDATE journal_entries
                SET status = ?, rolled_back = 1
                WHERE id = ?
                """,
                (OperationStatus.ROLLED_BACK.value, entry_id),
            )

            if details:
                await db.execute(
                    """
                    UPDATE journal_entries
                    SET metadata = json_set(COALESCE(metadata, '{}'), '$.rollback_details', ?)
                    WHERE id = ?
                    """,
                    (details, entry_id),
                )

            await db.commit()

        logger.info("Operation rolled back", extra={"entry_id": entry_id, "details": details})

    async def _update_status(self, entry_id: int, status: OperationStatus) -> None:
        """Actualizar el estado de una operación."""
        db = await self._ensure_connected()

        if self._lifecycle is not None:
            async with self._lifecycle.transaction(self._db_path) as conn:
                await conn.execute(
                    "UPDATE journal_entries SET status = ? WHERE id = ?",
                    (status.value, entry_id),
                )
            return

        async with self._lock:
            await db.execute(
                "UPDATE journal_entries SET status = ? WHERE id = ?",
                (status.value, entry_id),
            )
            await db.commit()

    # =========================================================================
    # QUERY OPERATIONS
    # =========================================================================

    async def get_operations_by_transaction(self, transaction_id: int) -> list[JournalEntry]:
        """
        Obtener todas las operaciones de una transacción.

        Args:
            transaction_id: ID de la transacción.

        Returns:
            Lista de entradas del journal.
        """
        db = await self._ensure_connected()

        sql = """
            SELECT id, timestamp, agent_id, operation_type, target_path,
                   status, snapshot_path, checksum, metadata
            FROM journal_entries
            WHERE transaction_id = ?
            ORDER BY timestamp ASC, id ASC
            """
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(sql, (transaction_id,)) as cursor,
            ):
                rows = await cursor.fetchall()
        else:
            async with self._lock, db.execute(sql, (transaction_id,)) as cursor:
                rows = await cursor.fetchall()

        entries: list[JournalEntry] = []
        for row in rows:
            entries.append(self._row_to_entry(row))

        return entries

    async def get_last_operation(
        self,
        agent_id: str,
        statuses: list[OperationStatus] | None = None,
        *,
        bajo_raiz: pathlib.Path | None = None,
        excluir_kind: str | None = None,
    ) -> JournalEntry | None:
        """
        Obtener la última operación de un agente.

        Args:
            agent_id: ID del agente.
            statuses: Lista de estados a buscar (por defecto: COMPLETED, FAILED)
            bajo_raiz: Si se pasa, sólo cuentan operaciones que tocaron un
                archivo bajo esa raíz (``target_path`` o ``metadata.files_touched``).
                D-01: el journal es compartido entre instalaciones y los
                ``agent_id`` son constantes; sin acotar, «la última del agente»
                puede ser de otra instalación.
            excluir_kind: Si se pasa, se saltean las operaciones cuyo
                ``metadata["kind"]`` sea ese valor (p. ej. ``"flight_report"``
                para obtener el último MANIFIESTO de un ritual y no su informe).

        Returns:
            La última entrada encontrada o None.
        """
        if statuses is None:
            statuses = [OperationStatus.COMPLETED, OperationStatus.FAILED]

        db = await self._ensure_connected()

        status_values = [s.value for s in statuses]
        placeholders = ",".join("?" * len(status_values))

        query = (
            "SELECT id, timestamp, agent_id, operation_type, target_path, "
            "status, snapshot_path, checksum, metadata "
            "FROM journal_entries "
            f"WHERE agent_id = ? AND status IN ({placeholders}) "  # nosec
            # El timestamp de SQLite tiene precisión de segundos. El id desempata por inserción.
            "ORDER BY timestamp DESC, id DESC"
            # Con filtros en Python no hay tope: el LIMIT 1 descartaría la fila que sí cumple.
            + ("" if bajo_raiz is not None or excluir_kind is not None else " LIMIT 1")
        )
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(query, (agent_id, *status_values)) as cursor,
            ):
                return await self._primera_bajo(cursor, bajo_raiz, excluir_kind)
        async with self._lock, db.execute(query, (agent_id, *status_values)) as cursor:
            return await self._primera_bajo(cursor, bajo_raiz, excluir_kind)

    async def _primera_bajo(
        self,
        cursor: aiosqlite.Cursor,
        bajo_raiz: pathlib.Path | None,
        excluir_kind: str | None = None,
    ) -> JournalEntry | None:
        """Primera fila (más reciente) que cumple el acotamiento; corta sin leer el resto.

        Sin tope fijo: un ``LIMIT N`` perdería en silencio la fila propia más
        vieja que las N más recientes de otras instalaciones.
        """
        async for row in cursor:
            entry = self._row_to_entry(row)
            metadata = entry.metadata
            if excluir_kind is not None and isinstance(metadata, dict) and metadata.get("kind") == excluir_kind:
                continue
            if bajo_raiz is None or _toco_algo_bajo(entry, bajo_raiz):
                return entry
        return None

    async def get_operation_by_id(self, entry_id: int) -> JournalEntry | None:
        """
        Obtener una operación puntual por su ``entry_id``.

        A diferencia de :meth:`get_last_operation` (que resuelve por agente y es
        vulnerable a revertir una operación no relacionada), esto permite al
        RollbackManager deshacer exactamente la operación que falló.

        Args:
            entry_id: ID de la entrada del journal.

        Returns:
            La entrada encontrada o None.
        """
        db = await self._ensure_connected()

        sql = """
            SELECT id, timestamp, agent_id, operation_type, target_path,
                   status, snapshot_path, checksum, metadata
            FROM journal_entries
            WHERE id = ?
            """
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(sql, (entry_id,)) as cursor,
            ):
                row = await cursor.fetchone()
        else:
            async with self._lock, db.execute(sql, (entry_id,)) as cursor:
                row = await cursor.fetchone()

        if row is None:
            return None

        return self._row_to_entry(row)

    async def get_operations_by_agent(self, agent_id: str, limit: int = 100) -> list[JournalEntry]:
        """
        Obtener todas las operaciones de un agente.

        Args:
            agent_id: ID del agente.
            limit: Máximo número de entradas.

        Returns:
            Lista de entradas del journal.
        """
        db = await self._ensure_connected()

        sql = """
            SELECT id, timestamp, agent_id, operation_type, target_path,
                   status, snapshot_path, checksum, metadata
            FROM journal_entries
            WHERE agent_id = ?
            ORDER BY timestamp DESC, id DESC
            LIMIT ?
            """
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(sql, (agent_id, limit)) as cursor,
            ):
                rows = await cursor.fetchall()
        else:
            async with self._lock, db.execute(sql, (agent_id, limit)) as cursor:
                rows = await cursor.fetchall()

        entries: list[JournalEntry] = []
        for row in rows:
            entries.append(self._row_to_entry(row))

        return entries

    async def get_operations_by_path(self, target_path: str, limit: int = 50) -> list[JournalEntry]:
        """
        Obtener operaciones que afectaron un path específico.

        Args:
            target_path: Path del archivo.
            limit: Máximo número de entradas.

        Returns:
            Lista de entradas del journal.
        """
        db = await self._ensure_connected()

        sql = """
            SELECT id, timestamp, agent_id, operation_type, target_path,
                   status, snapshot_path, checksum, metadata
            FROM journal_entries
            WHERE target_path = ?
            ORDER BY timestamp DESC, id DESC
            LIMIT ?
            """
        if self._lifecycle is not None:
            async with (
                self._lifecycle.operation(self._db_path) as conn,
                conn.execute(sql, (target_path, limit)) as cursor,
            ):
                rows = await cursor.fetchall()
        else:
            async with self._lock, db.execute(sql, (target_path, limit)) as cursor:
                rows = await cursor.fetchall()

        entries: list[JournalEntry] = []
        for row in rows:
            entries.append(self._row_to_entry(row))

        return entries

    # =========================================================================
    # MARK TRANSACTION ROLLED BACK
    # =========================================================================

    async def mark_transaction_rolled_back(self, transaction_id: int) -> None:
        """
        Marca una transacción completa como rolled back.

        Args:
            transaction_id: ID de la transacción.
        """
        db = await self._ensure_connected()

        if self._lifecycle is not None:
            async with self._lifecycle.transaction(self._db_path) as conn:
                await conn.execute(
                    """
                    UPDATE transactions
                    SET status = ?, rolled_back_at = datetime('now')
                    WHERE transaction_id = ?
                    """,
                    (TransactionStatus.ROLLED_BACK.value, transaction_id),
                )

            logger.info(
                "Transaction marked as rolled back",
                extra={"transaction_id": transaction_id},
            )

            return

        async with self._lock:
            await db.execute(
                """
                UPDATE transactions
                SET status = ?, rolled_back_at = datetime('now')
                WHERE transaction_id = ?
                """,
                (TransactionStatus.ROLLED_BACK.value, transaction_id),
            )
            await db.commit()

            logger.info(
                "Transaction marked as rolled back",
                extra={"transaction_id": transaction_id},
            )

    # =========================================================================
    # UTILITY METHODS
    # =========================================================================

    @staticmethod
    def _row_to_entry(row: aiosqlite.Row | tuple[Any, ...]) -> JournalEntry:
        """Convierte una fila de BD a JournalEntry."""
        return JournalEntry(
            id=row[0],
            timestamp=datetime.fromisoformat(row[1]),
            agent_id=row[2],
            operation_type=OperationType(row[3]),
            target_path=row[4],
            status=OperationStatus(row[5]),
            snapshot_path=row[6],
            checksum=row[7],
            metadata=json.loads(row[8]) if row[8] else None,
        )

    async def __aenter__(self) -> OperationJournal:
        """Context manager entry."""
        await self.open()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        """Context manager exit."""
        await self.close()


class NoOpJournal(OperationJournal):
    """Journal de operaciones que no realiza ninguna operación de escritura en DB.

    Útil para ejecuciones en sandbox donde no se quiere persistir el historial
    antes de la aprobación del operador.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def open(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def begin_transaction(self, description: str, mod_id: int | None = None, agent_id: str = "system") -> int:
        return 999999

    async def commit_transaction(self, transaction_id: int) -> None:
        pass

    async def rollback_transaction(self, transaction_id: int) -> None:
        pass

    async def begin_operation(
        self,
        agent_id: str,
        operation_type: OperationType,
        target_path: str,
        transaction_id: int | None = None,
        snapshot_path: str | None = None,
        checksum: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        return 999999

    async def complete_operation(self, entry_id: int) -> None:
        pass

    async def fail_operation(self, entry_id: int, error: str = "", metadata: dict[str, Any] | None = None) -> None:
        pass

    async def log_operation(
        self,
        agent_id: str,
        operation_type: str,
        file_path: str,
        details: dict[str, Any] | None = None,
    ) -> int:
        return 999999

    async def persist_action_manifest(self, manifest: Any, *, agent_id: str, transaction_id: int) -> int:
        return 999999

    async def persist_flight_report(self, report: Any, *, agent_id: str, transaction_id: int) -> int:
        return 999999

    async def mark_rolled_back(self, entry_id: int, details: str | None = None) -> None:
        pass

    async def mark_transaction_rolled_back(self, transaction_id: int) -> None:
        pass

    # D2 (PR #493): sin DB no hay handoff durable — no-op honestos para el
    # sandbox (nunca consultar `_ensure_connected` acá: abriría una conexión
    # real bajo la instancia no-op).

    async def consultar_handoff_activo(self, artifact_path: str) -> None:
        return None

    async def crear_handoff_de_deployment(
        self,
        transaction_id: int,
        *,
        descripcion: str | None,
        registro: DeploymentHandoff,
        viejo: DeploymentHandoff | None = None,
    ) -> int:
        return 999999

    async def completar_handoff_de_resume(self, transaction_id: int, handoff_id: int) -> None:
        pass

    async def transicionar_handoff(
        self, handoff_id: int, *, desde: HandoffState, hacia: HandoffState, **campos: object
    ) -> bool:
        return True

    async def registrar_handoff_indeterminado(
        self,
        *,
        registro: DeploymentHandoff,
        consumir_receipts_de: Iterable[int] = (),
        absorber_evidencia_de: Iterable[int] | None = None,
    ) -> None:
        return None

    async def transacciones_que_nombran(self, objetivo: str) -> list[int]:
        return []

    async def resolver_evidencia_como_no_artifact(self, artifact_path: str, tx_ids: Iterable[int]) -> None:
        return None

    async def cerrar_receipts_como_no_artifact(self, tx_ids: Iterable[int]) -> None:
        return None

    async def registrar_resolucion_de_restauracion_de_artifact(
        self,
        *,
        transaction_id: int,
        artifact_path: str,
    ) -> None:
        return None


class StagingJournal(OperationJournal):
    """Journal que difiere el commit de la transacción en el journal real

    hasta que se confirma la promoción del sandbox.
    """

    def __init__(self, real_journal: OperationJournal) -> None:
        self._real_journal = real_journal
        self._staged_tx_id: int | None = None
        self._staged_commit = False

    @property
    def staged_transaction_id(self) -> int | None:
        """La TX real diferida, o ``None`` si aún no se abrió o ya se resolvió.

        El caller la captura ANTES de ``commit_staged``/``rollback_staged`` (que
        la resetean a ``None``) para poder cerrar la caja negra post-vuelo (T-28)
        contra el journal real una vez que la TX tiene su estado final.
        """
        return self._staged_tx_id

    async def open(self) -> None:
        # El real_journal ya debería estar abierto.
        pass

    async def close(self) -> None:
        pass

    async def begin_transaction(self, description: str, mod_id: int | None = None, agent_id: str = "system") -> int:
        tx_id = await self._real_journal.begin_transaction(
            description=description,
            mod_id=mod_id,
            agent_id=agent_id,
        )
        self._staged_tx_id = tx_id
        self._staged_commit = False
        return tx_id

    async def commit_transaction(self, transaction_id: int) -> None:
        if transaction_id == self._staged_tx_id:
            self._staged_commit = True
            logger.info("StagingJournal: commit diferido para la transacción %d", transaction_id)
        else:
            await self._real_journal.commit_transaction(transaction_id)

    async def rollback_transaction(self, transaction_id: int) -> None:
        await self._real_journal.rollback_transaction(transaction_id)

    async def mark_transaction_rolled_back(self, transaction_id: int) -> None:
        if transaction_id == self._staged_tx_id:
            self._staged_commit = False
        await self._real_journal.mark_transaction_rolled_back(transaction_id)

    async def begin_operation(self, *args: Any, **kwargs: Any) -> int:
        return await self._real_journal.begin_operation(*args, **kwargs)

    async def complete_operation(self, *args: Any, **kwargs: Any) -> None:
        await self._real_journal.complete_operation(*args, **kwargs)

    async def fail_operation(self, *args: Any, **kwargs: Any) -> None:
        await self._real_journal.fail_operation(*args, **kwargs)

    async def log_operation(self, *args: Any, **kwargs: Any) -> int:
        return await self._real_journal.log_operation(*args, **kwargs)

    async def persist_action_manifest(self, *args: Any, **kwargs: Any) -> int:
        return await self._real_journal.persist_action_manifest(*args, **kwargs)

    async def persist_flight_report(self, *args: Any, **kwargs: Any) -> int:
        return await self._real_journal.persist_flight_report(*args, **kwargs)

    async def mark_rolled_back(self, *args: Any, **kwargs: Any) -> None:
        await self._real_journal.mark_rolled_back(*args, **kwargs)

    # Las lecturas también. El guard de la etapa 7 acredita operaciones de OTRAS
    # corridas (LOOT, cálculo y activación de la etapa 6), que ya son durables. Esta
    # clase no tiene conexión propia: heredarlas fallaba con ``AttributeError``.

    @property
    def swept_pending_transaction_ids_this_open(self) -> frozenset[int]:
        return self._real_journal.swept_pending_transaction_ids_this_open

    async def get_transaction(self, *args: Any, **kwargs: Any) -> Transaction | None:
        return await self._real_journal.get_transaction(*args, **kwargs)

    async def list_recent_transactions(self, *args: Any, **kwargs: Any) -> list[Transaction]:
        return await self._real_journal.list_recent_transactions(*args, **kwargs)

    async def get_operations_by_transaction(self, *args: Any, **kwargs: Any) -> list[JournalEntry]:
        return await self._real_journal.get_operations_by_transaction(*args, **kwargs)

    async def get_last_operation(
        self,
        agent_id: str,
        statuses: list[OperationStatus] | None = None,
        *,
        bajo_raiz: pathlib.Path | None = None,
        excluir_kind: str | None = None,
    ) -> JournalEntry | None:
        # Firma explícita: el límite de instalación que pide el llamador no puede perderse acá.
        return await self._real_journal.get_last_operation(
            agent_id, statuses, bajo_raiz=bajo_raiz, excluir_kind=excluir_kind
        )

    async def get_operation_by_id(self, *args: Any, **kwargs: Any) -> JournalEntry | None:
        return await self._real_journal.get_operation_by_id(*args, **kwargs)

    async def get_operations_by_agent(self, *args: Any, **kwargs: Any) -> list[JournalEntry]:
        return await self._real_journal.get_operations_by_agent(*args, **kwargs)

    async def get_operations_by_path(self, *args: Any, **kwargs: Any) -> list[JournalEntry]:
        return await self._real_journal.get_operations_by_path(*args, **kwargs)

    # D2 (PR #493): el handoff durable vive en el journal REAL — el sandbox no
    # crea identidad durable hasta la promoción. Las lecturas se delegan sin
    # diferir: un resume no ocurre dentro del sandbox.

    async def consultar_handoff_activo(self, *args: Any, **kwargs: Any) -> DeploymentHandoff | None:
        return await self._real_journal.consultar_handoff_activo(*args, **kwargs)

    async def crear_handoff_de_deployment(self, *args: Any, **kwargs: Any) -> int:
        return await self._real_journal.crear_handoff_de_deployment(*args, **kwargs)

    async def completar_handoff_de_resume(self, *args: Any, **kwargs: Any) -> None:
        await self._real_journal.completar_handoff_de_resume(*args, **kwargs)

    async def transicionar_handoff(self, *args: Any, **kwargs: Any) -> bool:
        return await self._real_journal.transicionar_handoff(*args, **kwargs)

    async def registrar_handoff_indeterminado(self, *args: Any, **kwargs: Any) -> int | None:
        return await self._real_journal.registrar_handoff_indeterminado(*args, **kwargs)

    async def transacciones_que_nombran(self, *args: Any, **kwargs: Any) -> list[int]:
        return await self._real_journal.transacciones_que_nombran(*args, **kwargs)

    async def resolver_evidencia_como_no_artifact(self, *args: Any, **kwargs: Any) -> None:
        await self._real_journal.resolver_evidencia_como_no_artifact(*args, **kwargs)

    async def cerrar_receipts_como_no_artifact(self, *args: Any, **kwargs: Any) -> None:
        await self._real_journal.cerrar_receipts_como_no_artifact(*args, **kwargs)

    async def registrar_resolucion_de_restauracion_de_artifact(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        await self._real_journal.registrar_resolucion_de_restauracion_de_artifact(*args, **kwargs)

    async def commit_staged(self) -> None:
        """Confirma la transacción diferida en el journal real."""
        if self._staged_tx_id is not None and self._staged_commit:
            logger.info("StagingJournal: confirmando transacción diferida %d", self._staged_tx_id)
            await self._real_journal.commit_transaction(self._staged_tx_id)
            self._staged_tx_id = None
            self._staged_commit = False

    async def rollback_staged(self) -> None:
        """Revierte la transacción diferida en el journal real."""
        if self._staged_tx_id is not None:
            logger.info("StagingJournal: revirtiendo transacción diferida %d", self._staged_tx_id)
            await self._real_journal.mark_transaction_rolled_back(self._staged_tx_id)
            self._staged_tx_id = None
            self._staged_commit = False
