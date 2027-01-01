"""Generar el caché de punta a punta con procesos REALES, desde ``GrassCacheService.generate`` hasta el veredicto.

Servicio, runner, perfil clon, broker, bridge, Job y worker son los de producción. Skyrim y su loader son de juguete
(``_skyrim_falso``): el juego hace de NGIO y MO2 copia los mods en ``Data`` en lugar de proyectarlos. Lo que esta prueba
no puede decir —USVFS, SKSE y NGIO verdaderos— lo tiene que decir el rig.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import pathlib
import shutil
import sqlite3
import sys
from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import AsyncMock

import psutil
import pytest

from sky_claw.app.db.load_order_coordination import _CORTE_HABILITADO, _RESERVAS_SQL
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.config import SystemPaths
from sky_claw.local.mo2.grass_profile import GrassProfileManager
from sky_claw.local.mo2.vfs import MO2Controller
from sky_claw.local.mo2.vfs_attestation import read_enabled_mods
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker, vfs_instance_id
from sky_claw.local.tools.grass_cache_runner import GrassCacheConfig, GrassCacheRunner
from sky_claw.local.tools.grass_cache_service import GrassCacheService
from sky_claw.local.tools.grass_preflight import ResultadoPreflightGrass
from tests import _skyrim_falso
from tests._loot_evidencia import simular_loot_vigente
from tests._mo2_de_juguete import OrganizerDeJuguete, crear_broker, mo2_abierto

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Job Objects reales: solo Windows")

_CELDAS = tuple(f"Sovngardex000{x}y000{y}" for x in range(3) for y in range(2))


class _Data:
    """Hace de USVFS para el worker: copia a ``Data`` los mods activos del perfil y después saca lo que puso."""

    def __init__(self, mo2_root: pathlib.Path, data: pathlib.Path) -> None:
        self._mo2_root = mo2_root
        self._data = data
        self._puestos: list[pathlib.Path] = []

    def montar(self, perfil: str) -> None:
        for mod in read_enabled_mods(self._mo2_root / "profiles" / perfil / "modlist.txt"):
            origen = self._mo2_root / "mods" / mod
            for archivo in (a for a in origen.rglob("*") if a.is_file()):
                destino = self._data / archivo.relative_to(origen)
                if not destino.exists():  # el primero de la lista tiene la mayor prioridad
                    destino.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(archivo, destino)
                    self._puestos.append(destino)

    def desmontar(self) -> None:
        for archivo in self._puestos:
            archivo.unlink(missing_ok=True)
        self._puestos.clear()


@dataclasses.dataclass
class _Instalacion:
    servicio: GrassCacheService
    broker: VfsExecutionBroker
    organizer: OrganizerDeJuguete
    juego: pathlib.Path
    grass: pathlib.Path
    estado: pathlib.Path
    eventos: list[tuple[str, dict[str, Any]]]

    async def generar(self, **cambios: Any) -> dict[str, Any]:
        return await self.servicio.generate(
            {
                "worldspaces": ["Sovngarde"],
                "mode": "new",
                "max_runtime_s": 180,
                "max_restarts": 3,
                **cambios,
            }
        )

    def lo_que_quedo_tomado(self) -> tuple[int, int]:
        """(marcas del fence, reservas del load order) que sobreviven a la corrida."""
        with contextlib.closing(sqlite3.connect(self.estado / "load_order" / "locks.db")) as conn:
            reservas = conn.execute("SELECT COUNT(*) FROM load_order_reservation").fetchone()[0]
        return len(list((self.estado / "grass_cache" / "fence").glob("*"))), reservas

    def skyrims_vivos(self) -> list[int]:
        vivos = []
        for proceso in psutil.process_iter(["pid", "exe"]):
            if proceso.info["exe"] and pathlib.Path(proceso.info["exe"]) == self.juego:
                vivos.append(proceso.info["pid"])
        return vivos


@pytest.fixture(scope="module")
def compilados(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    return _skyrim_falso.compilar(tmp_path_factory.mktemp("compilados"))


@pytest.fixture
async def instalacion(
    tmp_path: pathlib.Path, compilados: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[_Instalacion]:
    home, mo2_root, game = tmp_path / "home", tmp_path / "mo2", tmp_path / "game"
    grass = mo2_root / "overwrite" / "Grass"
    origen = mo2_root / "profiles" / "Origen"
    for carpeta in (home, game / "Data", mo2_root / "overwrite", mo2_root / "mods", origen):
        carpeta.mkdir(parents=True)
    for master in ("Skyrim.esm", "Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm"):
        (game / "Data" / master).write_bytes(b"TES4")  # el juego los carga siempre: el worker exige verlos
    (origen / "modlist.txt").write_bytes(b"# header\n")
    (origen / "plugins.txt").write_bytes(b"*Skyrim.esm\n")
    (origen / "loadorder.txt").write_bytes(b"Skyrim.esm\n")
    juego = _skyrim_falso.instalar(compilados, game, vive_ms=300)
    (game / "precache.txt").write_text("\n".join([str(grass), *_CELDAS]), encoding="utf-8")

    # El worker es otro proceso: encuentra el estado por su HOME, el mismo que se declara acá.
    estado = home / ".sky_claw" / "state"
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda _cls: estado))
    autoridad = estado / "load_order"
    autoridad.mkdir(parents=True)
    with contextlib.closing(sqlite3.connect(autoridad / "locks.db")) as conn, conn:
        conn.execute(_RESERVAS_SQL)
    (autoridad / "cutover-v1").write_bytes(_CORTE_HABILITADO)

    validador = PathValidator([tmp_path])
    controlador = MO2Controller(mo2_root, validador)
    perfiles = GrassProfileManager(
        mo2_root,
        validador,
        source_profile="Origen",
        clone_profile="Clon",
        config_mod_name="Config NGIO",
        controller=controlador,
    )
    locks = DistributedLockManager(db_path=estado / "locks.db")
    await locks.initialize()
    broker = crear_broker(estado / "vfs", instance_id=vfs_instance_id(controlador.install_root))
    await broker.start()
    eventos: list[tuple[str, dict[str, Any]]] = []

    def runner_apurado(config: GrassCacheConfig, *args: Any, **kwargs: Any) -> GrassCacheRunner:
        """El runner de producción con las esperas entre muestras acortadas; ninguna decisión cambia."""
        return GrassCacheRunner(
            dataclasses.replace(config, relaunch_delay_s=0.1, poll_interval_s=0.1, spawn_poll_interval_s=0.05),
            *args,
            **kwargs,
        )

    class _Bus:
        async def publish(self, evento: Any) -> None:
            eventos.append((evento.topic, dict(evento.payload)))

    servicio = GrassCacheService(
        lock_manager=locks,
        snapshot_manager=FileSnapshotManager(estado / "snapshots"),
        journal=simular_loot_vigente(AsyncMock(), perfil=origen),
        event_bus=_Bus(),  # type: ignore[arg-type]
        profile_manager=perfiles,
        mo2=controlador,
        game_path=game,
        overwrite_grass_dir=grass,
        vfs_broker=broker,
        runner_factory=runner_apurado,
        preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
    )
    data = _Data(mo2_root, game / "Data")
    try:
        async with mo2_abierto(broker, home, montar=data.montar, desmontar=data.desmontar) as organizer:
            yield _Instalacion(servicio, broker, organizer, juego, grass, estado, eventos)
    finally:
        await broker.close()
        await locks.close()


async def _hasta(condicion: Callable[[], bool], *, segundos: float = 60.0) -> None:
    async with asyncio.timeout(segundos):
        while not condicion():
            await asyncio.sleep(0.05)


async def test_genera_retomando_despues_de_una_caida_del_juego(instalacion: _Instalacion) -> None:
    """El ciclo que hace útil a la herramienta: el juego se cae a mitad, se lo reabre y termina lo que faltaba."""
    # Arrange: se cae después de dos celdas, una sola vez.
    (instalacion.juego.parent / "crash.txt").write_text("2", encoding="utf-8")

    # Act
    resultado = await instalacion.generar()

    # Assert
    detalle = f"{resultado}\n{instalacion.organizer.lo_que_dijo_el_worker()}"
    assert resultado["success"] is True, detalle
    assert resultado["crash_count"] == 1, detalle
    assert sorted(a.stem for a in instalacion.grass.glob("*.cgid")) == sorted(_CELDAS)
    assert resultado["evidencia"]["terminalidad"] == "terminado"
    assert resultado["evidencia"]["cobertura_usvfs"] == "i2_broker_verificada"
    assert resultado["evidencia"]["completitud_de_celdas"] == "no_verificada"
    assert resultado["evidencia"]["terminalidad_integral"] is True
    assert resultado["reserva_load_order_pendiente"] is False
    assert instalacion.skyrims_vivos() == []
    assert not (instalacion.juego.parent / "PrecacheGrass.txt").exists()
    assert instalacion.lo_que_quedo_tomado() == (0, 0)
    assert instalacion.broker.quarantine_reason is None
    # Cada lanzamiento son dos workers: el que sincroniza el perfil y el que abre el juego.
    assert len(instalacion.organizer.procesos) == 4
    assert [nombre for nombre, _ in instalacion.eventos][:: len(instalacion.eventos) - 1] == [
        "pipeline.grass_cache.started",
        "pipeline.grass_cache.completed",
    ]


async def test_cancelar_a_mitad_cierra_el_juego_y_suelta_todo(instalacion: _Instalacion) -> None:
    _skyrim_falso.instalar_plan(instalacion.juego.parent, vive_ms=90_000, codigo=0)
    # Sin lista de celdas el juego no borra el flag: queda abierto «trabajando».
    (instalacion.juego.parent / "precache.txt").unlink()
    tarea = asyncio.create_task(instalacion.generar())
    await _hasta(lambda: bool(instalacion.skyrims_vivos()) or tarea.done())
    assert not tarea.done(), tarea.result()

    tarea.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(tarea, timeout=60)

    assert instalacion.skyrims_vivos() == []
    assert instalacion.lo_que_quedo_tomado() == (0, 0)
    assert instalacion.broker.quarantine_reason is None
    assert not (instalacion.juego.parent / "PrecacheGrass.txt").exists()


async def test_un_loader_roto_no_quema_la_ventana_y_dice_que_paso(instalacion: _Instalacion) -> None:
    (instalacion.juego.parent / "loader.txt").write_text("1", encoding="utf-8")

    resultado = await asyncio.wait_for(instalacion.generar(), timeout=60)

    assert resultado["success"] is False
    assert "el loader de SKSE terminó con código 1" in resultado["message"], resultado
    assert resultado["reserva_load_order_pendiente"] is False
    assert instalacion.lo_que_quedo_tomado() == (0, 0)
