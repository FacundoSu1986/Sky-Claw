"""NGIO de punta a punta con procesos REALES: broker, bridge, Job, worker, loader y un Skyrim de juguete.

Es la condición que dejó escrita #1246 para volver a lanzar NGIO, salvo por el juego: que el broker acredite quién es
Skyrim y cómo terminó aunque el loader ya no exista. Lo que falta acá (USVFS, SKSE y NGIO verdaderos) lo cubre el rig.
"""

from __future__ import annotations

import asyncio
import pathlib
import sys
import time

import psutil
import pytest

from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker
from sky_claw.local.mo2.vfs_manifest import VfsWorkerManifest
from sky_claw.local.mo2.vfs_session import VfsProcessSession
from tests import _skyrim_falso
from tests._mo2_de_juguete import crear_broker, mo2_abierto
from tests.test_vfs_fence_de_supervision import _manifiesto

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Job Objects reales: solo Windows")


@pytest.fixture(scope="module")
def compilados(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    return _skyrim_falso.compilar(tmp_path_factory.mktemp("compilados"))


async def _abrir(broker: VfsExecutionBroker, manifiesto: VfsWorkerManifest) -> VfsProcessSession:
    return await asyncio.wait_for(
        broker.open_session(
            manifiesto.job,
            challenge=manifiesto.challenge,
            mo2_root=manifiesto.mo2_root,
            virtual_data_dir=manifiesto.virtual_data_dir,
        ),
        timeout=60,
    )


def _skyrims_de(juego: pathlib.Path) -> list[int]:
    """Los procesos vivos de ESE ejecutable. Mirar por ruta alcanza: la carpeta es exclusiva del test."""
    vivos = []
    for proceso in psutil.process_iter(["pid", "exe"]):
        if proceso.info["exe"] and pathlib.Path(proceso.info["exe"]) == juego:
            vivos.append(proceso.info["pid"])
    return vivos


@pytest.mark.parametrize(
    ("codigo", "esperado"), [(0, 0), (-1073741819, 0xC0000005)], ids=["cierre_normal", "violacion_de_acceso"]
)
async def test_la_sesion_acredita_a_skyrim_y_su_salida_aunque_el_loader_ya_termino(
    tmp_path: pathlib.Path, compilados: pathlib.Path, codigo: int, esperado: int
) -> None:
    # Arrange
    manifiesto = _manifiesto(tmp_path, tool_id="ngio", timeout_seconds=60)
    juego = _skyrim_falso.instalar(compilados, manifiesto.virtual_data_dir.parent, vive_ms=2_500, codigo=codigo)
    broker = crear_broker(tmp_path / "state")
    await broker.start()
    try:
        async with mo2_abierto(broker, tmp_path / "home") as organizer:
            # Act
            sesion = await _abrir(broker, manifiesto)
            # Assert: la identidad que recibe el daemon es la del juego vivo, con el create_time que usa el fence.
            proceso = psutil.Process(sesion.pid)
            assert pathlib.Path(proceso.exe()) == juego
            assert sesion.create_time == proceso.create_time()
            assert proceso.parent() is None or proceso.parent().name() != "skse64_loader.exe"  # type: ignore[union-attr]
            resultado = await asyncio.wait_for(sesion.result(), timeout=60)
            assert resultado.exit_code == esperado, organizer.lo_que_dijo_el_worker()
            assert resultado.success is (codigo == 0)
            assert sesion.returncode == esperado
            assert sesion.confirmed_terminal is True
            assert broker.quarantine_reason is None
        assert _skyrims_de(juego) == []
    finally:
        await broker.close()


async def test_cancelar_la_sesion_cierra_a_skyrim_y_lo_acredita(
    tmp_path: pathlib.Path, compilados: pathlib.Path
) -> None:
    """Skyrim quedó sin padre y el worker no lo termina: tiene que cerrarlo el Job, y la sesión confirmarlo."""
    manifiesto = _manifiesto(tmp_path, tool_id="ngio", timeout_seconds=90)
    juego = _skyrim_falso.instalar(compilados, manifiesto.virtual_data_dir.parent, vive_ms=80_000)
    broker = crear_broker(tmp_path / "state")
    await broker.start()
    try:
        async with mo2_abierto(broker, tmp_path / "home"):
            sesion = await _abrir(broker, manifiesto)
            assert _skyrims_de(juego) == [sesion.pid]
            inicio = time.monotonic()
            await asyncio.wait_for(sesion.cancel(), timeout=40)
            assert _skyrims_de(juego) == [], "cancelar no puede dejar el juego abierto"
            assert sesion.confirmed_terminal is True
            assert broker.quarantine_reason is None
            assert time.monotonic() - inicio < 15
    finally:
        await broker.close()


async def test_un_loader_que_falla_se_informa_y_no_deja_la_instancia_en_cuarentena(
    tmp_path: pathlib.Path, compilados: pathlib.Path
) -> None:
    manifiesto = _manifiesto(tmp_path, tool_id="ngio", timeout_seconds=60)
    raiz = manifiesto.virtual_data_dir.parent
    juego = _skyrim_falso.instalar(compilados, raiz)
    (raiz / "loader.txt").write_text("1", encoding="utf-8")
    broker = crear_broker(tmp_path / "state")
    await broker.start()
    try:
        async with mo2_abierto(broker, tmp_path / "home"):
            with pytest.raises(Exception, match="loader de SKSE terminó con código 1"):
                await _abrir(broker, manifiesto)
            assert _skyrims_de(juego) == []
            assert broker.quarantine_reason is None
    finally:
        await broker.close()
