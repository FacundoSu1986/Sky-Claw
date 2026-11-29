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
import pathlib
import sqlite3
import time

import pytest

from sky_claw.app.core import legacy_state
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
        try:
            escritor.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:  # pragma: no cover - mejor esfuerzo
            pass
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


def test_raiz_declarada_entra_en_el_inventario(tmp_path: pathlib.Path) -> None:
    """Una raíz declarada con trabajo pendiente BLOQUEA el cutover.

    Es el sentido de REV-04: si la segunda raíz queda fuera del inventario, su
    trabajo pendiente nunca se ve y el corte avanza sobre un journal vivo.
    """
    from sky_claw.app.core.cutover_admission import evaluar_admision

    actual = tmp_path / "actual"
    actual.mkdir()
    _journal_con_transaccion(actual / ".skyclaw_backups", commit=False)
    historica = tmp_path / "historico" / ".skyclaw_backups"
    _journal_con_transaccion(historica, commit=True)

    solo_cwd = evaluar_admision((actual / ".skyclaw_backups",))
    con_declarada = evaluar_admision((actual / ".skyclaw_backups", historica))

    assert solo_cwd.admissible is False, "la raíz del cwd tiene TX pendiente"
    assert con_declarada.admissible is False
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
