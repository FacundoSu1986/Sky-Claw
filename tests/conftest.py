"""Global fixtures shared across the sky_claw test suite.

Add fixtures here when the same setup appears in 3+ test files.
Do NOT add single-use or highly specific fixtures — keep those inline.

Naming convention: fixtures are snake_case and describe WHAT they provide,
not how. Example: `async_registry` (not `make_registry_with_lifecycle`).

Coverage policy: target +5pp per sprint until 80% minimum.
Current gate: 60% (raised from 55% on 2026-05-28, P0.4). Actual: ~65%.
"""

from __future__ import annotations

import contextlib
import gc
import os
import pathlib
import shutil
import sqlite3
import stat
import sys
import uuid
from collections.abc import AsyncGenerator, Callable, Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests._hogar_aislado import HogarDeSesion

#: El hogar de esta sesión. Va ANTES de importar ``sky_claw``, que congela rutas de ``~`` al importarse.
HOGAR = HogarDeSesion.aislar()

from sky_claw.app.core.db_lifecycle import (  # noqa: E402
    DatabaseLifecycleConfig,
    DatabaseLifecycleManager,
)
from sky_claw.app.db.async_registry import AsyncModRegistry  # noqa: E402
from sky_claw.app.security.network_gateway import NetworkGateway  # noqa: E402
from sky_claw.config import SystemPaths  # noqa: E402
from sky_claw.local.tools import bodyslide_procesos  # noqa: E402
from sky_claw.logging_config import correlation_id_var  # noqa: E402
from tests._lifecycle_guard import close_registry_then_lifecycle, find_leaked_threads  # noqa: E402
from tests._raiz_ntfs import crear_directorio_de_test, crear_raiz_ntfs_propia, limpiar_raiz_propia  # noqa: E402

#: Flag que enciende el GC determinista por test. Ver ``_gc_al_cerrar_cada_test``.
GC_POR_TEST = "--gc-por-test"


def pytest_addoption(parser: pytest.Parser) -> None:
    """Registra ``--gc-por-test``, el modo de diagnóstico de fugas de lifecycle."""
    parser.addoption(
        GC_POR_TEST,
        action="store_true",
        default=False,
        help=(
            "Corre gc.collect() al cerrar cada test para que un "
            "PytestUnraisableExceptionWarning acuse al test que fugó el recurso "
            "y no a uno posterior al azar. Cuadruplica la duración de la suite: "
            "encendelo para diagnosticar, no en cada corrida."
        ),
    )


@pytest.fixture(autouse=True)
def _gc_al_cerrar_cada_test(request: pytest.FixtureRequest) -> Iterator[None]:
    """Corre el GC cíclico en el teardown, para que el warning acuse al culpable.

    ``pyproject.toml`` convierte ``PytestUnraisableExceptionWarning`` en error
    (#409). Ese warning se emite cuando el intérprete finaliza un objeto cuyo
    ``__del__`` protesta —un socket o un event loop sin cerrar—, y **eso ocurre
    cuando corre el GC, no cuando el test fugó el recurso**. Si el recurso quedó
    atrapado en un ciclo de referencias, el refcount nunca llega a cero y sólo lo
    libera el GC generacional, que se dispara por presión de asignación en un
    test *posterior* y arbitrario. pytest le carga la falla a ese test.

    El resultado medido, antes de este fixture: #413 acusó a
    ``test_ningun_modulo_borra_arboles_con_shutil_rmtree`` —que sólo hace
    ``ast.parse`` en memoria y no abre un solo descriptor— y en otra corrida a
    ``test_wrong_token_returns_false``; #414 reprodujo la misma firma sobre
    ``origin/main`` limpio, en un tercer test distinto. Tres víctimas inocentes,
    todas verdes al reejecutarse enfocadas: la marca de una acusación falsa, no
    de un test inestable.

    **La propiedad que se restaura:** *un warning emitido durante el GC
    pertenece al test que dejó el objeto inalcanzable, y eso sólo es cierto si el
    GC corre dentro del teardown de ese test.* Con el ciclo recolectado acá, la
    falla es reproducible y nombra a quien la causó.

    **El orden se fija por dependencia, no por declaración.** pytest ordena por
    scope → dependencias → autouse, y el orden en que los fixtures se declaran
    *no* ordena nada (docs de pytest, «Fixture instantiation order»). Para que
    este ``gc.collect()`` corra después de que el resto soltó sus referencias
    —que es cuando el recurso fugado recién queda inalcanzable— los otros
    autouse de este módulo lo **piden** explícitamente: quien lo pide se arma
    después y se desarma antes. Frente a los fixtures NO autouse alcanza con ser
    autouse, que sí los precede por regla.

    Una versión previa decía «se declara primero a propósito». Era falso: lo
    atajó un revisor automático citando la documentación, y con dos autouse
    hermanos en el mismo archivo el orden quedaba sin definir.

    **Va apagado por defecto, y eso se decidió con números.** Medido sobre esta
    suite (3863 tests, misma máquina, misma corrida completa):

    ===============================================  ==========
    sin ``gc.collect()``                              129 s
    con ``gc.collect()`` por test                     536 s
    lo mismo + ``gc.freeze()`` al arrancar la sesión   583 s
    ===============================================  ==========

    Son ~105 ms por test: un recorrido completo del heap, que ``gc.freeze()`` no
    abarata porque el costo lo ponen los objetos que asignan los propios tests,
    no los del import. Cuadruplicar cada corrida de CI para adelantarse a una
    mala atribución hipotética es mal negocio; el diagnóstico se paga sólo
    cuando hace falta.

    **Cuando haga falta**, que es al ver un ``PytestUnraisableExceptionWarning``
    en un test que no abre recursos::

        pytest --gc-por-test

    Eso convierte la acusación falsa en el nombre del culpable. Es el camino que
    a #413 y #414 les faltó: entre los dos gastaron dos PRs sin poder reproducir
    la falla, y la fuga real —el event loop huérfano que fabricaba pytest-asyncio
    hasta 1.3.0, cerrado subiendo el piso de la dependencia— apareció en la
    primera corrida con este flag.

    No arregla ninguna fuga: la vuelve atribuible. El ancla de esta propiedad
    vive en ``tests/test_atribucion_de_warnings.py``, y corre en CI con el flag
    encendido en un pytest hijo — así que el mecanismo está verificado aunque la
    suite grande no lo use.
    """
    yield
    if request.config.getoption(GC_POR_TEST):
        gc.collect()


@pytest.fixture()
async def async_registry(tmp_path: pathlib.Path) -> AsyncGenerator[AsyncModRegistry, None]:
    """AsyncModRegistry backed by a per-test tmp_path SQLite database.

    M-01 compliant: uses an explicit DatabaseLifecycleManager so the registry
    participates in the process-wide connection-pool lifecycle. Closes cleanly
    on teardown — no leaked aiosqlite connections.
    """
    lifecycle = DatabaseLifecycleManager(
        db_paths=[],
        config=DatabaseLifecycleConfig(enable_signal_handlers=False),
    )
    registry = AsyncModRegistry(db_path=tmp_path / "test.db", lifecycle=lifecycle)
    await registry.open()
    try:
        yield registry
    finally:
        # Nested finally: shutdown_all() must run even if close() raises,
        # otherwise non-daemon aiosqlite threads hang the session (CI 20-min timeout).
        await close_registry_then_lifecycle(registry, lifecycle)


@pytest.fixture()
def mock_network_gateway() -> MagicMock:
    """NetworkGateway stub for tests that should NOT hit the real network.

    Matches the real API: ``resp = await gateway.request(method, url, session, ...)``.
    The stub returns a 200-OK mock response with async ``text()``/``json()``
    and synchronous ``release()``, matching ``aiohttp.ClientResponse``.
    Override ``mock_network_gateway.request.return_value`` in a test to simulate
    specific status codes or response bodies.
    """
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.raise_for_status = MagicMock()
    mock_resp.text = AsyncMock(return_value="")
    mock_resp.json = AsyncMock(return_value={})
    mock_resp.release = MagicMock()

    gateway = MagicMock(spec=NetworkGateway)
    gateway.request = AsyncMock(return_value=mock_resp)
    return gateway


@pytest.fixture(autouse=True)
def _reset_governance_singleton(_gc_al_cerrar_cada_test: None) -> Iterator[None]:
    """Reset the GovernanceManager singleton around every test.

    Pide ``_gc_al_cerrar_cada_test`` para FIJAR EL ORDEN, no porque use su
    valor: quien pide un fixture se desarma antes que él, así que el
    ``gc.collect()`` corre después de que este singleton soltó su instancia.

    Tests that call ``GovernanceManager.get_instance()`` would otherwise leak
    a base_path-bound instance into unrelated tests (order-dependent failures).
    Mutates under the same class lock ``get_instance()`` uses, so a background
    thread mid-``get_instance()`` never observes a torn singleton.
    """
    from sky_claw.app.security.governance import GovernanceManager

    with GovernanceManager._lock:
        GovernanceManager._instance = None
    yield
    with GovernanceManager._lock:
        GovernanceManager._instance = None


@pytest.fixture(autouse=True)
def _localappdata_aislado(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    _gc_al_cerrar_cada_test: None,
) -> None:
    """Redirige LOCALAPPDATA a un directorio vacío por test (aislamiento del host).

    ``LoadOrderFileResolver`` (y todo lo que lo construye por defecto, como
    ``LootSortingService._ensure_load_order_resolver``) cae al env
    ``LOCALAPPDATA`` cuando no se inyecta ``local_app_data``. En una máquina
    con Skyrim SE instalado eso hacía que los tests vieran el
    ``plugins.txt``/``loadorder.txt`` REALES del host y fallaran de forma
    dependiente del entorno. Los tests que necesitan candidatos en
    LOCALAPPDATA inyectan su propio directorio; los que necesitan la variable
    ausente la borran con ``monkeypatch.delenv``.
    """
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path_factory.mktemp("localappdata_aislado")))


@pytest.fixture(scope="session")
def _esquema_load_order() -> bytes:
    from sky_claw.app.db.load_order_coordination import _RESERVAS_SQL

    with contextlib.closing(sqlite3.connect(":memory:")) as conexion:
        conexion.execute(_RESERVAS_SQL)
        return conexion.serialize()


@pytest.fixture(autouse=True)
def _aislar_estado_durable_de_runtime(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    _esquema_load_order: bytes,
) -> None:
    """Redirige el estado durable POR USUARIO a un directorio por test.

    ``SystemPaths.runtime_state_dir()`` es ``~/.sky_claw/state`` y no se deriva de
    ninguna variable de entorno **a propósito** (P0.2 de ADR 0011: una segunda
    fuente de selección reabre el split-brain que la resolución de rutas ya
    cerró). Esa misma propiedad hace que un test que arranque ``AppContext`` cree
    y abra la DB de coordinación de etapa 9 en el HOME. El del desarrollador ya
    queda afuera (``HOGAR``), pero el aislado lo comparten todos los tests de la
    sesión: esto los separa entre sí.

    Autouse y a nivel de `SystemPaths` —no de cada caller— por la razón de
    siempre acá: aislarlo test por test sería el defecto hermano garantizado, con
    el próximo camino que consulte el estado durable escribiendo en el HOME sin
    que nada falle.
    """
    raiz = tmp_path_factory.mktemp("estado_durable_aislado")
    # `load_order_sin_cutover`: el test ve lo que ve un usuario nuevo, sin la autoridad durable de load-order. Sin el
    # marker todos los tests corrían con el cutover ya provisionado, y ninguno podía ver el fallo del rig MVP (P11).
    if request.node.get_closest_marker("load_order_sin_cutover") is None:
        dominio = raiz / "load_order"
        dominio.mkdir()
        (dominio / "locks.db").write_bytes(_esquema_load_order)
        (dominio / "cutover-v1").write_bytes(b"load-order-v1\n")
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: raiz))


#: El ``classmethod`` REAL, capturado al importar el conftest — antes de que la
#: fixture de arriba lo sustituya en ningún test.
_RUNTIME_STATE_DIR_REAL = SystemPaths.__dict__["runtime_state_dir"]


@pytest.fixture()
def estado_durable_real(
    _aislar_estado_durable_de_runtime: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Devuelve ``SystemPaths.runtime_state_dir`` a su implementación real.

    Para los pocos tests cuyo SUJETO es la ubicación misma (que sea por usuario,
    estable entre arranques e independiente del cwd/TEMP): con el aislamiento
    puesto verificarían la fixture en vez del contrato. Depende explícitamente de
    la fixture de aislamiento para que el orden sea un dato y no una casualidad
    de cómo pytest resuelve autouse.
    """
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", _RUNTIME_STATE_DIR_REAL)


@pytest.fixture(scope="session")
def _raiz_ntfs_de_sesion() -> Iterator[pathlib.Path]:
    """Raíz NTFS propia de la sesión (bajo ``tempfile.gettempdir()``), verificada; se borra al cerrar la sesión.

    La limpieza vive acá y no en ``tmp_path_ntfs`` por la misma razón que pytest no borra ``tmp_path`` por test: un
    test puede parchear los mutadores de ``os``/``pathlib`` (``test_gp_t20_monkeypatch_python_mutators``) y el
    ``monkeypatch`` compartido se deshace DESPUÉS de los fixtures pedidos por el test. Un finalizador de sesión corre
    cuando ya no queda ningún parche vivo. Sólo se instancia en Windows (lo pide ``tmp_path_ntfs`` tras su guarda).
    """
    raiz = crear_raiz_ntfs_propia()
    try:
        yield raiz
    finally:
        limpiar_raiz_propia(raiz, base=raiz.parent)


@pytest.fixture()
def tmp_path_ntfs(request: pytest.FixtureRequest) -> pathlib.Path:
    """Directorio propio del test en un volumen NTFS VERIFICADO con la admisión de Runtime Vault (``tests/_raiz_ntfs.py``).

    Para los tests que llegan a una sonda nativa (``inspect_golden_protection``, ``probe_node_evidence``) sobre el
    filesystem real. ``tmp_path`` vive bajo ``--basetemp`` (el workspace), que en los runners Windows puede ser ReFS
    desde 2026-11-30; este directorio nace bajo la raíz NTFS de la sesión y se mide al crearlo. Si no hay NTFS
    admitido, el test FALLA con el diagnóstico: nunca se omite por filesystem. Fuera de Windows replica la omisión por
    plataforma que esos tests ya tenían (la medición nativa no existe ahí). La limpieza es la de la raíz de sesión.
    """
    if sys.platform != "win32":
        pytest.skip("tmp_path_ntfs: la sonda nativa de Runtime Vault sólo existe en Windows")
    raiz_de_sesion: pathlib.Path = request.getfixturevalue("_raiz_ntfs_de_sesion")
    return crear_directorio_de_test(raiz_de_sesion)


@pytest.fixture()
def correlation_id() -> Iterator[str]:
    """Set a UUID4 correlation_id on the logging ContextVar for test duration.

    Yields the string ID so tests can assert against it in log records.
    Resets the ContextVar on teardown to avoid leaking into other tests.
    """
    cid = str(uuid.uuid4())
    token = correlation_id_var.set(cid)
    yield cid
    correlation_id_var.reset(token)


def crear_arbol_mo2(
    tmp_path: pathlib.Path,
    modlist: str,
    mods: dict[str, dict[str, str]],
) -> pathlib.Path:
    """Crea un árbol MO2 minimal para tests de FOMOD.

    ``profiles/Default/modlist.txt`` (líneas ``+mod``/``-mod``) más
    ``mods/<nombre>/`` con los archivos dados. Devuelve el ``mo2_root``.

    Compartido por los tests que ejercitan ``fileDependency`` contra el estado
    de instalación (``test_fomod_file_state`` / ``test_fomod_plugin_types``) —
    la copia local divergiría cuando cambie el layout de MO2.
    """
    mo2_root = tmp_path / "mo2"
    profile_dir = mo2_root / "profiles" / "Default"
    profile_dir.mkdir(parents=True)
    (profile_dir / "modlist.txt").write_text(modlist, encoding="utf-8")
    for mod_name, files in mods.items():
        for rel, content in files.items():
            target = mo2_root / "mods" / mod_name / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
    return mo2_root


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:  # noqa: ARG001
    """Remove .pytest-tmp after every session to prevent Windows ACL lock buildup.

    On Windows, temp dirs created under AppData can accumulate ACL entries that
    cause PermissionError on the next pytest run. Using a workspace-local basetemp
    (.pytest-tmp) and cleaning it here keeps CI and local runs reproducible.

    Only runs on the controller process — xdist workers set ``workerinput`` on
    their config, so we skip cleanup there to avoid deleting the shared basetemp
    root while sibling workers are still writing to it.
    """
    if hasattr(session.config, "workerinput"):
        return  # xdist worker — controller handles cleanup

    basetemp = pathlib.Path(".pytest-tmp")
    if not basetemp.exists():
        return

    def _force_remove(func: Callable[[str], None], path: str, _exc: object) -> None:
        """onerror handler: chmod read-only flag then retry the original operation."""
        with contextlib.suppress(OSError):
            os.chmod(path, stat.S_IWRITE)
            # func may be os.open (requires flags) when rmtree fails on PermissionError
            # for a directory listing. Fall back to unlink/rmdir based on path type.
            try:
                func(path)
            except TypeError:
                # os.open case: try unlink, then rmdir
                with contextlib.suppress(OSError):
                    try:
                        os.unlink(path)
                    except OSError:
                        with contextlib.suppress(OSError):
                            os.rmdir(path)

    shutil.rmtree(basetemp, onerror=_force_remove)


def pytest_unconfigure(config: pytest.Config) -> None:
    """Fail fast when non-daemon threads survive the session.

    Leaked aiosqlite worker threads (non-daemon) block interpreter exit, so a
    single missed ``close()`` turns into a silent hang that burns the full CI
    job timeout (20 min). ``os._exit(3)`` converts that hang into an immediate,
    attributable failure. Runs after the terminal summary, controller only.
    """
    if hasattr(config, "workerinput"):
        return  # xdist worker — controller owns the verdict

    leaked = find_leaked_threads(grace_seconds=2.0)
    if leaked:
        names = ", ".join(f"{t.name!r} (ident={t.ident})" for t in leaked)
        print(
            f"\n[LIFECYCLE FAIL-FAST] {len(leaked)} hilo(s) non-daemon sin cerrar "
            f"al final de la sesion: {names}. Saliendo con codigo 3 para evitar "
            "el cuelgue del proceso (timeout CI de 20 min).",
            file=sys.stderr,
        )
        HOGAR.limpiar()  # ``os._exit`` no corre los ``atexit``
        sys.stderr.flush()
        sys.stdout.flush()
        os._exit(3)


@pytest.fixture(autouse=True)
def _espacio_de_disco_suficiente_en_la_etapa_9(monkeypatch: pytest.MonkeyPatch) -> None:
    """El sensor de presupuesto de disco de la etapa 9 no depende de la máquina que corre la suite.

    ``DynDOLODPipelineService._ensure_preflight`` cablea ``DiskBudgetChecker`` con un piso de varios GiB
    por volumen. Más de 20 módulos de tests construyen ese servicio con el preflight real; sin este
    aislamiento, un ``%TEMP%`` o un ``tmp_path`` con poco espacio libre pondría en rojo tests que hablan
    de visibilidad, handoff o rollback. Sólo se fija la MEDICIÓN por defecto: los tests del sensor
    (``test_dyndolod_disk_budget.py``) inyectan su propia ``free_bytes`` y no lo notan.
    """
    monkeypatch.setattr(
        "sky_claw.local.validators.dyndolod_disk_budget._disk_usage_free",
        lambda _ruta: 1024**4,
    )


#: La medición de producción, capturada antes de que el fixture de abajo la sustituya en ningún test.
_PROCESOS_VIVOS_REALES = bodyslide_procesos._procesos_vivos
_PROCESOS_CON_COMANDO_REALES = bodyslide_procesos._procesos_con_comando


@pytest.fixture(autouse=True)
def _sin_bodyslide_abierto_en_la_maquina(monkeypatch: pytest.MonkeyPatch) -> None:
    """El censo de BodySlide (D8) no depende de qué tenga abierto la máquina que corre la suite.

    Más de 15 módulos corren ``BodySlideRunner.run_batch``: con un BodySlide abierto en la PC del
    desarrollador, todos fallarían con ``PRECONDITION_FAILED``. Sólo se fija la MEDICIÓN; el censo, su
    clasificación y sus dos llamadas siguen siendo los de producción
    (``test_bodyslide_censo_de_procesos.py`` inyecta la suya, y A9 usa la real).
    """
    monkeypatch.setattr(bodyslide_procesos, "_procesos_vivos", lambda: ())
    monkeypatch.setattr(bodyslide_procesos, "_procesos_con_comando", lambda: ())


@pytest.fixture()
def procesos_vivos_reales(_sin_bodyslide_abierto_en_la_maquina: None) -> Callable[[], object]:
    """La medición real de procesos, para el test que abre un proceso de verdad."""
    return _PROCESOS_VIVOS_REALES


@pytest.fixture()
def procesos_con_comando_reales(_sin_bodyslide_abierto_en_la_maquina: None) -> Callable[[], object]:
    """La medición real de líneas de comando, para el test que abre un worker de verdad."""
    return _PROCESOS_CON_COMANDO_REALES
