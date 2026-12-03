"""La lease de un mutador vive mientras su mutación no llegó a terminal.

Propiedad del mecanismo: *el lock solo excluye si la lease no vence con la mutación en vuelo*.
``DistributedLockManager.acquire_lock`` da TTL FIJO: una mutación que lo excede (un ``rmtree`` de un
backup grande en un disco lento) deja la lease vencida y otro proceso reclama el recurso con la
primera todavía escribiendo. ``SnapshotTransactionLock`` ya renueva solo (``auto_renew``); quien toma
la lease a mano con ``adquirir_lease_definitiva`` tiene que sostenerla él.

El ancla ENUMERA a todos los que toman una lease a mano (por AST, congelado por igualdad literal) y
exige que cada uno la sostenga; los tests de comportamiento cubren a los dos reconciliadores del
arranque con un TTL diminuto y una mutación más larga que él.
"""

from __future__ import annotations

import ast
import asyncio
import pathlib
from typing import TYPE_CHECKING

import pytest

from sky_claw.app.db.locks import DistributedLockManager, LockLeaseLostError, sostener_lease
from sky_claw.local import tools_installer
from sky_claw.local.tools import grass_cache_service, rollback_reconciler
from sky_claw.local.tools._dir_rollback import mutar_hasta_terminal

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

RAIZ = pathlib.Path(__file__).resolve().parents[1]

#: Quien llama a ``adquirir_lease_definitiva`` (o a ``acquire_lock`` crudo) fuera de ``locks.py``.
#: Un sitio nuevo rompe este censo hasta que se decide cómo sostiene su lease.
TOMADORES_DE_LEASE_A_MANO = {
    ("sky_claw/local/tools/rollback_reconciler.py", "_bajo_el_lock_del_ritual"),
    ("sky_claw/local/tools/grass_cache_service.py", "reconcile_orphan_precache_flag"),
    ("sky_claw/local/tools_installer.py", "_bajo_lock_de_instalacion"),
}

#: Las piezas que renuevan una lease tomada a mano mientras el bloque corre.
SOSTENEDORES = {"sostener_lease"}

#: TTL diminuto y mutación cuatro veces más larga: sin renovación, la lease vence en vuelo.
_TTL_DE_PRUEBA = 0.3
_DURACION_DE_LA_MUTACION = 1.2


def _nombres_llamados(nodo: ast.AST) -> set[str]:
    nombres: set[str] = set()
    for hijo in ast.walk(nodo):
        if isinstance(hijo, ast.Call):
            if isinstance(hijo.func, ast.Name):
                nombres.add(hijo.func.id)
            elif isinstance(hijo.func, ast.Attribute):
                nombres.add(hijo.func.attr)
    return nombres


def _funciones_que_toman_lease() -> dict[tuple[str, str], ast.AST]:
    encontradas: dict[tuple[str, str], ast.AST] = {}
    for ruta in sorted((RAIZ / "sky_claw").rglob("*.py")):
        relativa = ruta.relative_to(RAIZ).as_posix()
        if relativa == "sky_claw/app/db/locks.py":
            continue
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if {"adquirir_lease_definitiva", "acquire_lock"} & _nombres_llamados(nodo):
                encontradas[(relativa, nodo.name)] = nodo
    return encontradas


def test_censo_de_quienes_toman_una_lease_a_mano() -> None:
    """Igualdad literal: un tomador nuevo rompe el ancla hasta que se decide su receta."""
    assert set(_funciones_que_toman_lease()) == TOMADORES_DE_LEASE_A_MANO


def test_todo_tomador_de_lease_a_mano_la_sostiene_mientras_muta() -> None:
    """Cada tomador del censo pasa por un sostenedor; ninguno queda con TTL fijo."""
    for clave, funcion in _funciones_que_toman_lease().items():
        assert SOSTENEDORES & _nombres_llamados(funcion), clave


# ------------------------------------------------------------------ comportamiento


@pytest.fixture
async def lock_manager(tmp_path: pathlib.Path) -> AsyncIterator[DistributedLockManager]:
    mgr = DistributedLockManager(tmp_path / "locks.db", default_ttl=30.0, max_retries=1, backoff_base=0.05)
    await mgr.initialize()
    yield mgr
    await mgr.close()


async def _lease_viva_a_mitad(
    lock_manager: DistributedLockManager, resource_id: str, agente: str
) -> tuple[bool, str | None]:
    """Mira la lease cuando la mutación ya superó varias veces el TTL."""
    await asyncio.sleep(_DURACION_DE_LA_MUTACION * 0.8)
    info = await lock_manager.get_lock_info(resource_id)
    if info is None:
        return False, None
    return (not info.is_expired and info.agent_id == agente), info.agent_id


async def test_el_reconciliador_de_rollback_sostiene_su_lease_durante_la_mutacion(
    lock_manager: DistributedLockManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rollback_reconciler, "_RECONCILE_TTL_SECONDS", _TTL_DE_PRUEBA)
    recurso = "bodyslide-meshes"
    acc = rollback_reconciler._Acumulador()

    async def _mutacion_larga() -> None:
        await mutar_hasta_terminal(lambda: __import__("time").sleep(_DURACION_DE_LA_MUTACION))

    _, (viva, dueno) = await asyncio.gather(
        rollback_reconciler._bajo_el_lock_del_ritual(
            nombre="prueba",
            resource_id=recurso,
            lock_manager=lock_manager,
            acc=acc,
            accion=_mutacion_larga,
        ),
        _lease_viva_a_mitad(lock_manager, recurso, rollback_reconciler._RECONCILE_AGENT_ID),
    )

    assert viva, f"la lease venció con la mutación en vuelo (dueño visto: {dueno})"
    assert acc.omitidos == []
    assert await lock_manager.get_lock_info(recurso) is None  # liberada al terminar


async def test_el_reconciliador_del_flag_de_precache_sostiene_su_lease_durante_el_borrado(
    lock_manager: DistributedLockManager, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(grass_cache_service, "_RECONCILE_TTL_SECONDS", _TTL_DE_PRUEBA)
    juego = tmp_path / "juego"
    juego.mkdir()
    flag = juego / grass_cache_service._PRECACHE_FLAG
    flag.write_text("x", encoding="utf-8")

    unlink_real = pathlib.Path.unlink

    def _unlink_lento(self: pathlib.Path, missing_ok: bool = False) -> None:
        __import__("time").sleep(_DURACION_DE_LA_MUTACION)
        unlink_real(self, missing_ok=missing_ok)

    monkeypatch.setattr(pathlib.Path, "unlink", _unlink_lento)

    borrado, (viva, dueno) = await asyncio.gather(
        grass_cache_service.reconcile_orphan_precache_flag(juego, lock_manager),
        _lease_viva_a_mitad(
            lock_manager, grass_cache_service.GRASS_CACHE_RESOURCE_ID, grass_cache_service._RECONCILE_AGENT_ID
        ),
    )

    assert borrado is True
    assert viva, f"la lease venció con el borrado en vuelo (dueño visto: {dueno})"
    assert await lock_manager.get_lock_info(grass_cache_service.GRASS_CACHE_RESOURCE_ID) is None


# ------------------------------------------------------------------ el sostenedor


async def test_una_lease_perdida_no_corta_el_bloque_pero_impide_confirmarlo(
    lock_manager: DistributedLockManager, caplog: pytest.LogCaptureFixture
) -> None:
    """Otro dueño reclamó el recurso: el bloque termina (la mutación no se corta) y la salida limpia
    levanta ``LockLeaseLostError``. Invariante de ``sky_claw/app/db/AGENTS.md``: pérdida de lease
    impide confirmar la operación (review Codex #1063)."""
    lease = await lock_manager.acquire_lock("recurso", "dueno", ttl=_TTL_DE_PRUEBA)
    await lock_manager.release_lock("recurso", "dueno", acquired_at=lease.acquired_at)
    terminado = False
    with pytest.raises(LockLeaseLostError):
        async with sostener_lease(lock_manager, "recurso", "dueno", ttl=_TTL_DE_PRUEBA, acquired_at=lease.acquired_at):
            await asyncio.sleep(_TTL_DE_PRUEBA)
            terminado = True

    assert terminado
    assert any(r.levelname == "CRITICAL" and "PERDIDA" in r.getMessage() for r in caplog.records)


async def test_con_la_lease_perdida_la_excepcion_del_bloque_no_queda_tapada(
    lock_manager: DistributedLockManager,
) -> None:
    lease = await lock_manager.acquire_lock("recurso", "dueno", ttl=_TTL_DE_PRUEBA)
    await lock_manager.release_lock("recurso", "dueno", acquired_at=lease.acquired_at)
    with pytest.raises(RuntimeError, match="del bloque"):
        async with sostener_lease(lock_manager, "recurso", "dueno", ttl=_TTL_DE_PRUEBA, acquired_at=lease.acquired_at):
            await asyncio.sleep(_TTL_DE_PRUEBA)
            raise RuntimeError("falla del bloque")


async def _renovacion_que_falla(*_args: object, **_kwargs: object) -> bool:
    return False


async def test_el_reconciliador_de_rollback_no_confirma_con_la_lease_perdida(
    lock_manager: DistributedLockManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La mutación termina, pero el resultado no se confirma: el error sube a quien lo llamó."""
    monkeypatch.setattr(rollback_reconciler, "_RECONCILE_TTL_SECONDS", _TTL_DE_PRUEBA)
    monkeypatch.setattr(lock_manager, "renew_lock", _renovacion_que_falla)
    terminada = False

    async def _mutacion() -> None:
        nonlocal terminada
        await asyncio.sleep(_TTL_DE_PRUEBA)
        terminada = True

    with pytest.raises(LockLeaseLostError):
        await rollback_reconciler._bajo_el_lock_del_ritual(
            nombre="prueba",
            resource_id="bodyslide-meshes",
            lock_manager=lock_manager,
            acc=rollback_reconciler._Acumulador(),
            accion=_mutacion,
        )
    assert terminada


async def test_el_reconciliador_del_flag_de_precache_no_confirma_con_la_lease_perdida(
    lock_manager: DistributedLockManager, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(grass_cache_service, "_RECONCILE_TTL_SECONDS", _TTL_DE_PRUEBA)
    monkeypatch.setattr(lock_manager, "renew_lock", _renovacion_que_falla)
    juego = tmp_path / "juego"
    juego.mkdir()
    (juego / grass_cache_service._PRECACHE_FLAG).write_text("x", encoding="utf-8")
    unlink_real = pathlib.Path.unlink

    def _unlink_lento(self: pathlib.Path, missing_ok: bool = False) -> None:
        __import__("time").sleep(_TTL_DE_PRUEBA * 2)
        unlink_real(self, missing_ok=missing_ok)

    monkeypatch.setattr(pathlib.Path, "unlink", _unlink_lento)

    with pytest.raises(LockLeaseLostError):
        await grass_cache_service.reconcile_orphan_precache_flag(juego, lock_manager)


async def test_la_cancelacion_del_llamador_no_se_traga_al_detener_el_latido(
    lock_manager: DistributedLockManager,
) -> None:
    """Cancelar la tarea que sostiene la lease la cancela de verdad: el latido no se queda con la señal."""
    lease = await lock_manager.acquire_lock("recurso", "dueno", ttl=_TTL_DE_PRUEBA)

    async def _sostener() -> None:
        async with sostener_lease(lock_manager, "recurso", "dueno", ttl=_TTL_DE_PRUEBA, acquired_at=lease.acquired_at):
            await asyncio.sleep(10)

    tarea = asyncio.create_task(_sostener())
    await asyncio.sleep(0.05)
    tarea.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarea
    assert not [t for t in asyncio.all_tasks() if t.get_name() == "latido-lease-recurso"]


async def test_una_cancelacion_previa_ya_manejada_no_aborta_al_salir_del_bloque(
    lock_manager: DistributedLockManager,
) -> None:
    """Regresión: ``Task.cancelling()`` queda marcado tras una cancelación ya manejada (el arranque de
    ``AppContext`` lo hace); salir del bloque no puede convertir eso en una ``CancelledError`` nueva."""
    lease = await lock_manager.acquire_lock("recurso", "dueno", ttl=_TTL_DE_PRUEBA)

    async def _con_cancelacion_previa() -> str:
        try:
            asyncio.current_task().cancel()  # type: ignore[union-attr]
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            pass  # manejada sin ``uncancel()``: ``cancelling()`` sigue en 1
        async with sostener_lease(lock_manager, "recurso", "dueno", ttl=_TTL_DE_PRUEBA, acquired_at=lease.acquired_at):
            await asyncio.sleep(0.01)
        return "terminado"

    assert await asyncio.create_task(_con_cancelacion_previa()) == "terminado"


async def test_una_lease_robada_antes_del_primer_latido_no_se_confirma(
    lock_manager: DistributedLockManager,
) -> None:
    """Review CodeRabbit #1063: el bloque termina antes de que el latido renueve una sola vez y, entre
    medio, otro dueño se quedó con el recurso. El resultado del latido cancelado no lo ve; la
    verificación final de la salida sí."""
    lease = await lock_manager.acquire_lock("recurso", "dueno", ttl=_TTL_DE_PRUEBA)
    with pytest.raises(LockLeaseLostError):
        async with sostener_lease(lock_manager, "recurso", "dueno", ttl=_TTL_DE_PRUEBA, acquired_at=lease.acquired_at):
            await lock_manager.release_lock("recurso", "dueno", acquired_at=lease.acquired_at)
            await lock_manager.acquire_lock("recurso", "otro", ttl=30.0)


class _ManagerQueNoSuelta:
    """``renew_lock`` que no termina ni ante la cancelación (una base colgada a mitad del commit)."""

    def __init__(self) -> None:
        self._pending_cleanup_tasks: set[asyncio.Task[None]] = set()

    async def renew_lock(self, *_args: object, **_kwargs: object) -> bool:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            await asyncio.sleep(3600)
        return True


async def test_un_latido_que_no_termina_no_bloquea_la_salida_y_queda_supervisado() -> None:
    """Review CodeRabbit #1063: la espera del latido cancelado está acotada; vencido el plazo, el
    resultado no se confirma y el latido queda bajo supervisión (no se pierde)."""
    from sky_claw.app.db.locks import tareas_de_cleanup_pendientes

    manager = _ManagerQueNoSuelta()
    inicio = asyncio.get_running_loop().time()
    with pytest.raises(LockLeaseLostError):
        async with sostener_lease(
            manager, "recurso", "dueno", ttl=_TTL_DE_PRUEBA, acquired_at=1.0, cleanup_timeout=0.2
        ):
            await asyncio.sleep(_TTL_DE_PRUEBA)  # el latido ya está adentro de renew_lock
    assert asyncio.get_running_loop().time() - inicio < 2.0
    pendientes = tareas_de_cleanup_pendientes(manager)
    assert pendientes, "el latido que no terminó quedó sin supervisión"
    for tarea in [t for t in asyncio.all_tasks() if t.get_name() == "latido-lease-recurso"] + list(pendientes):
        tarea.cancel()
        tarea.cancel()


async def test_el_lock_de_instalacion_sostiene_su_lease_durante_la_instalacion(
    lock_manager: DistributedLockManager,
) -> None:
    """Hermano del instalador: la lease sigue siendo propia con la instalación más larga que el TTL."""
    recurso = "install:prueba"

    async def _instalacion_larga() -> None:
        async with tools_installer._bajo_lock_de_instalacion(lock_manager, recurso, ttl=_TTL_DE_PRUEBA):
            await asyncio.sleep(_DURACION_DE_LA_MUTACION)

    _, (viva, dueno) = await asyncio.gather(
        _instalacion_larga(), _lease_viva_a_mitad(lock_manager, recurso, tools_installer._INSTALL_AGENT_ID)
    )
    assert viva, f"la lease venció con la instalación en vuelo (dueño visto: {dueno})"
    assert await lock_manager.get_lock_info(recurso) is None


async def test_el_lock_de_instalacion_no_confirma_con_la_lease_perdida(
    lock_manager: DistributedLockManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #1063: antes el instalador logueaba CRÍTICO y confirmaba igual. Ahora el error sube, la
    cadena de reentrada se limpia y la lease se libera."""
    monkeypatch.setattr(lock_manager, "renew_lock", _renovacion_que_falla)
    recurso = "install:prueba"
    terminada = False

    with pytest.raises(LockLeaseLostError):
        async with tools_installer._bajo_lock_de_instalacion(lock_manager, recurso, ttl=_TTL_DE_PRUEBA):
            await asyncio.sleep(_TTL_DE_PRUEBA)
            terminada = True
    assert terminada
    assert recurso not in tools_installer._cadena_de_locks.get()
    assert await lock_manager.get_lock_info(recurso) is None


async def test_cancelar_al_llamador_mientras_espera_al_latido_lo_deja_supervisado() -> None:
    """Review CodeRabbit #1063: si la cancelación del llamador llega durante la espera acotada del
    latido, el latido que no terminó queda supervisado igual y la cancelación se propaga."""
    from sky_claw.app.db.locks import tareas_de_cleanup_pendientes

    manager = _ManagerQueNoSuelta()

    async def _bloque() -> None:
        async with sostener_lease(
            manager, "recurso", "dueno", ttl=_TTL_DE_PRUEBA, acquired_at=1.0, cleanup_timeout=30.0
        ):
            await asyncio.sleep(_TTL_DE_PRUEBA)  # el latido ya está adentro de renew_lock

    tarea = asyncio.create_task(_bloque())
    await asyncio.sleep(_TTL_DE_PRUEBA + 0.2)  # el bloque salió y el finally espera al latido
    tarea.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarea
    pendientes = tareas_de_cleanup_pendientes(manager)
    assert pendientes, "el latido que no terminó quedó sin supervisión"
    for t in list(pendientes):
        t.cancel()
        t.cancel()
