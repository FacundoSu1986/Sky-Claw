"""REV-02 / Paquete D R2 — F05: Credential Vault.

Contrato (mandato D R2 §6: *Credential Vault*). Tres exigencias:

1. Mantener la exclusión ANTES del ``connect`` (ya estaba, D-R1-03; no se toca).
2. Corregir el fallo de salida de ``async_bootstrap_lock`` en
   ``_create_connection``: *"hoy puede abandonar una conexión local que nunca
   llega al pool"*.
3. Eliminar el DDL redundante y no coordinado de ``initialize()`` *"o
   reemplazarlo por una verificación verdaderamente de sólo lectura"*, con la
   prohibición explícita: *"No considerar CREATE TABLE IF NOT EXISTS equivalente
   a una consulta de verificación."*

Ésta era la última pieza del defecto dominante del repo —*arreglar un hermano y
no al otro*—: el DDL quedó duplicado en el pool (coordinado) y en
``initialize()`` (sin coordinar).
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import functools
import inspect
import pathlib
import sqlite3
import textwrap
import threading
import time
from typing import Any

import aiosqlite
import pytest

from sky_claw.app.security import credential_vault as vault_mod
from sky_claw.app.security.credential_vault import CredentialVault, VaultStorageError

_CLAVE = b"clave-de-prueba-rev02-f05"


@pytest.fixture(autouse=True)
def _acl_neutralizado(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neutraliza el endurecimiento de ACL: NO es parte del contrato de F05.

    Cuando se escribió F05, ``restrict_to_owner`` fallaba en el host del
    paquete con un error PREEXISTENTE de ``file_permissions._get_current_logon_sid``
    (``re.search`` sobre ``result.stdout is None``: ``whoami /groups`` en cp850
    decodificado como UTF-8 estricto bajo ``PYTHONUTF8=1``). Ese defecto ya está
    corregido y anclado en ``tests/test_file_permissions_decodificacion_consola.py``.

    La neutralización se conserva por su motivo de fondo: el ACL no es parte del
    contrato de F05, y un fallo de ACL contaminaría los seis tests y haría
    imposible saber si miden lo que dicen medir. La cobertura del ACL vive en las
    suites de ``file_permissions``.
    """
    from sky_claw.app.security import file_permissions

    monkeypatch.setattr(file_permissions, "restrict_to_owner", lambda _p: None)
    monkeypatch.setattr(vault_mod, "restrict_to_owner", lambda _p: None)


def _sentencias_sql(arbol: ast.AST) -> list[str]:
    """Literales de string del AST que parecen SQL, excluyendo docstrings.

    Un docstring es un ``ast.Expr`` cuyo valor es un ``Constant`` de tipo ``str``
    en la PRIMERA posición del cuerpo. Se excluye explícitamente porque la
    doctrina del repo es que el texto que explica el contrato no puede hacer
    fallar ni pasar un ancla.
    """
    docstrings: set[int] = set()
    for nodo in ast.walk(arbol):
        cuerpo = getattr(nodo, "body", None)
        if not isinstance(cuerpo, list) or not cuerpo:
            continue
        primero = cuerpo[0]
        if (
            isinstance(primero, ast.Expr)
            and isinstance(primero.value, ast.Constant)
            and isinstance(primero.value.value, str)
        ):
            docstrings.add(id(primero.value))
    return [
        nodo.value
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str) and id(nodo) not in docstrings
    ]


def _cuerpo_sin_docstring(funcion: ast.AST) -> ast.AST:
    """Devuelve la función con su docstring eliminado."""
    cuerpo = list(getattr(funcion, "body", []))
    if (
        cuerpo
        and isinstance(cuerpo[0], ast.Expr)
        and isinstance(cuerpo[0].value, ast.Constant)
        and isinstance(cuerpo[0].value.value, str)
    ):
        funcion.body = cuerpo[1:] or [ast.Pass()]
    return funcion


@contextlib.asynccontextmanager
async def _boveda(db: pathlib.Path):
    """Bóveda inicializada y SIEMPRE cerrada, con salt en ``tmp_path``.

    El ``close()`` no es cortesía: ``_SQLitePool`` mantiene un hilo worker por
    conexión (``aiosqlite`` lo crea por ``Connection``) y el guard non-daemon de
    la suite aborta la sesión entera si queda uno vivo. Un helper que no cierra
    convierte cada test en una fuga de hilo y el veredicto del último test en el
    de todos.
    """
    if not db.parent.exists():
        db.parent.mkdir(parents=True, exist_ok=True)
    boveda = CredentialVault(db_path=str(db), master_key=_CLAVE, salt_dir=db.parent.resolve())
    try:
        await boveda.initialize()
        yield boveda
    finally:
        with contextlib.suppress(BaseException):
            await boveda.close()


# ---------------------------------------------------------------------------
# F05-1 — el fallo del ``__aexit__`` no abandona la conexión
# ---------------------------------------------------------------------------


async def test_f05_1_fallo_de_salida_del_lock_no_abandona_la_conexion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si ``__aexit__`` del bootstrap levanta, la conexión local se CIERRA.

    La versión anterior tenía ``return conn`` FUERA del ``async with``. Si
    ``__aexit__`` fallaba al liberar el byte-lock, la excepción salía sin cerrar
    ``conn``: la conexión quedaba abierta, jamás llegaba al pool y por lo tanto
    nadie la podía reclamar después. Un descriptor filtrado por reintento; en
    Windows, además, un handle que impide borrar el archivo.

    El ``try`` interno del cuerpo no cubre esto: corre ANTES de ``__aexit__``.
    """
    db = tmp_path / "f05_salida.db"
    abiertas: list[aiosqlite.Connection] = []
    cerradas: list[int] = []
    original_connect = aiosqlite.connect
    original_close = aiosqlite.Connection.close
    original_lock = vault_mod.async_bootstrap_lock

    async def connect_observado(*args: Any, **kwargs: Any) -> Any:
        conn = await original_connect(*args, **kwargs)
        abiertas.append(conn)
        return conn

    async def close_observado(conn_self: Any) -> Any:
        cerradas.append(id(conn_self))
        return await original_close(conn_self)

    def lock_que_falla_al_salir(destination: Any, *, timeout: float) -> Any:
        contexto = original_lock(destination, timeout=timeout)

        class _SalidaRota:
            async def __aenter__(self) -> dict:
                return await contexto.__aenter__()

            async def __aexit__(self, *exc: Any) -> Any:
                # Se libera de verdad el lock para no dejar el archivo tomado en
                # el resto de la suite, y DESPUÉS se simula el fallo de salida.
                await contexto.__aexit__(*exc)
                raise OSError("fallo inyectado al liberar la exclusión de bootstrap")

        return _SalidaRota()

    monkeypatch.setattr(aiosqlite, "connect", connect_observado)
    monkeypatch.setattr(aiosqlite.Connection, "close", close_observado)
    monkeypatch.setattr(vault_mod, "async_bootstrap_lock", lock_que_falla_al_salir)

    pool = vault_mod._SQLitePool(str(db), max_size=1)
    try:
        with pytest.raises(BaseException) as info:
            await pool._create_connection()
    finally:
        monkeypatch.setattr(aiosqlite, "connect", original_connect)
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        monkeypatch.setattr(vault_mod, "async_bootstrap_lock", original_lock)

    assert "fallo inyectado al liberar la exclusión" in str(info.value) or isinstance(info.value, OSError), (
        f"el error de la exclusión no llegó al llamador: {info.value!r}"
    )

    assert abiertas, "el test no abrió ninguna conexión: no mide nada"
    huerfanas = [c for c in abiertas if id(c) not in cerradas]
    assert not huerfanas, (
        f"{len(huerfanas)} de {len(abiertas)} conexiones quedaron ABIERTAS: nunca llegaron al "
        "pool, así que ni shutdown ni close() las pueden reclamar. Descriptor filtrado."
    )


# ---------------------------------------------------------------------------
# F05-2 — initialize() NO emite DDL
# ---------------------------------------------------------------------------


async def test_f05_2_initialize_no_emite_ddl(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``initialize()`` no puede emitir ``CREATE TABLE``: la creación tiene un dueño.

    ``_create_connection`` crea el schema DENTRO de la exclusión y commitea. Si
    ``initialize()`` repite la creación sobre una conexión del pool, queda un
    segundo emisor del mismo DDL fuera de la coordinación — y un
    ``CREATE TABLE IF NOT EXISTS`` exitoso NO distingue "ya estaba" de "lo acabo
    de crear", así que un bootstrap fallido queda enmascarado como éxito.
    """
    db = tmp_path / "f05_ddl.db"
    async with _boveda(db) as boveda:
        sql_visto: list[str] = []
        original_execute = aiosqlite.Connection._execute

        async def execute_espia(conn_self: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
            sql = args[0] if args and isinstance(args[0], str) else ""
            sql_visto.append(sql)
            return await original_execute(conn_self, fn, *args, **kwargs)

        # Se espía SÓLO la segunda llamada. La primera (dentro de ``_boveda``)
        # es la que crea el schema por el camino productivo y sí emite DDL: es
        # el dueño legítimo. Mezclarlas haría que la aserción midiera la
        # creación correcta en vez de la duplicación que se quiere atajar.
        monkeypatch.setattr(aiosqlite.Connection, "_execute", execute_espia)
        try:
            await boveda.initialize()
        finally:
            monkeypatch.setattr(aiosqlite.Connection, "_execute", original_execute)

    escrituras = [s for s in sql_visto if "CREATE" in s.upper() or "INSERT" in s.upper()]
    assert not escrituras, (
        "initialize() volvió a emitir DDL/DML: la creación del schema tiene un único "
        f"dueño (_create_connection, dentro de la exclusión). Visto: {escrituras}"
    )
    assert sql_visto, (
        "no se observó NINGUNA sentencia en la segunda llamada a initialize(): el espía "
        "no estaba instalado cuando se ejecutó y la aserción de arriba sería vacua"
    )


# ---------------------------------------------------------------------------
# F05-3 — la verificación falla cerrado si el schema falta
# ---------------------------------------------------------------------------


async def test_f05_3_verificacion_falla_cerrado_sin_schema(
    tmp_path: pathlib.Path,
) -> None:
    """Sin tabla, ``initialize()`` levanta ``VaultStorageError`` — no la crea.

    Control negativo de F05-2: si la verificación se limitara a "no emitir DDL"
    podría ser un no-op que siempre pasa. Tiene que DISTINGUIR. Un ``CREATE IF
    NOT EXISTS`` nunca distinguiría: devuelve éxito en los dos casos.
    """
    db = tmp_path / "f05_sin_schema.db"
    boveda = CredentialVault(db_path=str(db), master_key=_CLAVE, salt_dir=db.parent.resolve())
    try:
        # 1) Se crea el schema por el camino productivo (exclusión incluida).
        await boveda.initialize()
        # 2) Se destruye usando una conexión PRESTADA del propio pool: así se
        #    conserva el modelo de concurrencia y no se abre un segundo
        #    descriptor sobre el archivo (que en Windows puede bloquear).
        async with boveda._pool.acquire() as conn:
            await conn.execute("DROP TABLE IF EXISTS sky_vault")
            await conn.commit()
        # 3) La verificación tiene que DISTINGUIR, no recrear.
        with pytest.raises(VaultStorageError) as info:
            await boveda.initialize()
        assert "schema" in str(info.value).lower(), f"mensaje poco informativo: {info.value}"
        # 4) Y el fallo no puede haber sido "en silencio exitoso": la tabla sigue
        #    sin existir. Un CREATE IF NOT EXISTS la habría repuesto.
        async with (
            boveda._pool.acquire() as conn,
            conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sky_vault'") as cursor,
        ):
            assert await cursor.fetchone() is None, (
                "initialize() recreó la tabla en vez de fallar cerrado: CREATE IF NOT EXISTS no verifica, crea"
            )
    finally:
        with contextlib.suppress(BaseException):
            await boveda.close()


# ---------------------------------------------------------------------------
# F05-6 — ancla: la verificación es de SOLO LECTURA
# ---------------------------------------------------------------------------


def test_f05_6_ancla_initialize_no_emite_sql_de_escritura() -> None:
    """Ancla AST: ``initialize`` no llama a ``_asegurar_schema_vault`` ni emite DDL.

    Reversión que ataja: volver a poner ``await _asegurar_schema_vault(conn)``
    dentro de ``initialize``. Los tests dinámicos lo detectan (F05-2), pero el
    ancla lo congela también para quien edite sin correr la suite.
    """
    # ``dedent``: ``getsource`` de un MÉTODO devuelve el bloque con su sangría y
    # ``ast.parse`` la rechaza con IndentationError.
    arbol = ast.parse(textwrap.dedent(inspect.getsource(CredentialVault.initialize)))
    llamados = {
        nodo.func.id for nodo in ast.walk(arbol) if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name)
    }
    assert "_asegurar_schema_vault" not in llamados, (
        "initialize() volvió a crear el schema: la creación tiene un dueño (_create_connection) "
        "y CREATE TABLE IF NOT EXISTS no es una verificación"
    )
    assert "_verificar_schema_vault" in llamados, "initialize() dejó de verificar el schema de forma explícita"
    # Se buscan SENTENCIAS SQL REALES, no texto: ni el docstring ni los
    # comentarios pueden gobernar esta asercion. Un docstring que NOMBRA la
    # prohibicion (como el de initialize) reportaba el comentario como defecto.
    sentencias = _sentencias_sql(arbol)
    ddl = [s for s in sentencias if "CREATE TABLE" in s.upper()]
    assert not ddl, f"initialize() contiene DDL de creacion: {ddl}"


def test_f05_7_ancla_asegurar_schema_tiene_un_solo_llamador_productivo() -> None:
    """Ancla: ``_asegurar_schema_vault`` se llama desde UN solo sitio productivo.

    Es el contrato del "dueño único" expresado como inventario. Si aparece un
    segundo llamador, el DDL volvió a tener dos emisores y la exclusión ya no
    cubre todos los caminos.
    """
    fuente = pathlib.Path(vault_mod.__file__).read_text(encoding="utf-8")
    arbol = ast.parse(fuente)
    portadores: list[str] = []
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for sub in ast.walk(nodo):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "_asegurar_schema_vault":
                portadores.append(nodo.name)
    assert portadores == ["_create_connection"], (
        f"_asegurar_schema_vault se llama desde {portadores}: la creación del schema tiene "
        "que tener UN dueño (dentro de la exclusión), no dos"
    )


def test_f05_8_ancla_la_verificacion_no_escribe() -> None:
    """La verificación consulta ``sqlite_master`` y no contiene DDL ni DML.

    Es la prohibición del mandato en forma ejecutable: *"No considerar CREATE
    TABLE IF NOT EXISTS equivalente a una consulta de verificación."*
    """
    arbol = ast.parse(textwrap.dedent(inspect.getsource(vault_mod._verificar_schema_vault)))
    sentencias = _sentencias_sql(arbol)
    assert any("sqlite_master" in s for s in sentencias), "la verificación no consulta el catálogo del motor"
    for prohibido in ("CREATE TABLE", "INSERT INTO", "ALTER TABLE", "DROP TABLE"):
        infractoras = [s for s in sentencias if prohibido in s.upper()]
        assert not infractoras, f"la verificación contiene '{prohibido}': no es de sólo lectura. {infractoras}"


# ===========================================================================
# F02 (D R3) — UN SOLO DUEÑO DEL CIERRE EN ``_create_connection``
# ===========================================================================
#
# DEFECTO MEDIDO POR LA AUDITORÍA INDEPENDIENTE: inyectó un fallo de WAL y
# observó EXACTAMENTE DOS llamadas a ``close()`` sobre la misma conexión.
#
# La causa era estructural: había un ``except`` interno al cuerpo del
# ``async with`` (que cerraba) y otro exterior que envolvía la salida del lock
# (que cerraba OTRA VEZ, porque ``conn is not None``). Todo fallo de WAL o de
# DDL pasaba por los dos.
#
# Un segundo ``close()`` sobre una conexión ya cerrada NO es un no-op:
# ``aiosqlite`` levanta ``ValueError: Connection closed``, y el ``except`` que lo
# envolvía lo registraba como "el cierre también falló" — diagnóstico FALSO,
# porque el cierre no había fallado: ya había ocurrido.
#
# La doctrina que gobierna estos tests
# ====================================
# "No equipares «se llamó a close» con «se confirmó el cierre»." Por eso cada
# test distingue tres cosas distintas: cuántos ``close()`` se INTENTARON, si el
# cierre se CONFIRMÓ, y qué se hace cuando NO se confirma (retener el ownership,
# no abandonarlo).


def _contar_cierres(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Cuenta intentos de ``close()`` por identidad de conexión."""
    original = aiosqlite.Connection.close
    intentos: list[int] = []

    async def _close_contado(conn_self: Any) -> Any:
        intentos.append(id(conn_self))
        return await original(conn_self)

    monkeypatch.setattr(aiosqlite.Connection, "close", _close_contado)
    return intentos


def _pool(db: pathlib.Path) -> Any:
    from sky_claw.app.security.credential_vault import _SQLitePool

    return _SQLitePool(str(db))


async def test_f02_1_fallo_de_wal_cierra_una_sola_vez_y_preserva_el_error(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fallo durante WAL: UN cierre, y el error que llega es el del WAL.

    Es el escenario exacto que la auditoría midió con dos ``close()``.
    """
    db = tmp_path / "f02_1.db"
    pool = _pool(db)
    intentos = _contar_cierres(monkeypatch)

    def _wal_que_falla(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: WAL")

    monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_que_falla)

    try:
        with pytest.raises(sqlite3.OperationalError, match="fallo inyectado: WAL"):
            await pool._create_connection()
        assert len(intentos) == 1, (
            f"se intentó cerrar {len(intentos)} veces la MISMA conexión; el contrato "
            "es un único dueño del cierre (la auditoría midió dos)"
        )
    finally:
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_2_fallo_de_ddl_cierra_una_sola_vez_y_preserva_el_error(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fallo durante DDL: UN cierre, y el error que llega es el del DDL."""
    db = tmp_path / "f02_2.db"
    pool = _pool(db)
    intentos = _contar_cierres(monkeypatch)

    async def _ddl_que_falla(_conn: Any) -> None:
        raise sqlite3.OperationalError("fallo inyectado: DDL")

    monkeypatch.setattr(vault_mod, "_asegurar_schema_vault", _ddl_que_falla)

    try:
        with pytest.raises(sqlite3.OperationalError, match="fallo inyectado: DDL"):
            await pool._create_connection()
        assert len(intentos) == 1, f"se intentó cerrar {len(intentos)} veces la MISMA conexión"
    finally:
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_3_fallo_al_salir_del_bootstrap_cierra_una_sola_vez(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fallo en el ``__aexit__`` del lock: también UN solo cierre.

    Este es el camino que el ``except`` INTERNO no cubría y que obligaba a tener
    un segundo cierre. Ahora hay uno solo que envuelve al ``async with`` completo.
    """
    db = tmp_path / "f02_3.db"
    pool = _pool(db)
    intentos = _contar_cierres(monkeypatch)
    original_lock = vault_mod.async_bootstrap_lock

    @contextlib.asynccontextmanager
    async def _lock_que_falla_al_salir(*args: Any, **kwargs: Any) -> Any:
        async with original_lock(*args, **kwargs):
            yield
        raise sqlite3.OperationalError("fallo inyectado: salida del lock")

    monkeypatch.setattr(vault_mod, "async_bootstrap_lock", _lock_que_falla_al_salir)

    try:
        with pytest.raises(sqlite3.OperationalError, match="fallo inyectado: salida del lock"):
            await pool._create_connection()
        assert len(intentos) == 1, f"se intentó cerrar {len(intentos)} veces la MISMA conexión"
    finally:
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_4_cancelacion_durante_la_apertura_no_publica_conexion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelación durante WAL: no se publica conexión y el cierre se completa.

    Se retiene la conversión WAL con una compuerta y se cancela el llamador. El
    contrato es doble: la conexión no se entrega, y su worker non-daemon no queda
    vivo (por eso el cierre es blindado).
    """
    db = tmp_path / "f02_4.db"
    pool = _pool(db)
    intentos = _contar_cierres(monkeypatch)
    entrado = asyncio.Event()
    liberar = asyncio.Event()

    async def _wal_retenido(*_args: Any, **_kwargs: Any) -> None:
        entrado.set()
        await liberar.wait()

    monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_retenido)

    try:
        tarea = asyncio.create_task(pool._create_connection())
        await asyncio.wait_for(entrado.wait(), timeout=20.0)
        tarea.cancel()
        liberar.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(tarea, timeout=20.0)

        assert len(intentos) >= 1, "no se intentó cerrar la conexión de la apertura cancelada"
        assert pool._pool.empty(), "se publicó una conexión en el pool tras una apertura cancelada"
    finally:
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_5_cancelacion_repetida_durante_el_cierre_no_abandona_la_finalizacion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dos ``cancel()``: el cierre se completa igual (blindado) y no queda worker.

    ``asyncio.shield`` absorbe sólo la primera cancelación; el primitivo
    compartido insiste hasta que el cierre termina.
    """
    db = tmp_path / "f02_5.db"
    pool = _pool(db)
    original_close = aiosqlite.Connection.close
    entrado = asyncio.Event()
    liberar = asyncio.Event()

    async def _close_retenido(conn_self: Any) -> Any:
        entrado.set()
        await liberar.wait()
        return await original_close(conn_self)

    async def _wal_retenido(*_args: Any, **_kwargs: Any) -> None:
        raise sqlite3.OperationalError("fallo inyectado: WAL")

    monkeypatch.setattr(aiosqlite.Connection, "close", _close_retenido)
    monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_retenido)

    try:
        tarea = asyncio.create_task(pool._create_connection())
        await asyncio.wait_for(entrado.wait(), timeout=20.0)
        tarea.cancel()
        await asyncio.sleep(0)
        tarea.cancel()
        liberar.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(tarea, timeout=20.0)
        assert pool._pool.empty()
        assert not pool._aperturas_sin_confirmar, (
            "el cierre se completó pero la conexión quedó retenida como no confirmada"
        )
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_6_cierre_confirmado_no_se_duplica(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cierre CONFIRMADO: exactamente un intento, y la conexión no se retiene.

    Es la aserción que distingue "un solo dueño" de "cerró y además reintentó".
    """
    db = tmp_path / "f02_6.db"
    pool = _pool(db)
    intentos = _contar_cierres(monkeypatch)

    def _wal_que_falla(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: WAL")

    monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_que_falla)

    try:
        with pytest.raises(sqlite3.OperationalError):
            await pool._create_connection()
        assert len(intentos) == 1, f"cierre duplicado: {len(intentos)} intentos"
        assert not pool._aperturas_sin_confirmar, "el cierre se confirmó y aun así la conexión quedó retenida"
    finally:
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_7_cierre_no_confirmado_no_abandona_el_ownership(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cierre NO confirmado: se retiene y ``close()`` del pool lo reintenta.

    Abandonar la conexión sería peor que el defecto original: nunca llegó al
    pool, así que ningún drain la vería — fd vivo y worker non-daemon vivo.
    """
    db = tmp_path / "f02_7.db"
    pool = _pool(db)
    original_close = aiosqlite.Connection.close
    fallos_restantes = {"n": 1}

    async def _close_que_falla_una_vez(conn_self: Any) -> Any:
        if fallos_restantes["n"] > 0:
            fallos_restantes["n"] -= 1
            raise sqlite3.OperationalError("fallo inyectado: close")
        return await original_close(conn_self)

    def _wal_que_falla(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: WAL")

    monkeypatch.setattr(aiosqlite.Connection, "close", _close_que_falla_una_vez)
    monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_que_falla)

    try:
        with pytest.raises(sqlite3.OperationalError, match="fallo inyectado: WAL"):
            await pool._create_connection()
        assert len(pool._aperturas_sin_confirmar) == 1, "el cierre NO se confirmó y la conexión se abandonó igual"

        # El reintento de close() la recupera: el ownership retenido sirve.
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        await pool.close()
        assert not pool._aperturas_sin_confirmar, "close() del pool no reintentó el cierre de la conexión retenida"
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_8_error_primario_no_se_reemplaza_por_el_del_cierre(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El error del cierre es diagnóstico: gobierna el error primario."""
    db = tmp_path / "f02_8.db"
    pool = _pool(db)
    original_close = aiosqlite.Connection.close

    async def _close_que_falla(_conn_self: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: close")

    def _wal_que_falla(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: WAL primario")

    monkeypatch.setattr(aiosqlite.Connection, "close", _close_que_falla)
    monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_que_falla)

    try:
        with pytest.raises(sqlite3.OperationalError) as capturada:
            await pool._create_connection()
        assert "WAL primario" in str(capturada.value), f"el error del cierre reemplazó al primario: {capturada.value!r}"
        assert len(pool._aperturas_sin_confirmar) == 1, "el cierre no se confirmó y la conexión no quedó retenida"
    finally:
        # El cierre falla a propósito durante el escenario; para no dejar el
        # worker non-daemon vivo hay que permitir que el reintento funcione.
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_9_ninguna_conexion_utilizable_tras_inicializacion_fallida(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tras una apertura fallida, la bóveda no entrega conexiones usables."""
    db = tmp_path / "f02_9.db"

    def _wal_que_falla(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: WAL")

    monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_que_falla)
    boveda = CredentialVault(db_path=str(db), master_key=_CLAVE, salt_dir=db.parent.resolve())
    try:
        # Se espera el error TIPADO que produce ``initialize()``: el fallo de WAL
        # es un ``aiosqlite.Error`` (``sqlite3.Error``), y ``initialize`` lo
        # traduce a ``VaultStorageError``. Restringirlo no deja escapar nada que
        # el contrato deba observar.
        with pytest.raises(VaultStorageError):
            await boveda.initialize()
        assert boveda._pool._pool.empty(), "el pool publicó una conexión tras un fallo de apertura"
    finally:
        with contextlib.suppress(BaseException):
            await boveda.close()


async def test_f02_10_ningun_worker_non_daemon_abandonado(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un fallo de apertura no deja hilos worker vivos.

    ``aiosqlite`` crea un ``Thread`` por conexión y lo hereda NON-daemon del
    hilo que lo crea. Un worker abandonado impide que el proceso termine, así que
    "se llamó a close" no basta: hay que verificar que no quedó ninguno.
    """
    db = tmp_path / "f02_10.db"
    pool = _pool(db)

    antes = {t.ident for t in threading.enumerate() if not t.daemon}

    def _wal_que_falla(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: WAL")

    monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_que_falla)
    try:
        with pytest.raises(sqlite3.OperationalError):
            await pool._create_connection()
        await pool.close()
        # Dar tiempo acotado a que el worker termine su sentinel de parada.
        for _ in range(200):
            vivos = {t.ident for t in threading.enumerate() if not t.daemon} - antes
            if not vivos:
                break
            await asyncio.sleep(0.01)
        vivos = {t.ident for t in threading.enumerate() if not t.daemon} - antes
        assert not vivos, f"quedaron {len(vivos)} worker(s) non-daemon abandonados: {vivos}"
    finally:
        with contextlib.suppress(BaseException):
            await pool.close()


# ===========================================================================
# F02 (D R4) — EL RETORNO PREMATURO DE ``_SQLitePool.close()``
# ===========================================================================
#
# DEFECTO MEDIDO POR LA AUDITORÍA DEL PAQUETE D R3
# ================================================
# ``close()`` marca ``_closed = True`` ANTES de reclamar las conexiones
# retenidas en ``_aperturas_sin_confirmar``. Si el cierre de una de ellas vuelve
# a fallar, el método retorna NORMALMENTE. Como ``_closed`` ya está en ``True``,
# el guard de la entrada hace que TODO ``close()`` posterior retorne de
# inmediato: la conexión queda viva para siempre y el contador de intentos no
# vuelve a subir. La auditoría lo midió así:
#
#     close #1  → retorna normal · conexión VIVA · intentos=1
#     (se elimina la causa del fallo)
#     close #2  → retorna normal · conexión VIVA · intentos=1
#
# LA CAUSA
# ========
# ``_closed`` está conflando dos hechos distintos: "el pool no admite nuevas
# adquisiciones" (irreversible, y correcto fijarlo al principio) y "el shutdown
# terminó" (depende de que TODO cierre se haya confirmado). Mientras ambos
# hechos compartan un solo booleano, el segundo no se puede consultar: el guard
# de entrada no distingue "ya drenado" de "retorné con conexiones retenidas".
#
# Los ocho contratos del mandato §1 se reparten así:
#
#   1. El primer intento NO confirma el cierre ⇒ se conserva el ownership.
#   2. ``close()`` no puede informar éxito completo con cierres sin confirmar.
#   3. Un ``close()`` posterior PUEDE recuperarlas, aunque el pool esté cerrado.
#   4. No se reabre el pool a adquisiciones durante el shutdown.
#   5. No se duplican los cierres ya confirmados.
#   6. Se preserva la cancelación externa observada durante el cierre.
#   7. Recuperación efectiva y sin workers non-daemon tras resolver el fallo.
#   8. Sin acumulación ilimitada de retenidas por nuevos préstamos.
#
# La política NO se rediseña: ``cerrar_conexion(conn, shielded=True)`` y su
# ``_CloseOutcome`` son los mismos que ya usa ``_finalizar_apertura_fallida``.
# Lo único nuevo es que la decisión de "¿queda algo sin confirmar?" se guarda.


# Los tests F02 de D R4 se numeran ``f02_r4_*`` para que ``-k f02_1`` (que es
# como se invocan los de D R3) no arrastre a los nuevos por prefijo: un filtro
# que selecciona tests de más hace ilegible el resultado de una ronda posterior.
# La primera versión de esta ronda usaba ``f02_11``.., y ``-k f02_1`` ya
# seleccionaba ``f02_11``..``f02_19`` además de ``f02_1``.


def _pool_y_cierre_retenido(db: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, int], list[int]]:
    """Pool con UNA conexión retenida cuyo ``close()`` falla bajo demanda.

    Devuelve el pool, el interruptor del fallo y la lista de intentos.

    Se usa un contador de fallos restantes en vez de un booleano fijo porque el
    escenario del auditor necesita DOS fases: fallar en el primer ``close()`` y
    NO fallar en el segundo. Con un doble que falla siempre, la segunda llamada
    no podría distinguir "no reintentó" de "reintentó y volvió a fallar" —y esa
    distinción es justamente el defecto.

    El doble falla SIEMPRE mientras el interruptor esté en ``True``, y el test
    lo apaga explícitamente cuando quiere que el cierre se confirme. No se usa un
    contador de "fallos restantes" que se agota: ``_create_connection`` ya
    consume un cierre fallido durante la apertura, y un contador con el valor
    equivocado (por ejemplo 2, para cubrir ese consumo) hace que el reintento de
    ``close()`` TAMBIÉN falle... o, peor, que el test crea que el escape ocurrió
    cuando en realidad el cierre se confirmó. Un interruptor explícito no tiene
    esa ambigüedad: el test dice exactamente cuándo el fallo deja de existir,
    que es el paso "se elimina la causa" del escenario del auditor.

    Se restaura ``aiosqlite.Connection.close`` antes del teardown en todos los
    caminos: el doble deja la conexión viva a propósito, así que si la
    restauración dependiera del ``finally`` del test, un fallo de aserción
    dejaría el worker non-daemon vivo y abortaría la suite entera con exit 3.

    El doble se instala por CLASE y no por instancia: ``conn.close()`` se ve a
    sí misma como una instancia que tiene ``close`` en su ``__dict__``, así que
    un ``setattr`` sobre la instancia no intercepta esa llamada.
    """
    pool = _pool(db)
    interruptor = {"fallar": True}
    intentos: list[int] = []
    original_close = aiosqlite.Connection.close

    async def _close_condicionado(conn_self: Any) -> Any:
        intentos.append(id(conn_self))
        if interruptor["fallar"]:
            raise sqlite3.OperationalError("fallo inyectado: close retenido")
        resultado = await original_close(conn_self)
        conn_self._cierre_confirmado_r4 = True
        return resultado

    def _wal_que_falla(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: WAL")

    monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_que_falla)
    monkeypatch.setattr(aiosqlite.Connection, "close", _close_condicionado)
    return pool, interruptor, intentos


async def _generar_conexion_retenida(pool: Any) -> Any:
    """Deja UNA conexión en ``_aperturas_sin_confirmar`` y la devuelve.

    Usa ``_create_connection`` directo, y eso es correcto ACÁ: ``_create_connection``
    es el productor y su llamador productivo es ``acquire``; el fallo de apertura
    ocurre dentro de ``_create_connection`` y la retención se decide ahí. Lo que
    NO se puede es llamarlo directo y luego esperar que ``close()`` la vea como
    parte del pool: nunca entró al pool. Por eso los tests que miden el drenaje
    construyen el escenario con ``acquire``.

    ``pool`` se parametriza por tipo en vez de importar ``_SQLitePool``: el test
    no necesita construir el pool, sólo observarlo, y así el helper no agrega un
    segundo punto de acoplamiento al módulo que se está midiendo.
    """
    with pytest.raises(sqlite3.OperationalError, match="fallo inyectado: WAL"):
        await pool._create_connection()
    retenidas = list(pool._aperturas_sin_confirmar)
    assert len(retenidas) == 1, (
        f"el escenario no dejó exactamente una conexión retenida ({len(retenidas)}): "
        "el test no estaría midiendo el defecto del retorno prematuro"
    )
    return retenidas[0]


async def _generar_conexion_retenida_por_acquire(pool: Any) -> Any:
    """Igual que ``_generar_conexion_retenida`` pero por el camino PRODUCTIVO.

    La retención se produce dentro de ``acquire``: es ahí donde
    ``_create_connection`` falla y donde el pool decide el ownership. Un test
    que llame a ``_create_connection`` por su cuenta mide una conexión que el
    pool no conoce —válida para F02 (D R3), inválida para lo que se mide acá.
    """
    with pytest.raises(sqlite3.OperationalError, match="fallo inyectado: WAL"):
        async with pool.acquire():
            pass
    retenidas = list(pool._aperturas_sin_confirmar)
    assert len(retenidas) == 1, f"el acquire fallido no dejó exactamente una conexión retenida ({len(retenidas)})"
    return retenidas[0]


def _esta_cerrada(conn: aiosqlite.Connection) -> bool:
    """¿Se CONFIRMÓ el cierre de esta conexión? Se mide contra el doble.

    Medido sobre ``aiosqlite`` 0.22.1, ``Connection.close()`` hace
    ``self._connection = None`` en un ``finally`` que corre SIEMPRE, incluso
    cuando el cierre físico falló. ``_running`` tampoco sirve: se pone en
    ``False`` recién en ``stop()``, que va DESPUÉS del cierre. Y sondear el
    descriptor crudo con un ``SELECT 1`` no es opción: sobre un handle ya
    cerrado la llamada bloquea el proceso de test —se midió— en lugar de
    levantar.

    La fuente de verdad es el contador de intentos del doble: ``_contar_cierres``
    y ``_pool_y_cierre_retenido`` registran cada ``close()`` que se intentó y
    cada uno que se dejó pasar al cierre real. Una conexión sólo está cerrada de
    verdad si hubo un intento que llegó al ``close`` original.
    """
    return bool(getattr(conn, "_cierre_confirmado_r4", False))


def _marcar_confirmacion_en_el_doble(conn_self: Any, original_close: Any) -> Any:
    """Envuelve el cierre real para dejar constancia de que SÍ se completó."""
    resultado = original_close(conn_self)
    conn_self._cierre_confirmado_r4 = True
    return resultado


async def test_f02_r4_01_close_no_confirma_exito_con_cierres_pendientes(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 1 y 5: el primer ``close()`` no miente y conserva el ownership.

    El cierre de la conexión retenida vuelve a fallar. El pool NO puede
    informar un shutdown completo —no cerró nada de lo que quedaba— y tampoco
    puede soltar el ownership: abandonarla es peor que el defecto, porque la
    conexión nunca llegó al pool y ningún drain la vería.
    """
    db = tmp_path / "f02_r4_01.db"
    pool, interruptor, intentos = _pool_y_cierre_retenido(db, monkeypatch)
    original_close = aiosqlite.Connection.close
    try:
        conn = await _generar_conexion_retenida(pool)
        retenida = id(conn)

        await pool.close()

        assert retenida in intentos, "close() del pool no llegó a intentar el cierre de la conexión retenida"
        assert pool._aperturas_sin_confirmar, (
            "close() informó un shutdown completo habiendo un cierre NO confirmado: "
            "la conexión se abandonó y queda un fd vivo"
        )
        assert not _esta_cerrada(conn), "el escenario es inconsistente: el cierre sí se confirmó"
        assert pool.shutdown_completo is False, (
            "close() no dejó constancia de que el shutdown NO se completó: un llamador "
            "posterior (o el teardown) no tiene forma de saberlo"
        )
        # Dos intentos: el de la apertura fallida y el del reintento de close().
        # El orden importa — se cuenta lo que el doble VIO, no lo que se supone.
        assert intentos.count(retenida) == 2, (
            f"intentos sobre la retenida: {intentos.count(retenida)} "
            "(se esperan 2: apertura fallida + reintento de close)"
        )
    finally:
        # El veredicto se asienta en las aserciones de arriba; a partir de acá
        # sólo importa no dejar un worker non-daemon vivo. El doble de fallo se
        # APAGA (no sólo se restaura la clase): ``_pool_y_cierre_retenido``
        # instaló un ``close`` que consulta ese interruptor, y restaurar la clase
        # no lo neutraliza. Sin apagarlo, el teardown vuelve a fallar, la
        # conexión queda retenida y su ``Thread`` non-daemon aborta la sesión
        # con exit 3 — que es exactamente lo que el guard está para detectar.
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        interruptor["fallar"] = False
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_r4_02_close_posterior_recupera_la_conexion_retenida(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EL DEFECTO DEL AUDITOR, literal: el segundo ``close()`` tiene que reintentar.

    Reproduce la secuencia medida sobre D R3:
    ``close #1`` retorna normal con la conexión viva e intentos=1; se elimina la
    causa del fallo; ``close #2`` retorna normal con la conexión viva e
    intentos=1. Sobre D R3 el guard de ``_closed`` hace que la segunda llamada
    sea un no-op. El contrato 3 exige que reclamar las retenidas siga siendo
    posible aunque el pool esté cerrado a nuevas adquisiciones.

    Ojo con el contador de intentos exacto: el fallo de WAL inyectado hace que
    ``_create_connection`` llame a ``close()`` una vez, y esa llamada es la que
    el doble hace fallar. El primer ``close()`` del pool agrega la segunda —la
    que vuelve a fallar— y el segundo ``close()`` la tercera, que sí confirma.
    """
    db = tmp_path / "f02_r4_02.db"
    pool, interruptor, intentos = _pool_y_cierre_retenido(db, monkeypatch)
    original_close = aiosqlite.Connection.close
    try:
        conn = await _generar_conexion_retenida(pool)
        retenida = id(conn)
        assert intentos.count(retenida) == 1, "el fallo inyectado no ocurrió en la apertura"

        await pool.close()
        assert intentos.count(retenida) == 2, (
            f"el primer close() no reintentó el cierre ({intentos.count(retenida)} intentos): "
            "no llegó a las aperturas sin confirmar"
        )
        assert pool.shutdown_completo is False
        assert not _esta_cerrada(conn)

        # Se elimina la causa del fallo. Desde acá el cierre SÍ puede confirmarse.
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        interruptor["fallar"] = False

        await pool.close()

        assert intentos.count(retenida) == 3, (
            "el segundo close() NO reintentó el cierre de la conexión retenida "
            f"({intentos.count(retenida)} intentos): el guard de _closed le impidió llegar "
            "hasta las aperturas sin confirmar. La conexión queda viva para siempre."
        )
        assert not pool._aperturas_sin_confirmar, "close() posterior no retiró la conexión al confirmar el cierre"
        assert _esta_cerrada(conn), (
            "el segundo close() retornó pero la conexión SIGUE viva: es el retorno prematuro "
            "que midió la auditoría (fd y worker non-daemon filtrados)"
        )
        assert pool.shutdown_completo is True, "tras recuperar el cierre el shutdown tiene que informarse completo"
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_r4_03_el_pool_no_se_reabre_para_nuevas_adquisiciones(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 4: cerrar el pool es irreversible aunque el shutdown no complete.

    ``close()`` fija ``_closed`` antes de drenar a propósito: es lo que despierta
    a los waiters del semáforo y hace que los borrowers en vuelo fallen cerrado.
    Separar "shutdown completo" de "cerrado" no puede reintroducir admisión: si
    el pool volviera a entregar conexiones después de un ``close()`` fallido, el
    cierre dejaría de ser un límite.

    El escenario se arma por el camino PRODUCTIVO y en dos fases:

    - fase A, WAL sano: ``acquire`` publica una conexión viva que ``close()``
      drenará, y el drenaje la cierra por el camino real;
    - fase B, WAL roto: la apertura siguiente falla y su conexión queda retenida
      en ``_aperturas_sin_confirmar``, que es lo que impide informar el shutdown
      como completo.

    Encender el WAL roto desde el principio abortaría la fase A y el test mediría
    un pool que nunca tuvo nada que drenar. Invertir el orden tampoco sirve: con
    el WAL ya roto, la primera adquisición no llega a publicar.
    """
    db = tmp_path / "f02_r4_03.db"
    pool = _pool(db)
    original_close = aiosqlite.Connection.close
    original_wal = vault_mod.convertir_a_wal
    intentos: list[int] = []

    async def _close_contado(conn_self: Any) -> Any:
        intentos.append(id(conn_self))
        resultado = await original_close(conn_self)
        conn_self._cierre_confirmado_r4 = True
        return resultado

    async def _close_fallando(conn_self: Any) -> Any:
        intentos.append(id(conn_self))
        raise sqlite3.OperationalError("fallo inyectado: close retenido")

    def _wal_que_falla(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("fallo inyectado: WAL")

    try:
        monkeypatch.setattr(aiosqlite.Connection, "close", _close_contado)

        # Fase A: camino productivo íntegro, WAL sano. La conexión queda
        # publicada (qsize == 1) y es la que el drenaje va a cerrar.
        async with pool.acquire() as conn:
            await conn.execute("SELECT 1")
        assert pool._pool.qsize() == 1, "el acquire-exit no publicó la conexión"

        # Fase B: el WAL falla, la apertura no completa y su conexión se retiene.
        #
        # ``acquire`` sólo abre en ``_create_connection`` cuando la cola está
        # vacía y no queda slot libre; con la publicada disponible la reutiliza
        # y el fallo de WAL nunca se ejerce. Por eso el escenario retiene la
        # publicada DENTRO de un préstamo (``acquire`` anidado): queda prestada,
        # el pool no la ve como libre, y el siguiente ``acquire`` tiene que abrir
        # una nueva. Sacarla de la cola con ``get_nowait`` sería una fuga real
        # —nadie la cerraría y su worker non-daemon sobreviviría a la sesión—,
        # que es justo lo que este paquete existe para impedir.
        #
        # Además de tener el slot ocupado, este test necesita que el cierre de
        # la conexión del intento fallido NO se confirme. Con el cierre real la
        # retención no ocurre (medido: el cierre del camino de WAL sí completa),
        # así que hace falta el doble de fallo — y ese doble no puede estar
        # activo durante la fase A, porque cerraría una conexión sana a la mitad.
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_que_falla)
        monkeypatch.setattr(aiosqlite.Connection, "close", _close_fallando)
        async with pool.acquire() as prestada:
            retenida = await _generar_conexion_retenida_por_acquire(pool)
            assert prestada is not None

        # El doble de fallo se retira ANTES de cerrar: su papel era hacer que la
        # apertura no confirmara el cierre de SU conexión, y eso ya ocurrió. Si
        # siguiera puesto, el drenaje fallaría con él y no habría forma de
        # distinguir "el pool se reabrió" de "el drenaje está roto".
        #
        # Se verifica ENTONCES, no después de ``close()``: el pool reintenta el
        # cierre de las retenidas en la PRIMERA llamada y, con el cierre sano ya
        # restaurado, ese reintento se confirma. El estado "shutdown incompleto
        # con una retenida" existe entre la apertura fallida y ese primer cierre,
        # y es el único instante en que se puede medir el contrato 4 sobre él.
        monkeypatch.setattr(aiosqlite.Connection, "close", _close_contado)
        assert len(pool._aperturas_sin_confirmar) == 1, (
            "el escenario no llegó con una conexión retenida al momento de cerrar"
        )

        await pool.close()
        assert _esta_cerrada(retenida), "el reintento de close() no confirmó el cierre de la retenida"
        assert pool.shutdown_completo is True, "tras confirmar el cierre el shutdown tiene que informarse completo"

        # Contrato 4: el pool ya no admite adquisiciones aunque el cierre ya
        # completó. Separar ambos hechos no puede reabrir la puerta.
        with pytest.raises(VaultStorageError, match="closed"):
            async with pool.acquire():
                pass
        assert pool._pool.empty(), "el pool quedó con conexiones publicadas tras el cierre"
        assert pool.shutdown_completo is True, "un acquire rechazado no puede cambiar el veredicto del shutdown"
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        monkeypatch.setattr(vault_mod, "convertir_a_wal", original_wal)
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_r4_04_el_cierre_confirmado_no_se_duplica_entre_llamadas(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 5 desde el otro lado: lo ya confirmado no se vuelve a cerrar.

    Un arreglo apresurado podría hacer que cada ``close()`` re-iterara TODO, con
    lo cual un segundo ``close()`` sobre una conexión ya cerrada levantaría
    ``ValueError: Connection closed`` de aiosqlite y se reportaría como "cierre
    no confirmado" — un diagnóstico falso, que es exactamente el defecto F02 de
    D R3 reapareciendo con otra ropa.

    La conexión se obtiene por ``acquire`` y se mide su ``id`` DENTRO del bloque:
    es la única que el pool conoce y la que ``close()`` va a drenar. Medir la
    que devuelve ``_create_connection`` por fuera de ``acquire`` no mediría el
    drenaje, porque esa conexión nunca entra al pool.
    """
    db = tmp_path / "f02_r4_04.db"
    pool = _pool(db)
    intentos = _contar_cierres(monkeypatch)
    try:
        async with pool.acquire() as conn:
            retenida = id(conn)
            await conn.execute("SELECT 1")

        assert pool._pool.qsize() == 1, "el acquire-exit no devolvió la conexión al pool"
        await pool.close()
        assert pool.shutdown_completo is True, "un cierre limpio tiene que informarse como completo"
        tras_primero = intentos.count(retenida)
        assert tras_primero == 1, f"un cierre limpio debería intentarse una vez: {tras_primero}"

        await pool.close()
        await pool.close()

        assert intentos.count(retenida) == tras_primero, (
            f"los close() posteriores volvieron a cerrar una conexión YA cerrada "
            f"({intentos.count(retenida)} intentos vs {tras_primero}): eso reporta un cierre "
            "confirmado como no confirmado"
        )
        assert pool.shutdown_completo is True
        assert not pool._aperturas_sin_confirmar
    finally:
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_r4_05_recuperacion_efectiva_sin_workers_non_daemon(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 7: tras resolver la causa, no queda ni conexión viva ni worker.

    Es la diferencia entre "se llamó a close" y "el cierre se confirmó". Se mide
    sobre los hilos del proceso porque ``aiosqlite`` crea un ``Thread`` NON
    daemon por conexión: un worker abandonado impide que el intérprete termine.
    """
    db = tmp_path / "f02_r4_05.db"
    pool, interruptor, _intentos = _pool_y_cierre_retenido(db, monkeypatch)
    original_close = aiosqlite.Connection.close
    antes = {t.ident for t in threading.enumerate() if not t.daemon}
    try:
        conn = await _generar_conexion_retenida(pool)
        await pool.close()
        assert pool.shutdown_completo is False

        # Se restaura el cierre real Y el interruptor: hay dos dobles en juego
        # (el de este helper y el que ``_pool_y_cierre_retenido`` instaló) y hay
        # que neutralizar los dos, o el reintento sigue fallando y la conexión
        # nunca se confirmaría.
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        interruptor["fallar"] = False
        await pool.close()

        for _ in range(200):
            vivos = {t.ident for t in threading.enumerate() if not t.daemon} - antes
            if not vivos:
                break
            await asyncio.sleep(0.01)

        assert not pool._aperturas_sin_confirmar, "la conexión retenida no se liberó al recuperar el cierre"
        vivos = {t.ident for t in threading.enumerate() if not t.daemon} - antes
        assert not vivos, f"quedaron {len(vivos)} worker(s) non-daemon abandonados: {vivos}"
        assert pool.shutdown_completo is True, "tras recuperar el cierre el shutdown tiene que informarse completo"
        # La conexión se cerró por el cierre real, no por el doble: se comprueba
        # que el camino llegó hasta ``aiosqlite``.
        assert conn._connection is None, "el reintento no llegó a cerrar la conexión real"
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_r4_06_la_cancelacion_externa_del_cierre_se_preserva(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 6: cancelar durante ``close()`` no convierte la cancelación en éxito.

    La política ya está en ``cerrar_conexion(..., shielded=True)``: CLOSE-3
    devuelve ``closed=True`` CON la cancelación adjunta. Lo que este test
    congela es que el pool no la trague al reclamar las retenidas mientras
    propaga la cancelación al llamador: descartarla convertiría un shutdown
    cancelado en un shutdown exitoso.

    Nota de instrumentación: el doble de cierre choca con el ``conn.close()``
    que ``_create_connection`` ya hace sobre su conexión ante el fallo de WAL,
    así que el orden es: primero se genera la conexión retenida con el doble
    que FALLA, y sólo después se cambia a un doble que RETIENE. Al revés, la
    retención se dispararía durante la apertura y el escenario no llegaría a
    existir.
    """
    db = tmp_path / "f02_r4_06.db"
    pool, interruptor, _intentos = _pool_y_cierre_retenido(db, monkeypatch)
    original_close = aiosqlite.Connection.close
    entrado = asyncio.Event()
    liberar = asyncio.Event()

    async def _close_retenido(conn_self: Any) -> Any:
        # El doble sí se RETIENE: no delega hasta que el test lo libera. Pero la
        # conexión que se retiene tiene que ser la que ya estaba en el conjunto,
        # así que este doble sólo se instala DESPUÉS de generarla; y cuando se
        # instala, el interruptor de fallo queda apagado para no mezclar dos
        # causas de retención en el mismo intento.
        entrado.set()
        await liberar.wait()
        return await original_close(conn_self)

    try:
        conn = await _generar_conexion_retenida(pool)
        # Se apaga el interruptor ANTES de cambiar el doble: el cierre de
        # recuperación tiene que poder completarse (retrasado, no fallido), que
        # es la condición de CLOSE-3 en ``cerrar_conexion``. Con el interruptor
        # encendido el doble de fallo seguiría gobernando y el escenario mediría
        # CLOSE-2 en lugar de la cancelación.
        interruptor["fallar"] = False
        monkeypatch.setattr(aiosqlite.Connection, "close", _close_retenido)

        tarea = asyncio.create_task(pool.close())
        await asyncio.wait_for(entrado.wait(), timeout=20.0)
        tarea.cancel()
        await asyncio.sleep(0)
        liberar.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(tarea, timeout=20.0)

        # El cierre se completó (blindado) pese a la cancelación: no puede
        # quedar retenida, y el pool tiene que reflejarlo.
        assert not pool._aperturas_sin_confirmar, "la conexión quedó retenida aunque el cierre blindado se completó"
        assert conn._connection is None, "la cancelación abortó el cierre físico"
        assert pool.shutdown_completo is True, (
            "la cancelación hizo que el pool informara un shutdown incompleto pese a que "
            "no quedó ninguna conexión sin cerrar"
        )
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        interruptor["fallar"] = False
        liberar.set()
        with contextlib.suppress(BaseException):
            await pool.close()


async def test_f02_r4_07_los_nuevos_prestamos_no_se_acumulan_en_las_retenidas(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrato 8: una conexión retenida sólo se retira al CONFIRMAR su cierre.

    El riesgo del arreglo es el opuesto al defecto: si cada intento de
    recuperación agregara una entrada al conjunto, un cierre que falla
    repetidamente lo haría crecer sin límite. El conjunto sólo puede tener las
    conexiones efectivamente retenidas —una por apertura fallida— y un cierre
    confirmado tiene que retirarla, no dejarla por las dudas.
    """
    db = tmp_path / "f02_r4_07.db"
    pool, interruptor, intentos = _pool_y_cierre_retenido(db, monkeypatch)
    original_close = aiosqlite.Connection.close
    try:
        primera = await _generar_conexion_retenida(pool)
        assert len(pool._aperturas_sin_confirmar) == 1

        # Varios cierres seguidos, todos fallando: el conjunto no puede crecer.
        interruptor["fallar"] = True
        for _ in range(3):
            await pool.close()
            assert len(pool._aperturas_sin_confirmar) == 1, (
                f"los reintentos acumularon entradas: {len(pool._aperturas_sin_confirmar)}"
            )
        assert pool.shutdown_completo is False

        # El pool está cerrado a nuevas adquisiciones: no puede acumular más.
        with pytest.raises(VaultStorageError, match="closed"):
            async with pool.acquire():
                pass
        assert len(pool._aperturas_sin_confirmar) == 1, "un acquire rechazado acumuló otra apertura retenida"

        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        interruptor["fallar"] = False
        await pool.close()
        assert not pool._aperturas_sin_confirmar, "el cierre confirmado no retiró la conexión del conjunto"
        assert _esta_cerrada(primera)

        intentos_tras_confirmar = intentos.count(id(primera))
        await pool.close()
        assert intentos.count(id(primera)) == intentos_tras_confirmar, (
            "el conjunto volvió a poblarse con una conexión ya confirmada"
        )
    finally:
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        with contextlib.suppress(BaseException):
            await pool.close()


def test_f02_r4_08_ancla_close_reclama_las_retenidas_antes_de_marcar_exito() -> None:
    """Ancla AST: ``close()`` no puede volver a retornar temprano sin reclamarlas.

    Los tests dinámicos atajan la conducta. El ancla ataja a quien edite el
    archivo sin correr la suite, y lo hace sobre la FORMA que produjo el
    defecto.

    Tres propiedades, y las tres son sobre el AST del MÓDULO, no sólo sobre el
    cuerpo de ``close()``: un ancla que se limita a ``close()`` deja pasar la
    regresión más probable de todas, que es volver a meter el reclamo DENTRO de
    ``_drenar`` — donde corre una sola vez y el retorno prematuro reaparece por
    la puerta de atrás.

    1. ``close()`` llama a ``_reclamar_aperturas_sin_confirmar``.
    2. Ningún ``if self._closed`` del módulo tiene un ``return`` en su cuerpo.
    3. El reclamo está en ``close()`` y NO en ``_drenar`` —lo único
       no idempotente—, porque ahí se ejecutaría una sola vez.
    """
    fuente = pathlib.Path(vault_mod.__file__).read_text(encoding="utf-8")
    arbol_modulo = ast.parse(fuente)

    clase = next(
        nodo for nodo in ast.walk(arbol_modulo) if isinstance(nodo, ast.ClassDef) and nodo.name == "_SQLitePool"
    )
    metodos = {n.name: n for n in clase.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    cuerpo_close = _cuerpo_sin_docstring(ast.parse(textwrap.dedent(inspect.getsource(vault_mod._SQLitePool.close))))
    llamados_close = {
        nodo.func.id
        for nodo in ast.walk(cuerpo_close)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name)
    }
    llamados_close |= {
        nodo.func.attr
        for nodo in ast.walk(cuerpo_close)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute)
    }
    assert "_reclamar_aperturas_sin_confirmar" in llamados_close, (
        "close() dejó de reclamar las aperturas sin confirmar: sin eso, un cierre que falló "
        "no se vuelve a intentar nunca y la conexión queda viva para siempre"
    )

    guardas = [
        nodo
        for nodo in ast.walk(arbol_modulo)
        if isinstance(nodo, ast.If)
        and isinstance(nodo.test, ast.Attribute)
        and nodo.test.attr == "_closed"
        and any(isinstance(s, ast.Return) for s in nodo.body)
    ]
    assert not guardas, (
        "volvió un `if self._closed: return`: esa guarda no distingue 'ya drenado' de "
        "'retorné con pendientes', que es exactamente el retorno prematuro del defecto"
    )

    if "_drenar" in metodos:
        cuerpo_drenar = _cuerpo_sin_docstring(
            ast.parse(textwrap.dedent(inspect.getsource(vault_mod._SQLitePool._drenar)))
        )
        llamados_drenar = {
            nodo.func.attr
            for nodo in ast.walk(cuerpo_drenar)
            if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute)
        }
        assert "_reclamar_aperturas_sin_confirmar" not in llamados_drenar, (
            "el reclamo de retenidas volvió a DENTRO de _drenar, que corre una sola vez: "
            "el reintento posterior dejaría de ocurrir y el defecto reaparecería"
        )

    assert "cerrar_conexion" in {
        nodo.func.id
        for nodo in ast.walk(metodos["_reclamar_aperturas_sin_confirmar"])
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name)
    }, "el reclamo dejó de usar la política compartida de cierre (cerrar_conexion)"


# ===========================================================================
# D R5 — cierre funcional definitivo (F01, F02, F03)
# ===========================================================================
#
# La intervención del Tech Lead sobre D R4 aceptó el paquete, el exportador de
# inventario, la eliminación del test temporal redundante y la recuperación
# SECUENCIAL de las conexiones retenidas. Lo que rechazó son tres defectos
# funcionales de ``_SQLitePool`` que ni la suite R4 ni sus anclas veían, porque
# los tres viven en la interacción entre piezas que individualmente estaban bien:
#
#   F01 — el drenaje fallido descarta el ownership. ``_drenar`` hacía
#         ``conn = self._pool.get_nowait(); await conn.close()``. Si ese
#         ``close()`` levanta, la conexión ya salió de la cola y nunca entró a
#         ``_borrowed`` ni a ``_aperturas_sin_confirmar``: no la posee nadie.
#         Y el veredicto miraba sólo ``_aperturas_sin_confirmar``, así que el
#         pool publicaba ``shutdown_completo=True`` con la conexión viva.
#
#   F02 — la exclusión no cubre el RESULTADO. ``_close_lock`` sólo protegía el
#         tramo que fija banderas; ``_drenar`` y el reclamo corrían fuera. Dos
#         ``close()`` concurrentes: el segundo ve ``_drenaje_iniciado=True``, se
#         salta su propio drenaje, reclama un conjunto vacío y publica
#         ``shutdown_completo=True`` mientras el primero sigue bloqueado
#         cerrando una conexión viva.
#
#   F03 — la retención no tiene cota. ``_finalizar_apertura_fallida`` hacía
#         ``self._aperturas_sin_confirmar.add(conn)`` sin límite. Con el pool
#         todavía abierto, cinco aperturas fallidas dejan cinco conexiones
#         retenidas, cada una con su worker non-daemon.
#
# Los tres se miden sobre conducta. Las anclas AST de R4 que siguen vigentes se
# dejan intactas: ``f02_r4_08`` exige que ``close()`` reclame las retenidas, que
# no vuelva el ``if self._closed: return`` y que el reclamo NO viva dentro de
# ``_drenar``. Nada de este paquete las relaja.
#
# Los tests de R5 se numeran ``*_r5_*`` para que los filtros ``-k`` de las rondas
# anteriores sigan seleccionando exactamente lo mismo que seleccionaban.
#
# ORDEN DE MONTAJE — la lección que costó dos rondas de RED inútiles
# ------------------------------------------------------------------
# ``acquire`` sólo CREA una conexión cuando ``_pool`` está vacío Y hay cupo de
# semáforo; si hay una en la cola, la REUSA. De ahí salen las dos reglas que
# TODOS los escenarios de R5 respetan:
#
#   1. PUBLICAR PRIMERO y doblar el WAL DESPUÉS. La publicación usa ``acquire``,
#      y con el WAL roto ni siquiera puede crear la primera conexión, así que el
#      escenario nunca llegaría a montarse y el test fallaría en el montaje.
#   2. PUBLICAR SIN REUSAR. ``async with pool.acquire()`` en bucle devuelve la
#      MISMA conexión a la cola, así que la segunda iteración la reusa: medido
#      ``qsize() == 1`` para ``cantidad == 2``. ``_publicar_conexiones`` mantiene
#      las anteriores PRESTADAS mientras crea las siguientes.
#
# Y una tercera, que costó una ronda entera de fallos con la razón equivocada:
#
#   3. EL DESTINO DE UN ACQUIRE EXITOSO ES LA COLA. Al salir del gestor, la
#      conexión vuelve a ``_pool``. Si el test quiere que un ``acquire``
#      POSTERIOR cree en vez de reusar, tiene que quedarse con el gestor abierto
#      (prestada). Todo ``acquire`` exitoso de un escenario deja, por lo tanto,
#      o una conexión en la cola o un gestor que el ``finally`` cierra.

#: Plazo de los eventos del escenario. No es un ``sleep``: cada evento se espera
#: por su hecho exacto; el plazo sólo convierte "el hecho nunca ocurre" (un
#: defecto) en fallo legible en vez de job colgado.
_TIMEOUT_EVENTO_S = 10.0

#: Turnos del loop que se le conceden a la fase concurrente para que el segundo
#: dueño de un cierre se haga OBSERVABLE. No es un plazo en segundos: es una
#: cuenta de ``await asyncio.sleep(0)``, que cede el control sin esperar reloj.
#: Con R4 el segundo dueño aparece a través de la tarea hija blindada de
#: ``completar_operacion_db`` y entra dentro de esta ventana; con el candidato el
#: ``_close_lock`` lo impide y la ventana se agota sin que la cuenta suba. Un
#: valor generoso no cuesta tiempo de pared y descarta el falso verde por
#: muestrear demasiado pronto.
#:
#: LÍMITE: girar turnos sólo adelanta lo que corre EN el loop. Un desenlace que
#: depende de un hilo —el cierre real de aiosqlite— no avanza con ``sleep(0)``:
#: 2000 turnos son unos 5 ms de reloj, y en Windows el cierre real los supera
#: (rojo de main en el run 47711818987). Para esperar a que una tarea TERMINE
#: se usa ``_esperar_desenlace``; esta ventana queda para "algo que, si existe,
#: aparece dentro del loop". ``test_las_ventanas_de_turnos_no_esperan_desenlaces``
#: congela qué espera cada una.
_TURNOS_VENTANA = 2000

_CONVERTIR_A_WAL_ORIGINAL = vault_mod.convertir_a_wal


def _wal_r5_que_falla(*_args: Any, **_kwargs: Any) -> Any:
    raise sqlite3.OperationalError("fallo inyectado: WAL")


def _outcome_de_cierre() -> Any:
    """``_CloseOutcome``, importado de donde REALMENTE vive.

    ``credential_vault`` no re-exporta el tipo: sólo importa
    ``BUSY_TIMEOUT_POR_DEFECTO_MS``, ``cerrar_conexion`` y ``convertir_a_wal``.
    Un test que intente ``vault_mod._CloseOutcome`` mide el namespace del módulo,
    no la política de cierre, y se rompería el día que alguien reordene los
    imports sin que nada conductual haya cambiado.
    """
    from sky_claw.app.core.db_lifecycle import _CloseOutcome

    return _CloseOutcome


def _pool_r5(db: pathlib.Path, capacidad: int) -> Any:
    """Pool con capacidad explícita.

    La capacidad es el parámetro del escenario en F03 (cinco aperturas fallidas
    sobre un pool de dos), así que el helper no puede tenerla fija sin volver
    ilegible la relación entre el número de fallos y el límite.
    """
    from sky_claw.app.security.credential_vault import _SQLitePool

    return _SQLitePool(str(db), max_size=capacidad)


def _propietarios_de_recursos_pendientes(pool: Any) -> list[Any]:
    """Todo recurso que el pool todavía posee y cuyo cierre NO se confirmó.

    Es la superficie que F01 y F03 exigen, y se consulta como función del test
    para no fijar de antemano la forma interna con la que la producción la
    implemente. Se lee por atributo con ``getattr``: si la producción no expone la
    noción, el test falla con un mensaje que dice QUÉ falta, en vez de con un
    ``AttributeError`` que parece un error del test.

    Qué cuenta como "pendiente" y qué no:

    - SÍ las conexiones RETENIDAS (``_aperturas_sin_confirmar`` y su equivalente
      para el drenaje): salieron de la cola o nunca entraron, y su cierre no se
      confirmó.
    - NO las que están en la cola sin más: están bajo custodia del pool y
      ``close()`` las cerrará. Contarlas haría que el pool recién creado
      "acumulara" desde el primer acquire, y el límite no mediría nada.
    - NO las prestadas: tienen dueño (el borrower) y ``_all_returned`` gobierna su
      retorno.

    El nombre es el del hecho —"propietarios de recursos pendientes"— y no el de un
    atributo, porque lo que se mide es la propiedad del diseño.
    """
    vista = getattr(pool, "_propietarios_de_recursos_pendientes", None)
    if callable(vista):
        return list(vista())

    acumuladas: list[Any] = []
    for nombre in ("_aperturas_sin_confirmar", "_drenaje_sin_confirmar", "_cierre_pendiente"):
        coleccion = getattr(pool, nombre, None)
        if coleccion is None:
            continue
        if callable(getattr(coleccion, "values", None)):
            acumuladas.extend(coleccion.values())
        else:
            acumuladas.extend(coleccion)

    vistas: dict[int, Any] = {}
    for conn in acumuladas:
        vistas.setdefault(id(conn), conn)
    return list(vistas.values())


async def _publicar_conexiones(pool: Any, cantidad: int) -> list[Any]:
    """Deja ``cantidad`` conexiones DISTINTAS publicadas y devuelve los gestores.

    Devuelve los GESTORES que el ``finally`` tiene que cerrar, porque cada uno
    deja una conexión en la cola al salir (regla 3 del encabezado). Cerrarlos es
    lo que hace que ``close()`` pueda drenar algo.

    Por qué se mantienen abiertos primero: ``acquire`` sólo crea cuando la cola
    está VACÍA. Manteniendo las anteriores prestadas, cada iteración encuentra la
    cola vacía y CREA, así que el resultado son ``cantidad`` conexiones distintas
    nacidas del camino productivo ``acquire`` → ``_create_connection``.

    ``cantidad <= 1`` usa la forma simple (``async with``) para que el caso de un
    solo elemento se lea como lo que es.
    """
    gestores: list[Any] = []
    if cantidad <= 1:
        # Un solo elemento: se publica y se devuelve a la cola, que es donde el
        # escenario lo necesita (un ``close()`` posterior lo drena).
        for _ in range(cantidad):
            async with pool.acquire():
                pass
        return gestores

    for _ in range(cantidad):
        gestor = pool.acquire()
        await gestor.__aenter__()
        gestores.append(gestor)

    # Se devuelven todas: la última en salir queda en la cola, las anteriores
    # también. El orden inverso imita el anidamiento normal de gestores.
    for gestor in reversed(gestores):
        with contextlib.suppress(BaseException):
            await gestor.__aexit__(None, None, None)
    return gestores


async def _devolver_gestores(gestores: list[Any]) -> None:
    """Cierra gestores que quedaron abiertos, sin propagar nada.

    Un gestor abierto al final del test es una conexión prestada y el pool la
    fuerza a cerrar al vencer el presupuesto; si el test falla antes, esa
    conexión queda viva y el guard non-daemon convierte el fallo del test en
    exit 3 de la sesión entera.
    """
    for gestor in reversed(gestores):
        with contextlib.suppress(BaseException):
            await gestor.__aexit__(None, None, None)


async def _cerrar_directo(conn: Any) -> None:
    """Cierra por la vía REAL, sin pasar por el doble que pueda estar instalado.

    Es la fuga de rescate del test. Se toma ``aiosqlite.Connection.close`` de la
    CLASE en cada llamada —no del doble— para que funcione aunque el
    ``monkeypatch`` siga activo.
    """
    with contextlib.suppress(BaseException):
        if not _esta_cerrada(conn):
            await aiosqlite.Connection.close(conn)
            conn._cierre_confirmado_r4 = True


async def _rescatar(*colecciones: list[Any]) -> None:
    """Cierra todo lo que el test abrió, deduplicado por identidad."""
    vistas: dict[int, Any] = {}
    for coleccion in colecciones:
        for conn in coleccion:
            vistas.setdefault(id(conn), conn)
    for conn in vistas.values():
        await _cerrar_directo(conn)


class _DobleDeCierre:
    """Doble de ``aiosqlite.Connection.close`` con control POR CONEXIÓN.

    El doble de R4 (``_pool_y_cierre_retenido``) tiene un interruptor global: o
    fallan todos los cierres o no falla ninguno. F01 necesita lo contrario
    —dentro del MISMO ``close()`` del pool, la primera conexión de la cola no se
    deja cerrar y la segunda sí—, y con un interruptor global ese escenario no se
    puede ni expresar. Con control por identidad, el test elige qué conexión
    resiste.

    Es un DESCRIPTOR y no un simple callable porque se instala como atributo de
    CLASE: sin ``__get__``, ``conn.close`` devuelve el objeto tal cual y
    ``conn.close()`` lo invoca SIN la conexión —medido en la primera ronda de RED:
    ``TypeError: __call__() missing 1 required positional argument:
    'conn_self'``—. Con ``__get__`` se devuelve un ``functools.partial`` ya unido
    a la instancia, que es cómo se comporta un método de verdad.

    Se instala por CLASE y no por instancia por la misma razón que el doble de R4:
    ``conn.close()`` se ve a sí misma como una instancia con ``close`` en su
    ``__dict__``, así que un ``setattr`` sobre la instancia no intercepta esa
    llamada.

    ``_cierre_confirmado_r4`` se marca igual que en el doble de R4 para que
    ``_esta_cerrada`` sirva para los dos y no haya dos definiciones de "cerrada"
    en el mismo archivo.
    """

    def __init__(self) -> None:
        self.original = aiosqlite.Connection.close
        self.fallan: set[int] = set()
        #: Falla el cierre de TODA conexión, sin enumerarlas: es como se expresa
        #: "fallos de cierre PERSISTENTES" cuando las conexiones todavía no
        #: existen (F03, donde cada apertura crea una nueva).
        self.fallan_todas = False
        self.intentos: list[int] = []
        self.cerradas: set[int] = set()
        self.gate: dict[int, asyncio.Event] = {}
        self.en_cierre: dict[int, asyncio.Event] = {}
        #: Segundos que el cierre REAL tarda en un hilo una vez concedido el
        #: permiso. Modela lo que en Windows es rutina —planificación de hilos,
        #: granularidad del timer, el antivirus sobre el cierre del handle— y en
        #: Linux casi no existe: que el desenlace de un cierre real dependa del
        #: RELOJ y no de cuántos turnos gire el loop.
        self.latencia: dict[int, float] = {}

    def __get__(self, instancia: Any, propietario: Any = None) -> Any:
        """Enlaza el doble a ``instancia``, como haría un método real."""
        if instancia is None:
            return self
        return functools.partial(self._cerrar, instancia)

    async def __call__(self, conn_self: Any) -> Any:
        """Permite usar el doble directamente (``await doble(conn)``)."""
        return await self._cerrar(conn_self)

    async def _cerrar(self, conn_self: Any) -> Any:
        identidad = id(conn_self)
        self.intentos.append(identidad)
        llegada = self.en_cierre.get(identidad)
        if llegada is not None:
            llegada.set()
        permiso = self.gate.get(identidad)
        if permiso is not None:
            # Suspensión EXPLÍCITA: el test controla cuándo sigue. No hay plazo que
            # expire en el escenario correcto; el ``wait_for`` sólo existe para que
            # un defecto (nadie libera) falle con un mensaje en vez de colgar.
            await asyncio.wait_for(permiso.wait(), timeout=_TIMEOUT_EVENTO_S)
        latencia = self.latencia.get(identidad, 0.0)
        if latencia > 0:
            # En un HILO, como el cierre real de aiosqlite: el loop sigue libre
            # y ningún ``sleep(0)`` adelanta este desenlace.
            await asyncio.to_thread(time.sleep, latencia)
        if self.fallan_todas or identidad in self.fallan:
            raise sqlite3.OperationalError("fallo inyectado: cierre rechazado")
        resultado = await self.original(conn_self)
        conn_self._cierre_confirmado_r4 = True
        self.cerradas.add(identidad)
        return resultado

    def suspender(self, conn: Any, latencia_cierre_s: float = 0.0) -> tuple[asyncio.Event, asyncio.Event]:
        """Deja el cierre de ``conn`` detenido hasta que el test libere ``gate``.

        Devuelve ``(llegada, gate)``: ``llegada`` se dispara desde DENTRO del
        cierre, así que esperarla prueba que el cierre empezó; ``gate`` es el
        permiso que el test concede cuando quiere que termine.

        ``latencia_cierre_s`` es lo que el cierre real tarda, en un hilo, DESPUÉS
        del permiso (ver ``self.latencia``).
        """
        gate = asyncio.Event()
        llegada = asyncio.Event()
        self.gate[id(conn)] = gate
        self.en_cierre[id(conn)] = llegada
        self.latencia[id(conn)] = latencia_cierre_s
        return llegada, gate

    def soltar(self, conn: Any) -> None:
        """Libera una suspensión pendiente de ``conn`` (para el ``finally``)."""
        gate = self.gate.get(id(conn))
        if gate is not None:
            gate.set()

    def soltar_todo(self) -> None:
        for gate in self.gate.values():
            gate.set()

    def dejar_de_fallar(self, conn: Any) -> None:
        """Se elimina la causa: el cierre de ESA conexión pasa a funcionar."""
        self.fallan.discard(id(conn))

    def restaurar(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(aiosqlite.Connection, "close", self.original)


def _instalar_doble(monkeypatch: pytest.MonkeyPatch) -> _DobleDeCierre:
    doble = _DobleDeCierre()
    monkeypatch.setattr(aiosqlite.Connection, "close", doble)
    return doble


async def _esperar(evento: asyncio.Event, descripcion: str) -> None:
    """Espera un evento del escenario, fallando con diagnóstico si no llega."""
    try:
        await asyncio.wait_for(evento.wait(), timeout=_TIMEOUT_EVENTO_S)
    except TimeoutError:  # pragma: no cover - sólo con defecto
        pytest.fail(f"el escenario no alcanzó el estado esperado: {descripcion}")


async def _esperar_desenlace(tarea: asyncio.Task[Any]) -> None:
    """Espera a que ``tarea`` TERMINE, por el hecho y no por turnos del loop.

    Es el hermano de ``_esperar`` para tareas. Usa ``asyncio.wait`` y no
    ``wait_for`` porque ``wait_for`` cancelaría la tarea al vencer el plazo, y acá
    la tarea es la que el escenario ya canceló: una segunda cancelación cambiaría
    el estado que se mide. El plazo no decide nada en el escenario correcto
    —``wait`` vuelve en cuanto la tarea termina—; sólo convierte "nunca termina"
    (un defecto) en un fallo legible. Quien llama conserva su propio ``assert``
    sobre ``tarea.done()``: el mensaje de qué estado no se alcanzó es suyo.
    """
    await asyncio.wait({tarea}, timeout=_TIMEOUT_EVENTO_S)


async def _correr(awaitable: Any) -> None:
    """``await`` de algo que puede ser un ``CancelledError`` deliberado."""
    with contextlib.suppress(BaseException):
        await awaitable


# ---------------------------------------------------------------------------
# F01 — el drenaje fallido no puede descartar el ownership
# ---------------------------------------------------------------------------


async def test_f01_r5_01_el_drenaje_fallido_conserva_al_propietario(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§3.1: una conexión que sale de la cola y NO se confirma sigue teniendo dueño.

    Escenario literal del auditor: dos conexiones en la cola, la primera no se
    deja cerrar. Antes del arreglo, esa primera salía de ``_pool`` por
    ``get_nowait`` y el ``close()`` que fallaba la dejaba sin dueño: ni la cola, ni
    ``_borrowed``, ni ``_aperturas_sin_confirmar``. El objeto seguía vivo con su fd
    y su worker, y nadie podía ya cerrarlo.

    La aserción es sobre el PROPIETARIO, no sobre el número de entradas de un
    conjunto: lo que se exige es que la conexión concreta sea alcanzable desde el
    pool después del fallo. Un ``set`` que admite o no duplicados no dice nada
    sobre si la conexión que falló sigue localizable.
    """
    db = tmp_path / "f01_r5_01.db"
    pool = _pool_r5(db, capacidad=2)
    doble = _instalar_doble(monkeypatch)

    gestores: list[Any] = []
    publicadas: list[Any] = []
    try:
        # PUBLICAR PRIMERO: el WAL tiene que funcionar para crear las conexiones.
        gestores = await _publicar_conexiones(pool, 2)
        publicadas = [
            conn
            for conn in list(pool._pool._queue)  # type: ignore[attr-defined]
        ]
        assert pool._pool.qsize() == 2, f"el escenario no publicó dos conexiones ({pool._pool.qsize()})"
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_r5_que_falla)

        primera, segunda = publicadas[0], publicadas[1]
        doble.fallan.add(id(primera))

        await pool.close()

        assert id(primera) in doble.intentos, "el drenaje ni siquiera intentó el cierre de la primera conexión"
        assert id(segunda) in doble.cerradas, (
            "el escenario es inconsistente: la segunda conexión tendría que haberse cerrado"
        )
        assert not _esta_cerrada(primera), "el escenario es inconsistente: el cierre de la primera sí se confirmó"

        propietarios = _propietarios_de_recursos_pendientes(pool)
        assert any(conn is primera for conn in propietarios), (
            "una conexión salió de la cola, su cierre NO se confirmó y no la posee nadie: ni la cola, "
            "ni _borrowed, ni las retenidas. Queda un fd vivo y un worker non-daemon que nadie puede "
            "ya cerrar"
        )
    finally:
        doble.soltar_todo()
        if publicadas:
            doble.dejar_de_fallar(publicadas[0])
        doble.restaurar(monkeypatch)
        await _devolver_gestores(gestores)
        with contextlib.suppress(BaseException):
            await pool.close()
        await _rescatar(publicadas)


async def test_f01_r5_02_la_segunda_llamada_completa_el_drenaje_pendiente(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§3.2: la llamada siguiente completa lo que quedó pendiente del drenaje.

    F01 no se arregla sólo con "no perder la conexión": hay que RECUPERARLA. El
    pool ya no admite adquisiciones, así que la única vía es que ``close()`` vuelva
    a intentarlo. Si la conexión se retuvo pero nunca se reintenta, el resultado es
    idéntico al defecto —una conexión viva para siempre—, sólo que con un libro
    contable más prolijo.
    """
    db = tmp_path / "f01_r5_02.db"
    pool = _pool_r5(db, capacidad=2)
    doble = _instalar_doble(monkeypatch)

    gestores: list[Any] = []
    publicadas: list[Any] = []
    try:
        gestores = await _publicar_conexiones(pool, 2)
        publicadas = list(pool._pool._queue)  # type: ignore[attr-defined]
        assert pool._pool.qsize() == 2, f"el escenario no publicó dos conexiones ({pool._pool.qsize()})"
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_r5_que_falla)
        primera = publicadas[0]
        doble.fallan.add(id(primera))

        await pool.close()
        assert not _esta_cerrada(primera)
        assert pool.shutdown_completo is False, "el primer close() publicó un shutdown completo con la primera viva"

        intentos_antes = doble.intentos.count(id(primera))

        # Se elimina la causa, tal como el auditor describe el escenario.
        doble.dejar_de_fallar(primera)
        await pool.close()

        assert _esta_cerrada(primera), (
            "el close() posterior no completó el drenaje pendiente: la conexión que quedó sin dueño "
            "usable sigue viva y ya no hay ninguna vía para cerrarla"
        )
        assert doble.intentos.count(id(primera)) > intentos_antes, (
            "el segundo close() no volvió a intentar el cierre de la conexión pendiente"
        )
        assert pool.shutdown_completo is True, "el segundo close() cerró todo y no lo informó"
    finally:
        doble.soltar_todo()
        if publicadas:
            doble.dejar_de_fallar(publicadas[0])
        doble.restaurar(monkeypatch)
        await _devolver_gestores(gestores)
        with contextlib.suppress(BaseException):
            await pool.close()
        await _rescatar(publicadas)


async def test_f01_r5_03_no_repitir_el_cierre_de_lo_ya_confirmado(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§3.3: lo confirmado no se vuelve a cerrar, ni en el reintento ni después.

    El arreglo de F01 mete el drenaje pendiente en la MISMA estructura que las
    retenidas. Eso abre un riesgo nuevo: si el reintento recorre todo lo que pasó
    alguna vez por el drenaje, vuelve a llamar ``close()`` sobre conexiones ya
    cerradas. Medido sobre ``aiosqlite`` 0.22.1 eso levanta ``ValueError: Connection
    closed`` —que se leería como un fallo de cierre que NO ocurrió— y, peor, deja
    el veredicto en ``False`` para siempre.

    La aserción se hace sobre el número EXACTO de intentos que el doble vio, no
    sobre una cota: "no creció" es compatible con "no se reintentó nunca".
    """
    db = tmp_path / "f01_r5_03.db"
    pool = _pool_r5(db, capacidad=2)
    doble = _instalar_doble(monkeypatch)

    gestores: list[Any] = []
    publicadas: list[Any] = []
    try:
        gestores = await _publicar_conexiones(pool, 2)
        publicadas = list(pool._pool._queue)  # type: ignore[attr-defined]
        assert pool._pool.qsize() == 2, f"el escenario no publicó dos conexiones ({pool._pool.qsize()})"
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_r5_que_falla)
        primera = publicadas[0]
        doble.fallan.add(id(primera))

        await pool.close()
        doble.dejar_de_fallar(primera)
        await pool.close()

        assert _esta_cerrada(primera)
        intentos_tras_confirmar = doble.intentos.count(id(primera))

        await pool.close()
        await pool.close()

        assert doble.intentos.count(id(primera)) == intentos_tras_confirmar, (
            f"se repitió el cierre de una conexión ya confirmada: "
            f"{doble.intentos.count(id(primera))} intentos contra {intentos_tras_confirmar}. En "
            "aiosqlite eso levanta ValueError('Connection closed') y se leería como un fallo de cierre "
            "que no ocurrió"
        )
        assert pool.shutdown_completo is True, "un cierre ya completo dejó de informarse como completo"
    finally:
        doble.soltar_todo()
        if publicadas:
            doble.dejar_de_fallar(publicadas[0])
        doble.restaurar(monkeypatch)
        await _devolver_gestores(gestores)
        with contextlib.suppress(BaseException):
            await pool.close()
        await _rescatar(publicadas)


async def test_f01_r5_04_el_fallo_del_drenaje_cuenta_para_el_veredicto(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§3.4: no se declara shutdown completo mientras queden recursos pendientes.

    El veredicto de R4 era ``not self._aperturas_sin_confirmar``: miraba sólo las
    retenidas de APERTURA. Un fallo de drenaje no entraba nunca en el conjunto ni
    en la cuenta, así que el pool publicaba éxito con una conexión viva. Acá se
    mide el veredicto con el pool sano en todo lo demás: una sola conexión
    publicada y su cierre rechazado.
    """
    db = tmp_path / "f01_r5_04.db"
    pool = _pool_r5(db, capacidad=1)
    doble = _instalar_doble(monkeypatch)

    gestores: list[Any] = []
    publicadas: list[Any] = []
    try:
        gestores = await _publicar_conexiones(pool, 1)
        publicadas = list(pool._pool._queue)  # type: ignore[attr-defined]
        assert pool._pool.qsize() == 1, f"el escenario no publicó una conexión ({pool._pool.qsize()})"
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_r5_que_falla)
        unica = publicadas[0]
        doble.fallan.add(id(unica))

        await pool.close()

        assert not _esta_cerrada(unica), "el escenario es inconsistente: el cierre se confirmó"
        assert pool.shutdown_completo is False, (
            "el pool publicó shutdown_completo=True con una conexión del DRENAJE viva. El veredicto "
            "tiene que cubrir TODO recurso pendiente —drenaje, prestadas y retenidas—, no sólo las "
            "aperturas fallidas"
        )
    finally:
        doble.soltar_todo()
        if publicadas:
            doble.dejar_de_fallar(publicadas[0])
        doble.restaurar(monkeypatch)
        await _devolver_gestores(gestores)
        with contextlib.suppress(BaseException):
            await pool.close()
        await _rescatar(publicadas)


async def test_f01_r5_05_la_cancelacion_durante_el_drenaje_se_preserva(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§3.5: la cancelación durante el drenaje no se traga ni se convierte.

    ``cerrar_conexion(..., shielded=True)`` puede devolver CLOSE-4: el cierre no se
    confirmó Y hay una cancelación externa que conservar. El contrato de ese
    desenlace (``db_lifecycle``) es que el llamador la propague después de asentar
    el estado. Un drenaje que sólo mira ``outcome.closed`` descarta la cancelación
    en silencio, y una cancelación descartada deja a la tarea sin poder ser
    cancelada por su dueño.

    Se dobla ``cerrar_conexion`` en el namespace del vault —que es donde el pool la
    resuelve—, no ``aiosqlite.Connection.close``: lo que se mide es la
    interpretación del desenlace, y doblar el ``close`` crudo no produce
    ``_CloseOutcome``.

    Se acota con ``asyncio.timeout``: si el pool NO propaga la cancelación, el test
    no puede colgarse esperándola — tiene que fallar.
    """
    db = tmp_path / "f01_r5_05.db"
    pool = _pool_r5(db, capacidad=1)
    doble = _instalar_doble(monkeypatch)

    # La clase del desenlace se toma del módulo de producción (no se importa en
    # el archivo de tests): el nombre local va en minúscula porque es una
    # variable, no una clase — ``ruff`` N806 lo marca si se escribe como clase.
    clase_desenlace = _outcome_de_cierre()
    original_cerrar = vault_mod.cerrar_conexion
    cancelacion = asyncio.CancelledError("cancelación externa durante el drenaje")
    vistos: list[int] = []

    async def _cerrar_con_cancelacion(conn: Any, *, shielded: bool = True) -> Any:
        vistos.append(id(conn))
        return clase_desenlace(
            closed=False,
            error=sqlite3.OperationalError("fallo inyectado"),
            cancellation=cancelacion,
        )

    # Conexiones que el cierre doblado NO cerró: la única publicada y cualquier
    # conexión que el escenario haya creado por el camino de ``_create_connection``.
    # Se rescatan por la vía real (``aiosqlite.Connection.close`` de la clase) para
    # no dejar workers non-daemon vivos al cerrarse el bucle.
    creadas: list[Any] = []
    original_connect = aiosqlite.connect

    async def _connect_observado(*args: Any, **kwargs: Any) -> Any:
        conn = await original_connect(*args, **kwargs)
        creadas.append(conn)
        return conn

    gestores: list[Any] = []
    publicadas: list[Any] = []
    propagada: asyncio.CancelledError | None = None
    try:
        gestores = await _publicar_conexiones(pool, 1)
        publicadas = list(pool._pool._queue)  # type: ignore[attr-defined]
        assert pool._pool.qsize() == 1, f"el escenario no publicó una conexión ({pool._pool.qsize()})"
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_r5_que_falla)
        monkeypatch.setattr(aiosqlite, "connect", _connect_observado)
        unica = publicadas[0]
        monkeypatch.setattr(vault_mod, "cerrar_conexion", _cerrar_con_cancelacion)

        try:
            async with asyncio.timeout(_TIMEOUT_EVENTO_S):
                await pool.close()
        except asyncio.CancelledError as atrapada:
            propagada = atrapada

        assert any(identidad == id(unica) for identidad in vistos), (
            "el drenaje no pasó la conexión por la política de cierre compartida"
        )
        assert propagada is not None, (
            "el drenaje descartó la cancelación que devolvió el cierre: el dueño de la tarea queda sin "
            "poder cancelarla y un fallo de cierre se leería como un cierre normal"
        )
        assert propagada is cancelacion, "la cancelación propagada no es la misma que devolvió el cierre"
        assert pool.shutdown_completo is False, (
            "el veredicto no se asentó antes de propagar la cancelación: el pool quedaría con el "
            "veredicto del cierre anterior aunque en éste quedó una conexión sin confirmar"
        )
    finally:
        monkeypatch.setattr(vault_mod, "cerrar_conexion", original_cerrar)
        monkeypatch.setattr(aiosqlite, "connect", original_connect)
        doble.soltar_todo()
        doble.restaurar(monkeypatch)
        await _devolver_gestores(gestores)
        with contextlib.suppress(BaseException):
            await pool.close()
        await _rescatar(publicadas, creadas, list(getattr(pool, "_aperturas_sin_confirmar", [])))


# ---------------------------------------------------------------------------
# F02 — la exclusión concurrente del shutdown
# ---------------------------------------------------------------------------


async def test_f02_r5_01_dos_cierres_concurrentes_no_publican_exito_prematuro(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§4: ningún llamador observa shutdown completo mientras otro sigue cerrando.

    Escenario del auditor, con intercalación FORZADA por eventos en vez de por
    ``sleep``: el primer ``close()`` entra al cierre de una conexión viva y ahí
    queda suspendido (el doble dispara ``en_cierre`` desde dentro del cierre). Con
    el primero detenido dentro del drenaje, se lanza el segundo ``close()``.

    Antes del arreglo el segundo veía ``_drenaje_iniciado=True`` —el primero ya lo
    había fijado antes de bloquearse—, se saltaba su drenaje, reclamaba un conjunto
    vacío y publicaba ``shutdown_completo=True``. La exclusión protegía las
    BANDERAS, no el RESULTADO.

    El segundo debe quedar esperando al primero. Se mide: mientras el primero está
    bloqueado, el segundo no terminó. Y al final los dos dicen lo mismo que el
    estado real.

    ``_drenar`` recorre la cola de a una y la conexión suspendida ya salió de ella
    cuando se dispara ``llegada``, así que el segundo ``close()`` encuentra la cola
    con una conexión y no con dos: lo que se mide no depende de cuántas queden.
    """
    db = tmp_path / "f02_r5_01.db"
    pool = _pool_r5(db, capacidad=2)
    doble = _instalar_doble(monkeypatch)

    gestores: list[Any] = []
    publicadas: list[Any] = []
    primero: asyncio.Task[None] | None = None
    segundo: asyncio.Task[None] | None = None
    try:
        gestores = await _publicar_conexiones(pool, 2)
        publicadas = list(pool._pool._queue)  # type: ignore[attr-defined]
        assert pool._pool.qsize() == 2, f"el escenario no publicó dos conexiones ({pool._pool.qsize()})"
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_r5_que_falla)
        primera = publicadas[0]

        llegada, _gate = doble.suspender(primera)

        primero = asyncio.create_task(pool.close(), name="close-1")
        await _esperar(llegada, "el primer close() debe estar DENTRO del cierre de la primera conexión")

        segundo = asyncio.create_task(pool.close(), name="close-2")
        # Se le da al segundo la oportunidad de conspirar: si va a publicar éxito
        # sin esperar, lo hace ahora. ``sleep(0)`` no espera tiempo: sólo deja
        # correr lo que ya está listo.
        for _ in range(5):
            await asyncio.sleep(0)

        assert not segundo.done(), (
            "el segundo close() retornó mientras el primero seguía cerrando una conexión viva: la "
            "exclusión protege la bandera, no el resultado, así que publicó un shutdown completo que no "
            "ocurrió"
        )
        assert pool.shutdown_completo is False, (
            "con el primer close() todavía cerrando, el pool ya se leía como shutdown completo"
        )
        assert not _esta_cerrada(primera), "el escenario es inconsistente: la primera ya se cerró"

        doble.soltar(primera)
        await asyncio.wait_for(asyncio.gather(primero, segundo), timeout=_TIMEOUT_EVENTO_S)

        assert _esta_cerrada(primera), "la primera conexión no se cerró al liberar el escenario"
        assert pool.shutdown_completo is True, "todo se cerró y el veredicto no lo refleja"
    finally:
        doble.soltar_todo()
        for tarea in (primero, segundo):
            if tarea is not None and not tarea.done():
                tarea.cancel()
                with contextlib.suppress(BaseException):
                    await tarea
        doble.restaurar(monkeypatch)
        await _devolver_gestores(gestores)
        with contextlib.suppress(BaseException):
            await pool.close()
        await _rescatar(publicadas)


async def test_f02_r5_02_el_segundo_cierre_no_duplica_el_cierre_de_la_retenida(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§4: la exclusión tampoco puede duplicar cierres de conexiones retenidas.

    Al serializar el shutdown, el segundo ``close()`` ya no se "salta" el trabajo
    del primero — y eso abre el riesgo simétrico: que lo repita. Sobre una conexión
    retenida cuyo cierre cuesta (aquí, uno suspendido), cerrarla dos veces en
    paralelo es el defecto que F02 (D R3) eliminó: dos dueños del mismo cierre.

    Se mide el número de cierres CONCURRENTES observados sobre la retenida: el doble
    registra entrada y salida, así que si el segundo ``close()`` entra mientras el
    primero está dentro, la cuenta concurrente llega a 2.

    La retenida se produce con el POOL ABIERTO y la cola VACÍA: se publican dos
    conexiones, se dejan prestadas, y recién entonces el ``acquire`` que falla no
    puede reusar ninguna y tiene que crear (regla 3 del encabezado).

    El WAL se rompe SÓLO para esa apertura —después de vaciar la cola— y se
    restaura enseguida: el ``close()`` posterior tiene que encontrar una conexión
    viva que cerrar y un cierre que pueda completarse cuando el escenario lo
    libere. Rompiendo el WAL durante todo el escenario, la primera ronda moría con
    ``DID NOT RAISE`` (el acquire reusaba) y el ``close()`` habría fallado por WAL
    en vez de por el defecto que F02 mide.
    """
    db = tmp_path / "f02_r5_02.db"
    # Capacidad 4: se prestan dos conexiones para dejar la cola vacía y el acquire
    # que falla necesita un permiso LIBRE. Con capacidad 2 los dos permisos estarían
    # consumidos por las prestadas y el acquire moriría por timeout del semáforo
    # (``VaultStorageError``) en vez de fallar por WAL, que es lo que el escenario
    # necesita (defecto de montaje medido en la ronda anterior).
    pool = _pool_r5(db, capacidad=4)
    doble = _instalar_doble(monkeypatch)

    dentro = 0
    maximo_concurrente = 0

    gestores: list[Any] = []
    publicadas: list[Any] = []
    prestadas: list[Any] = []
    primero: asyncio.Task[None] | None = None
    segundo: asyncio.Task[None] | None = None
    la_retenida: Any = None
    try:
        # PASO 1 — la cola queda VACÍA: se publican dos y se dejan prestadas.
        # ``_publicar_conexiones`` DEVUELVE los gestores y además deja la última
        # conexión EN LA COLA (su ``__aexit__`` ya corrió), así que lo que queda
        # publicado son 1, no 2: el ``assert`` de 2 medía una expectativa falsa y
        # nadie se había dado cuenta porque el test nunca llegaba a ejecutarse
        # contra R4 —el RED lo veía colgado por otra razón—. Lo que el escenario
        # necesita es la cola vacía al final; se presta lo que haya, sin afirmar
        # un número que el helper no promete.
        gestores = await _publicar_conexiones(pool, 2)
        prestadas = await _vaciar_cola(pool)
        assert pool._pool.qsize() == 0, "el escenario dejó conexiones en la cola: el acquire reusaría"

        # PASO 2 — la retenida: WAL roto SÓLO durante esta apertura, y cierre
        # también roto durante ella. Con sólo el WAL roto la apertura fallida
        # CIERRA bien su conexión y no retiene nada (defecto de montaje medido:
        # ``retenidas=0``), así que el escenario no llegaría a tener una retenida
        # que el segundo ``close()`` pudiera duplicar. La causa se retira
        # inmediatamente después, para que el ``close()`` posterior encuentre un
        # cierre que SÍ puede completarse cuando el escenario lo libere.
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_r5_que_falla)
        doble.fallan_todas = True
        with pytest.raises(sqlite3.OperationalError, match="fallo inyectado: WAL"):
            async with pool.acquire():
                pass
        doble.fallan_todas = False
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _CONVERTIR_A_WAL_ORIGINAL)
        assert len(pool._aperturas_sin_confirmar) == 1, (
            f"el escenario no dejó exactamente una retenida ({len(pool._aperturas_sin_confirmar)})"
        )
        la_retenida = next(iter(pool._aperturas_sin_confirmar))

        # Instrumentación de concurrencia sobre la retenida. Se envuelve la
        # ENTRADA a ``_cerrar`` del doble, no su ``original``: el doble suspende
        # ANTES de llamar a ``original``, así que envolver ``original`` cuenta
        # los cierres que ya pasaron la suspensión y nunca ve el solapamiento
        # —medido: dos tareas entraban a ``_cerrar`` y la cuenta máxima quedaba
        # en 1—. La entrada a ``_cerrar`` es el punto donde el cierre EMPIEZA,
        # que es lo que la exclusión tiene que serializar.
        original_crudo_cerrar = type(doble)._cerrar

        async def _cerrar_instrumentado(mismo: Any, conn_self: Any) -> Any:
            nonlocal dentro, maximo_concurrente
            if id(conn_self) != id(la_retenida):
                return await original_crudo_cerrar(mismo, conn_self)
            dentro += 1
            maximo_concurrente = max(maximo_concurrente, dentro)
            try:
                return await original_crudo_cerrar(mismo, conn_self)
            finally:
                dentro -= 1

        monkeypatch.setattr(type(doble), "_cerrar", _cerrar_instrumentado)
        llegada, _gate = doble.suspender(la_retenida)

        # Las prestadas se devuelven ANTES de cerrar: ``_drenar`` espera hasta
        # ``_timeout`` a que los borrowers devuelvan, y con dos conexiones
        # prestadas el escenario pagaría cinco segundos por algo que no mide. Se
        # devuelven a la cola y el drenaje las cierra, que es el camino normal.
        await _devolver_gestores(prestadas)
        prestadas = []

        primero = asyncio.create_task(pool.close(), name="close-1")
        await _esperar(llegada, "el primer close() debe estar DENTRO del cierre de la retenida")

        segundo = asyncio.create_task(pool.close(), name="close-2")

        # BARRERA, no muestreo. Se cede el control hasta que el solapamiento sea
        # OBSERVABLE —``maximo_concurrente > 1``— o hasta que expire una ventana
        # acotada. Las cinco ``await asyncio.sleep(0)`` de la versión anterior
        # eran una muestra: en R4 el segundo dueño del cierre aparece a través de
        # la tarea hija blindada de ``completar_operacion_db``, que arranca
        # DESPUÉS de esos cinco turnos, así que el ``assert`` se decidía antes de
        # que el defecto existiera y el test quedaba colgado en el ``gather``
        # esperando un cierre que R4 nunca completa. Una ventana acotada mide el
        # defecto en vez de suponer cuándo aparece; si no aparece, el ``assert``
        # siguiente falla con el diagnóstico de que la exclusión funcionó.
        # La ventana se mide en TURNOS del loop, no en segundos: el solapamiento
        # —cuando existe— aparece en los primeros turnos en que la tarea hija
        # blindada arranca, y girar ``sleep(0)`` durante 10 s sólo encarecía el
        # GREEN. ``_TURNOS_VENTANA`` es holgadamente mayor que la cadena de
        # ``await`` que separa al segundo llamador de su entrada real —medido:
        # con R4 el solapamiento se observa dentro de la ventana, y con el
        # candidato no aparece en ningún turno porque el lock lo impide—.
        for _ in range(_TURNOS_VENTANA):
            if maximo_concurrente > 1:
                break
            await asyncio.sleep(0)

        try:
            assert maximo_concurrente <= 1, (
                f"{maximo_concurrente} cierres concurrentes sobre la MISMA conexión retenida: la exclusión "
                "serializó la entrada pero no el trabajo, así que dos llamadores son dueños del mismo cierre"
            )
        finally:
            # La suspensión se libera ACÁ, cuando termina la fase concurrente, y no
            # al final del test: ``suspender`` registra por ``id(conn)``, y el
            # ``id`` de la retenida puede ser reutilizado por una conexión que la
            # limpieza cree o cierre después. Si el registro quedara vivo, esa
            # conexión ajena caería en un ``gate`` que ya nadie dispara y el
            # ``finally`` se colgaría —un cuelgue no es un veredicto, y se midió
            # exactamente eso—. Con ``soltar_todo()`` desde el ``finally`` NO
            # alcanza: el problema no es un gate pendiente, es uno NUEVO.
            doble.soltar(la_retenida)

        await asyncio.wait_for(asyncio.gather(primero, segundo), timeout=_TIMEOUT_EVENTO_S)
        assert _esta_cerrada(la_retenida), "la retenida no se cerró al liberar el escenario"
    finally:
        # ORDEN CRÍTICO — la suspensión se libera ANTES de cualquier limpieza.
        # La retenida sigue suspendida en ``doble.gate``, y
        # ``_devolver_gestores`` / ``pool.close()`` la vuelven a cerrar: con la
        # instrumentación puesta y el doble todavía activo, cada uno de esos
        # cierres espera el ``gate`` que nadie va a liberar salvo
        # ``soltar_todo()``.  Una limpieza que depende del orden accidental de
        # esas llamadas convierte cualquier rojo del cuerpo en un cuelgue del
        # ``finally`` —y un cuelgue no es un veredicto—.  Se mide primero contra
        # producción: el cuerpo colgaba y la limpieza, que ya soltaba, nunca
        # llegaba a correr.
        doble.soltar_todo()
        for tarea in (primero, segundo):
            if tarea is not None and not tarea.done():
                # Se pide la cancelación y NO se la espera. En R4 ``close()``
                # reclama las retenidas por ``cerrar_conexion``, que corre el
                # cierre en una tarea hija BLINDADA; al ser cancelado, ``close()``
                # sigue esperando a esa hija antes de propagar, así que el
                # ``await tarea`` de la limpieza se cuelga igual que el cuerpo
                # —medido: el test quedaba vivo en esta línea con ``close-1``
                # frenado en ``credential_vault.py:508``—. La conexión que ese
                # cierre tenía en la mano la cierra ``_rescatar`` por el camino
                # crudo, que sí es cancelable.
                tarea.cancel()
        doble.restaurar(monkeypatch)
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _CONVERTIR_A_WAL_ORIGINAL)
        await _devolver_gestores(gestores)
        await _devolver_gestores(prestadas)
        # Presupuesto de limpieza. NO alcanza con ``wait_for(pool.close(), 5s)``:
        # ``close()`` reclama las retenidas a través de ``cerrar_conexion``, que
        # ejecuta el cierre en una tarea hija BLINDADA (``completar_operacion_db``
        # → ``asyncio.shield``). Un ``wait_for`` cancela al que espera, no a la
        # tarea blindada, así que con R4 la espera no expira nunca y la limpieza
        # se come el ``--timeout`` del test: se midió —el cuerpo ya había fallado
        # con el diagnóstico correcto y el veredicto se perdía en la limpieza—.
        # Se cancela la tarea de limpieza y se la deja; lo que quede abierto lo
        # cierra ``_rescatar`` con un ``close()`` crudo, que sí es cancelable.
        limpieza = asyncio.create_task(pool.close(), name="limpieza-cierre")
        try:
            await asyncio.wait_for(asyncio.shield(limpieza), timeout=5.0)
        except BaseException:
            # NO se la espera: ``close()`` de R4, al ser cancelado, sigue
            # esperando a la tarea hija blindada antes de propagar la
            # cancelación, así que ``await limpieza`` vuelve a colgarse. Se pide
            # la cancelación y se la abandona; ``_rescatar`` cierra las
            # conexiones por el camino crudo, que sí es cancelable.
            limpieza.cancel()
        retenidas = list(getattr(pool, "_aperturas_sin_confirmar", []))
        await _rescatar(publicadas, retenidas, [la_retenida] if la_retenida is not None else [])


async def test_f02_r5_03_una_apertura_en_vuelo_no_entra_al_pool_tras_el_shutdown(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§4: una apertura en vuelo no puede incorporarse después del veredicto.

    El escenario concurrente obliga a sostener el lock durante el trabajo, y eso
    deja una ventana: un ``acquire`` que ya pasó el re-chequeo de ``_closed`` y está
    dentro de ``_create_connection`` puede terminar de crear su conexión justo
    después de que ``close()`` publique el veredicto. Si esa conexión se entregara,
    quedaría viva después de un shutdown declarado completo.

    ``acquire`` ya tenía el re-chequeo correcto (CV-1): al volver de crear, si
    ``_closed`` está puesto, cierra la conexión y falla cerrado. Lo que se mide acá
    es que SIGUE siendo así con el shutdown serializado — es la parte de §4 que un
    arreglo mal hecho (mover el re-chequeo, o retener la conexión creada) rompería
    sin que ningún test de R4 lo notara.

    Montaje: capacidad 6, las DOS conexiones publicadas quedan prestadas (cola
    vacía), así el acquire en vuelo TIENE que crear. El ``connect`` se suspende
    antes de crear, el ``close()`` se lanza mientras está suspendido, y recién
    entonces se le permite crear: la conexión nace con ``_closed`` ya puesto.

    Capacidad 6 y no 2: ``close()`` espera a que el in-flight termine y, al
    vencer ese presupuesto, pasa las prestadas por la política de cierre. Con un
    solo permiso libre, el acquire en vuelo no llega a crear y el evento que el
    escenario espera no se dispara nunca (medido: el escenario moría por timeout
    de montaje y no medía la ventana). Con holgura de permisos el acquire entra a
    ``_create_connection`` y la ventana existe.
    """
    db = tmp_path / "f02_r5_03.db"
    pool = _pool_r5(db, capacidad=6)
    doble = _instalar_doble(monkeypatch)

    creada: list[Any] = []
    original_connect = aiosqlite.connect
    entrando = asyncio.Event()
    puede_terminar = asyncio.Event()

    async def _connect_suspendido(*args: Any, **kwargs: Any) -> Any:
        entrando.set()
        await asyncio.wait_for(puede_terminar.wait(), timeout=_TIMEOUT_EVENTO_S)
        conn = await original_connect(*args, **kwargs)
        creada.append(conn)
        return conn

    gestores: list[Any] = []
    publicadas: list[Any] = []
    tarea: asyncio.Task[None] | None = None
    cierre: asyncio.Task[None] | None = None
    try:
        gestores = await _publicar_conexiones(pool, 2)
        publicadas = list(pool._pool._queue)  # type: ignore[attr-defined]
        assert pool._pool.qsize() == 2, f"el escenario no publicó dos conexiones ({pool._pool.qsize()})"
        # Se VACÍA la cola: con una conexión publicada, el acquire en vuelo la
        # REUSARÍA y nunca entraría a crear — el evento ``entrando`` no llegaba y
        # el test moría por timeout de montaje, no por conducta (medido en la
        # ronda anterior). Se prestan las dos y quedan así durante todo el
        # escenario; el ``finally`` las devuelve.
        vaciadas = await _vaciar_cola(pool)
        assert pool._pool.qsize() == 0, "el escenario dejó conexiones en la cola: el acquire en vuelo reusaría"
        monkeypatch.setattr(aiosqlite, "connect", _connect_suspendido)

        async def _prestamo_largo() -> None:
            async with pool.acquire():
                await asyncio.wait_for(puede_terminar.wait(), timeout=_TIMEOUT_EVENTO_S)

        tarea = asyncio.create_task(_prestamo_largo(), name="acquire-en-vuelo")
        await _esperar(entrando, "el acquire en vuelo debe estar dentro de la creación")

        cierre = asyncio.create_task(pool.close(), name="close")
        for _ in range(5):
            await asyncio.sleep(0)
        # close() está esperando a que el in-flight termine: se le permite crear y
        # fracasar cerrado.
        puede_terminar.set()
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(cierre, timeout=_TIMEOUT_EVENTO_S)

        assert creada, "el escenario no creó la conexión en vuelo: no está midiendo la ventana"
        for conn in creada:
            assert _esta_cerrada(conn), (
                "una conexión creada por un acquire en vuelo quedó VIVA después del shutdown: el "
                "re-chequeo de _closed tras crear dejó de cerrarla, y el pool ya publicó su veredicto"
            )
    finally:
        puede_terminar.set()
        monkeypatch.setattr(aiosqlite, "connect", original_connect)
        for pendiente in (tarea, cierre):
            if pendiente is not None and not pendiente.done():
                pendiente.cancel()
                with contextlib.suppress(BaseException):
                    await pendiente
        doble.soltar_todo()
        doble.restaurar(monkeypatch)
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _CONVERTIR_A_WAL_ORIGINAL)
        await _devolver_gestores(gestores)
        await _devolver_gestores(vaciadas)
        with contextlib.suppress(BaseException):
            await pool.close()
        await _rescatar(publicadas, creada)


# ---------------------------------------------------------------------------
# F03 — acumulación acotada antes del shutdown
# ---------------------------------------------------------------------------
#
# MONTAJE DE F03, y por qué no es el de F01
# -----------------------------------------
# Para que el defecto se MANIFIESTE hace falta que se cumplan tres cosas a la
# vez, y las tres costaron una ronda de medición encontrarlas:
#
#   1. El pool tiene que ADMITIR adquisiciones (``_closed`` en False): el
#      contrato es explícito en que el test R4-07 no cubre esto porque verifica
#      adquisiciones después de cerrar, cuando ``acquire`` ya rechaza.
#   2. Cada intento tiene que CREAR una conexión nueva, no reusar. Eso exige la
#      cola vacía (conexiones prestadas), pero —y acá está la trampa medida— prestar
#      conexiones consume PERMISOS del ``BoundedSemaphore``. Con un pool de
#      capacidad 2 y las 2 conexiones prestadas, el intento siguiente se queda
#      esperando el semáforo y muere por ``VaultStorageError: SQLite pool
#      timeout``: el resultado fue 0 conexiones creadas y 0 retenidas, y el test
#      habría pasado en falso sin medir nada. Por eso el pool del escenario se
#      dimensiona con holgura (capacidad 5) y se presta lo mínimo para vaciar la
#      cola: la acumulación se mide en el número de RETENIDAS —que es lo que el
#      defecto produce— y no en la capacidad nominal del pool. Con el pool
#      ARREGLADO hay que prestar TODO lo que quede en la cola: el gestor de
#      ``acquire`` devuelve su conexión al salir, así que una conexión liberada
#      repuebla la cola y el intento siguiente reusaría en vez de crear.
#   3. El CIERRE de esas conexiones tiene que fallar también. Si sólo falla el
#      WAL, las cinco conexiones se crean y se cierran bien: medido, ``creadas=5``
#      y ``retenidas=0``. La acumulación que el defecto produce es de conexiones
#      *retenidas*, es decir de aperturas Y cierres fallidos, que es exactamente lo
#      que §5 pide ejercitar ("fallos de apertura y de cierre PERSISTENTES mientras
#      el pool todavía admite adquisiciones").

#: Capacidad del pool de los escenarios de F03.
#:
#: Es la COTA (``_cota_retenidas`` = ``max_size``) y a la vez el techo de permisos
#: del semáforo, y las dos cosas tienen que satisfacerse con el mismo número:
#:
#: - Como COTA tiene que ser MENOR que el número de intentos; si no, la retención
#:   nunca la alcanza y el escenario no mide ninguna política de cota (medido: con
#:   capacidad 8 y cinco intentos, ``pendientes=5`` y ``5 < 5`` falla).
#: - Como SEMÁFORO tiene que dejar permiso libre después de prestar las conexiones
#:   que vacían la cola. Con capacidad 3, se publica y presta 1 y quedan 2
#:   permisos; cada intento fallido devuelve el suyo, así que alcanza para los 5.
#:
#: 3 y 5 son, entonces, los dos números que hacen que el escenario mida la cota:
#: la retención se topa con 3 antes de llegar al quinto intento.
_CAPACIDAD_F03 = 3
#: Intentos fallidos de F03. Mayor que la cota por construcción (3), para que el
#: exceso exista y el fallo cerrado sea observable.
_INTENTOS_F03 = 5


async def _vaciar_cola(pool: Any) -> list[Any]:
    """Saca de la cola lo que haya y devuelve los gestores que la retienen.

    Es lo que F03 necesita y ``_publicar_conexiones`` NO hace: para que cada
    intento CREE, la cola tiene que estar VACÍA, y para eso las conexiones tienen
    que quedar PRESTADAS —no devueltas— mientras duran los intentos.

    Con el pool ARREGLADO el motivo es doble: además de que el intento tiene que
    crear, el ``finally`` del gestor de ``acquire`` DEVUELVE su conexión a la cola
    —regla 3—, así que si un intento fallido dejara la suya ahí, la cola se
    repoblaría y el intento siguiente reusaría en vez de crear. Se presta todo lo
    que haya, no una por conexión liberada después.
    """
    gestores: list[Any] = []
    while not pool._pool.empty():
        gestor = pool.acquire()
        await gestor.__aenter__()
        gestores.append(gestor)
        # Un intento fallido puede haber publicado su conexión en el medio: se
        # sigue vaciando hasta que la cola quede realmente vacía.
    return gestores


async def _aperturas_y_cierres_fallidos(pool: Any, cantidad: int) -> list[Any]:
    """Produce ``cantidad`` aperturas fallidas cuyo cierre también falla.

    ``acquire`` sólo crea cuando la cola está vacía, así que el escenario deja el
    pool sin conexiones en la cola (todas prestadas) antes de llamar acá. Cada
    intento levanta; lo que interesa no es la excepción sino el efecto sobre el
    ownership.

    Devuelve las conexiones que cada intento fallido dejó EN LA COLA. Con el pool
    arreglado el ``finally`` del gestor devuelve su conexión —o la del intento
    anterior— a la cola, y una conexión devuelta que nadie presta vuelve a ser
    reusada en el intento siguiente. Si el test no la aparta después de cada
    intento, el siguiente REUSA y no CREA, y el escenario deja de medir la
    acumulación. Se aparta acá, en el mismo bucle, para que el escenario no
    dependa de que el llamador acierte el orden.
    """
    apartadas: list[Any] = []
    for _ in range(cantidad):
        with contextlib.suppress(sqlite3.OperationalError, VaultStorageError):
            async with pool.acquire():
                pass
        # Se vacía la cola después de CADA intento, no al final: si el intento
        # devolvió una conexión, se aparta antes de que el siguiente pueda
        # reusarla.
        apartadas.extend(await _vaciar_cola(pool))
    return apartadas


async def test_f03_r5_01_las_aperturas_fallidas_no_se_acumulan_sin_cota(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§5: con el pool ABIERTO, las aperturas fallidas no crecen sin límite.

    Escenario del auditor: aperturas fallidas consecutivas con el pool todavía
    admitiendo adquisiciones. En R4 el resultado medido es UNA conexión retenida
    por intento, cada una con su worker non-daemon: no hay ninguna política que
    acote la acumulación.

    La COTA de referencia es la admisión del pool —``_max_size``—, que es también
    el techo de conexiones que puede sostener vivas a la vez. El escenario la deja
    en 3 y hace 5 intentos: retener más de 3, o una por intento, es exactamente el
    defecto. Una política de cota acota los recursos retenidos en la admisión del
    pool, porque por encima de ella no hay nada que el pool pueda entregar: si
    retuviera uno por intento, no acotaría nada.

    La aserción no es "el conjunto no admite duplicados" —las conexiones son
    distintas, el conjunto las acepta felizmente—, sino que el número de recursos
    pendientes quede acotado por una política explícita, que el exceso falle
    CERRADO y que el pool no se auto-cierre como forma de acotar.
    """
    db = tmp_path / "f03_r5_01.db"
    capacidad = _CAPACIDAD_F03
    intentos_fallidos = _INTENTOS_F03
    pool = _pool_r5(db, capacidad=capacidad)
    doble = _instalar_doble(monkeypatch)

    gestores: list[Any] = []
    estables: list[Any] = []
    try:
        # Conexiones ESTABLES que abren el camino de creación: se publican
        # suficientes y se dejan prestadas para vaciar la cola, pero no todas las
        # que el semáforo permite — si se consumieran todos los permisos, el
        # intento fallido moriría por timeout del semáforo y no por el WAL.
        #
        # Se publica UNA sola conexión y se deja prestada: con la cola vacía el
        # intento CREA, y con el semáforo en 3 menos 1 quedan 2 permisos libres
        # para los cinco intentos (cada intento devuelve el permiso que usa).
        # Prestar más conexiones vacía la cola igual pero come permisos, y con
        # todos consumidos el intento muere por timeout.
        await _publicar_conexiones(pool, 1)
        estables = await _vaciar_cola(pool)
        assert pool._pool.qsize() == 0, "el escenario dejó conexiones en la cola: los intentos reusarían"
        assert not pool._closed, "el pool tiene que ADMITIR adquisiciones para que el escenario mida lo que dice medir"

        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_r5_que_falla)
        # Fallo de cierre PERSISTENTE sobre toda conexión nueva: es lo que hace que
        # una apertura fallida deje una conexión RETENIDA en vez de cerrarla.
        doble.fallan_todas = True

        apartadas = await _aperturas_y_cierres_fallidos(pool, intentos_fallidos)

        pendientes = _propietarios_de_recursos_pendientes(pool)
        assert pendientes, (
            "el escenario no retuvo ninguna conexión: no está midiendo la acumulación. Revisar el "
            "montaje (permisos del semáforo y fallo de cierre), no la producción"
        )
        # La cota se exige ESTRICTAMENTE menor que el número de intentos: si se
        # retuvo una por intento, no hay cota. Y se acota además por la capacidad
        # de admisión del pool, que es el techo de lo que puede sostener vivo.
        assert len(pendientes) < intentos_fallidos, (
            f"{len(pendientes)} recursos pendientes tras {intentos_fallidos} aperturas fallidas con el "
            "pool ABIERTO: se retuvo UNA POR INTENTO, así que no hay ninguna política que acote la "
            "acumulación antes del shutdown. Cada apertura fallida suma una conexión retenida con su "
            "worker non-daemon"
        )
        assert len(pendientes) <= capacidad, (
            f"la retención ({len(pendientes)}) excede la cota de admisión del pool ({capacidad})"
        )
        assert not pool._closed, (
            "el pool se cerró por su cuenta para acotar la acumulación: cerrar el pool no admite "
            "adquisiciones, y el contrato pide una política de retención, no un cierre encubierto"
        )
        assert not pool.shutdown_completo, "el pool publicó un shutdown completo sin que nadie lo cerrara"
    finally:
        doble.fallan_todas = False
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _CONVERTIR_A_WAL_ORIGINAL)
        doble.soltar_todo()
        doble.restaurar(monkeypatch)
        await _devolver_gestores(gestores)
        with contextlib.suppress(BaseException):
            await pool.close()
        await _rescatar(estables, apartadas, list(getattr(pool, "_aperturas_sin_confirmar", [])))


async def test_f03_r5_02_el_exceso_falla_cerrado_y_no_pierde_ownership(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§5: al llegar al límite, el pool falla CERRADO — nunca pierde una conexión.

    Una política de cota tiene dos formas equivocadas y una correcta:

    - Dejar de retener: la conexión excedente se abandona. Es el defecto de F01 con
      otro disfraz — el pool deja de ser dueño de una conexión viva.
    - No hacer nada: acumula. Es el defecto de F03.
    - Fallar cerrado: la apertura nueva NO se publica y su conexión se cierra o se
      retiene dentro de la cota. Ninguna conexión queda sin dueño.

    Acá se mide la tercera: tras exceder el límite, TODA conexión creada por el
    pool está o confirmada como cerrada, o alcanzable desde el pool.
    """
    db = tmp_path / "f03_r5_02.db"
    capacidad = _CAPACIDAD_F03
    pool = _pool_r5(db, capacidad=capacidad)
    doble = _instalar_doble(monkeypatch)

    creadas: list[Any] = []
    original_connect = aiosqlite.connect

    async def _connect_observado(*args: Any, **kwargs: Any) -> Any:
        conn = await original_connect(*args, **kwargs)
        creadas.append(conn)
        return conn

    gestores: list[Any] = []
    try:
        await _publicar_conexiones(pool, 1)
        gestores = await _vaciar_cola(pool)
        assert pool._pool.qsize() == 0, "el escenario dejó conexiones en la cola: los intentos reusarían"
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_r5_que_falla)
        monkeypatch.setattr(aiosqlite, "connect", _connect_observado)
        doble.fallan_todas = True

        apartadas = await _aperturas_y_cierres_fallidos(pool, _INTENTOS_F03)

        assert creadas, "el escenario no creó ninguna conexión: no está midiendo la acumulación"
        pendientes = _propietarios_de_recursos_pendientes(pool)
        huerfanas = [conn for conn in creadas if not _esta_cerrada(conn) and not any(p is conn for p in pendientes)]
        assert not huerfanas, (
            f"{len(huerfanas)} conexión(es) creadas por el pool no están ni cerradas ni retenidas: la "
            "política de cota las abandonó, que es el defecto de F01 con otro disfraz"
        )
        assert len(pendientes) <= capacidad, (
            f"la cota no se aplicó: {len(pendientes)} pendientes tras {_INTENTOS_F03} aperturas "
            f"fallidas, con la cota en {capacidad}. Retener por encima de la cota significa que no hay "
            "límite"
        )
    finally:
        doble.fallan_todas = False
        monkeypatch.setattr(aiosqlite, "connect", original_connect)
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _CONVERTIR_A_WAL_ORIGINAL)
        doble.soltar_todo()
        doble.restaurar(monkeypatch)
        await _devolver_gestores(gestores)
        with contextlib.suppress(BaseException):
            await pool.close()
        await _rescatar(creadas, apartadas, list(getattr(pool, "_aperturas_sin_confirmar", [])))


async def test_f03_r5_03_lo_retenido_se_recupera_sin_reabrir_el_pool(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§5: retirada la causa, lo retenido se recupera dentro del MISMO ``close()``.

    Una cota que no deja recuperar convierte la retención en una fuga lenta: el
    pool no acumula más, pero tampoco libera lo acumulado. Y una que recupera
    reabriendo el pool rompe el contrato irreversible de ``_closed``.

    La recuperación se exige en la MISMA llamada a ``close()``, no en una
    siguiente. Reintentar en la llamada siguiente ya lo hacía R4 —su recuperación
    secuencial de retenidas quedó aceptada y no se reabre—, así que pedir sólo
    "algún ``close()`` futuro lo cierra" deja el test en verde sobre el defecto de
    §3.2: una llamada que retorna dejando la conexión viva y declara el trabajo
    hecho. Lo que §5 pide es que la cota no impida recuperar DENTRO del shutdown:
    el drenaje y el reclamo son la misma operación de cierre.

    Sobre R4 esto falla por dos motivos independientes: ``shutdown_completo`` sale
    ``True`` con conexiones vivas (la retenida nunca entró en el veredicto porque
    el drenaje no la recorre) y las retenidas siguen abiertas.
    """
    db = tmp_path / "f03_r5_03.db"
    capacidad = _CAPACIDAD_F03
    pool = _pool_r5(db, capacidad=capacidad)
    doble = _instalar_doble(monkeypatch)

    gestores: list[Any] = []
    apartadas: list[Any] = []
    try:
        await _publicar_conexiones(pool, 1)
        gestores = await _vaciar_cola(pool)
        assert pool._pool.qsize() == 0, "el escenario dejó conexiones en la cola: los intentos reusarían"
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_r5_que_falla)
        doble.fallan_todas = True
        apartadas = await _aperturas_y_cierres_fallidos(pool, _INTENTOS_F03)

        retenidas = list(getattr(pool, "_aperturas_sin_confirmar", []))
        assert retenidas, (
            "el escenario no retuvo ninguna conexión: con la política de cota, cinco aperturas cuyo "
            "cierre falla tienen que dejar los pendientes que la cota permite. Si no retuvo ninguno, o "
            "no hay cota que recuperar o el montaje dejó de inyectar el fallo de cierre"
        )

        # Se retira la causa que producía los fallos de apertura y de cierre.
        doble.fallan_todas = False
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _CONVERTIR_A_WAL_ORIGINAL)
        # Se devuelven ANTES de cerrar las conexiones que el escenario dejó
        # prestadas: una conexión prestada es un recurso pendiente que su dueño
        # todavía sostiene, así que el veredicto tiene que ser ``False`` mientras
        # siga prestada — y estos tests miden la recuperación de lo RETENIDO, no
        # la de lo prestado.
        await _devolver_gestores(gestores)
        gestores = []
        await _devolver_gestores(apartadas)
        apartadas = []
        await pool.close()

        for conn in retenidas:
            assert _esta_cerrada(conn), (
                "una conexión retenida siguió abierta al retornar close(): la recuperación quedó "
                "diferida a una llamada posterior, que es el diferimiento que §3.2 prohíbe mientras "
                "una conexión viva mantiene su worker non-daemon y el proceso no puede terminar"
            )
        assert pool.shutdown_completo is True, "todo se cerró y el veredicto no lo refleja"
        assert pool._closed, "el pool se reabrió: el cierre no es reversible"
        with pytest.raises(VaultStorageError, match="closed"):
            async with pool.acquire():
                pass
    finally:
        doble.fallan_todas = False
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _CONVERTIR_A_WAL_ORIGINAL)
        doble.soltar_todo()
        doble.restaurar(monkeypatch)
        await _devolver_gestores(gestores)
        with contextlib.suppress(BaseException):
            await pool.close()
        await _rescatar(apartadas, list(getattr(pool, "_aperturas_sin_confirmar", [])))


# ---------------------------------------------------------------------------
# §6 — el contrato PÚBLICO: ``CredentialVault.close()`` informa el veredicto
# ---------------------------------------------------------------------------


async def test_s06_r5_01_el_consumidor_publico_distingue_un_shutdown_incompleto(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§6: ``CredentialVault.close()`` no puede tapar un cierre fallido.

    ``CredentialVault.close()`` era ``await self._pool.close()``: un passthrough sin
    veredicto. El consumidor público —el teardown de la app, el manager— no tenía
    forma de distinguir "cerré todo" de "retorné con conexiones vivas", y el único
    sitio donde ese hecho existía era un atributo del pool privado.

    El arreglo no puede ser "devolver siempre True" ni "levantar siempre": el cierre
    normal tiene que seguir siendo un retorno normal (compatibilidad), y una
    cancelación tiene que seguir propagándose (política del proyecto). Lo que se
    exige es que el veredicto sea OBSERVABLE por el consumidor.
    """
    db = tmp_path / "s06_r5_01.db"
    boveda = CredentialVault(db_path=str(db), master_key=_CLAVE, salt_dir=db.parent.resolve())
    doble = _instalar_doble(monkeypatch)
    try:
        await boveda.initialize()
        assert hasattr(boveda, "shutdown_completo"), (
            "CredentialVault no expone el veredicto: el consumidor público no puede distinguir un "
            "shutdown completo de uno que no lo fue"
        )
        assert boveda.shutdown_completo is False, "'todavía no se intentó' no puede leerse como 'se completó'"

        await boveda.close()
        assert boveda.shutdown_completo is True, "el cierre normal no se informó como completo"
    finally:
        doble.soltar_todo()
        doble.restaurar(monkeypatch)
        with contextlib.suppress(BaseException):
            await boveda.close()


async def test_s06_r5_02_un_cierre_fallido_no_se_oculta_detras_de_un_retorno_exitoso(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§6: un cierre real que falla no puede presentarse como éxito.

    Es la forma pública de F01-4. Si el pool tiene una conexión viva y
    ``CredentialVault.close()`` retorna normal, el consumidor concluye "ya está": no
    reintenta, no alerta y el proceso no puede terminar por el worker non-daemon.
    El retorno tiene que distinguir el caso.

    La retenida se produce por el camino productivo del pool de la bóveda: se toma
    prestada la única conexión publicada por ``initialize`` y se deja la cola
    vacía, así el ``acquire`` con el WAL roto tiene que crear. Y el CIERRE de esa
    conexión también tiene que fallar: con sólo el WAL roto, la apertura fallida
    cierra bien su conexión y no retiene nada — medido, ``retenidas=0`` —, así que
    el escenario no llegaba a medir el veredicto (defecto de montaje de la ronda
    anterior).
    """
    db = tmp_path / "s06_r5_02.db"
    boveda = CredentialVault(db_path=str(db), master_key=_CLAVE, salt_dir=db.parent.resolve())
    doble = _instalar_doble(monkeypatch)
    prestatarios: list[Any] = []
    retenidas: list[Any] = []
    try:
        await boveda.initialize()
        # La causa se instala DESPUÉS de inicializar: ``initialize`` usa el pool y
        # con el WAL roto no podría completar.
        # Se VACÍA la cola de la bóveda: ``initialize`` deja conexiones publicadas,
        # y con una en la cola el ``acquire`` la REUSARÍA en vez de crear. Para que
        # cree hace falta cola vacía; para que pueda adquirir, permiso libre.
        prestatarios = await _vaciar_cola(boveda._pool)
        assert boveda._pool._pool.qsize() == 0, "el escenario dejó conexiones en la cola de la bóveda"
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_r5_que_falla)
        doble.fallan_todas = True
        with contextlib.suppress(BaseException):
            async with boveda._pool.acquire():
                pass
        retenidas = list(getattr(boveda._pool, "_aperturas_sin_confirmar", []))
        assert retenidas, "el escenario no dejó ninguna conexión retenida"

        # La causa se retira ANTES de ``close()``: lanzar también ``_reclamar_aperturas_sin_confirmar``
        # no cambiaría el veredicto —lo mantiene ``False`` por dos caminos distintos, y
        # entonces el test pasaría por la razón equivocada—. Con el cierre sano, el
        # único hecho que puede dejar el veredicto en ``False`` es que el pool no
        # publica ningún veredicto, que es exactamente el defecto de §6. Y el
        # pendiente sigue pendiente porque R4 sólo reintenta lo retenido en la
        # SIGUIENTE llamada: ``_drenar`` corre una sola vez por pool.
        doble.fallan_todas = False
        await boveda.close()

        assert boveda.shutdown_completo is False, (
            "CredentialVault.close() retornó como un cierre normal habiendo una conexión viva: el "
            "consumidor no reintenta, no alerta, y el worker non-daemon impide terminar"
        )
    finally:
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _CONVERTIR_A_WAL_ORIGINAL)
        await _devolver_gestores(prestatarios)
        doble.soltar_todo()
        doble.restaurar(monkeypatch)
        with contextlib.suppress(BaseException):
            await boveda.close()
        await _rescatar(retenidas)


# ---------------------------------------------------------------------------
# Anclas AST de R5 — congelan la FORMA que los tres defectos tenían
# ---------------------------------------------------------------------------


def _metodos_del_pool() -> tuple[ast.Module, dict[str, Any]]:
    """AST del módulo y el mapa de métodos de ``_SQLitePool``."""
    fuente = pathlib.Path(vault_mod.__file__).read_text(encoding="utf-8")
    arbol_modulo = ast.parse(fuente)
    clase = next(
        nodo for nodo in ast.walk(arbol_modulo) if isinstance(nodo, ast.ClassDef) and nodo.name == "_SQLitePool"
    )
    metodos = {n.name: n for n in clase.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    return arbol_modulo, metodos


def test_ancla_r5_01_el_drenaje_no_descarta_el_ownership() -> None:
    """F01: ninguna conexión sale de la cola sin quedar bajo custodia del pool.

    Los tests dinámicos miden conducta; el ancla ataja a quien edite el archivo sin
    correr la suite. Se congela el patrón EXACTO que produjo el defecto:
    ``conn = self._pool.get_nowait()`` seguido de un ``await conn.close()`` dentro
    del mismo cuerpo, SIN que la conexión se registre en ninguna estructura de
    ownership. La forma correcta (retenerla y confirmar con ``cerrar_conexion``) se
    verifica por la presencia de la política compartida.
    """
    _, metodos = _metodos_del_pool()
    cuerpo_drenar = metodos["_drenar"]
    cierres_crudos = [
        nodo
        for nodo in ast.walk(cuerpo_drenar)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "close"
    ]
    assert not cierres_crudos, (
        "_drenar volvió a llamar conn.close() por su cuenta: si ese cierre falla, la conexión ya salió de "
        "la cola y no la posee nadie. Tiene que pasar por la política compartida (cerrar_conexion) y "
        "registrar el resultado"
    )


def test_ancla_r5_02_la_retencion_tiene_una_cota_explicita() -> None:
    """F03: la retención no puede volver a ser un ``add`` sin límite.

    Se congela que exista una COTA —un nombre propio, no un número mágico suelto—
    y que la retención la CONSULTE. Sin esta ancla, borrar la comprobación deja la
    suite dinámica en verde mientras el defecto de acumulación vuelve entero.

    La cota se busca en el camino de retención que ``_finalizar_apertura_fallida``
    usa, NO necesariamente en su propio cuerpo: el arreglo concentra la retención
    en un único punto (``_retener``) para que los dos caminos —apertura fallida y
    drenaje— no diverjan. Exigir el nombre dentro de ``_finalizar_apertura_fallida``
    congelaría la duplicación que el defecto dominante del repo produce.

    Lo que se exige, entonces, es: (a) existe una cota nombrada, y (b) la función
    que retiene la consulta — sea el cuerpo de ``_finalizar_apertura_fallida`` o
    la del método que éste invoca para retener.
    """
    _, metodos = _metodos_del_pool()

    # (a) La cota existe como concepto nombrado en el pool.
    fuente_clase = ast.parse(textwrap.dedent(inspect.getsource(vault_mod._SQLitePool)))
    atributos_de_cota = {
        nodo.attr
        for nodo in ast.walk(fuente_clase)
        if isinstance(nodo, ast.Attribute) and ("cota" in nodo.attr.lower() or "limite" in nodo.attr.lower())
    }
    metodos_de_cota = {nombre for nombre in metodos if "cota" in nombre.lower() or "limite" in nombre.lower()}
    assert atributos_de_cota or metodos_de_cota, (
        "no existe ninguna noción de cota en _SQLitePool: la retención de conexiones de aperturas "
        "fallidas volvió a no tener límite explícito"
    )

    # (b) Quien retiene la CONSULTA. Se sigue un salto de delegación como mucho:
    # el cuerpo de _finalizar_apertura_fallida o el del método que éste llama.
    cuerpo_finalizar = metodos["_finalizar_apertura_fallida"]
    delegados = {
        nodo.func.attr
        for nodo in ast.walk(cuerpo_finalizar)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr in metodos
    }
    cuerpos = [cuerpo_finalizar] + [metodos[nombre] for nombre in sorted(delegados)]

    usa_cota = False
    for cuerpo in cuerpos:
        for nodo in ast.walk(cuerpo):
            if isinstance(nodo, ast.Attribute) and nodo.attr in atributos_de_cota:
                usa_cota = True
    assert usa_cota, (
        "la retención no consulta la cota: _finalizar_apertura_fallida (ni el método al que delega) "
        f"mira {sorted(atributos_de_cota)}, así que el exceso crece sin límite otra vez"
    )

    ramas = [nodo for nodo in ast.walk(cuerpo_finalizar) if isinstance(nodo, ast.If)]
    assert ramas, (
        "_finalizar_apertura_fallida no tiene ninguna rama: retiene incondicionalmente, que es "
        "exactamente el add sin cota que F03 mide"
    )


def test_ancla_r5_03_el_veredicto_cubre_todo_recurso_pendiente() -> None:
    """§3.4/§6: el veredicto no puede volver a mirar un solo conjunto.

    En R4 el veredicto era ``not self._aperturas_sin_confirmar``. Alcanzaba porque
    era el único sitio donde se retenía; con el drenaje también retenido, un
    veredicto que mire un solo conjunto vuelve a mentir. El ancla exige que el
    veredicto no se calcule con una expresión sobre un atributo suelto.
    """
    _, metodos = _metodos_del_pool()
    assert "close" in metodos

    cuerpo_close = _cuerpo_sin_docstring(ast.parse(textwrap.dedent(inspect.getsource(vault_mod._SQLitePool.close))))
    asignaciones = []
    for nodo in ast.walk(cuerpo_close):
        # ``AnnAssign`` tiene ``target`` en singular y ``Assign`` tiene
        # ``targets``: leer ``targets[0]`` sobre un ``AnnAssign`` levanta
        # ``AttributeError``, que es un fallo del ancla y no del código medido.
        objetivo = (
            nodo.target
            if isinstance(nodo, ast.AnnAssign)
            else (nodo.targets[0] if isinstance(nodo, ast.Assign) else None)
        )
        if isinstance(objetivo, ast.Attribute) and objetivo.attr == "_shutdown_completo":
            asignaciones.append(nodo)
    assert asignaciones, "close() dejó de publicar el veredicto en _shutdown_completo"

    for asignacion in asignaciones:
        atributos_citados = {
            nodo.attr
            for nodo in ast.walk(asignacion.value)
            if isinstance(nodo, ast.Attribute) and nodo.attr.startswith("_aperturas")
        }
        assert not atributos_citados, (
            f"el veredicto volvió a calcularse sobre un único conjunto de retenidas "
            f"({sorted(atributos_citados)}): con el drenaje también retenido, un veredicto que mira "
            "una sola fuente publica shutdown completo con conexiones vivas"
        )


# ---------------------------------------------------------------------------
# §7.F — recuperación REAL con aiosqlite, y CERO workers non-daemon
# ---------------------------------------------------------------------------


async def test_f_recuperacion_real_sin_workers_non_daemon(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§7.F: la recuperación se mide con conexiones REALES, no sólo con dobles.

    La distinción que importa no es "¿hay un ``monkeypatch``?" sino "¿el objeto que
    sobrevive al fallo es un ``aiosqlite.Connection`` de verdad?". Un doble que
    sustituye la CONEXIÓN mide lógica; una conexión real cuyo cierre real se
    rechaza mide el daño que el contrato describe —un fd vivo y un worker
    ``non-daemon`` que impide terminar el proceso—.

    Por eso acá:

    - La conexión es REAL: la crea ``_create_connection`` llamando a
      ``aiosqlite.connect``, con su hilo y su fd. No hay doble de conexión.
    - El fallo es REAL y ocurre en la frontera de ``aiosqlite``:
      ``aiosqlite.Connection.close`` se envuelve una sola vez para que la primera
      llamada levante ``sqlite3.OperationalError`` y las siguientes funcionen. Es
      el mismo ``close`` del objeto real, ejercitado de verdad.
    - Lo que se mide es lo que los dobles NO pueden mostrar: que con el pool
      arreglado, ``close()`` cierra la conexión real y deja CERO workers
      ``non-daemon`` de ``aiosqlite`` vivos.

    Si el escenario no lograra retener nada, el test falla en vez de pasar en
    falso: un test que se satisface sin haber ejercitado el camino no mide nada.
    """
    db = tmp_path / "f_real.db"
    pool = _pool_r5(db, capacidad=3)

    def _workers_aiosqlite() -> set[threading.Thread]:
        vivos = set()
        for hilo in threading.enumerate():
            if hilo is threading.current_thread():
                continue
            objetivo = getattr(hilo, "_target", None)
            nombre_modulo = getattr(objetivo, "__module__", "") or ""
            if "aiosqlite" in nombre_modulo or "aiosqlite" in (hilo.name or ""):
                vivos.add(hilo)
        return vivos

    antes = _workers_aiosqlite()

    # Envoltura sobre el close REAL. Sólo se rechaza cuando el pestillo está
    # ARMADO, y una sola vez por conexión: si rechazara desde el principio, la
    # conexión estable de la publicación —que existe antes del escenario— se
    # llevaría el rechazo y la que hay que retener se cerraría sin problema
    # (defecto de montaje medido: la retenida quedaba abierta porque el rechazo se
    # había consumido en otra conexión).
    armado = {"si": False}
    cierres_rechazados: set[int] = set()
    original_close = aiosqlite.Connection.close

    async def _close_que_rechaza_una_vez(conn_self: Any) -> Any:
        if armado["si"] and id(conn_self) not in cierres_rechazados:
            cierres_rechazados.add(id(conn_self))
            raise sqlite3.OperationalError("fallo inyectado: cierre real rechazado una vez")
        resultado = await original_close(conn_self)
        # ``_esta_cerrada`` lee esta marca, y el doble de las otras pruebas la pone
        # al pasar al cierre real. Acá no hay doble, así que la pone la envoltura —
        # inmediatamente después del cierre REAL, que es lo que la marca significa.
        conn_self._cierre_confirmado_r4 = True
        return resultado

    monkeypatch.setattr(aiosqlite.Connection, "close", _close_que_rechaza_una_vez)

    retenida: Any = None
    gestores: list[Any] = []
    try:
        # Primero se publica y se presta todo: la cola queda vacía y el acquire
        # siguiente CREA una conexión real nueva. Después se rompe el WAL para esa
        # creación — con la cola vacía y el permiso libre, ``acquire`` crea.
        await _publicar_conexiones(pool, 1)
        gestores = await _vaciar_cola(pool)

        # Recién acá se arma el rechazo: la publicación ya terminó, así que la
        # única conexión que puede recibirlo es la que se va a crear ahora.
        armado["si"] = True

        async def _wal_real_roto(
            conn: Any, *, busy_timeout_ms: int, busy_timeout_operativo_ms: int | None = None
        ) -> None:
            raise sqlite3.OperationalError("fallo inyectado: WAL real rechazado")

        monkeypatch.setattr(vault_mod, "convertir_a_wal", _wal_real_roto)

        with contextlib.suppress(BaseException):
            async with pool.acquire():
                pass

        pendientes = list(pool._aperturas_sin_confirmar) + list(pool._drenaje_sin_confirmar)
        assert pendientes, (
            "el escenario no retuvo ninguna conexión REAL: la recuperación real no se estaría "
            "midiendo. Con la cola vacía, el WAL roto y el cierre rechazado una vez, la conexión "
            "tiene que quedar retenida"
        )
        retenida = pendientes[0]
        assert isinstance(retenida, aiosqlite.Connection), (
            f"la retenida no es una conexión real de aiosqlite sino {type(retenida).__name__}: el "
            "contrato de §7.F pide medir con conexiones reales, no con dobles"
        )

        # La causa se retira: el cierre de la retenida ya funciona (sólo se rechazó
        # una vez) y el WAL vuelve a funcionar para las conexiones que queden.
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _CONVERTIR_A_WAL_ORIGINAL)
        armado["si"] = False
        await _devolver_gestores(gestores)
        gestores = []

        await pool.close()

        assert _esta_cerrada(retenida), (
            "con una conexión REAL la retenida siguió abierta al retornar close(): la recuperación "
            "sólo funciona con los dobles"
        )
        assert pool.shutdown_completo is True, "la recuperación real cerró todo y el veredicto no lo refleja"
    finally:
        monkeypatch.setattr(vault_mod, "convertir_a_wal", _CONVERTIR_A_WAL_ORIGINAL)
        monkeypatch.setattr(aiosqlite.Connection, "close", original_close)
        if not pool._closed:
            with contextlib.suppress(BaseException):
                await pool.close()
        for pendiente in list(pool._aperturas_sin_confirmar) + list(pool._drenaje_sin_confirmar):
            await _cerrar_directo(pendiente)

    # Se le da a los workers la oportunidad de terminar: ``close()`` de aiosqlite
    # señala al hilo y éste sale al procesar el centinela.
    for _ in range(300):
        if not (_workers_aiosqlite() - antes):
            break
        await asyncio.sleep(0.01)

    nuevos = _workers_aiosqlite() - antes
    assert not nuevos, (
        f"{len(nuevos)} worker(s) non-daemon de aiosqlite sobrevivieron a close(): "
        f"{sorted(h.name for h in nuevos)}. Un worker vivo impide que el proceso termine, que es el "
        "daño que F01 y F03 describen"
    )


# ---------------------------------------------------------------------------
# §2 de la verificación puntual de cierre (R5-06) — hipótesis del Tech Lead
# ---------------------------------------------------------------------------


#: Latencias del cierre REAL de la PRIMERA conexión en los escenarios de drenaje
#: interrumpido. ``0.0`` es lo que mide Linux; la lenta reproduce el rojo de
#: Windows en main (run 47711818987): con 5 ms ya alcanzaba, porque 2000 turnos
#: de ``sleep(0)`` duran unos 5 ms de reloj. Se deja holgada para que el caso no
#: dependa de la velocidad del runner.
_LATENCIAS_DE_CIERRE = pytest.mark.parametrize(
    "latencia_cierre_s",
    [0.0, 0.25],
    ids=["cierre-inmediato", "cierre-lento-como-windows"],
)


@_LATENCIAS_DE_CIERRE
async def test_f01_r5_06_el_drenaje_interrumpido_no_publica_exito_en_el_segundo_cierre(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, latencia_cierre_s: float
) -> None:
    """§2: ¿un drenaje interrumpido deja la cola servible para el segundo ``close()``?

    HIPÓTESIS BAJO PRUEBA (Tech Lead, §1 del mandato de cierre):

    - ``credential_vault.py:647-649`` fija ``_drenaje_iniciado = True`` ANTES de
      que ``_drenar()`` complete;
    - ``:679-681`` (``_verdadero_pendiente``) no consulta ``_pool``.

    Encadenadas: una cancelación que interrumpa el drenaje de la PRIMERA de dos
    conexiones encoladas deja la SEGUNDA en ``_pool``; el ``close()`` posterior
    se salta el drenaje —la bandera ya está puesta—, no la ve en ninguna
    estructura de retenidas y publica ``shutdown_completo=True`` con una conexión
    viva. Es un falso éxito, que es exactamente lo que R4 y R5 vinieron a cerrar.

    POR QUÉ ESTE ESCENARIO ES DISCRIMINANTE Y NO ILUSTRATIVO. La diferencia con
    ``test_f01_r5_05`` no es de énfasis, es de qué se mide:

    - F05-5 dobla ``cerrar_conexion`` para DEVOLVER un ``_CloseOutcome`` con
      cancelación. Mide la interpretación del desenlace, pero con una sola
      conexión y sin un segundo ``close()``: el estado de ``_pool`` no participa.
    - Acá el cierre es el REAL. La cancelación se pide desde FUERA sobre la tarea
      que corre ``close()``, mientras el cierre real de la primera conexión está
      retenido en el doble. Así se interrumpe el drenaje por el mismo camino que
      en producción: ``cerrar_conexion(..., shielded=True)`` devuelve CLOSE-4 con
      la cancelación del llamador, ``_cerrar_bajo_custodia`` la propaga (:780),
      ``_cerrar_encoladas`` aborta su ``while True`` y ``_drenar()`` sale por
      :649 —con la SEGUNDA conexión todavía en ``_pool``—.
    - Y después hay un SEGUNDO ``close()`` SIN cancelación, que es el que decide:
      el contrato de §2.5 exige que ESE cierre confirme ambas conexiones y deje la
      cola vacía. Un veredicto optimista en el primero se detecta acá.

    "No uses limpieza del arnés para satisfacer el contrato productivo": las
    aserciones de §2.5 se evalúan sobre lo que hizo el SEGUNDO ``close()``; el
    ``finally`` sólo rescata lo que el cuerpo ya declaró rojo, y no puede cambiar
    el veredicto porque las aserciones corren antes.

    La cancelación se pide sobre la tarea de ``close()`` y NO se la espera: en
    R4/R5 ``close()``, al ser cancelado, sigue esperando a la tarea hija blindada
    de ``completar_operacion_db`` antes de propagar. Ese detalle ya se midió en
    ``test_f02_r5_02`` y es la razón por la que ``await tarea`` colgaría. Lo que
    el escenario necesita saber —que la cancelación interrumpió el drenaje— se
    observa por sus EFECTOS: ``close()`` terminó en ``CancelledError`` y la
    segunda conexión no está cerrada.
    """
    db = tmp_path / "f01_r5_06.db"
    pool = _pool_r5(db, capacidad=2)
    doble = _instalar_doble(monkeypatch)

    def _workers_aiosqlite() -> set[threading.Thread]:
        """Workers de aiosqlite vivos, excluyendo el hilo de test.

        Se mide por DELTA contra el arranque del escenario: el proceso de pytest
        puede arrastrar workers de tests anteriores, y contarlos como daño de
        éste sería un rojo falso. Lo que se mide es lo que ESTE escenario dejó.
        """
        vivos = set()
        for hilo in threading.enumerate():
            if hilo is threading.current_thread():
                continue
            objetivo = getattr(hilo, "_target", None)
            nombre_modulo = getattr(objetivo, "__module__", "") or ""
            if "aiosqlite" in nombre_modulo or "aiosqlite" in (hilo.name or ""):
                vivos.add(hilo)
        return vivos

    # Se toma la foto del estado de workers ANTES del escenario. Es el instrumento
    # real de §2.5: una conexión que el pool declara cerrada sin cerrarla conserva
    # su hilo, que es ``non-daemon`` y mantiene el proceso vivo.
    workers_antes = _workers_aiosqlite()

    gestores: list[Any] = []
    publicadas: list[Any] = []
    primer_cierre: asyncio.Task[None] | None = None
    try:
        # -- Montaje: DOS conexiones reales, encoladas, distintas ------------
        gestores = await _publicar_conexiones(pool, 2)
        publicadas = list(pool._pool._queue)  # type: ignore[attr-defined]
        assert pool._pool.qsize() == 2, (
            f"el escenario no encoló dos conexiones: qsize={pool._pool.qsize()}. Sin dos conexiones en la "
            "cola no hay 'segunda' que el drenaje interrumpido pueda dejar atrás"
        )
        primera, segunda = publicadas
        assert id(primera) != id(segunda), "las dos conexiones encoladas son la MISMA instancia"

        # El cierre de la PRIMERA queda retenido: su llegada prueba que el
        # drenaje empezó. El permiso NO se retiene para siempre —medido en la
        # primera corrida: con el cierre soldado, ``close()`` queda suspendido
        # dentro de la tarea hija blindada de ``completar_operacion_db`` y la
        # cancelación no puede propagarse, así que el escenario no mide el
        # drenaje interrumpido sino una suspensión del arnés—. Se retiene lo justo
        # para que el segundo ``close()`` no pueda entrar mientras el drenaje
        # corre, y se libera en el paso 2 para que el cierre real de la PRIMERA
        # termine y el aborto ocurra donde el contrato dice: al sacar de la cola
        # la SEGUNDA.
        llego_primera, permiso_primera = doble.suspender(primera, latencia_cierre_s)

        # -- 1. Inicia el shutdown -------------------------------------------
        primer_cierre = asyncio.create_task(pool.close(), name="close-1")
        await _esperar(llego_primera, "el drenaje debe estar cerrando la PRIMERA conexión")

        # -- 2. Interrumpe el drenaje durante el cierre de la primera --------
        # Las dos cosas en el mismo turno, en este orden: se concede el permiso
        # —el cierre de la PRIMERA puede completarse— y se pide la cancelación
        # —que cae en el primer ``await`` cancelable del drenaje, ya con la
        # PRIMERA fuera de la cola y la SEGUNDA adentro—.
        permiso_primera.set()
        primer_cierre.cancel()

        # -- 3. Estado de ambas conexiones y propagación de la cancelación ---
        # Se espera el DESENLACE, no una cuenta de turnos: cancelado, ``close()``
        # sigue esperando a la tarea hija blindada de ``completar_operacion_db``,
        # que termina cuando el cierre REAL de la PRIMERA vuelve de su hilo. Eso
        # es reloj, y ``sleep(0)`` no lo adelanta (ver ``_TURNOS_VENTANA``).
        await _esperar_desenlace(primer_cierre)

        assert primer_cierre.done(), (
            "la cancelación no interrumpió el shutdown: close() siguió corriendo. El escenario no llegó a "
            "poner a prueba la hipótesis, así que no puede rendir veredicto"
        )
        cancelacion_propagada = primer_cierre.cancelled() is True or (
            isinstance(primer_cierre.exception(), asyncio.CancelledError)
        )
        assert cancelacion_propagada, (
            f"close() no propagó la cancelación: terminó con {primer_cierre.exception()!r}. Una cancelación "
            "descartada deja al dueño de la tarea sin poder cancelarla"
        )

        # La PRIMERA tiene su cierre CONFIRMADO —el drenaje llegó a terminarla
        # antes de que la cancelación lo interrumpiera— y la SEGUNDA no: el aborto
        # tiene que haber caído en el instante en que la PRIMERA ya salió de la
        # cola y la SEGUNDA todavía está adentro. Si la SEGUNDA estuviera cerrada,
        # el drenaje habría completado las dos y no habría nada que probar.
        assert _esta_cerrada(primera), (
            "la PRIMERA conexión no figura cerrada: el drenaje no había empezado a cerrarla cuando se lo "
            "interrumpió, así que el escenario no mide un drenaje interrumpido a mitad de camino"
        )
        assert not _esta_cerrada(segunda), (
            "la SEGUNDA conexión se cerró antes del segundo shutdown: el drenaje completó la cola y no quedó "
            "nada que la hipótesis pudiera dejar atrás"
        )
        encoladas_tras_interrupcion = pool._pool.qsize()
        assert encoladas_tras_interrupcion >= 1, (
            "tras interrumpir el drenaje la cola quedó vacía: el escenario perdió la conexión que tenía que "
            f"quedar atrás (qsize={encoladas_tras_interrupcion})"
        )

        # -- 4. Segundo shutdown, SIN cancelación ----------------------------
        # Se libera la retención del doble: si el segundo close() SÍ drena, tiene
        # que poder terminar. Si no drena, liberar el permiso no le cambia nada.
        doble.soltar(primera)
        try:
            async with asyncio.timeout(_TIMEOUT_EVENTO_S):
                await asyncio.shield(pool.close())
        except TimeoutError:  # pragma: no cover - sólo con defecto
            pytest.fail(
                "el segundo close() no terminó: quedó esperando un cierre que ya no puede completarse "
                "(el escenario no rinde veredicto)"
            )

        # -- 5. El contrato: ambas cerradas, cola vacía, nada pendiente ------
        assert _esta_cerrada(primera), (
            "el segundo close() no confirmó el cierre de la PRIMERA conexión, que había quedado retenida por "
            "el drenaje interrumpido"
        )
        assert _esta_cerrada(segunda), (
            "EL DEFECTO: el segundo close() declaró shutdown completo y la SEGUNDA conexión —la que el drenaje "
            "interrumpido dejó en la cola— sigue ABIERTA. Su cierre no se confirmó y el veredicto dice que sí: "
            "es el falso éxito que R4 y R5 vinieron a cerrar, por la puerta del drenaje interrumpido"
        )
        assert pool._pool.qsize() == 0, (
            f"el segundo close() dejó {pool._pool.qsize()} conexión(es) en la cola sobre un pool cerrado"
        )
        assert not _propietarios_de_recursos_pendientes(pool), (
            "el pool declara shutdown completo y todavía posee recursos cuyo cierre no se confirmó: "
            f"{_propietarios_de_recursos_pendientes(pool)!r}"
        )
        assert pool.shutdown_completo is True, (
            "el segundo close() cerró ambas conexiones y el veredicto no lo refleja: el consumidor público "
            "seguiría viendo un shutdown incompleto indefinidamente"
        )
    finally:
        # Limpieza: NO participa del veredicto —las aserciones de §2.5 ya corrieron
        # o el cuerpo ya falló—. Sólo evita dejar workers non-daemon vivos.
        doble.soltar_todo()
        if primer_cierre is not None and not primer_cierre.done():
            primer_cierre.cancel()
        doble.restaurar(monkeypatch)
        await _devolver_gestores(gestores)
        limpieza = asyncio.create_task(pool.close(), name="limpieza-cierre")
        try:
            await asyncio.wait_for(asyncio.shield(limpieza), timeout=5.0)
        except BaseException:
            limpieza.cancel()
        pendientes = list(pool._aperturas_sin_confirmar) + list(pool._drenaje_sin_confirmar)
        with contextlib.suppress(BaseException):
            while True:
                try:
                    pendientes.append(pool._pool.get_nowait())
                except asyncio.QueueEmpty:
                    break
        await _rescatar(publicadas, pendientes)

    # -- 5 bis. Workers non-daemon: el daño que una conexión viva deja ------
    # Se le da a los workers la oportunidad de terminar: ``close()`` de aiosqlite
    # señala al hilo y éste sale al procesar el centinela.
    for _ in range(300):
        if not (_workers_aiosqlite() - workers_antes):
            break
        await asyncio.sleep(0.01)

    nuevos = _workers_aiosqlite() - workers_antes
    assert not nuevos, (
        f"{len(nuevos)} worker(s) non-daemon de aiosqlite sobrevivieron al segundo shutdown: "
        f"{sorted(h.name for h in nuevos)}. Es el daño observable de una conexión que el pool declaró "
        "cerrada sin cerrarla — un worker vivo impide que el proceso termine"
    )


@_LATENCIAS_DE_CIERRE
async def test_f01_r5_07_el_veredicto_cuenta_la_conexion_que_quedo_en_la_cola(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, latencia_cierre_s: float
) -> None:
    """§2 (segunda mitad): la cola participa del veredicto, no sólo del reintento.

    POR QUÉ HACE FALTA UN SEGUNDO ESCENARIO, MEDIDO. Con mutantes se comprobó que
    revertir la replección de ``_drenaje_iniciado`` mata a R5-06, pero revertir la
    consulta a ``_pool`` en ``_verdadero_pendiente`` no mataba NADA. R5-06 ancla
    la bandera; la cuenta de la cola quedaba sin ancla, y una mitad sin ancla se
    borra sin que nada se ponga rojo.

    EL ESTADO QUE SE MIDE, CONFIRMADO POR DIAGNÓSTICO SOBRE LA PRODUCCIÓN:

        tras el primer close() interrumpido: q=1, ret=0, flag=False

    La PRIMERA conexión se cerró (el drenaje llegó a terminar su cierre), la
    SEGUNDA quedó EN LA COLA, y ``_drenaje_sin_confirmar`` está VACÍO — la
    cancelación cayó antes de que su cierre empezara, así que nunca hubo
    desenlace que retener. Esa conexión no está en ``_aperturas_sin_confirmar``,
    ni en ``_drenaje_sin_confirmar``, ni en ``_en_drenaje``, ni en ``_borrowed``:
    para ``_verdadero_pendiente`` es inexistente. Y es el único punto donde la
    consulta a ``_pool`` decide sola, porque el resto de la cuenta está en cero.

    CÓMO SE FUERZA. Dos conexiones encoladas; el cierre de la PRIMERA se suspende
    con el doble para que la interrupción caiga con la SEGUNDA todavía en la cola;
    al liberar el permiso y cancelar en el mismo turno, el drenaje termina el
    cierre de la PRIMERA y aborta antes de tocar la SEGUNDA. La SEGUNDA no falla
    al cerrarse: si fallara, el re-drain de seguridad la sacaría de la cola y la
    retendría, y el estado volvería a estar cubierto por los conjuntos.

    LO QUE SE AFIRMA. El primer ``close()`` NO puede publicar
    ``shutdown_completo=True``: la SEGUNDA sigue viva y el pool todavía la posee.
    Un veredicto optimista acá es el falso éxito que R4 y R5 vinieron a cerrar,
    reaparecido por la puerta de la cola.
    """
    db = tmp_path / "f01_r5_07.db"
    pool = _pool_r5(db, capacidad=2)
    doble = _instalar_doble(monkeypatch)

    gestores: list[Any] = []
    publicadas: list[Any] = []
    primer_cierre: asyncio.Task[None] | None = None
    try:
        gestores = await _publicar_conexiones(pool, 2)
        publicadas = list(pool._pool._queue)  # type: ignore[attr-defined]
        assert pool._pool.qsize() == 2, f"el escenario no encoló dos conexiones ({pool._pool.qsize()})"
        primera, segunda = publicadas
        assert id(primera) != id(segunda), "las dos conexiones encoladas son la MISMA instancia"

        llego_primera, permiso_primera = doble.suspender(primera, latencia_cierre_s)

        # -- Se inicia el shutdown y se interrumpe con la SEGUNDA en la cola -
        primer_cierre = asyncio.create_task(pool.close(), name="close-1")
        await _esperar(llego_primera, "el drenaje debe estar cerrando la PRIMERA conexión")
        permiso_primera.set()
        primer_cierre.cancel()

        # El desenlace depende del cierre REAL de la PRIMERA, que corre en un
        # hilo: se espera el hecho, no turnos del loop (ver ``_TURNOS_VENTANA``).
        await _esperar_desenlace(primer_cierre)
        assert primer_cierre.done(), (
            "la cancelación no interrumpió el shutdown: el escenario no llegó a producir el estado que mide"
        )

        # -- El estado tiene que ser EL estado, no uno parecido --------------
        assert _esta_cerrada(primera), (
            "la PRIMERA no se cerró: el drenaje no llegó a completarla antes de la interrupción"
        )
        assert not _esta_cerrada(segunda), "la SEGUNDA se cerró: el drenaje completó la cola y no quedó nada atrás"
        assert pool._pool.qsize() == 1, (
            f"la SEGUNDA no quedó en la cola (qsize={pool._pool.qsize()}): el estado no es el que confirma "
            "el defecto y la consulta a _pool no tendría nada que ver"
        )
        retenidas = len(pool._aperturas_sin_confirmar) + len(pool._drenaje_sin_confirmar) + len(pool._en_drenaje)
        assert retenidas == 0, (
            f"hay {retenidas} conexión(es) en estructuras de retenidas: eso ya hace pendiente al veredicto "
            "por otra vía y el escenario dejaría de aislar la consulta a _pool"
        )

        # -- El veredicto: NO puede ser éxito con una conexión viva encolada -
        assert pool.shutdown_completo is False, (
            "EL DEFECTO (mitad de la cola): el pool publicó shutdown_completo=True con la SEGUNDA conexión "
            "todavía en la cola y ABIERTA. _verdadero_pendiente no consulta _pool, así que la única estructura "
            "que la poseía era la cola y el veredicto la declaró inexistente"
        )

        # -- Y la recuperación tiene que completarla -------------------------
        # La bandera replegada es lo que permite que este close() drene lo que
        # quedó. Sin ella, la conexión no se cerraría nunca.
        await pool.close()
        assert _esta_cerrada(segunda), (
            "el close() posterior no drenó la SEGUNDA: la bandera del drenaje no se replegó pese a que la cola "
            "no había quedado vacía"
        )
        assert pool._pool.qsize() == 0, f"quedaron {pool._pool.qsize()} conexión(es) en la cola"
        assert pool.shutdown_completo is True, "el close() posterior cerró todo y el veredicto no lo refleja"
    finally:
        doble.soltar_todo()
        if primer_cierre is not None and not primer_cierre.done():
            primer_cierre.cancel()
        doble.restaurar(monkeypatch)
        await _devolver_gestores(gestores)
        limpieza = asyncio.create_task(pool.close(), name="limpieza-cierre-r5-07")
        try:
            await asyncio.wait_for(asyncio.shield(limpieza), timeout=5.0)
        except BaseException:
            limpieza.cancel()
        pendientes = list(pool._aperturas_sin_confirmar) + list(pool._drenaje_sin_confirmar)
        with contextlib.suppress(BaseException):
            while True:
                try:
                    pendientes.append(pool._pool.get_nowait())
                except asyncio.QueueEmpty:
                    break
        await _rescatar(publicadas, pendientes)


# ---------------------------------------------------------------------------
# Ancla del arnés: una ventana de turnos no espera desenlaces que dependen del reloj
# ---------------------------------------------------------------------------


def _esperas_por_turnos(arbol: ast.AST) -> list[tuple[str, list[str]]]:
    """Todo bucle que cede con ``await asyncio.sleep(0)``, con las condiciones que lo cortan.

    Se detecta por FORMA, no por el nombre ``_TURNOS_VENTANA``: una ventana
    renombrada o con otro límite pertenece a la misma familia.
    """
    esperas: list[tuple[str, list[str]]] = []
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, (ast.For, ast.AsyncFor, ast.While)):
            continue
        cede = any(
            isinstance(sub, ast.Await) and ast.unparse(sub.value) == "asyncio.sleep(0)"
            for hijo in nodo.body
            for sub in ast.walk(hijo)
        )
        if not cede:
            continue
        cabecera = ast.unparse(nodo.iter) if isinstance(nodo, (ast.For, ast.AsyncFor)) else ast.unparse(nodo.test)
        condiciones = [ast.unparse(hijo.test) for hijo in nodo.body if isinstance(hijo, ast.If)]
        esperas.append((cabecera, condiciones))
    return esperas


def test_las_ventanas_de_turnos_no_esperan_desenlaces() -> None:
    """La PROPIEDAD: girar ``sleep(0)`` sólo adelanta lo que corre EN el loop.

    Rojo de main en el run 47711818987 (Windows, py3.11): R5-06 y R5-07 esperaban
    ``primer_cierre.done()`` girando 2000 turnos, unos 5 ms de reloj. Ese
    desenlace depende del cierre REAL de aiosqlite, que corre en un hilo; en
    Windows tardó más que la ventana y el escenario "no llegó al estado que mide"
    sin que el pool hubiera hecho nada mal. Esperar a que una tarea termine es
    trabajo de ``_esperar_desenlace`` (acotado por reloj, no por turnos).

    Se ENUMERA cada espera por turnos del archivo y se congela por igualdad
    literal: una nueva —o una que vuelva a cortar por ``.done()``— rompe el
    ancla hasta que alguien decide si lo que espera vive dentro del loop.
    """
    arbol = ast.parse(pathlib.Path(__file__).read_text(encoding="utf-8"))
    esperas = _esperas_por_turnos(arbol)

    cortan_por_desenlace = [e for e in esperas if any(".done()" in c for c in e[1])]
    assert not cortan_por_desenlace, (
        f"ventana(s) de turnos que esperan a que una tarea TERMINE: {cortan_por_desenlace}. Si el desenlace "
        "depende de un hilo (cierre real de aiosqlite), ningún sleep(0) lo adelanta: usar _esperar_desenlace"
    )
    assert esperas == [
        # Muestras "dejar correr lo que ya está listo", sin condición: lo que
        # afirman después es AUSENCIA (o lo esperan con ``wait_for`` acotado).
        ("range(5)", []),
        # Solapamiento de dos dueños: si existe, aparece DENTRO del loop.
        ("range(_TURNOS_VENTANA)", ["maximo_concurrente > 1"]),
        ("range(5)", []),
    ], f"el censo de esperas por turnos cambió: {esperas}"
