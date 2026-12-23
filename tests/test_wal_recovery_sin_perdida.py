"""El recovery del WAL huérfano nunca pierde lo que la sesión anterior ya confirmó.

Defecto que estos tests fijan: ante un error de escritura (disco lleno, E/S), el
recovery renombraba el ``-wal`` a ``*-wal.corrupted.<ts>`` y se tragaba el error. Un
checkpoint puede fallar A MITAD: la base ya recibió páginas nuevas y el resto sigue
sólo en el WAL. Sacar el WAL en ese punto dejaba la base ``malformed`` para siempre.
SQLite solo necesita que el WAL siga en su lugar: lo reaplica en la apertura siguiente,
y a uno inválido lo ignora por checksum.

Propiedad: *ningún código productivo mueve, renombra ni borra un sidecar de SQLite*.
"""

from __future__ import annotations

import ast
import contextlib
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Generator

import aiosqlite
import pytest

from sky_claw.app.core.db_lifecycle import (
    DatabaseLifecycleConfig,
    DatabaseLifecycleManager,
    DatabaseWalRecoveryError,
)
from sky_claw.app.db.journal import JournalConnectionError, OperationJournal

RAIZ_REPO = pathlib.Path(__file__).resolve().parent.parent
#: Ya están en la base: la hacen más grande que el ``-shm`` (32 KiB). Si no, el límite de
#: tamaño corta al crear el ``-shm`` y el checkpoint nunca llega a escribir a medias.
_FILAS_EN_LA_BASE = 200
_FILAS_EN_EL_WAL = 300
_FILAS = _FILAS_EN_LA_BASE + _FILAS_EN_EL_WAL


def _imagen_de_crash(directorio: pathlib.Path) -> pathlib.Path:
    """Base + ``-wal`` tal como quedan tras morir con filas confirmadas sólo en el WAL.

    Se copian los bytes con la conexión todavía abierta: cerrarla haría el checkpoint
    que un crash real nunca llega a hacer.
    """
    origen = directorio / "origen.db"
    destino = directorio / "coordinacion.db"
    conn = sqlite3.connect(origen)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE trabajo (id INTEGER PRIMARY KEY, dato TEXT NOT NULL)")
        conn.execute("CREATE INDEX idx_trabajo ON trabajo (dato)")
        for n in range(_FILAS):
            if n == _FILAS_EN_LA_BASE:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("INSERT INTO trabajo (dato) VALUES (?)", (f"{n * 7919 % _FILAS:04d}" + "x" * 400,))
            conn.commit()
        shutil.copyfile(origen, destino)
        shutil.copyfile(f"{origen}-wal", f"{destino}-wal")
    finally:
        conn.close()
    assert _leer_sin_wal(destino) == _FILAS_EN_LA_BASE, "precondición: el resto vive sólo en el WAL"
    assert destino.stat().st_size > 32768, "precondición: la base es más grande que el -shm"
    return destino


def _leer_sin_wal(ruta: pathlib.Path) -> int:
    conn = sqlite3.connect(f"{ruta.as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        return int(conn.execute("SELECT count(*) FROM trabajo").fetchone()[0])
    finally:
        conn.close()


def _apartados(ruta: pathlib.Path) -> list[str]:
    return sorted(p.name for p in ruta.parent.iterdir() if ".corrupted." in p.name)


async def _abrir_y_medir(ruta: pathlib.Path) -> tuple[str, int]:
    """(integrity_check, filas) por el camino productivo, con un manager nuevo."""
    manager = DatabaseLifecycleManager(db_paths=[ruta], config=DatabaseLifecycleConfig(enable_signal_handlers=False))
    try:
        await manager.init_all()
        conn = await manager.get_connection(ruta)
        async with conn.execute("PRAGMA integrity_check") as cursor:
            integridad = await cursor.fetchone()
        async with conn.execute("SELECT count(*) FROM trabajo") as cursor:
            filas = await cursor.fetchone()
        assert integridad is not None and filas is not None
        return str(integridad[0]), int(filas[0])
    finally:
        await manager.shutdown_all()


# ---------------------------------------------------------------------------
# Conducta
# ---------------------------------------------------------------------------


_HIJO_SIN_ESPACIO = """
import asyncio, pathlib, resource, signal, sys

from sky_claw.app.core.db_lifecycle import DatabaseLifecycleConfig, DatabaseLifecycleManager

ruta, margen = pathlib.Path(sys.argv[1]), int(sys.argv[2])
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
_, duro = resource.getrlimit(resource.RLIMIT_FSIZE)
resource.setrlimit(resource.RLIMIT_FSIZE, (ruta.stat().st_size + margen, duro))


async def abrir():
    manager = DatabaseLifecycleManager(db_paths=[ruta], config=DatabaseLifecycleConfig(enable_signal_handlers=False))
    try:
        await manager.init_all()
        print("ABRIO")
    except Exception as exc:
        print(type(exc).__name__)
    finally:
        await manager.shutdown_all()


asyncio.run(abrir())
"""


@pytest.mark.skipif(
    sys.platform == "win32", reason="RLIMIT_FSIZE es POSIX; en Windows cubre el test con error inyectado"
)
@pytest.mark.parametrize("margen", [0, 8192], ids=["sin_un_byte", "checkpoint_a_medias"])
async def test_disco_lleno_real_no_rompe_la_base(tmp_path: pathlib.Path, margen: int) -> None:
    """El SO rechaza de verdad la escritura del checkpoint; con espacio de nuevo, está todo.

    Con margen, el checkpoint escribe parte de las páginas antes de fallar: es el caso
    que dejaba la base ``malformed`` si después se sacaba el WAL.
    """
    ruta = _imagen_de_crash(tmp_path)
    hijo = subprocess.run(  # noqa: S603 - intérprete propio y script literal
        [sys.executable, "-c", _HIJO_SIN_ESPACIO, str(ruta), str(margen)],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PYTHONPATH": str(RAIZ_REPO)},
        check=False,
    )
    assert hijo.returncode == 0, hijo.stderr
    assert await _abrir_y_medir(ruta) == ("ok", _FILAS)
    assert _apartados(ruta) == []
    assert hijo.stdout.strip() == "DatabaseWalRecoveryError", (hijo.stdout, hijo.stderr)


class _FallaAlUsarse:
    """Falla con ``await`` y con ``async with``: ``aiosqlite`` admite las dos formas."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    def __await__(self) -> Generator[None, None, None]:
        raise self._error
        yield

    async def __aenter__(self) -> None:
        raise self._error

    async def __aexit__(self, *_: object) -> None:
        return None


class _ConexionQueFalla:
    """Delega en la conexión real y falla en la conversión a WAL del recovery."""

    def __init__(self, conn: aiosqlite.Connection, error: Exception) -> None:
        self._conn = conn
        self._error = error

    def execute(self, sql: str, *args: object) -> object:
        if "journal_mode=WAL" in sql:
            return _FallaAlUsarse(self._error)
        return self._conn.execute(sql, *args)  # type: ignore[arg-type]

    def __getattr__(self, nombre: str) -> object:
        return getattr(self._conn, nombre)


def _inyectar_fallo(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    conectar_real = aiosqlite.connect

    async def _conectar(ruta: object, **kwargs: object) -> object:
        return _ConexionQueFalla(await conectar_real(ruta, **kwargs), error)  # type: ignore[arg-type]

    monkeypatch.setattr(aiosqlite, "connect", _conectar)


def _error_sqlite(clase: type[sqlite3.Error], mensaje: str, codigo: int, nombre: str) -> sqlite3.Error:
    error = clase(mensaje)
    error.sqlite_errorcode = codigo
    error.sqlite_errorname = nombre
    return error


@pytest.mark.parametrize(
    "error",
    [
        _error_sqlite(sqlite3.OperationalError, "database or disk is full", sqlite3.SQLITE_FULL, "SQLITE_FULL"),
        _error_sqlite(sqlite3.OperationalError, "disk I/O error", sqlite3.SQLITE_IOERR_WRITE, "SQLITE_IOERR_WRITE"),
        _error_sqlite(
            sqlite3.OperationalError, "attempt to write a readonly database", sqlite3.SQLITE_READONLY, "SQLITE_READONLY"
        ),
        _error_sqlite(
            sqlite3.DatabaseError, "database disk image is malformed", sqlite3.SQLITE_CORRUPT, "SQLITE_CORRUPT"
        ),
        OSError("fallo de E/S"),
        RuntimeError("fallo inesperado"),
    ],
    ids=["disco_lleno", "io", "solo_lectura", "malformed", "oserror", "otra_exception"],
)
async def test_todo_error_no_reintentable_deja_el_wal_en_su_lugar(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Cualquiera sea el error: se propaga con su causa, el WAL no cambia un byte y no se pierde nada."""
    ruta = _imagen_de_crash(tmp_path)
    wal = pathlib.Path(f"{ruta}-wal")
    antes = wal.read_bytes()
    manager = DatabaseLifecycleManager(db_paths=[ruta], config=DatabaseLifecycleConfig(enable_signal_handlers=False))

    with monkeypatch.context() as parche:
        _inyectar_fallo(parche, error)
        with pytest.raises(DatabaseWalRecoveryError) as excinfo:
            await manager.get_connection(ruta)
    await manager.shutdown_all()

    assert excinfo.value.__cause__ is error
    assert getattr(excinfo.value, "sqlite_errorcode", None) == getattr(error, "sqlite_errorcode", None)
    assert wal.read_bytes() == antes
    assert _apartados(ruta) == []
    assert await _abrir_y_medir(ruta) == ("ok", _FILAS)


async def test_el_error_que_ve_el_operador_dice_que_hacer(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El mensaje sobrevive a la envoltura del journal y trae causa, base y salida."""
    ruta = _imagen_de_crash(tmp_path)
    manager = DatabaseLifecycleManager(db_paths=[ruta], config=DatabaseLifecycleConfig(enable_signal_handlers=False))
    journal = OperationJournal(ruta, lifecycle=manager)
    _inyectar_fallo(monkeypatch, sqlite3.OperationalError("database or disk is full"))
    try:
        with pytest.raises(JournalConnectionError) as excinfo:
            await journal.open()
    finally:
        with contextlib.suppress(Exception):
            await journal.close()
        await manager.shutdown_all()

    mensaje = str(excinfo.value)
    for parte in (str(ruta), "database or disk is full", "Liberá espacio", "volvé a abrir Sky-Claw", "No borres"):
        assert parte in mensaje, mensaje
    # La misma excepción envuelve una base dañada: ahí liberar espacio no alcanza y no se promete.
    assert "Si el error sigue" in mensaje, mensaje
    assert "se recupera solo" not in mensaje, mensaje


# ---------------------------------------------------------------------------
# Ancla: ningún código productivo mueve, renombra ni borra un sidecar
# ---------------------------------------------------------------------------

_LITERAL_SIDECAR = re.compile(r"-(wal|shm)\b")
_NOMBRE_SIDECAR = re.compile(r"(wal|shm)_(path|ruta|file)|(path|ruta|file)_(wal|shm)")
_MUTADORES = frozenset(
    {"rename", "renames", "replace", "move", "unlink", "remove", "rmtree", "truncate", "write_bytes", "write_text"}
)

#: Funciones productivas que nombran un sidecar (medido, no supuesto). Una nueva rompe
#: el ancla a propósito: hay que mirar que sólo lea.
FUNCIONES_QUE_NOMBRAN_UN_SIDECAR = {
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._get_wal_size"),
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._init_single"),
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._shutdown_all_under_transition"),
    ("sky_claw/app/core/legacy_state.py", "_abrir_solo_lectura"),
    ("sky_claw/app/core/legacy_state.py", "_exigir_wal_entero"),
    ("sky_claw/app/core/legacy_state.py", "_firma"),
    ("sky_claw/app/core/legacy_state.py", "_wal_apartados"),
    ("sky_claw/app/core/legacy_state.py", "_wal_se_lee_entero"),
    ("sky_claw/app/core/legacy_state.py", "inspeccionar_base"),
    ("sky_claw/app/db/load_order_coordination.py", "_verificar_autoridad"),
    ("sky_claw/local/mo2/wrye_bash_contract.py", "stage6_sqlite_path"),
}


def _funciones(arbol: ast.AST, prefijo: str = "") -> list[tuple[str, ast.AST]]:
    encontradas: list[tuple[str, ast.AST]] = []
    for nodo in ast.iter_child_nodes(arbol):
        if isinstance(nodo, ast.ClassDef):
            encontradas += _funciones(nodo, f"{prefijo}{nodo.name}.")
        elif isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
            encontradas.append((f"{prefijo}{nodo.name}", nodo))
    return encontradas


def _constantes_de_sidecar(arbol: ast.Module) -> frozenset[str]:
    """Constantes de módulo cuyo texto nombra un sidecar: usarlas es nombrarlo."""
    nombres: set[str] = set()
    for nodo in arbol.body:
        if isinstance(nodo, ast.Assign | ast.AnnAssign) and isinstance(nodo.value, ast.Constant):
            destinos = nodo.targets if isinstance(nodo, ast.Assign) else [nodo.target]
            if isinstance(nodo.value.value, str) and _LITERAL_SIDECAR.search(nodo.value.value):
                nombres |= {destino.id for destino in destinos if isinstance(destino, ast.Name)}
    return frozenset(nombres)


def _nombra_un_sidecar(funcion: ast.AST, constantes: frozenset[str]) -> bool:
    docstrings = {
        id(nodo.body[0].value)
        for nodo in ast.walk(funcion)
        if isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        and nodo.body
        and isinstance(nodo.body[0], ast.Expr)
    }
    literales = (
        nodo.value
        for nodo in ast.walk(funcion)
        if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str) and id(nodo) not in docstrings
    )
    nombres = {
        nodo.id if isinstance(nodo, ast.Name) else nodo.arg
        for nodo in ast.walk(funcion)
        if isinstance(nodo, ast.Name | ast.arg)
    }
    return (
        any(_LITERAL_SIDECAR.search(literal) for literal in literales)
        or any(_NOMBRE_SIDECAR.search(nombre) for nombre in nombres)
        or not constantes.isdisjoint(nombres)
    )


def _mutaciones(funcion: ast.AST) -> list[str]:
    return [
        ast.unparse(nodo.func)
        for nodo in ast.walk(funcion)
        if isinstance(nodo, ast.Call)
        and (nodo.func.attr if isinstance(nodo.func, ast.Attribute) else getattr(nodo.func, "id", "")) in _MUTADORES
    ]


def _censo(fuentes: dict[str, str]) -> dict[tuple[str, str], list[str]]:
    censo: dict[tuple[str, str], list[str]] = {}
    for ruta, fuente in fuentes.items():
        arbol = ast.parse(fuente)
        constantes = _constantes_de_sidecar(arbol)
        for nombre, funcion in _funciones(arbol):
            if _nombra_un_sidecar(funcion, constantes):
                censo[(ruta, nombre)] = _mutaciones(funcion)
    return censo


def test_ningun_codigo_productivo_muta_un_sidecar() -> None:
    fuentes = {
        ruta.relative_to(RAIZ_REPO).as_posix(): ruta.read_text(encoding="utf-8")
        for ruta in sorted((RAIZ_REPO / "sky_claw").rglob("*.py"))
    }
    censo = _censo(fuentes)
    assert set(censo) == FUNCIONES_QUE_NOMBRAN_UN_SIDECAR
    assert {punto: llamadas for punto, llamadas in censo.items() if llamadas} == {}


def test_el_ancla_detecta_el_rename_que_se_retiro() -> None:
    """Control positivo: el código anterior, con literal, parámetro o constante, cae en el censo."""
    fuente = (
        "_SUFIJO = '-wal'\n"
        "class Manager:\n"
        "    async def con_literal(self, base):\n"
        "        shutil.move(base + '-wal', base + '-wal.corrupted.1')\n"
        "    async def con_parametro(self, wal_path, destino):\n"
        "        os.replace(wal_path, destino)\n"
        "    async def con_constante(self, base):\n"
        "        os.unlink(base + _SUFIJO)\n"
        "    async def ajena(self, ruta):\n"
        "        ruta.unlink()\n"
    )
    assert _censo({"m.py": fuente}) == {
        ("m.py", "Manager.con_literal"): ["shutil.move"],
        ("m.py", "Manager.con_parametro"): ["os.replace"],
        ("m.py", "Manager.con_constante"): ["os.unlink"],
    }
