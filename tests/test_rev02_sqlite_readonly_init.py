"""REV-02 T01/T03/T09 — inicialización real y oráculo de carrera.

Una carrera es exitosa sólo si AMBOS procesos completan, verifican el esquema,
no registran error terminal y salen con código 0. El oráculo es una función pura
y se prueba por separado con casos sintéticos.
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import time
from typing import Any

import pytest

RAIZ = pathlib.Path(__file__).resolve().parents[1]


def cadena_de_excepciones(exc: BaseException) -> list[dict[str, Any]]:
    """Cadena causal recursiva ``__cause__``/``__context__`` sin duplicados ni ciclos."""
    resultado: list[dict[str, Any]] = []
    vistos: set[int] = set()
    actual: BaseException | None = exc
    while actual is not None and id(actual) not in vistos:
        vistos.add(id(actual))
        codigo = getattr(actual, "sqlite_errorcode", None)
        resultado.append(
            {
                "clase": type(actual).__name__,
                "mensaje": str(actual),
                "sqlite_errorcode": codigo,
                "sqlite_errorname": getattr(actual, "sqlite_errorname", None),
                "codigo_primario": None if codigo is None else codigo & 0xFF,
            }
        )
        actual = actual.__cause__ or actual.__context__
    return resultado


def carrera_es_exitosa(registros: list[dict[str, Any]], salidas: list[dict[str, Any]]) -> bool:
    """Oráculo único: verificación real, sin errores y terminación limpia."""
    if len(registros) != 2 or len(salidas) != 2:
        return False
    for registro, salida in zip(registros, salidas, strict=True):
        if salida.get("timeout") or salida.get("returncode") != 0:
            return False
        if not registro.get("completado") or not registro.get("esquema_verificado"):
            return False
        if registro.get("errores") or not registro.get("cierre_ok"):
            return False
        if salida.get("stderr", "").strip():
            return False
    return True


def eventos_bootstrap_son_validos(eventos: list[dict[str, Any]]) -> bool:
    """Oráculo estructural: provee contra liberación anticipada, reapertura y tardía."""
    nombres = [e["evento"] for e in eventos]
    necesario = ("intento", "adquirido", "connect", "ddl", "verificado", "liberado", "cierre")
    if not all(n in nombres for n in necesario):
        return False
    if nombres.index("adquirido") > nombres.index("connect"):
        return False
    if nombres.index("liberado") < nombres.index("ddl"):
        return False
    if nombres.index("liberado") < nombres.index("verificado"):
        return False
    if nombres.index("cierre") < nombres.index("verificado"):
        return False
    if any(n in nombres for n in ("reapertura", "adquisicion_tardia", "global_lock")):
        return False
    return not any(e.get("recurso_lock") != e.get("recurso_db") for e in eventos if "recurso_lock" in e)


def cancelacion_es_valida(registro: dict[str, Any]) -> bool:
    """La limpieza la hace producción; el rescate del arnés no cuenta."""
    return bool(
        registro.get("cancelada")
        and registro.get("limpieza_produccion")
        and registro.get("lock_liberado")
        and not registro.get("rescate_arnes")
        and not registro.get("adquisicion_tardia")
    )


@pytest.mark.parametrize(
    ("nombre", "eventos", "esperado"),
    [
        (
            "correcto",
            [{"evento": n} for n in ("intento", "adquirido", "connect", "ddl", "verificado", "liberado", "cierre")],
            True,
        ),
        (
            "lock_recurso_equivocado",
            [
                {"evento": n, "recurso_lock": "otra.db", "recurso_db": "db.db"}
                for n in ("intento", "adquirido", "connect", "ddl", "verificado", "liberado", "cierre")
            ],
            False,
        ),
        (
            "liberado_antes_de_ddl",
            [{"evento": n} for n in ("intento", "adquirido", "connect", "liberado", "ddl", "verificado", "cierre")],
            False,
        ),
        (
            "waiter_sin_exclusion",
            [{"evento": n} for n in ("intento", "connect", "ddl", "verificado", "liberado", "cierre")],
            False,
        ),
        (
            "cierre_prematuro",
            [{"evento": n} for n in ("intento", "adquirido", "connect", "ddl", "cierre", "verificado", "liberado")],
            False,
        ),
        (
            "readonly_seguido_de_reapertura",
            [
                {"evento": n}
                for n in ("intento", "adquirido", "connect", "ddl", "verificado", "reapertura", "liberado", "cierre")
            ],
            False,
        ),
        (
            "adquisicion_tardia",
            [
                {"evento": n}
                for n in (
                    "intento",
                    "adquirido",
                    "connect",
                    "ddl",
                    "verificado",
                    "liberado",
                    "adquisicion_tardia",
                    "cierre",
                )
            ],
            False,
        ),
    ],
)
def test_orador_estructural_rechaza_comportamientos_incorrectos(
    nombre: str, eventos: list[dict[str, Any]], esperado: bool
) -> None:
    """§5: validación discriminante de los propios oráculos."""
    assert eventos_bootstrap_son_validos(eventos) is esperado, nombre


@pytest.mark.parametrize(
    ("registro", "esperado"),
    [
        ({"cancelada": True, "limpieza_produccion": True, "lock_liberado": True}, True),
        ({"cancelada": True, "limpieza_produccion": False, "rescate_arnes": True, "lock_liberado": True}, False),
        ({"cancelada": True, "limpieza_produccion": True, "lock_liberado": False}, False),
        ({"cancelada": True, "limpieza_produccion": True, "lock_liberado": True, "adquisicion_tardia": True}, False),
    ],
)
def test_oraculo_de_cancelacion_no_acepta_rescate_del_arnes(registro: dict[str, Any], esperado: bool) -> None:
    """§5/§4B: el rescate del arnés nunca es veredicto de éxito."""
    assert cancelacion_es_valida(registro) is esperado


def _cadena_envuelta() -> list[dict[str, Any]]:
    causa = sqlite3.OperationalError("attempt to write a readonly database")
    envolvente = RuntimeError("Failed to open journal database")
    envolvente.__cause__ = causa
    return cadena_de_excepciones(envolvente)


@pytest.mark.parametrize(
    ("registros", "salidas", "esperado"),
    [
        (
            [
                {"completado": True, "esquema_verificado": True, "errores": [], "cierre_ok": True},
                {"completado": True, "esquema_verificado": True, "errores": [], "cierre_ok": True},
            ],
            [{"returncode": 0, "timeout": False, "stderr": ""}] * 2,
            True,
        ),
        (
            [
                {
                    "completado": False,
                    "esquema_verificado": False,
                    "errores": cadena_de_excepciones(sqlite3.OperationalError("attempt to write a readonly database")),
                    "cierre_ok": False,
                },
                {"completado": True, "esquema_verificado": True, "errores": [], "cierre_ok": True},
            ],
            [{"returncode": 1, "timeout": False, "stderr": ""}, {"returncode": 0, "timeout": False, "stderr": ""}],
            False,
        ),
        (
            [
                {
                    "completado": False,
                    "esquema_verificado": False,
                    "errores": _cadena_envuelta(),
                    "cierre_ok": False,
                },
                {"completado": True, "esquema_verificado": True, "errores": [], "cierre_ok": True},
            ],
            [{"returncode": 1, "timeout": False, "stderr": ""}, {"returncode": 0, "timeout": False, "stderr": ""}],
            False,
        ),
        (
            [
                {
                    "completado": False,
                    "esquema_verificado": False,
                    "errores": [{"clase": "OperationalError", "mensaje": "database is locked"}],
                    "cierre_ok": False,
                },
                {"completado": True, "esquema_verificado": True, "errores": [], "cierre_ok": True},
            ],
            [{"returncode": 1, "timeout": False, "stderr": ""}, {"returncode": 0, "timeout": False, "stderr": ""}],
            False,
        ),
        (
            [
                {
                    "completado": False,
                    "esquema_verificado": False,
                    "errores": [{"clase": "ErrorDesconocido", "mensaje": "?"}],
                    "cierre_ok": False,
                },
                {"completado": True, "esquema_verificado": True, "errores": [], "cierre_ok": True},
            ],
            [{"returncode": 1, "timeout": False, "stderr": ""}, {"returncode": 0, "timeout": False, "stderr": ""}],
            False,
        ),
        (
            [
                {"completado": True, "esquema_verificado": False, "errores": [], "cierre_ok": True},
                {"completado": True, "esquema_verificado": True, "errores": [], "cierre_ok": True},
            ],
            [{"returncode": 0, "timeout": False, "stderr": ""}] * 2,
            False,
        ),
        (
            [
                {"completado": True, "esquema_verificado": True, "errores": [], "cierre_ok": True},
                {"completado": True, "esquema_verificado": True, "errores": [], "cierre_ok": True},
            ],
            [{"returncode": 3, "timeout": False, "stderr": ""}, {"returncode": 0, "timeout": False, "stderr": ""}],
            False,
        ),
    ],
)
def test_oraculo_rechaza_todo_fallo_terminal(
    registros: list[dict[str, Any]], salidas: list[dict[str, Any]], esperado: bool
) -> None:
    """F01: el oráculo no depende del código ni de la clase del error."""
    assert carrera_es_exitosa(registros, salidas) is esperado


def _codigo_hijo() -> str:
    return r"""
import asyncio, json, os, pathlib, sys, time
worktree, db, listo, go, consumidor = sys.argv[1:6]
sys.path.insert(0, worktree)
os.environ['SKYCLAW_ISOLATED'] = '1'
registro = {'consumidor': consumidor, 'errores': [], 'paso': 'connect', 'completado': False,
            'esquema_verificado': False, 'cierre_ok': False, 'intentos': [],
            'estado_aislado': None}
# C-R1-05: el hijo DEMUESTRA que su estado cae bajo el HOME heredado, no en el
# perfil real. Si no cae ahí, falla: el aislamiento no puede quedar supuesto.
from sky_claw.config import SystemPaths
_raiz = pathlib.Path(os.environ['HOME']).resolve()
_estado = pathlib.Path(SystemPaths.runtime_state_dir()).resolve()
registro['estado_aislado'] = {'efectivo': str(_estado), 'home': str(_raiz),
                              'bajo_home': _raiz == _estado or _raiz in _estado.parents}
if not registro['estado_aislado']['bajo_home']:
    registro['errores'].append({'clase': 'AislamientoRoto', 'mensaje': str(_estado),
                                'sqlite_errorcode': None, 'sqlite_errorname': None,
                                'codigo_primario': None})
def cadena(exc):
    out, vistos, actual = [], set(), exc
    while actual is not None and id(actual) not in vistos:
        vistos.add(id(actual)); codigo = getattr(actual, 'sqlite_errorcode', None)
        out.append({'clase': type(actual).__name__, 'mensaje': str(actual),
                    'sqlite_errorcode': codigo, 'sqlite_errorname': getattr(actual, 'sqlite_errorname', None),
                    'codigo_primario': None if codigo is None else codigo & 255})
        actual = actual.__cause__ or actual.__context__
    return out
def escribir():
    pathlib.Path(listo + '.json').write_text(json.dumps(registro, ensure_ascii=False), encoding='utf-8')
pathlib.Path(listo).write_text('listo', encoding='utf-8')
try:
    limite = time.monotonic() + 30
    while not pathlib.Path(go).exists():
        if time.monotonic() > limite: raise TimeoutError('GO')
        time.sleep(0.002)
    gestor = None
    if consumidor == 'locks':
        from sky_claw.app.db.locks import DistributedLockManager
        gestor = DistributedLockManager(db, default_ttl=30.0)
        registro['paso'] = 'initialize'
        asyncio.run(gestor.initialize())
        registro['intentos'].append('initialize')
        registro['paso'] = 'ddl'
        registro['completado'] = True
    else:
        from sky_claw.app.db.journal import OperationJournal
        diario = OperationJournal(db)
        registro['paso'] = 'open'
        asyncio.run(diario.open())
        registro['intentos'].append('open')
        registro['paso'] = 'ddl'
        registro['completado'] = True
        gestor = diario
    conn = getattr(gestor, '_conn', None) or getattr(gestor, '_db', None)
    if conn is None: raise RuntimeError('sin conexión publicada')
    registro['paso'] = 'post_check'
    async def verificar():
        async with conn.execute("SELECT name FROM sqlite_master WHERE type='table'") as cursor:
            return await cursor.fetchall()
    filas = asyncio.run(verificar())
    if not filas: raise RuntimeError('esquema vacío')
    registro['esquema_verificado'] = True
except BaseException as exc:
    registro['errores'] = cadena(exc)
finally:
    try:
        if gestor is not None: asyncio.run(gestor.close())
        registro['cierre_ok'] = True
    except BaseException as exc:
        registro['errores'].extend(cadena(exc))
    escribir()
sys.exit(0 if (registro['completado'] and registro['esquema_verificado'] and
               not registro['errores'] and registro['cierre_ok']) else 1)
"""


def _carrera(tmp_path: pathlib.Path, indice: int, consumidor: str) -> dict[str, Any]:
    """Lanza dos procesos que compiten por el bootstrap de ``db``.

    C-R1-05 — aislamiento de los HIJOS
    ----------------------------------
    ``async_bootstrap_lock`` deriva su directorio de
    ``SystemPaths.runtime_state_dir()``, que sale de ``Path.home()`` — **no** del
    path de la base. Redirigir la DB a ``tmp_path`` no redirige el lockfile, y
    los parches en proceso NO los hereda un subproceso: los hijos escribían en el
    perfil real (medido: +24 lockfiles por corrida de este módulo).

    Por eso cada carrera entrega a sus hijos un ``HOME``/``USERPROFILE`` propio
    (``home/`` bajo el ``tmp_path`` de la prueba), desde el ARRANQUE del proceso.
    Cada hijo emite además el evento ``estado_aislado`` para que el aislamiento
    quede DEMOSTRADO por efecto observable y no sólo supuesto.
    """
    directorio = tmp_path / consumidor / f"t{indice:03d}"
    directorio.mkdir(parents=True)
    db = directorio / "locks.db"
    assert not db.exists()
    go = directorio / "go"
    listos = [directorio / "r1", directorio / "r2"]
    # Perfil de pruebas PROPIO de esta carrera; nunca el real (~/.sky_claw).
    home = directorio / "home"
    home.mkdir(parents=True, exist_ok=True)
    entorno = dict(os.environ)
    entorno["PYTHONPATH"] = str(RAIZ)
    entorno["SKYCLAW_ISOLATED"] = "1"
    entorno["HOME"] = str(home)
    entorno["USERPROFILE"] = str(home)
    ps: list[subprocess.Popen] = []
    try:
        for r in listos:
            ps.append(
                subprocess.Popen(  # noqa: S603
                    [sys.executable, "-c", _codigo_hijo(), str(RAIZ), str(db), str(r), str(go), consumidor],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=entorno,
                )
            )
        limite = time.monotonic() + 20
        while not all(r.exists() for r in listos) and time.monotonic() < limite:
            time.sleep(0.002)
        if all(r.exists() for r in listos):
            go.write_text("go", encoding="utf-8")
        salidas: list[dict[str, Any]] = []
        for p in ps:
            timeout = False
            try:
                out, err = p.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                p.kill()
                out, err = p.communicate()
                timeout = True
            salidas.append({"stdout": out or "", "stderr": err or "", "returncode": p.returncode, "timeout": timeout})
        registros: list[dict[str, Any]] = []
        for r in listos:
            ruta = pathlib.Path(str(r) + ".json")
            registros.append(json.loads(ruta.read_text(encoding="utf-8")) if ruta.exists() else {})
        exito = carrera_es_exitosa(registros, salidas)
        directorio.joinpath("carrera.json").write_text(
            json.dumps({"registros": registros, "salidas": salidas, "exito": exito}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return {"registros": registros, "salidas": salidas, "exito": exito}
    finally:
        for p in ps:
            if p.poll() is None:
                p.kill()
                p.communicate()


@pytest.mark.parametrize("consumidor", ["locks", "journal"])
def test_dos_procesos_inicializan_db_inexistente_sin_fallo_terminal(tmp_path: pathlib.Path, consumidor: str) -> None:
    """T01: cualquier fallo terminal rompe la prueba, cualquiera sea su clase/código."""
    fallos = [i for i in range(12) if not _carrera(tmp_path, i, consumidor)["exito"]]
    assert not fallos, f"carreras con fallo terminal: {fallos}"


@pytest.mark.asyncio
async def test_control_readonly_productivo_no_reabre(tmp_path: pathlib.Path, monkeypatch) -> None:
    """F06: consumidor real, READONLY legítimo, una tentativa y sin publicación parcial.

    C-R1-04 — qué se instrumenta y por qué
    --------------------------------------
    La versión anterior parcheaba ``OperationJournal.close``. Eso mide el método
    del CONSUMIDOR, no el cierre físico: la limpieza productiva de ``open()``
    llama ``aiosqlite.Connection.close()`` directamente, así que el contador
    quedaba en cero aunque el descriptor SÍ se hubiera cerrado — y el test
    fallaba por el oráculo, no por el producto.

    Ahora se instrumenta ``aiosqlite.Connection.close`` (el método de la clase,
    visto por toda instancia) y se registra, por cada cierre, si lo inició la
    limpieza PRODUCTIVA o la limpieza de EMERGENCIA del arnés. La de emergencia
    no puede contar como cierre productivo: si contara, un producto que no
    limpia pasaría el test gracias al test.
    """
    from sky_claw.app.core import bootstrap_lock as bl
    from sky_claw.app.db.journal import OperationJournal

    db = tmp_path / "readonly.db"
    with contextlib.closing(sqlite3.connect(db)) as creadora:
        creadora.execute("CREATE TABLE transactions (transaction_id INTEGER PRIMARY KEY)")
        creadora.commit()
    os.chmod(db, 0o444)

    diario = OperationJournal(db)
    intentos: list[dict[str, Any]] = []
    aperturas: list[str] = []
    cierres: list[dict[str, Any]] = []
    eventos_exclusion: list[dict[str, Any]] = []
    en_emergencia = False

    aiosqlite = __import__("aiosqlite")
    original_execute = aiosqlite.Connection._execute  # noqa: SLF001 — único punto donde la sentencia se awaitea
    original_connect = aiosqlite.connect
    original_close = aiosqlite.Connection.close

    def contar_connect(*args: Any, **kwargs: Any) -> Any:
        aperturas.append(str(args[0]) if args else "")
        return original_connect(*args, **kwargs)

    async def execute_instrumentado(self: Any, funcion: Any, *args: Any, **kwargs: Any) -> Any:
        sql = str(args[0]) if args else ""
        registro: dict[str, Any] = {"antes": sql, "despues": None}
        intentos.append(registro)
        try:
            resultado = await original_execute(self, funcion, *args, **kwargs)
            registro["despues"] = "ok"
            return resultado
        except BaseException as exc:
            codigo = getattr(exc, "sqlite_errorcode", None)
            registro["despues"] = type(exc).__name__
            registro["sqlite_errorname"] = getattr(exc, "sqlite_errorname", None)
            registro["codigo_extendido"] = codigo
            registro["codigo_primario"] = None if codigo is None else codigo & 0xFF
            raise

    async def close_instrumentado(self: Any) -> Any:
        registro: dict[str, Any] = {
            "origen": "emergencia" if en_emergencia else "productivo",
            "inicio": time.perf_counter(),
            "fin": None,
            "ok": None,
        }
        cierres.append(registro)
        try:
            resultado = await original_close(self)
            registro["ok"] = True
            return resultado
        except BaseException as exc:
            registro["ok"] = False
            registro["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            registro["fin"] = time.perf_counter()

    def observador(nombre: str, meta: dict[str, Any]) -> None:
        if nombre in ("adquirido", "liberado"):
            eventos_exclusion.append({"evento": nombre, "t": time.perf_counter()})

    monkeypatch.setattr(aiosqlite, "connect", contar_connect)
    monkeypatch.setattr(aiosqlite.Connection, "_execute", execute_instrumentado)
    monkeypatch.setattr(aiosqlite.Connection, "close", close_instrumentado)
    monkeypatch.setattr(bl, "_observador", observador)

    with pytest.raises(BaseException) as informacion:
        await diario.open()

    productivos = [c for c in cierres if c["origen"] == "productivo"]
    if getattr(diario, "_db", None) is not None:
        # Limpieza de emergencia del arnés: se MARCA y NO entra en el veredicto.
        en_emergencia = True
        with contextlib.suppress(BaseException):
            await diario.close()

    # 1. READONLY TERMINAL, con código extendido y primario registrados.
    cadenas = cadena_de_excepciones(informacion.value)
    readonly = [e for e in cadenas if e["codigo_primario"] == sqlite3.SQLITE_READONLY]
    assert readonly, f"la excepción no es READONLY: {cadenas}"
    assert readonly[0]["sqlite_errorcode"] is not None, "no se registró el código extendido"

    # 2. Exactamente UNA apertura (sin reapertura especulativa) y UNA operación
    #    terminal, que es la READONLY.
    assert len(aperturas) == 1, f"reapertura especulativa: {aperturas}"
    fallidas = [i for i in intentos if i["despues"] not in (None, "ok")]
    assert len(fallidas) == 1, f"más de una operación terminal: {fallidas}"
    assert fallidas[0]["codigo_primario"] == sqlite3.SQLITE_READONLY, f"fallo no READONLY: {fallidas[0]}"
    assert fallidas[0]["codigo_extendido"] is not None

    # 3. Exactamente UN cierre PRODUCTIVO, iniciado y COMPLETADO.
    assert len(productivos) == 1, f"cierre productivo ausente o duplicado: {cierres}"
    assert productivos[0]["fin"] is not None, "el cierre productivo no terminó"
    assert productivos[0]["ok"] is True, f"el cierre productivo falló: {productivos[0]}"

    # 4. El cierre productivo ocurrió ANTES de liberar la exclusión (C-R1-02).
    liberados = [e for e in eventos_exclusion if e["evento"] == "liberado"]
    assert liberados, f"la exclusión nunca se liberó: {eventos_exclusion}"
    assert productivos[0]["fin"] <= liberados[0]["t"], (
        "la conexión se descartó DESPUÉS de liberar la exclusión: "
        f"cierre={productivos[0]['fin']} liberado={liberados[0]['t']}"
    )

    # 5. Ninguna publicación parcial.
    assert diario._db is None  # noqa: SLF001 — ninguna conexión parcial publicada
