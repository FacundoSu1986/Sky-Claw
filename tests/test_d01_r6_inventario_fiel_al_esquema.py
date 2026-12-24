"""D-01 R6 — REV-01/REV-02: el inventario debe leer el esquema PRODUCTIVO.

Falla que estos tests fijan (R5, corregida acá):

- ``_contar_no_terminales`` consultaba ``SELECT * FROM operations``. Esa tabla
  **no existe** en el journal productivo (sólo ``transactions`` y
  ``journal_entries``), así que la consulta lanzaba ``OperationalError``, el
  ``except`` devolvía 0 y el inventario reportaba ``OK`` con trabajo pendiente
  real. Un fail-open permanente disfrazado de "fail-closed".
- El inventario de ``locks.db`` contaba filas de ``resource_locks`` sin mirar
  ``expires_at``: una lease VENCIDA y una VIVA se veían igual.

Regla de construcción (R6): las bases de estos tests se crean con los
constructores PRODUCTIVOS —``OperationJournal`` y ``DistributedLockManager``—
nunca con DDL escrito a mano. Un test que se fabrica su propia tabla ``operations``
no prueba nada sobre el esquema real: prueba que el código lee lo que el test
inventó. Ese fue exactamente el error de R5.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import os
import pathlib
import re
import sqlite3
import time

import pytest

from sky_claw.app.core import legacy_state
from sky_claw.app.core.cutover_admission import CutoverNoAdmisibleError, evaluar_admision
from sky_claw.app.db.journal import OperationJournal
from sky_claw.app.db.locks import DistributedLockManager

# ---------------------------------------------------------------------------
# Constructores productivos
# ---------------------------------------------------------------------------


def _journal_con_transaccion(raiz: pathlib.Path, *, commit: bool) -> pathlib.Path:
    """Crea ``journal.db`` con el esquema real y una TX pendiente o confirmada.

    Usa ``OperationJournal``: el esquema lo define el producto, no el test.
    """

    async def _correr() -> None:
        journal = OperationJournal(db_path=raiz / "journal.db")
        await journal.open()
        try:
            tx = await journal.begin_transaction(description="D-01 R6")
            if commit:
                await journal.commit_transaction(tx)
        finally:
            await journal.close()

    raiz.mkdir(parents=True, exist_ok=True)
    asyncio.run(_correr())
    return raiz / "journal.db"


def _locks_con_lease(raiz: pathlib.Path, *, ttl: float) -> pathlib.Path:
    """Crea ``locks.db`` con el esquema real y una lease de ``resource_locks``.

    ``ttl`` positivo ⇒ lease viva; negativo ⇒ lease ya vencida.
    """

    async def _correr() -> None:
        locks = DistributedLockManager(db_path=raiz / "locks.db")
        await locks.initialize()
        try:
            await locks.acquire_lock("load-order", "agente", ttl=ttl)
        finally:
            await locks.close()

    raiz.mkdir(parents=True, exist_ok=True)
    asyncio.run(_correr())
    return raiz / "locks.db"


# ---------------------------------------------------------------------------
# REV-01 — la tabla es ``transactions``, no ``operations``
# ---------------------------------------------------------------------------


def test_el_journal_productivo_no_tiene_tabla_operations(tmp_path: pathlib.Path) -> None:
    """Precondición explícita: ``operations`` NO existe en el esquema real.

    Sin esta aserción, un test que "pasa" podría estar leyendo una tabla que el
    propio test creó. Acá se fija el hecho que hace falso el fail-open de R5.
    """
    ruta = _journal_con_transaccion(tmp_path / "raiz", commit=False)
    conn = sqlite3.connect(f"file:{ruta}?mode=ro", uri=True)
    try:
        tablas = {f[0] for f in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert "transactions" in tablas
    assert "journal_entries" in tablas
    assert "operations" not in tablas, (
        "el journal productivo cambió de esquema: revisar legacy_state antes de confiar en este test"
    )


def test_transaccion_pendiente_bloquea_el_cutover(tmp_path: pathlib.Path) -> None:
    """Una TX ``pending`` real ⇒ PENDIENTE y no admisible.

    En R5 este mismo escenario devolvía ``OK`` porque la consulta moría en una
    tabla inexistente y el error se contaba como cero.
    """
    raiz = tmp_path / "raiz"
    _journal_con_transaccion(raiz, commit=False)

    informe = legacy_state.inventariar_raiz(raiz)
    journal = next(b for b in informe.bases if b.ruta.name == "journal.db")

    assert journal.estado == legacy_state.ESTADO_PENDIENTE
    assert journal.operaciones_no_terminales == 1
    assert informe.admisible is False, "una TX pendiente real no puede admitirse"


def test_transaccion_confirmada_no_bloquea(tmp_path: pathlib.Path) -> None:
    """Contraprueba: con la TX confirmada, la misma base es OK.

    Sin este par, un ``return ESTADO_PENDIENTE`` incondicional pasaría el test
    anterior. La discriminación es el punto.
    """
    raiz = tmp_path / "raiz"
    _journal_con_transaccion(raiz, commit=True)

    informe = legacy_state.inventariar_raiz(raiz)
    journal = next(b for b in informe.bases if b.ruta.name == "journal.db")

    assert journal.estado == legacy_state.ESTADO_OK
    assert journal.operaciones_no_terminales == 0
    assert informe.admisible is True


def test_entrada_de_journal_no_terminal_bloquea(tmp_path: pathlib.Path) -> None:
    """Una ``journal_entries`` en ``started`` es trabajo en vuelo, no ruido.

    La TX confirmada no obliga a que sus entradas lo estén: una entrada
    ``started`` sobreviviente señala una operación que se interrumpió.
    """
    raiz = tmp_path / "raiz"
    ruta = _journal_con_transaccion(raiz, commit=True)
    conn = sqlite3.connect(ruta)
    try:
        conn.execute(
            "INSERT INTO journal_entries "
            "(transaction_id, agent_id, operation_type, target_path, status) "
            "VALUES (1, 'agente', 'file_modify', '/x', 'started')"
        )
        conn.commit()
    finally:
        conn.close()

    informe = legacy_state.inventariar_raiz(raiz)
    journal = next(b for b in informe.bases if b.ruta.name == "journal.db")
    assert journal.estado == legacy_state.ESTADO_PENDIENTE
    assert journal.operaciones_no_terminales >= 1


# ---------------------------------------------------------------------------
# REV-02 — ``expires_at`` decide si una lease está viva
# ---------------------------------------------------------------------------


def test_lease_viva_bloquea_el_cutover(tmp_path: pathlib.Path) -> None:
    """Un agente con la lease vigente puede estar mutando AHORA."""
    raiz = tmp_path / "raiz"
    _locks_con_lease(raiz, ttl=3600.0)

    informe = legacy_state.inventariar_raiz(raiz)
    locks = next(b for b in informe.bases if b.ruta.name == "locks.db")

    assert locks.estado == legacy_state.ESTADO_PENDIENTE
    assert informe.admisible is False


def test_lease_vencida_no_bloquea(tmp_path: pathlib.Path) -> None:
    """Una fila en ``resource_locks`` con ``expires_at`` pasado es residuo.

    Contar filas sin mirar el vencimiento convertiría cualquier lease histórica
    en un HOLD perpetuo: el operador no podría hacer el cutover nunca.
    """
    raiz = tmp_path / "raiz"
    _locks_con_lease(raiz, ttl=-1.0)

    informe = legacy_state.inventariar_raiz(raiz)
    locks = next(b for b in informe.bases if b.ruta.name == "locks.db")

    assert locks.estado == legacy_state.ESTADO_OK
    assert informe.admisible is True


def test_locks_sin_tabla_resource_locks_no_admite(tmp_path: pathlib.Path) -> None:
    """Un ``locks.db`` que no es el esquema conocido es incertidumbre, no cero."""
    raiz = tmp_path / "raiz"
    raiz.mkdir(parents=True)
    conn = sqlite3.connect(raiz / "locks.db")
    try:
        conn.execute("CREATE TABLE otra_cosa (x)")
        conn.commit()
    finally:
        conn.close()

    informe = legacy_state.inventariar_raiz(raiz)
    locks = next(b for b in informe.bases if b.ruta.name == "locks.db")
    assert locks.estado == legacy_state.ESTADO_ILEGIBLE
    assert informe.admisible is False, (
        "un esquema desconocido no autoriza el cutover: bloquear es la única "
        "respuesta honesta cuando no se puede afirmar nada"
    )


def test_base_no_sqlite_no_admite(tmp_path: pathlib.Path) -> None:
    """``journal.db`` con contenido ajeno ⇒ ILEGIBLE (no se interpreta)."""
    raiz = tmp_path / "raiz"
    raiz.mkdir(parents=True)
    (raiz / "journal.db").write_bytes(b"esto no es una base sqlite")
    informe = legacy_state.inventariar_raiz(raiz)
    journal = next(b for b in informe.bases if b.ruta.name == "journal.db")
    assert journal.estado == legacy_state.ESTADO_ILEGIBLE
    assert informe.admisible is False


def test_lease_viva_se_mide_con_el_reloj_real(tmp_path: pathlib.Path) -> None:
    """El vencimiento se evalúa contra ``time.time()``, no contra un supuesto.

    Se escribe ``expires_at`` en el pasado lejano y en el futuro lejano dentro
    de la MISMA base, y se comprueba que el veredicto sigue al reloj.
    """
    raiz = tmp_path / "raiz"
    _locks_con_lease(raiz, ttl=3600.0)
    ruta = raiz / "locks.db"

    ahora = time.time()
    conn = sqlite3.connect(ruta)
    try:
        conn.execute(
            "UPDATE resource_locks SET expires_at = ? WHERE resource_id = 'load-order'",
            (ahora - 10.0,),
        )
        conn.commit()
    finally:
        conn.close()
    assert legacy_state.inventariar_raiz(raiz).admisible is True

    conn = sqlite3.connect(ruta)
    try:
        conn.execute(
            "UPDATE resource_locks SET expires_at = ? WHERE resource_id = 'load-order'",
            (ahora + 10.0,),
        )
        conn.commit()
    finally:
        conn.close()
    assert legacy_state.inventariar_raiz(raiz).admisible is False


@pytest.mark.parametrize("nombre", ["journal.db", "locks.db"])
def test_inventario_no_modifica_ni_crea_archivos(tmp_path: pathlib.Path, nombre: str) -> None:
    """El inventario es de sólo lectura: no crea la base que falta."""
    raiz = tmp_path / "raiz"
    raiz.mkdir()
    legacy_state.inventariar_raiz(raiz)
    assert not (raiz / nombre).exists()


# ---------------------------------------------------------------------------
# Rastro en disco: el inventario no debe crear estado (hallazgo de R6)
# ---------------------------------------------------------------------------


def test_inventario_no_deja_shm_ni_wal_cuando_la_base_no_tiene_wal(
    tmp_path: pathlib.Path,
) -> None:
    """Sin ``-wal``, abrir no debe crear ``-shm`` ni ``-wal``.

    Medido en R6: ``mode=ro`` dejaba un ``-shm`` de 32 KiB en el directorio del
    operador, contra la promesa "no deja rastro". Se usa ``immutable=1``, que no
    crea nada.
    """
    raiz = tmp_path / "raiz"
    ruta = _journal_con_transaccion(raiz, commit=True)
    assert not ruta.with_name(ruta.name + "-wal").exists(), "precondición"
    antes = {p.name for p in raiz.iterdir()}

    legacy_state.inventariar_raiz(raiz)

    nuevos = {p.name for p in raiz.iterdir()} - antes
    assert nuevos == set(), f"el inventario creó archivos en el estado del operador: {nuevos}"


def test_inventario_lee_el_wal_cuando_existe(tmp_path: pathlib.Path) -> None:
    """Con ``-wal`` vivo, las TX del WAL CUENTAN.

    ``immutable=1`` ignora el WAL por contrato: usarlo acá leería un estado viejo
    y subestimaría el trabajo pendiente. Una TX confirmada al WAL debe verse.
    """
    raiz = tmp_path / "raiz"
    raiz.mkdir(parents=True)
    ruta = raiz / "journal.db"

    async def _esquema() -> None:
        journal = OperationJournal(db_path=ruta)
        await journal.open()
        await journal.close()

    asyncio.run(_esquema())

    # Conexión PROPIA que queda abierta: mantiene el -wal con contenido.
    escritor = sqlite3.connect(ruta)
    try:
        escritor.execute("PRAGMA journal_mode=WAL")
        escritor.execute("PRAGMA wal_autocheckpoint=0")
        escritor.execute("INSERT INTO transactions (description, status) VALUES ('en wal', 'pending')")
        escritor.commit()
        assert ruta.with_name(ruta.name + "-wal").exists(), "precondición: hay -wal"

        informe = legacy_state.inventariar_raiz(raiz)
        journal = next(b for b in informe.bases if b.ruta.name == "journal.db")
        assert journal.estado == legacy_state.ESTADO_PENDIENTE, (
            "una TX pendiente que sólo vive en el -wal no se contó: el inventario "
            "ignoró el WAL y subestimó el trabajo en vuelo"
        )
        assert informe.admisible is False
    finally:
        # Windows: cerrar ANTES del teardown y en modo seguro. Sin esto, la conexión
        # de escritura retiene el archivo y `tmp_path` no se puede borrar, lo que
        # hace fallar el shard por el teardown y no por el test.
        with contextlib.suppress(sqlite3.Error):
            escritor.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        escritor.close()


# ---------------------------------------------------------------------------
# REV-05 — dos raíces homónimas de CWD distintos NO pueden pisarse
# ---------------------------------------------------------------------------


def _dos_raices_homonimas(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """Dos ``.../.skyclaw_backups`` en directorios distintos, ambos con journal."""
    uno = tmp_path / "lanzamiento_a" / ".skyclaw_backups"
    dos = tmp_path / "lanzamiento_b" / ".skyclaw_backups"
    _journal_con_transaccion(uno, commit=False)  # TX pendiente
    _journal_con_transaccion(dos, commit=True)  # TX cerrada
    return uno, dos


def test_dos_raices_homonimas_no_se_pisan_al_preservar(tmp_path: pathlib.Path) -> None:
    """Cada raíz conserva SU contenido; ninguna sobrescribe a la otra.

    En R5 el destino era ``destino / raiz.raiz.name / relativa``: ambas raíces se
    llaman ``.skyclaw_backups``, así que la segunda copia pisaba a la primera y
    el backup quedaba con una sola base —justo la que NO tenía trabajo pendiente—
    mientras el operador creía tener dos.
    """
    uno, dos = _dos_raices_homonimas(tmp_path)
    inventario = legacy_state.inventariar_estado_legado((uno, dos))
    destino = tmp_path / "preservado"

    copiadas = legacy_state.preservar_estado_legado(inventario, destino)

    assert len(copiadas) == 2, f"se esperaban dos copias, hubo {len(copiadas)}: {copiadas}"
    assert len(set(copiadas)) == 2, f"las dos raíces escribieron el MISMO archivo: {copiadas}"

    # Y lo copiado debe ser DISTINTO: la raíz con TX pendiente conserva su
    # pendiente y la otra su estado cerrado.
    estados = []
    for copia in copiadas:
        conn = sqlite3.connect(f"file:{copia}?mode=ro", uri=True)
        try:
            estados.append([f[0] for f in conn.execute("SELECT status FROM transactions")])
        finally:
            conn.close()
    assert sorted(estados) == [["committed"], ["pending"]], (
        f"el contenido preservado no distingue las dos raíces: {estados}"
    )


def test_preservar_es_idempotente_sobre_el_mismo_inventario(tmp_path: pathlib.Path) -> None:
    """Preservar dos veces el MISMO inventario no debe reventar ni duplicar rutas."""
    uno, dos = _dos_raices_homonimas(tmp_path)
    inventario = legacy_state.inventariar_estado_legado((uno, dos))
    destino = tmp_path / "preservado"

    primera = legacy_state.preservar_estado_legado(inventario, destino)
    segunda = legacy_state.preservar_estado_legado(inventario, destino)
    assert primera == segunda, (
        f"dos ejecuciones sobre el mismo inventario dieron destinos distintos: {primera} != {segunda}"
    )


# ---------------------------------------------------------------------------
# REV-04 — el operador puede DECLARAR raíces adicionales
# ---------------------------------------------------------------------------


def test_raices_declaradas_incluyen_la_del_cwd_y_las_extra(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La del ``cwd`` primero; las declaradas se respetan y no se inventan."""
    from sky_claw.config import SystemPaths

    (tmp_path / "actual").mkdir()
    monkeypatch.chdir(tmp_path / "actual")
    otra = tmp_path / "historico" / ".skyclaw_backups"

    raices = SystemPaths.legacy_staging_roots_declaradas((otra,))

    assert raices[0] == tmp_path / "actual" / ".skyclaw_backups"
    assert otra in raices
    assert len(raices) == 2


def test_raices_declaradas_deduplican(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Declarar la misma raíz dos veces (o la del cwd) no la duplica."""
    from sky_claw.config import SystemPaths

    monkeypatch.chdir(tmp_path)
    propia = tmp_path / ".skyclaw_backups"
    raices = SystemPaths.legacy_staging_roots_declaradas((propia, propia, "./.skyclaw_backups"))
    assert raices == (propia,), f"no deduplicó: {raices}"


def test_admision_con_tx_pendiente_en_raiz_historica_declarada_bloquea(tmp_path: pathlib.Path) -> None:
    """Una raíz declarada con trabajo pendiente BLOQUEA el cutover.

    Es el sentido de REV-04: si la segunda raíz queda fuera del inventario, su
    trabajo pendiente nunca se ve y el corte avanza sobre un journal vivo.
    """
    from sky_claw.app.core.cutover_admission import evaluar_admision

    actual = tmp_path / "actual"
    actual.mkdir()
    # R7: lo pendiente vive en la raíz HISTÓRICA; la del cwd está sana. Así la
    # diferencia entre los dos veredictos sólo puede venir de la declarada.
    _journal_con_transaccion(actual / ".skyclaw_backups", commit=True)
    historica = tmp_path / "historico" / ".skyclaw_backups"
    _journal_con_transaccion(historica, commit=False)

    solo_cwd = evaluar_admision((actual / ".skyclaw_backups",))
    con_declarada = evaluar_admision((actual / ".skyclaw_backups", historica))

    assert solo_cwd.admissible is True, "la raíz del cwd está sana"
    assert con_declarada.admissible is False, "la TX pendiente de la raíz declarada no bloqueó"
    assert len(con_declarada.inventario.raices) == 2, "la raíz declarada no se inventarió"


# ---------------------------------------------------------------------------
# REV-06 — el ancla de staging debe ENUMERAR LA FAMILIA, no listar 3 casos
# ---------------------------------------------------------------------------

_RAIZ_REPO = pathlib.Path(__file__).resolve().parents[1]

#: Clasificación de CADA constante de módulo que compone un literal
#: ``.skyclaw_backups``. Claves: ``"archivo:CONSTANTE"``.
#:
#: ``coordinacion``  ⇒ debe resolver la base DURABLE (``lock_state_dir``/prefijo).
#: ``artefacto``     ⇒ es un directorio de artefactos, no la base de coordinación.
#:
#: R6/REV-06: en R5 el "censo" era una lista literal de tres tuplas. Nunca podía
#: fallar por una constante NUEVA: agregar una séptima no rompía nada. Ahora se
#: descubre la familia por AST y se exige que TODA constante descubierta esté
#: clasificada: una constante sin clasificar es un fallo.
_CLASIFICACION_STAGING: dict[str, str] = {
    "app/orchestrator/orchestration_composition.py:_BACKUP_STAGING_DIR": "artefacto",
    "app/orchestrator/supervisor.py:BACKUP_STAGING_DIR": "artefacto",
    "app/orchestrator/sync_engine.py:BACKUP_STAGING_DIR": "artefacto",
    "app_context.py:_SNAPSHOT_STAGING_DIR": "artefacto",
    "local/tools/synthesis_service.py:_BACKUP_STAGING_DIR": "artefacto",
    "local/tools/xedit_service.py:_BACKUP_STAGING_DIR": "artefacto",
}

#: Constantes que SÍ tienen que resolver la base durable, con su valor esperado
#: en términos de ``lock_state_dir``/``runtime_state_dir``.
_DEBE_SER_DURABLE: dict[str, str] = {}


def _descubrir_staging() -> dict[str, tuple[pathlib.Path, int, str]]:
    """Descubre por AST toda constante de módulo con literal ``.skyclaw_backups``."""
    descubiertas: dict[str, tuple[pathlib.Path, int, str]] = {}
    raiz = _RAIZ_REPO / "sky_claw"
    for ruta in sorted(raiz.rglob("*.py")):
        if "native_parallax" in ruta.parts:
            # Cuarentena clean-room: no se abre ni se analiza (regla de sesión).
            continue
        try:
            arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        for nodo in arbol.body:
            if isinstance(nodo, ast.Assign):
                objetivos, valor = nodo.targets, nodo.value
            elif isinstance(nodo, ast.AnnAssign) and nodo.value is not None:
                objetivos, valor = [nodo.target], nodo.value
            else:
                continue
            if valor is None or ".skyclaw_backups" not in ast.unparse(valor):
                continue
            for objetivo in objetivos:
                nombre = getattr(objetivo, "id", None)
                if not nombre:
                    continue
                clave = f"{ruta.relative_to(raiz).as_posix()}:{nombre}"
                descubiertas[clave] = (ruta, nodo.lineno, ast.unparse(valor))
    return descubiertas


def test_toda_constante_de_staging_esta_clasificada() -> None:
    """Una constante de staging SIN clasificar rompe el ancla.

    Éste es el punto de REV-06: la familia se descubre, no se enumera a mano. Si
    alguien agrega un séptimo ``.skyclaw_backups`` sin decidir qué es, este test
    cae y lo obliga a decidir.
    """
    descubiertas = _descubrir_staging()
    sin_clasificar = sorted(set(descubiertas) - set(_CLASIFICACION_STAGING))
    assert not sin_clasificar, (
        "constantes de staging sin clasificar (¿es coordinación o artefacto?):\n  "
        + "\n  ".join(f"{c} = {descubiertas[c][2]}" for c in sin_clasificar)
    )


def test_la_clasificacion_no_tiene_entradas_fantasma() -> None:
    """Contraprueba: si una constante desaparece, su clasificación debe irse."""
    descubiertas = _descubrir_staging()
    fantasmas = sorted(set(_CLASIFICACION_STAGING) - set(descubiertas))
    assert not fantasmas, "clasificaciones que ya no corresponden a ninguna constante:\n  " + "\n  ".join(fantasmas)


def test_ninguna_constante_de_coordinacion_queda_relativa_al_cwd() -> None:
    """Ninguna constante clasificada como ``coordinacion`` puede ser literal puro.

    La base de coordinación se resuelve DURABLE (``lock_state_dir``). Un literal
    ``'.skyclaw_backups/'`` es relativo al cwd por definición: si apareciera acá,
    la doble entrada vuelve.
    """
    descubiertas = _descubrir_staging()
    mal: list[str] = []
    for clave, tipo in _CLASIFICACION_STAGING.items():
        if tipo != "coordinacion":
            continue
        valor = descubiertas[clave][2]
        if "lock_state_dir" not in valor and "runtime_state_dir" not in valor:
            mal.append(f"{clave} = {valor}")
    assert not mal, "constantes de coordinación relativas al cwd:\n  " + "\n  ".join(mal)


# ===========================================================================
# R7 — integración: hallazgos abiertos de R6 (COMPLETED, receipts/handoffs,
# datos inválidos, URI canónica, presencia fail-closed, raíces persistidas y
# backup sin sobrescritura). Cada test nació ROJO contra el árbol Arena R6 +
# main (ver docs/audits/2026-11-28_d01_r6_remediacion.md §R7).
# ===========================================================================


def _journal_con_operacion_completa(raiz: pathlib.Path) -> pathlib.Path:
    """TX confirmada + entrada ``completed`` por la API PRODUCTIVA (``log_operation``)."""

    async def _correr() -> None:
        journal = OperationJournal(db_path=raiz / "journal.db")
        await journal.open()
        try:
            await journal.log_operation("agente", "file_modify", str(raiz / "x.esp"))
        finally:
            await journal.close()

    raiz.mkdir(parents=True, exist_ok=True)
    asyncio.run(_correr())
    return raiz / "journal.db"


def _journal_con_receipt_sin_resolver(raiz: pathlib.Path) -> pathlib.Path:
    """Receipt ``unresolved`` producido por el stale sweep PRODUCTIVO.

    La TX se crea pendiente, se envejece y se marca con dueño muerto (R-A: el
    sweep mira ``created_at`` y la vida del proceso dueño) y el ``open()`` real
    la barre a ROLLED_BACK y deja el receipt. La TX queda TERMINAL: lo único que señala evidencia sin resolver es
    el receipt, que es justamente lo que R6 no leía.
    """
    ruta = _journal_con_transaccion(raiz, commit=False)
    conn = sqlite3.connect(ruta)
    try:
        conn.execute(
            "UPDATE transactions SET owner_create_time = owner_create_time - 3600, created_at = datetime('now', '-3 days')"
        )
        conn.commit()
    finally:
        conn.close()

    async def _reabrir() -> None:
        journal = OperationJournal(db_path=ruta)
        await journal.open()
        await journal.close()

    asyncio.run(_reabrir())
    return ruta


def _estado_journal(raiz: pathlib.Path) -> legacy_state.InformeDeBase:
    informe = legacy_state.inventariar_raiz(raiz)
    return next(b for b in informe.bases if b.ruta.name == "journal.db")


def test_r7_entrada_completed_de_tx_confirmada_no_bloquea(tmp_path: pathlib.Path) -> None:
    """``completed`` ES un desenlace: omitirlo convertía todo journal sano en HOLD."""
    raiz = tmp_path / "raiz"
    ruta = _journal_con_operacion_completa(raiz)
    conn = sqlite3.connect(ruta)
    try:
        filas = conn.execute(
            "SELECT t.status, e.status FROM transactions t JOIN journal_entries e USING (transaction_id)"
        )
        assert filas.fetchall() == [("committed", "completed")], "precondición: TX committed + entrada completed"
    finally:
        conn.close()

    assert _estado_journal(raiz).estado == legacy_state.ESTADO_OK


def test_r7_receipt_de_sweep_sin_resolver_bloquea(tmp_path: pathlib.Path) -> None:
    """Una TX barrida con receipt ``unresolved`` es evidencia viva: HOLD."""
    raiz = tmp_path / "raiz"
    ruta = _journal_con_receipt_sin_resolver(raiz)
    conn = sqlite3.connect(ruta)
    try:
        assert conn.execute("SELECT status FROM transactions").fetchall() == [("rolled_back",)]
        assert conn.execute("SELECT state FROM stale_pending_sweep_receipts").fetchall() == [("unresolved",)]
    finally:
        conn.close()

    informe = _estado_journal(raiz)
    assert informe.estado == legacy_state.ESTADO_PENDIENTE, informe


def test_r7_handoff_activo_bloquea_y_terminal_no(tmp_path: pathlib.Path) -> None:
    """``awaiting_deployment`` reclama un artifact físico; ``completed`` no."""
    from sky_claw.app.db.handoffs import HANDOFF_STATES_ACTIVOS, HandoffState

    for estado in HandoffState:
        raiz = tmp_path / f"raiz_{estado.value}"
        ruta = _journal_con_transaccion(raiz, commit=True)
        conn = sqlite3.connect(ruta)
        try:
            # Fila que satisface TODOS los CHECK del DDL productivo; la tabla la
            # creó ``OperationJournal.open()``, no el test.
            con_identidad = estado not in (HandoffState.INDETERMINATE,)
            conn.execute(
                "INSERT INTO deployment_handoffs (source_tx_id, state, artifact_path, game_key, "
                "mods_root_key, data_key, expected_profile, expected_digest, expected_files, expected_bytes) "
                "VALUES (1, ?, '/m/TexGen Output', 'g', 'm', 'd', 'p', ?, ?, ?)",
                (estado.value, *(("abc", 1, 1) if con_identidad else (None, None, None))),
            )
            conn.commit()
        finally:
            conn.close()

        esperado = legacy_state.ESTADO_PENDIENTE if estado in HANDOFF_STATES_ACTIVOS else legacy_state.ESTADO_OK
        assert _estado_journal(raiz).estado == esperado, estado


def test_r7_journal_sin_tablas_auxiliares_no_admite(tmp_path: pathlib.Path) -> None:
    """Sin ``deployment_handoffs``/receipts no se puede afirmar «sin evidencia viva»."""
    raiz = tmp_path / "raiz"
    ruta = _journal_con_transaccion(raiz, commit=True)
    conn = sqlite3.connect(ruta)
    try:
        conn.execute("DROP TABLE orphan_evidence_absorptions")
        conn.execute("DROP TABLE stale_pending_sweep_receipts")
        conn.commit()
    finally:
        conn.close()

    informe = _estado_journal(raiz)
    assert informe.estado == legacy_state.ESTADO_ILEGIBLE
    assert "stale_pending_sweep_receipts" in informe.detalle


@pytest.mark.parametrize("valor", [None, "nan", "inf", "no-es-un-numero"], ids=["null", "nan", "inf", "texto"])
def test_r7_vencimiento_invalido_no_admite_ni_revienta(tmp_path: pathlib.Path, valor: object) -> None:
    """``float(None)`` reventaba el inventario; ``NaN`` contaba como lease vencida."""
    raiz = tmp_path / "raiz"
    ruta = _locks_con_lease(raiz, ttl=-60.0)
    conn = sqlite3.connect(ruta)
    try:
        # ``expires_at`` es REAL NOT NULL en el DDL productivo: la fila inválida
        # sólo existe en una base vieja o corrupta, que es justo el caso a cubrir.
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute("PRAGMA writable_schema = OFF")
        if valor is None:
            conn.execute("CREATE TABLE r2 AS SELECT * FROM resource_locks")
            conn.execute("DROP TABLE resource_locks")
            conn.execute("ALTER TABLE r2 RENAME TO resource_locks")
            conn.execute("UPDATE resource_locks SET expires_at = NULL")
        else:
            # SQLite guarda un ``float('nan')`` como NULL; el texto ``'NaN'`` es la
            # forma en que un NaN sobrevive en disco (y ``float('NaN')`` lo lee).
            conn.execute("UPDATE resource_locks SET expires_at = ?", ("NaN" if valor == "nan" else valor,))
        conn.commit()
    finally:
        conn.close()

    informe = legacy_state.inventariar_raiz(raiz)
    locks = next(b for b in informe.bases if b.ruta.name == "locks.db")
    assert locks.estado == legacy_state.ESTADO_ILEGIBLE, locks
    assert informe.admisible is False


@pytest.mark.parametrize(
    "nombre",
    [
        "con espacio",
        "con#numeral",
        "con%25porciento",
        # `?` es inválido en nombres de Windows (WinError 123): allí esa ruta no
        # puede existir y el defecto tampoco. En POSIX sí, y se prueba.
        pytest.param(
            "con?pregunta",
            marks=pytest.mark.skipif(os.name == "nt", reason="'?' no es un carácter válido de ruta en Windows"),
        ),
    ],
)
def test_r7_uri_canonica_lee_la_base_correcta(tmp_path: pathlib.Path, nombre: str) -> None:
    """Interpolar la ruta en ``file:...?mode=ro`` la cortaba en ``#``/``?``/``%``.

    Una ruta truncada abre OTRA base (o ninguna) y el veredicto deja de hablar
    del archivo real. La TX pendiente obliga a leer el archivo correcto.
    """
    # La base se crea con un nombre neutro y el DIRECTORIO se renombra después:
    # el constructor productivo rechaza ``%xx`` por su propio guard de traversal,
    # pero una raíz legada con ese nombre puede existir en disco igual.
    _journal_con_transaccion(tmp_path / "neutro" / ".skyclaw_backups", commit=False)
    (tmp_path / "neutro").rename(tmp_path / nombre)
    raiz = tmp_path / nombre / ".skyclaw_backups"
    antes = sorted(p.name for p in tmp_path.rglob("*"))

    assert _estado_journal(raiz).estado == legacy_state.ESTADO_PENDIENTE
    assert sorted(p.name for p in tmp_path.rglob("*")) == antes, "el inventario creó archivos"


def test_r7_uri_es_canonica_y_escapa_reservados(tmp_path: pathlib.Path) -> None:
    uri = legacy_state._uri_solo_lectura(tmp_path / "a b#c?d%e" / "journal.db", inmutable=False)
    assert uri.startswith("file:///") or uri.startswith("file:////")
    assert "#" not in uri and " " not in uri and uri.count("?") == 1
    assert uri.endswith("?mode=ro")


def test_r7_raiz_que_no_se_puede_examinar_no_es_ausente(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``Path.exists()`` traga ``PermissionError`` (3.14): eso NO es «no hay estado»."""
    raiz = tmp_path / ".skyclaw_backups"
    _journal_con_transaccion(raiz, commit=False)
    stat_real = legacy_state.os.stat

    def _stat(ruta: object, *args: object, **kwargs: object) -> os.stat_result:
        if pathlib.Path(str(ruta)) == raiz:
            raise PermissionError(13, "denegado", str(ruta))
        return stat_real(ruta, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(legacy_state.os, "stat", _stat)
    inventario = legacy_state.inventariar_estado_legado((raiz,))
    assert inventario.admisible is False
    assert any("denegado" in m for m in inventario.bloqueos), inventario.bloqueos


def test_r7_presencia_con_semantica_314_no_lee_ausencia(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Con la semántica de Python 3.14 (``exists()`` → ``False`` ante OSError).

    CI corre 3.11, donde ``exists()`` todavía propaga ``PermissionError``: el
    defecto no se ve. Se reproduce la conducta de 3.14 sobre ``Path.exists``
    y se exige que el inventario siga sin leer «ausente».
    """
    raiz = tmp_path / ".skyclaw_backups"
    _journal_con_transaccion(raiz, commit=False)
    stat_real = os.stat

    def _stat(ruta: object, *args: object, **kwargs: object) -> os.stat_result:
        if pathlib.Path(str(ruta)) == raiz:
            raise PermissionError(13, "denegado", str(ruta))
        return stat_real(ruta, *args, **kwargs)  # type: ignore[arg-type]

    def _exists_314(self: pathlib.Path, *args: object, **kwargs: object) -> bool:
        try:
            _stat(self)
        except OSError:
            return False
        return True

    monkeypatch.setattr(legacy_state.os, "stat", _stat)
    monkeypatch.setattr(pathlib.Path, "exists", _exists_314)
    assert legacy_state.inventariar_estado_legado((raiz,)).admisible is False


def test_r7_base_que_cambia_durante_el_inventario_no_admite(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rama ``immutable``: si la firma cambia entre antes y después, no se afirma nada."""
    raiz = tmp_path / "raiz"
    ruta = _journal_con_transaccion(raiz, commit=True)
    original = legacy_state._pendientes_de_la_base

    def _con_escritor_concurrente(conn: sqlite3.Connection, nombre: str, ahora: float) -> int:
        resultado = original(conn, nombre, ahora)
        with ruta.open("ab") as archivo:  # otro proceso escribió durante la lectura
            archivo.write(b"\0")
        return resultado

    monkeypatch.setattr(legacy_state, "_pendientes_de_la_base", _con_escritor_concurrente)
    assert _estado_journal(raiz).estado == legacy_state.ESTADO_ILEGIBLE


# --- Raíces declaradas y persistidas (C2 / C4) ------------------------------


@pytest.fixture
def estado_aislado(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """``runtime_state_dir`` desechable: la declaración nunca toca el perfil real."""
    from sky_claw.config import SystemPaths

    estado = tmp_path / "estado_runtime"
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: estado))
    cwd = tmp_path / "cwd_actual"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return estado


def test_r7_raiz_declarada_persiste_entre_arranques(tmp_path: pathlib.Path, estado_aislado: pathlib.Path) -> None:
    """Una raíz declarada UNA vez entra en TODA admisión posterior, sin reinyectarla."""
    from sky_claw.app.core import cutover_admission

    historica = tmp_path / "historico" / ".skyclaw_backups"
    _journal_con_transaccion(historica, commit=False)
    assert cutover_admission.evaluar_admision().admissible is True, "precondición: sin declarar no se ve"

    cutover_admission.declarar_raices_legadas((historica,))

    admision = cutover_admission.evaluar_admision()
    assert admision.admissible is False
    assert any(str(historica) in m for m in admision.inventario.bloqueos)


def test_r7_declarar_no_pierde_raices_previas(tmp_path: pathlib.Path, estado_aislado: pathlib.Path) -> None:
    from sky_claw.app.core import cutover_admission

    uno, dos = tmp_path / "a" / ".skyclaw_backups", tmp_path / "b" / ".skyclaw_backups"
    cutover_admission.declarar_raices_legadas((uno,))
    cutover_admission.declarar_raices_legadas((dos,))
    assert set(cutover_admission.leer_raices_declaradas()) == {uno.absolute(), dos.absolute()}


def _huella_de(raiz: str) -> str:
    import hashlib

    return hashlib.sha256(b"sky-claw/d01-declaracion/v2\0" + raiz.encode("utf-8", errors="surrogateescape")).hexdigest()


_RAIZ_ABS = str(pathlib.Path("/historico/.skyclaw_backups").absolute())


@pytest.mark.parametrize(
    ("nombre", "contenido"),
    [
        (f"{_huella_de(_RAIZ_ABS)}.json", "{no es json"),
        (f"{_huella_de(_RAIZ_ABS)}.json", json.dumps({"version": 2, "raiz": _RAIZ_ABS})),
        (f"{_huella_de('relativa/.skyclaw_backups')}.json", '{"version": 1, "raiz": "relativa/.skyclaw_backups"}'),
        (f"{_huella_de(_RAIZ_ABS)}.json", json.dumps({"version": 1, "raiz": _RAIZ_ABS, "extra": True})),
        (f"{_huella_de(_RAIZ_ABS)}.json", '{"version": 1, "raiz": 3}'),
        (f"{'0' * 64}.json", json.dumps({"version": 1, "raiz": _RAIZ_ABS})),
        ("notas.txt", "un archivo ajeno"),
    ],
    ids=["json_roto", "version", "relativa", "campo_extra", "tipo", "nombre_no_corresponde", "entrada_ajena"],
)
def test_r7_declaracion_invalida_bloquea(estado_aislado: pathlib.Path, nombre: str, contenido: str) -> None:
    """Una declaración ilegible no se lee como «sin raíces extra»: fail-closed."""
    from sky_claw.app.core import cutover_admission
    from sky_claw.config import SystemPaths

    directorio = SystemPaths.cutover_declaration_dir()
    directorio.mkdir(parents=True, exist_ok=True)
    (directorio / nombre).write_text(contenido, encoding="utf-8")

    admision = cutover_admission.evaluar_admision()
    assert admision.admissible is False
    assert any("d01_cutover" in m for m in admision.inventario.bloqueos)


def test_r7_declarar_dos_veces_la_misma_raiz_es_idempotente(
    tmp_path: pathlib.Path, estado_aislado: pathlib.Path
) -> None:
    from sky_claw.app.core import cutover_admission

    raiz = tmp_path / "a" / ".skyclaw_backups"
    cutover_admission.declarar_raices_legadas((raiz,))
    cutover_admission.declarar_raices_legadas((raiz,))
    assert cutover_admission.leer_raices_declaradas() == (raiz.absolute(),)


def test_r7_raices_declaradas_no_usan_solo_la_primera(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """REV-04: unir TODAS las raíces conocidas, no ``legacy_staging_roots()[0]``."""
    from sky_claw.config import SystemPaths

    conocidas = (tmp_path / "k1" / ".skyclaw_backups", tmp_path / "k2" / ".skyclaw_backups")
    monkeypatch.setattr(SystemPaths, "legacy_staging_roots", classmethod(lambda cls, *, cwd=None: conocidas))
    raices = SystemPaths.legacy_staging_roots_declaradas((tmp_path / "x",))
    assert set(conocidas) <= set(raices)


def test_r7_dedup_por_identidad_fisica(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un enlace a la misma raíz es la MISMA raíz: no se inventaría dos veces."""
    from sky_claw.config import SystemPaths

    real = tmp_path / "real" / ".skyclaw_backups"
    real.mkdir(parents=True)
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("la plataforma no permite crear symlinks sin privilegio")
    monkeypatch.chdir(tmp_path)
    raices = SystemPaths.legacy_staging_roots_declaradas((real, alias))
    assert len([r for r in raices if r in (real, alias)]) == 1, raices


# --- Backup: identidad estable y sin sobrescritura (C5) --------------------


def test_r7_backup_nunca_sobrescribe_un_destino_ajeno(tmp_path: pathlib.Path) -> None:
    """Si el destino ya existe con OTRO contenido, se rechaza en vez de pisarlo."""
    uno, dos = _dos_raices_homonimas(tmp_path)
    inventario = legacy_state.inventariar_estado_legado((uno,))
    destino = tmp_path / "preservado"
    (copia,) = legacy_state.preservar_estado_legado(inventario, destino)
    ajeno = b"backup previo de otra corrida"
    copia.write_bytes(ajeno)

    with pytest.raises(legacy_state.DestinoDeBackupOcupadoError):
        legacy_state.preservar_estado_legado(inventario, destino)
    assert copia.read_bytes() == ajeno, "el backup previo fue sobrescrito"


def test_r7_etiqueta_de_raiz_no_depende_del_orden(tmp_path: pathlib.Path) -> None:
    """El destino sale de la identidad de la raíz, no de su posición en la lista."""
    uno, dos = _dos_raices_homonimas(tmp_path)
    destino_a, destino_b = tmp_path / "pa", tmp_path / "pb"
    a = legacy_state.preservar_estado_legado(legacy_state.inventariar_estado_legado((uno, dos)), destino_a)
    b = legacy_state.preservar_estado_legado(legacy_state.inventariar_estado_legado((dos, uno)), destino_b)

    def _contenido(copias: tuple[pathlib.Path, ...], base: pathlib.Path) -> dict[pathlib.Path, list[str]]:
        # Se compara RUTA -> CONTENIDO: con etiquetas por posición los nombres
        # coinciden como conjunto pero el contenido queda cruzado entre raíces.
        mapa = {}
        for copia in copias:
            conn = sqlite3.connect(copia)
            try:
                mapa[copia.relative_to(base)] = [f[0] for f in conn.execute("SELECT status FROM transactions")]
            finally:
                conn.close()
        return mapa

    assert _contenido(a, destino_a) == _contenido(b, destino_b)


def test_r7_backups_concurrentes_tienen_un_solo_ganador(tmp_path: pathlib.Path) -> None:
    """Dos preservaciones simultáneas al MISMO destino: una escribe, nadie pisa.

    La reserva es ``O_CREAT | O_EXCL``. El segundo encuentra el destino ocupado
    y, como el contenido aún no coincide o ya coincide, o rechaza o reconoce la
    copia idéntica — nunca la reescribe.
    """
    import threading

    uno, _ = _dos_raices_homonimas(tmp_path)
    inventario = legacy_state.inventariar_estado_legado((uno,))
    destino = tmp_path / "preservado"
    barrera = threading.Barrier(2)
    escritos: list[pathlib.Path] = []
    rechazos: list[BaseException] = []
    real = legacy_state._reservar_destino

    def _reservar(ruta: pathlib.Path) -> None:
        barrera.wait(timeout=10)
        real(ruta)
        escritos.append(ruta)

    exitos: list[tuple[pathlib.Path, ...]] = []
    otros: list[BaseException] = []

    def _preservar() -> None:
        try:
            exitos.append(legacy_state.preservar_estado_legado(inventario, destino))
        except legacy_state.DestinoDeBackupOcupadoError as exc:
            rechazos.append(exc)
        except BaseException as exc:  # noqa: BLE001 - se reporta en la aserción
            otros.append(exc)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(legacy_state, "_reservar_destino", _reservar)
        hilos = [threading.Thread(target=_preservar) for _ in range(2)]
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join(timeout=30)

    assert all(not hilo.is_alive() for hilo in hilos), "un worker no terminó"
    assert not otros, f"fallo inesperado: {otros}"
    assert len(escritos) == 1, f"más de un ganador reservó el destino: {escritos}"
    assert len(exitos) >= 1, "ningún backup terminó bien: la reserva no alcanza si falla la validación"
    assert len(exitos) + len(rechazos) == 2
    (copia,) = exitos[0]
    assert legacy_state._integridad_ok(copia)
    assert all(resultado == exitos[0] for resultado in exitos), f"los éxitos no apuntan a la misma copia: {exitos}"


# --- R7 ronda 2 (revisión CodeRabbit sobre 1aaa06d2) ------------------------


def test_r7_raiz_que_es_un_archivo_no_se_admite(tmp_path: pathlib.Path) -> None:
    """``.skyclaw_backups`` como ARCHIVO: stat de sus hijos da ``ENOTDIR``.

    Tratar ``NotADirectoryError`` como ausencia hacía que las bases figuraran
    «ausentes» y la admisión pasara sobre un estado que nadie entiende.
    """
    raiz = tmp_path / ".skyclaw_backups"
    raiz.write_bytes(b"no soy un directorio")
    assert legacy_state.inventariar_estado_legado((raiz,)).admisible is False


def test_r7_declaraciones_concurrentes_no_pierden_raices(
    tmp_path: pathlib.Path, estado_aislado: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dos declaraciones que leen el MISMO estado inicial: las dos raíces quedan.

    Se fuerza el entrelazado que pierde actualizaciones en un read-modify-write:
    ambas leen antes de que cualquiera escriba.
    """
    import threading

    from sky_claw.app.core import cutover_admission

    uno, dos = tmp_path / "a" / ".skyclaw_backups", tmp_path / "b" / ".skyclaw_backups"
    barrera = threading.Barrier(2)
    leer_real = cutover_admission.leer_raices_declaradas
    primera_lectura: dict[int, bool] = {}

    def _leer_sincronizado() -> tuple[pathlib.Path, ...]:
        actuales = leer_real()
        ident = threading.get_ident()
        if not primera_lectura.get(ident):
            primera_lectura[ident] = True
            barrera.wait(timeout=10)
        return actuales

    monkeypatch.setattr(cutover_admission, "leer_raices_declaradas", _leer_sincronizado)
    hilos = [threading.Thread(target=cutover_admission.declarar_raices_legadas, args=((r,),)) for r in (uno, dos)]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join(timeout=30)
    monkeypatch.setattr(cutover_admission, "leer_raices_declaradas", leer_real)

    assert set(cutover_admission.leer_raices_declaradas()) == {uno.absolute(), dos.absolute()}


def test_r7_raiz_archivo_con_semantica_windows_no_se_admite(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """En Windows el stat de ``archivo/locks.db`` da ``FileNotFoundError``.

    Ahí no hay ``NotADirectoryError`` que bloquee: si la raíz no se exige como
    directorio, las bases se leen «ausentes» y se admite (lo encontró el shard
    3/6 de windows-latest). Se reproduce esa semántica en cualquier plataforma.
    """
    import errno

    raiz = tmp_path / ".skyclaw_backups"
    raiz.write_bytes(b"no soy un directorio")
    stat_real = os.stat

    def _stat_como_windows(ruta: object, *args: object, **kwargs: object) -> os.stat_result:
        try:
            return stat_real(ruta, *args, **kwargs)  # type: ignore[arg-type]
        except NotADirectoryError:
            raise FileNotFoundError(errno.ENOENT, "ruta no encontrada (semántica Windows)", str(ruta)) from None

    monkeypatch.setattr(legacy_state.os, "stat", _stat_como_windows)
    inventario = legacy_state.inventariar_estado_legado((raiz,))
    assert inventario.admisible is False
    assert any("no es un directorio" in m for m in inventario.bloqueos), inventario.bloqueos


# --- R7 ronda 5 (revisión completa de CodeRabbit/Qodo al pasar a ready) -----


def test_r7_wal_sin_base_no_es_ausente(tmp_path: pathlib.Path) -> None:
    """Un ``journal.db-wal`` sin ``journal.db`` puede tener commits: no es «ausente»."""
    raiz = tmp_path / "raiz"
    raiz.mkdir()
    (raiz / "journal.db-wal").write_bytes(b"WAL huerfano con commits")
    informe = legacy_state.inventariar_raiz(raiz)
    journal = next(b for b in informe.bases if b.ruta.name == "journal.db")
    assert journal.estado == legacy_state.ESTADO_ILEGIBLE, journal
    assert informe.admisible is False


def _journal_con_wal_apartado(raiz: pathlib.Path, contenido: bytes | None = None) -> pathlib.Path:
    """``journal.db`` sin nada pendiente, con el ``-wal`` que tenía una TX pendiente ya apartado.

    Reproduce lo que dejaba el recovery anterior a H-1: la base se lee bien y miente,
    porque la TX pendiente quedó en ``journal.db-wal.corrupted.<ts>``.
    """
    ruta = _journal_con_transaccion(raiz, commit=True)
    apartado = raiz / "journal.db-wal.corrupted.1700000000"
    if contenido is None:
        copia = raiz.parent / "copia.db"
        copia.write_bytes(ruta.read_bytes())
        escritor = sqlite3.connect(copia)
        try:
            escritor.execute("PRAGMA journal_mode=WAL")
            escritor.execute("PRAGMA wal_autocheckpoint=0")
            escritor.execute("INSERT INTO transactions (description, status) VALUES ('en wal', 'pending')")
            escritor.commit()
            contenido = copia.with_name("copia.db-wal").read_bytes()
        finally:
            escritor.close()
    apartado.write_bytes(contenido)
    return apartado


@pytest.mark.parametrize("con_base", [True, False], ids=["base_legible", "base_ausente"])
def test_h1_wal_apartado_por_el_recovery_viejo_bloquea(tmp_path: pathlib.Path, con_base: bool) -> None:
    """Un ``*-wal.corrupted.*`` puede tener commits que la base no tiene: no es ``OK`` ni ``AUSENTE``.

    Red pre-fix: el inventario daba ``OK`` y el cutover seguía sin la TX pendiente.
    """
    raiz = tmp_path / "raiz"
    apartado = _journal_con_wal_apartado(raiz)
    if not con_base:
        (raiz / "journal.db").unlink()
    antes = apartado.read_bytes()

    admision = evaluar_admision((raiz,))

    journal = next(b for b in admision.inventario.raices[0].bases if b.ruta.name == "journal.db")
    assert journal.estado == legacy_state.ESTADO_ILEGIBLE, journal
    with pytest.raises(CutoverNoAdmisibleError) as excinfo:
        admision.exigir()
    # El operador tiene que saber QUÉ archivo es y que no lo borre.
    assert apartado.name in str(excinfo.value)
    assert "no lo borres" in str(excinfo.value)
    assert apartado.read_bytes() == antes, "el inventario no toca la evidencia"


@pytest.mark.parametrize("tamano", [0, 32], ids=["vacio", "solo_encabezado"])
def test_h1_wal_apartado_sin_transacciones_no_bloquea(tmp_path: pathlib.Path, tamano: int) -> None:
    """Un WAL de hasta 32 bytes es a lo sumo el encabezado: no hay nada que rescatar ni por qué frenar."""
    raiz = tmp_path / "raiz"
    _journal_con_wal_apartado(raiz, b"\0" * tamano)
    informe = legacy_state.inventariar_raiz(raiz)
    assert informe.admisible is True, informe.bloqueos


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="sin symlinks")
def test_h1_wal_apartado_que_no_se_puede_medir_bloquea(tmp_path: pathlib.Path) -> None:
    """Un apartado que es un enlace roto no prueba que no haya nada que rescatar."""
    raiz = tmp_path / "raiz"
    _journal_con_transaccion(raiz, commit=True)
    try:
        (raiz / "journal.db-wal.corrupted.1700000000").symlink_to(tmp_path / "desmontado")
    except OSError:
        pytest.skip("sin permiso para crear symlinks")
    estados = {b.ruta.name: b.estado for b in legacy_state.inventariar_raiz(raiz).bases}
    assert estados["journal.db"] == legacy_state.ESTADO_ILEGIBLE


def test_h1_el_wal_apartado_de_una_base_no_bloquea_a_la_otra(tmp_path: pathlib.Path) -> None:
    """El veredicto es por base: ``locks.db`` no hereda el apartado de ``journal.db``."""
    raiz = tmp_path / "raiz"
    _journal_con_wal_apartado(raiz)
    _locks_con_lease(raiz, ttl=-60.0)
    estados = {b.ruta.name: b.estado for b in legacy_state.inventariar_raiz(raiz).bases}
    assert estados == {"locks.db": legacy_state.ESTADO_OK, "journal.db": legacy_state.ESTADO_ILEGIBLE}


def _wal_para_rescatar(carpeta: pathlib.Path, base: pathlib.Path, caso: str) -> bytes:
    """``-wal`` real en el estado que pide *caso*.

    El último commit es una TX pendiente, salvo en ``restos_y_cola``: ahí todo lo confirmado
    ya está en la base y el WAL sólo tiene restos viejos y una transacción sin confirmar.
    """
    copia = carpeta / "origen.db"
    copia.write_bytes(base.read_bytes())
    alta = "INSERT INTO transactions (description, status) VALUES (?, ?)"
    escritor = sqlite3.connect(copia, isolation_level=None)
    try:
        escritor.execute("PRAGMA journal_mode=WAL")
        escritor.execute("PRAGMA wal_autocheckpoint=0")
        if caso in ("restos_de_antes", "restos_y_cola"):
            # Un checkpoint completo hace que el commit siguiente reescriba el WAL desde el principio.
            for n in range(20):
                escritor.execute(alta, (f"ya en la base {n}", "committed"))
            escritor.execute("PRAGMA wal_checkpoint(PASSIVE)")
            base.write_bytes(copia.read_bytes())
        if caso != "restos_y_cola":
            escritor.execute(alta, ("primera", "committed"))
            escritor.execute(alta, ("en wal", "pending"))
        if caso in ("cola_sin_confirmar", "restos_y_cola"):
            escritor.execute("PRAGMA cache_size=1")
            escritor.execute("BEGIN")
            for n in range(300):
                escritor.execute(alta, (f"nunca confirmada {n}" + "x" * 200, "pending"))
        wal = bytearray(copia.with_name("origen.db-wal").read_bytes())
    finally:
        escritor.close()
    return _danar(wal, caso)


def _danar(wal: bytes | bytearray, caso: str) -> bytes:
    """*wal* con el daño que pide *caso* (un byte cambiado, recortado o en ceros); igual si no es un daño."""
    if caso == "todo_en_ceros":
        # Corte de luz: el archivo creció y los datos no llegaron. Los ceros pasan el checksum.
        return bytes(len(wal))
    if caso == "ultimo_commit_recortado":
        return bytes(wal[:-1])
    ultimo_cuadro = len(wal) - 24 - int.from_bytes(wal[8:12], "big")
    posiciones = {
        "encabezado_danado": 0,
        "marca_danada": 16,
        "cuadro_danado": 32 + 24 + 100,
        "marca_del_ultimo_commit": ultimo_cuadro + 8,
    }
    danado = bytearray(wal)
    if caso == "ultimo_commit_en_sector_danado":
        # Marcas, checksum y contenido a la vez. Cambiar el bit alto deja la marca lejísimos
        # de la vigente, sea cual sea: con otra basura el caso dependería del azar.
        danado[ultimo_cuadro : ultimo_cuadro + 512] = (b ^ 0x80 for b in danado[ultimo_cuadro : ultimo_cuadro + 512])
    if caso in posiciones:
        danado[posiciones[caso]] ^= 0xFF
    return bytes(danado)


def _raiz_con_wal(tmp_path: pathlib.Path, caso: str) -> tuple[pathlib.Path, bytes]:
    """Raíz legada con ``journal.db`` sin nada pendiente y, en su lugar, el ``-wal`` de *caso*."""
    raiz = tmp_path / "raiz"
    base = _journal_con_transaccion(raiz, commit=True)
    wal = _wal_para_rescatar(tmp_path, base, caso)
    (raiz / "journal.db-wal").write_bytes(wal)
    return raiz, wal


_WAL_DANADOS = (
    "encabezado_danado",
    "marca_danada",
    "cuadro_danado",
    "marca_del_ultimo_commit",
    "todo_en_ceros",
    "ultimo_commit_recortado",
    "ultimo_commit_en_sector_danado",
)


@pytest.mark.parametrize("caso", _WAL_DANADOS)
def test_wal_en_su_lugar_que_sqlite_descarta_bloquea(tmp_path: pathlib.Path, caso: str) -> None:
    """SQLite descarta sin avisar lo que no pasa el checksum: leer bien la base no prueba nada.

    Red pre-fix: ``OK`` en todos, con la TX pendiente perdida en el ``-wal``.
    """
    raiz, wal = _raiz_con_wal(tmp_path, caso)
    base = (raiz / "journal.db").read_bytes()

    admision = evaluar_admision((raiz,))

    journal = next(b for b in admision.inventario.raices[0].bases if b.ruta.name == "journal.db")
    assert journal.estado == legacy_state.ESTADO_ILEGIBLE, journal
    with pytest.raises(CutoverNoAdmisibleError) as excinfo:
        admision.exigir()
    # El operador tiene que saber QUÉ archivo es, que no lo borre y dónde seguir.
    for parte in ("journal.db-wal", "no lo borres", "§2.2"):
        assert parte in str(excinfo.value)
    assert {p.name: p.read_bytes() for p in raiz.iterdir()} == {"journal.db": base, "journal.db-wal": wal}


@pytest.mark.parametrize(
    ("caso", "estado"),
    [
        ("sano", legacy_state.ESTADO_PENDIENTE),
        ("restos_de_antes", legacy_state.ESTADO_PENDIENTE),
        ("cola_sin_confirmar", legacy_state.ESTADO_PENDIENTE),
        ("restos_y_cola", legacy_state.ESTADO_OK),
        ("vacio", legacy_state.ESTADO_OK),
        ("solo_encabezado", legacy_state.ESTADO_OK),
        ("solo_encabezado_danado", legacy_state.ESTADO_OK),
    ],
)
def test_wal_en_su_lugar_que_sqlite_lee_entero_no_bloquea_por_eso(
    tmp_path: pathlib.Path, caso: str, estado: str
) -> None:
    """Lo que nunca fue un commit perdido no frena: el veredicto sale de lo que hay en la base."""
    recortes = {"vacio": ("sano", 0), "solo_encabezado": ("sano", 32), "solo_encabezado_danado": ("marca_danada", 32)}
    origen, largo = recortes.get(caso, (caso, None))
    raiz, wal = _raiz_con_wal(tmp_path, origen)
    (raiz / "journal.db-wal").write_bytes(wal[:largo])

    journal = _estado_journal(raiz)

    assert journal.estado == estado, journal
    assert (raiz / "journal.db-wal").read_bytes() == wal[:largo], "el inventario no toca el WAL"


def _cuadros_que_lee_sqlite(carpeta: pathlib.Path, base: bytes, wal: bytes) -> int:
    """Oráculo: hasta qué cuadro del WAL llega SQLite, sobre una copia (el checkpoint escribe)."""
    copia = carpeta / "oraculo.db"
    copia.write_bytes(base)
    copia.with_name("oraculo.db-wal").write_bytes(wal)
    conn = sqlite3.connect(copia)
    try:
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return int(conn.execute("PRAGMA wal_checkpoint").fetchone()[1])
    finally:
        conn.close()


def test_wal_danado_en_cualquier_byte_de_control_bloquea(tmp_path: pathlib.Path) -> None:
    """Enumera, no muestrea: cada byte del encabezado del WAL y del encabezado de cada cuadro.

    El oráculo es SQLite: si con ese byte cambiado llega a menos cuadros que con el WAL
    sano, el inventario no puede dar otra cosa que ``ILEGIBLE``.
    """
    raiz, sano = _raiz_con_wal(tmp_path, "sano")
    ruta, ruta_wal = raiz / "journal.db", raiz / "journal.db-wal"
    base = ruta.read_bytes()
    largo = 24 + int.from_bytes(sano[8:12], "big")
    cuadros = range(32, len(sano), largo)
    assert _cuadros_que_lee_sqlite(tmp_path, base, sano) == len(cuadros) == 4, "precondición"

    falsos_verdes = []
    for posicion in (*range(32), *(i + n for i in cuadros for n in (*range(24), 24, largo - 1))):
        wal = bytearray(sano)
        wal[posicion] ^= 0xFF
        assert _cuadros_que_lee_sqlite(tmp_path, base, bytes(wal)) < len(cuadros), f"byte {posicion}: el caso no daña"
        ruta_wal.write_bytes(wal)
        if legacy_state.inspeccionar_base(ruta).estado != legacy_state.ESTADO_ILEGIBLE:
            falsos_verdes.append(posicion)
    assert falsos_verdes == []


def test_wal_recortado_bloquea_mientras_se_vea_que_habia_un_commit(tmp_path: pathlib.Path) -> None:
    """Al último cuadro le faltan bytes: con 8 ya se lee que cerraba una transacción.

    Recorre cada recorte dentro del encabezado del cuadro. Red pre-fix: ``OK`` en todos,
    porque el cuadro incompleto se salteaba sin mirarlo. Con menos de 8 bytes no queda
    rastro del commit: es el límite que declara §2.2, y acá se fija que es sólo ése.
    """
    raiz, sano = _raiz_con_wal(tmp_path, "sano")
    ruta, ruta_wal = raiz / "journal.db", raiz / "journal.db-wal"
    base = ruta.read_bytes()
    largo = 24 + int.from_bytes(sano[8:12], "big")

    bloquea = {}
    for quedan in (*range(26), 500, largo - 8, largo - 1):
        wal = sano[: len(sano) - largo + quedan]
        assert _cuadros_que_lee_sqlite(tmp_path, base, wal) == 2, f"quedan {quedan}: el caso no pierde el commit"
        ruta_wal.write_bytes(wal)
        bloquea[quedan] = legacy_state.inspeccionar_base(ruta).estado == legacy_state.ESTADO_ILEGIBLE
    assert bloquea == {quedan: quedan >= 8 for quedan in bloquea}


@pytest.mark.parametrize("caso", ["cola_sin_confirmar", "restos_de_antes"])
def test_wal_recortado_donde_no_habia_commit_no_bloquea(tmp_path: pathlib.Path, caso: str) -> None:
    """Un corte a mitad de una transacción sin confirmar, o entre restos viejos, no pierde nada."""
    raiz, wal = _raiz_con_wal(tmp_path, caso)
    largo = 24 + int.from_bytes(wal[8:12], "big")
    for quedan in (4, 8, 16, 24, 100, largo - 1):
        (raiz / "journal.db-wal").write_bytes(wal[: len(wal) - largo + quedan])
        journal = _estado_journal(raiz)
        assert journal.estado == legacy_state.ESTADO_PENDIENTE, (quedan, journal)


def test_wal_con_restos_de_varias_generaciones_no_bloquea(tmp_path: pathlib.Path) -> None:
    """Con dos conexiones, el contador del encabezado queda por debajo de la edad de los restos.

    Es un WAL sano: usar ese contador para reconocer un resto frenaría a un usuario sin
    nada perdido. Lo único fiable es que el resto es de una generación anterior.
    """
    base = _journal_con_transaccion(tmp_path / "viva", commit=True)
    conexiones = [sqlite3.connect(base, isolation_level=None) for _ in range(2)]
    try:
        for conn in conexiones:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        primera, segunda = conexiones
        for commits in (9, 6, 4):
            for n in range(commits):
                primera.execute(f"PRAGMA user_version = {n + 1}")
            primera.execute("PRAGMA wal_checkpoint").fetchone()
        segunda.execute("PRAGMA user_version = 77")
        raiz = tmp_path / "raiz"
        raiz.mkdir()
        for nombre in ("journal.db", "journal.db-wal"):
            (raiz / nombre).write_bytes(base.with_name(nombre).read_bytes())
    finally:
        for conn in conexiones:
            conn.close()

    wal = (raiz / "journal.db-wal").read_bytes()
    vigente, contador = int.from_bytes(wal[16:20], "big"), int.from_bytes(wal[12:16], "big")
    largo = 24 + int.from_bytes(wal[8:12], "big")
    edades = {vigente - int.from_bytes(wal[i + 8 : i + 12], "big") for i in range(32, len(wal), largo)}
    assert max(edades) > contador, f"precondición: {edades} contra {contador}"
    assert _estado_journal(raiz).estado == legacy_state.ESTADO_OK


def test_wal_danado_de_locks_no_bloquea_al_journal(tmp_path: pathlib.Path) -> None:
    """``locks.db`` recibe el mismo control que ``journal.db``, y el veredicto es por base."""
    raiz, wal = _raiz_con_wal(tmp_path, "cuadro_danado")
    (raiz / "journal.db-wal").unlink()
    _locks_con_lease(raiz, ttl=-60.0)
    (raiz / "locks.db-wal").write_bytes(wal)

    estados = {b.ruta.name: b.estado for b in legacy_state.inventariar_raiz(raiz).bases}

    assert estados == {"locks.db": legacy_state.ESTADO_ILEGIBLE, "journal.db": legacy_state.ESTADO_OK}


def test_base_vacia_con_wal_al_lado_no_pierde_el_wal(tmp_path: pathlib.Path) -> None:
    """SQLite BORRA el ``-wal`` al abrir una base de 0 bytes, también en ``mode=ro``.

    Red pre-fix: el inventario decía ``ILEGIBLE`` y se había llevado la única evidencia.
    """
    raiz, wal = _raiz_con_wal(tmp_path, "sano")
    (raiz / "journal.db").write_bytes(b"")

    journal = _estado_journal(raiz)

    assert journal.estado == legacy_state.ESTADO_ILEGIBLE, journal
    assert "journal.db-wal" in journal.detalle
    assert {p.name: p.read_bytes() for p in raiz.iterdir()} == {"journal.db": b"", "journal.db-wal": wal}


@pytest.mark.parametrize("caso", _WAL_DANADOS)
def test_preservar_no_copia_a_medias_si_el_wal_se_dana_despues_del_inventario(
    tmp_path: pathlib.Path, caso: str
) -> None:
    """El hermano: un backup sin lo que SQLite descartó parece prueba y no lo es.

    Con el inventario al día la base es ``ILEGIBLE`` y no se copia; con uno anterior al
    daño (``PENDIENTE``, que sí se copia) el backup tiene que fallar sin dejar nada.
    """
    raiz, sano = _raiz_con_wal(tmp_path, "sano")
    inventario = legacy_state.inventariar_estado_legado((raiz,))
    assert inventario.raices[0].bases[1].estado == legacy_state.ESTADO_PENDIENTE, "precondición"
    (raiz / "journal.db-wal").write_bytes(_danar(sano, caso))
    destino = tmp_path / "preservado"

    with pytest.raises(sqlite3.DatabaseError, match="journal.db-wal"):
        legacy_state.preservar_estado_legado(inventario, destino)
    assert [p for p in destino.rglob("*") if p.is_file()] == []

    al_dia = legacy_state.inventariar_estado_legado((raiz,))
    assert legacy_state.preservar_estado_legado(al_dia, destino) == ()


@pytest.mark.parametrize(
    ("caso", "entero"),
    [
        ("sano", True),
        ("restos_de_antes", True),
        ("cola_sin_confirmar", True),
        ("encabezado_danado", False),
        ("marca_danada", False),
        ("cuadro_danado", False),
        ("marca_del_ultimo_commit", False),
        ("ultimo_commit_recortado", False),
        ("ultimo_commit_en_sector_danado", False),
    ],
)
def test_h1_el_guion_de_rescate_no_da_por_bueno_un_wal_descartado(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], caso: str, entero: bool
) -> None:
    """Corre el guion de §2.1 tal como está escrito, sobre WAL reales.

    SQLite descarta en silencio lo que no pasa el checksum y la copia queda íntegra sin la
    TX pendiente. El guion tiene que avisarlo, y no puede frenar por cuadros que nunca
    fueron parte de un commit perdido. El aviso sale del inventario: un solo criterio.
    """
    raiz, copia = tmp_path / "raiz", tmp_path / "copia"
    copia.mkdir()
    base = _journal_con_transaccion(raiz, commit=True)
    wal = _wal_para_rescatar(tmp_path, base, caso)
    apartado = raiz / "journal.db-wal.corrupted.1700000000"
    apartado.write_bytes(wal)
    antes = base.read_bytes()

    runbook = (_RAIZ_REPO / "docs/operations/d01_cutover_base_de_coordinacion.md").read_text(encoding="utf-8")
    bloque = re.search(r"^### 2\.1 .*?^```python\n(.*?)^```", runbook, re.S | re.M)
    assert bloque is not None
    guion = bloque.group(1)
    for marcador, ruta in (("<raíz>", raiz), ("<carpeta nueva y vacía>", copia)):
        assert guion.count(marcador) == 1
        guion = guion.replace(marcador, str(ruta))
    exec(compile(guion, "runbook-2.1", "exec"), {})  # noqa: S102 — es el guion versionado del repo

    salida = capsys.readouterr().out
    assert "integridad: ok" in salida, "sin esto el caso no prueba nada: lo frenaría la integridad"
    assert f"'journal.db': ('{'PENDIENTE' if entero else 'ILEGIBLE'}'" in salida, salida
    assert (base.read_bytes(), apartado.read_bytes()) == (antes, wal), "el rescate no toca los originales"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="sin symlinks")
def test_r7_raiz_que_es_un_enlace_roto_no_es_ausente(tmp_path: pathlib.Path) -> None:
    """Un enlace roto (unidad desmontada, destino movido) puede esconder estado legado."""
    raiz = tmp_path / ".skyclaw_backups"
    try:
        raiz.symlink_to(tmp_path / "unidad_desmontada" / ".skyclaw_backups", target_is_directory=True)
    except OSError:
        pytest.skip("la plataforma no permite crear symlinks sin privilegio")
    assert legacy_state.inventariar_estado_legado((raiz,)).admisible is False


@pytest.mark.skipif(os.name == "nt", reason="los surrogates de ruta son una realidad POSIX")
def test_r7_ruta_con_bytes_no_utf8_se_clasifica_sin_reventar(tmp_path: pathlib.Path) -> None:
    """``quote`` estricto reventaba con ``UnicodeEncodeError`` ante bytes no UTF-8."""
    nombre = os.fsdecode(b"lanzamiento_\xff")
    _journal_con_transaccion(tmp_path / "neutro" / ".skyclaw_backups", commit=False)
    (tmp_path / "neutro").rename(tmp_path / nombre)
    raiz = tmp_path / nombre / ".skyclaw_backups"
    assert _estado_journal(raiz).estado == legacy_state.ESTADO_PENDIENTE


def test_r7_copia_reutilizada_se_valida_con_integrity_check(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reusar un destino con la MISMA huella lógica exige que además esté íntegro."""
    uno, _ = _dos_raices_homonimas(tmp_path)
    inventario = legacy_state.inventariar_estado_legado((uno,))
    destino = tmp_path / "preservado"
    legacy_state.preservar_estado_legado(inventario, destino)

    real = legacy_state._integridad_ok
    llamadas: list[pathlib.Path] = []

    def _espia(ruta: pathlib.Path) -> bool:
        llamadas.append(ruta)
        return False  # la copia existente está dañada

    monkeypatch.setattr(legacy_state, "_integridad_ok", _espia)
    with pytest.raises(legacy_state.DestinoDeBackupOcupadoError):
        legacy_state.preservar_estado_legado(inventario, destino)
    assert llamadas, "la copia existente se reutilizó sin integrity_check"
    monkeypatch.setattr(legacy_state, "_integridad_ok", real)


# --- R7 ronda 6 (CodeRabbit sobre f9fbc4ff) --------------------------------


def test_r7_ancestro_enlace_roto_no_es_ausente(tmp_path: pathlib.Path) -> None:
    """Un ANCESTRO de la raíz declarada es un enlace roto: no se lee «ausente»."""
    historico = tmp_path / "history"
    try:
        historico.symlink_to(tmp_path / "unidad_desmontada", target_is_directory=True)
    except OSError:
        pytest.skip("la plataforma no permite crear symlinks sin privilegio")
    raiz = historico / ".skyclaw_backups"
    assert legacy_state.inventariar_estado_legado((raiz,)).admisible is False


def test_r7_ancestro_realmente_ausente_sigue_siendo_ausente(tmp_path: pathlib.Path) -> None:
    """Sin enlaces de por medio, un directorio que no existe sigue siendo admisible."""
    raiz = tmp_path / "nunca_existio" / "tampoco" / ".skyclaw_backups"
    inventario = legacy_state.inventariar_estado_legado((raiz,))
    assert inventario.admisible is True
    assert inventario.raices[0].existe is False


@pytest.mark.skipif(os.name == "nt", reason="los surrogates de ruta son una realidad POSIX")
def test_r7_preservar_raiz_con_bytes_no_utf8(tmp_path: pathlib.Path) -> None:
    """La etiqueta del backup se calcula sobre los bytes originales de la ruta."""
    nombre = os.fsdecode(b"lanzamiento_\xfe")
    _journal_con_transaccion(tmp_path / "neutro" / ".skyclaw_backups", commit=True)
    (tmp_path / "neutro").rename(tmp_path / nombre)
    raiz = tmp_path / nombre / ".skyclaw_backups"
    copias = legacy_state.preservar_estado_legado(legacy_state.inventariar_estado_legado((raiz,)), tmp_path / "dst")
    assert len(copias) == 1 and legacy_state._integridad_ok(copias[0])


def test_r7_dedup_no_fusiona_raices_si_el_fs_no_da_inodo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAT/exFAT o algunos recursos de red en Windows devuelven ``st_ino == 0``:
    dos raíces DISTINTAS de la misma unidad no pueden fusionarse por eso."""
    import sky_claw.config as config_mod
    from sky_claw.config import SystemPaths

    uno, dos = tmp_path / "a" / ".skyclaw_backups", tmp_path / "b" / ".skyclaw_backups"
    uno.mkdir(parents=True)
    dos.mkdir(parents=True)
    stat_real = os.stat

    def _stat_sin_inodo(ruta: object, *a: object, **k: object) -> os.stat_result:
        st = stat_real(ruta, *a, **k)  # type: ignore[arg-type]
        campos = list(st)
        campos[1] = 0  # st_ino
        return os.stat_result(campos)

    monkeypatch.setattr(config_mod.os, "stat", _stat_sin_inodo)
    monkeypatch.chdir(tmp_path)
    raices = SystemPaths.legacy_staging_roots_declaradas((uno, dos))
    assert uno in raices and dos in raices, raices


def test_r7_raices_inexaminables_que_solo_difieren_en_mayusculas_no_se_fusionan(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NTFS con sensibilidad a mayúsculas: ``Foo`` y ``foo`` pueden ser raíces distintas.

    Si ninguna se puede examinar, la clave de respaldo no puede pasar por
    ``normcase`` (que en Windows pasa a minúsculas): la declarada se descartaría
    antes del inventario. Se simula la ``normcase`` de Windows en cualquier plataforma.
    """
    import sky_claw.config as config_mod
    from sky_claw.config import SystemPaths

    def _stat_falla(ruta: object, *a: object, **k: object) -> os.stat_result:
        raise PermissionError(13, "denegado", str(ruta))

    monkeypatch.setattr(config_mod.os, "stat", _stat_falla)
    monkeypatch.setattr(config_mod.os.path, "normcase", lambda s: s.lower())
    monkeypatch.chdir(tmp_path)
    mayus, minus = tmp_path / "Foo" / ".skyclaw_backups", tmp_path / "foo" / ".skyclaw_backups"
    raices = SystemPaths.legacy_staging_roots_declaradas((mayus, minus))
    assert mayus in raices and minus in raices, raices


# --- Rig Windows D-01 (R2c): Foo/foo en la capa de declaración y de backup ---
#
# El rig en Windows real encontró que ``_huella`` de la declaración aplicaba
# ``normcase``: ``Foo`` y ``foo`` producían el MISMO ``<huella>.json`` y la
# segunda declaración reemplazaba a la primera. Es el hermano del fix de
# ``_identidad_fisica`` (config.py) que quedó sin aplicar. Propiedad: *ninguna
# clave de identidad de raíz del cutover pasa por ``normcase``*; la etiqueta del
# backup es el tercer miembro de la familia y se verifica igual.


def test_rig_declaraciones_que_solo_difieren_en_mayusculas_persisten_las_dos(
    estado_aislado: pathlib.Path, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """Se simula la ``normcase`` de Windows: declarar ``foo`` no puede borrar ``Foo``."""
    from sky_claw.app.core import cutover_admission

    monkeypatch.setattr(cutover_admission.os.path, "normcase", lambda s: s.lower())
    mayus, minus = tmp_path / "cs" / "Foo" / ".skyclaw_backups", tmp_path / "cs" / "foo" / ".skyclaw_backups"

    cutover_admission.declarar_raices_legadas((mayus,))
    cutover_admission.declarar_raices_legadas((minus,))

    declaradas = cutover_admission.leer_raices_declaradas()
    assert mayus in declaradas and minus in declaradas, declaradas
    archivos = [p for p in (estado_aislado / "d01_cutover").iterdir() if p.suffix == ".json"]
    assert len(archivos) == 2, archivos


def test_rig_declaracion_con_nombre_legado_normcase_sigue_siendo_valida(
    estado_aislado: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un archivo escrito por ffcaafc2 (nombre con ``normcase``) no bloquea el arranque.

    Sin esto, la corrección convertiría cada declaración ya hecha en Windows con
    mayúsculas en una ``DeclaracionInvalidaError`` (arranque bloqueado).
    """
    import hashlib

    from sky_claw.app.core import cutover_admission

    monkeypatch.setattr(cutover_admission.os.path, "normcase", lambda s: s.lower())
    raiz = str(pathlib.Path("/Historico/Lanzamiento/.skyclaw_backups").absolute())
    legado = hashlib.sha256(raiz.lower().encode("utf-8")).hexdigest()
    directorio = estado_aislado / "d01_cutover"
    directorio.mkdir(parents=True)
    (directorio / f"{legado}.json").write_text(json.dumps({"version": 1, "raiz": raiz}), encoding="utf-8")

    assert cutover_admission.leer_raices_declaradas() == (pathlib.Path(raiz),)


@pytest.mark.skipif(os.name == "nt", reason="los surrogates de ruta son una realidad POSIX")
def test_rig_declarar_raiz_con_bytes_no_utf8(estado_aislado: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """La huella de la declaración usa los bytes originales, como la etiqueta del backup."""
    from sky_claw.app.core import cutover_admission

    raiz = tmp_path / os.fsdecode(b"lanzamiento_\xfd") / ".skyclaw_backups"
    assert cutover_admission.declarar_raices_legadas((raiz,)) == (raiz,)
    assert cutover_admission.leer_raices_declaradas() == (raiz,)


def test_rig_etiqueta_de_backup_distingue_mayusculas(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Dos raíces ``Foo``/``foo`` no comparten subdirectorio de backup."""
    monkeypatch.setattr(legacy_state.os.path, "normcase", lambda s: s.lower())
    mayus, minus = tmp_path / "Foo" / ".skyclaw_backups", tmp_path / "foo" / ".skyclaw_backups"
    assert legacy_state._etiqueta_de_raiz(mayus) != legacy_state._etiqueta_de_raiz(minus)


def test_rig_ninguna_clave_de_identidad_de_raiz_pasa_por_normcase() -> None:
    """Ancla por AST: la familia entera, no sólo los tres casos de arriba.

    Censo de las funciones de los módulos del cutover que llaman a
    ``os.path.normcase``. La única admitida es ``_huella_legada`` (lectura de
    nombres escritos por ffcaafc2). Una clave de identidad nueva con ``normcase``
    rompe este test hasta que se decida si fusiona raíces distintas.
    """
    import inspect

    import sky_claw.config as config_mod
    from sky_claw.app.core import cutover_admission

    encontrados: set[str] = set()
    for modulo in (cutover_admission, legacy_state, config_mod):
        arbol = ast.parse(inspect.getsource(modulo))
        for funcion in ast.walk(arbol):
            if not isinstance(funcion, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for nodo in ast.walk(funcion):
                if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "normcase":
                    encontrados.add(f"{modulo.__name__.rsplit('.', 1)[-1]}.{funcion.name}")
    # ``config._lock_de_config`` es el lock del archivo config.toml, no una raíz
    # del cutover: fusionar grafías ahí sólo serializa de más (conservador).
    assert encontrados == {"cutover_admission._huella_legada", "config._lock_de_config"}, encontrados


def test_rig_declarar_minusculas_no_pisa_la_declaracion_legada_con_mayusculas(
    estado_aislado: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El nombre legado de ``Foo`` (huella de ``foo``) no puede ser el nombre nuevo de ``foo``.

    Sin un espacio de nombres disjunto, declarar ``foo`` hacía ``os.replace`` sobre
    el archivo legado de ``Foo`` y esa raíz desaparecía del inventario.
    """
    import hashlib

    from sky_claw.app.core import cutover_admission

    monkeypatch.setattr(cutover_admission.os.path, "normcase", lambda s: s.lower())
    mayus = pathlib.Path(str(pathlib.Path("/x/Foo/.skyclaw_backups").absolute()))
    minus = pathlib.Path(str(mayus).lower())
    legado = hashlib.sha256(str(mayus).lower().encode("utf-8")).hexdigest()
    directorio = estado_aislado / "d01_cutover"
    directorio.mkdir(parents=True)
    (directorio / f"{legado}.json").write_text(json.dumps({"version": 1, "raiz": str(mayus)}), encoding="utf-8")

    cutover_admission.declarar_raices_legadas((minus,))

    declaradas = cutover_admission.leer_raices_declaradas()
    assert mayus in declaradas and minus in declaradas, declaradas
