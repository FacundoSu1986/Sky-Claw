"""La liberación de una lease termina en tiempo acotado aunque la base no responda.

Propiedad del mecanismo: *la salida de un tomador de lease está acotada solo si TODAS sus esperas lo
están*. #1063 acotó el latido y el fence de ``sostener_lease``; quedaba ``liberar_lease_definitiva``,
que sin cancelación del llamador esperaba ``release_lock`` sin límite. Si una renovación colgada
retiene el lock del lifecycle, el DELETE posterior espera ese mismo lock y el arranque (barrido de
reconciliación) o una instalación quedan colgados con la lease tomada.

El límite vive en la primitiva, así que todo llamador participa por construcción; el ancla enumera a los
tres tomadores a mano (mismo censo que ``test_lease_renovacion_invariant.py``) y verifica que la salida
de cada uno termina con un ``release_lock`` colgado.
"""

from __future__ import annotations

import asyncio
import pathlib
from typing import TYPE_CHECKING

import pytest

from sky_claw.app.db import locks
from sky_claw.app.db.locks import (
    DistributedLockManager,
    EstadoDeCleanupDeLease,
    liberar_lease_definitiva,
    tareas_de_cleanup_pendientes,
)
from sky_claw.local import tools_installer
from sky_claw.local.tools import grass_cache_service, rollback_reconciler

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

_PLAZO_DE_PRUEBA = 0.3
#: Margen generoso para runners lentos; sin el límite la espera es infinita.
_TECHO = 5.0


@pytest.fixture
async def lock_manager(tmp_path: pathlib.Path) -> AsyncIterator[DistributedLockManager]:
    mgr = DistributedLockManager(tmp_path / "locks.db", default_ttl=30.0, max_retries=1, backoff_base=0.05)
    await mgr.initialize()
    yield mgr
    for tarea in list(tareas_de_cleanup_pendientes(mgr)):
        tarea.cancel()
    await mgr.close()


async def _release_colgado(*_args: object, **_kwargs: object) -> bool:
    """Un DELETE que espera el lock del lifecycle retenido por una renovación que no vuelve."""
    await asyncio.sleep(3600)
    return True


async def test_sin_cancelacion_un_release_colgado_no_cuelga_al_llamador(
    lock_manager: DistributedLockManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review CodeRabbit #1063: el plazo rige también sin cancelación; vencido, el estado es
    INDETERMINADO (nunca afirma que liberó), el DELETE queda supervisado y la lease expira por TTL."""
    lease = await lock_manager.acquire_lock("recurso", "dueno", ttl=30.0)
    monkeypatch.setattr(lock_manager, "release_lock", _release_colgado)
    estados: list[EstadoDeCleanupDeLease] = []

    inicio = asyncio.get_running_loop().time()
    liberada = await liberar_lease_definitiva(
        lock_manager,
        "recurso",
        "dueno",
        acquired_at=lease.acquired_at,
        release_timeout=_PLAZO_DE_PRUEBA,
        on_estado=estados.append,
    )

    assert asyncio.get_running_loop().time() - inicio < _TECHO
    assert liberada is False
    assert estados == [EstadoDeCleanupDeLease.INDETERMINADO]
    assert tareas_de_cleanup_pendientes(lock_manager), "el DELETE en vuelo quedó sin supervisión"


async def test_un_release_que_responde_no_cambia_de_contrato(lock_manager: DistributedLockManager) -> None:
    lease = await lock_manager.acquire_lock("recurso", "dueno", ttl=30.0)
    estados: list[EstadoDeCleanupDeLease] = []

    liberada = await liberar_lease_definitiva(
        lock_manager, "recurso", "dueno", acquired_at=lease.acquired_at, on_estado=estados.append
    )

    assert liberada is True
    assert estados == [EstadoDeCleanupDeLease.LIBERADA]
    assert await lock_manager.get_lock_info("recurso") is None


def test_el_plazo_por_defecto_es_finito() -> None:
    """Sin plazo explícito rige el del módulo: ningún llamador hereda una espera infinita."""
    assert 0 < locks.DEFAULT_RELEASE_TIMEOUT_SECONDS < float("inf")


# ------------------------------------------------------------------ los tres tomadores a mano


async def _salida_del_instalador(mgr: DistributedLockManager, _tmp: pathlib.Path) -> None:
    async with tools_installer._bajo_lock_de_instalacion(mgr, "install:prueba", ttl=30.0):
        pass


async def _salida_del_reconciliador_de_rollback(mgr: DistributedLockManager, _tmp: pathlib.Path) -> None:
    async def _nada() -> None:
        return None

    await rollback_reconciler._bajo_el_lock_del_ritual(
        nombre="prueba",
        resource_id="bodyslide-meshes",
        lock_manager=mgr,
        acc=rollback_reconciler._Acumulador(),
        accion=_nada,
    )


async def _salida_del_reconciliador_de_precache(mgr: DistributedLockManager, tmp: pathlib.Path) -> None:
    juego = tmp / "juego"
    juego.mkdir()
    (juego / grass_cache_service._PRECACHE_FLAG).write_text("x", encoding="utf-8")
    await grass_cache_service.reconcile_orphan_precache_flag(juego, mgr)


#: Igualdad con el censo de ``test_lease_renovacion_invariant.TOMADORES_DE_LEASE_A_MANO``: un tomador
#: nuevo rompe ese censo y acá hay que escribirle su receta.
RECETAS: dict[tuple[str, str], Callable[[DistributedLockManager, pathlib.Path], Awaitable[None]]] = {
    ("sky_claw/local/tools_installer.py", "_bajo_lock_de_instalacion"): _salida_del_instalador,
    ("sky_claw/local/tools/rollback_reconciler.py", "_bajo_el_lock_del_ritual"): (
        _salida_del_reconciliador_de_rollback
    ),
    ("sky_claw/local/tools/grass_cache_service.py", "reconcile_orphan_precache_flag"): (
        _salida_del_reconciliador_de_precache
    ),
}


def test_las_recetas_cubren_a_todos_los_tomadores_de_lease_a_mano() -> None:
    from tests.test_lease_renovacion_invariant import TOMADORES_DE_LEASE_A_MANO

    assert set(RECETAS) == TOMADORES_DE_LEASE_A_MANO


@pytest.mark.parametrize("clave", sorted(RECETAS), ids=lambda c: c[1])
async def test_la_salida_de_cada_tomador_termina_con_el_release_colgado(
    clave: tuple[str, str],
    lock_manager: DistributedLockManager,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """Escenario de la review: el DELETE espera un lock que no se suelta; la salida igual termina."""
    monkeypatch.setattr(locks, "DEFAULT_RELEASE_TIMEOUT_SECONDS", _PLAZO_DE_PRUEBA)
    monkeypatch.setattr(lock_manager, "release_lock", _release_colgado)

    await asyncio.wait_for(RECETAS[clave](lock_manager, tmp_path), timeout=_TECHO)

    assert tareas_de_cleanup_pendientes(lock_manager), "el DELETE en vuelo quedó sin supervisión"


async def test_una_cancelacion_que_llega_cuando_el_release_ya_termino_no_se_traga(
    lock_manager: DistributedLockManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review CodeRabbit #1064: en 3.11, ``wait_for`` devuelve el resultado si el futuro interno ya
    terminó cuando llega la cancelación, y la cancelación del llamador se pierde. La espera acotada
    sin cancelación no puede tragársela."""
    lease = await lock_manager.acquire_lock("recurso", "dueno", ttl=30.0)
    release_real = lock_manager.release_lock
    llamador: asyncio.Task[bool] | None = None

    async def _release_que_cancela_al_llamador(*args: object, **kwargs: object) -> bool:
        resultado = await release_real(*args, **kwargs)  # type: ignore[arg-type]
        assert llamador is not None
        objetivo = llamador
        loop = asyncio.get_running_loop()
        # Dos saltos del loop: la cancelación cae DESPUÉS de que el shield quedó resuelto y ANTES de
        # que ``wait_for`` despierte por su cuenta (la ventana exacta donde 3.11 se la traga).
        loop.call_soon(lambda: loop.call_soon(objetivo.cancel))
        return resultado

    monkeypatch.setattr(lock_manager, "release_lock", _release_que_cancela_al_llamador)
    llamador = asyncio.create_task(
        liberar_lease_definitiva(lock_manager, "recurso", "dueno", acquired_at=lease.acquired_at)
    )

    with pytest.raises(asyncio.CancelledError):
        await llamador
    assert await lock_manager.get_lock_info("recurso") is None  # el DELETE sí se hizo
