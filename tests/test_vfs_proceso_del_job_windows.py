"""Reconocer a Skyrim dentro del Job, con procesos y Job REALES: lo que sólo contesta el sistema operativo.

El «worker» es un proceso hijo que el test mete en un ``Win32JobObject`` (el del bridge); desde ahí lanza un loader
que crea ``SkyrimSE.exe`` y termina, como SKSE. ``test_vfs_proceso_del_job.py`` cubre las decisiones con una API falsa.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from typing import Any

import psutil
import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import Win32JobObject
from sky_claw.local.mo2.vfs_job_identity import generar_nombre_de_job
from tests import _skyrim_falso

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Job Objects reales: solo Windows")

_PYTHON = getattr(sys, "_base_executable", sys.executable)
_ENTORNO = {
    **os.environ,
    "PYTHONUNBUFFERED": "1",
    "PYTHONPATH": os.pathsep.join([str(pathlib.Path(__file__).resolve().parents[1]), *(p for p in sys.path if p)]),
}

#: El worker de mentira. ``go`` aparece cuando el test ya lo asignó al Job; cada línea que imprime es un hito.
_WORKER = r"""
import json, pathlib, subprocess, sys, time
import psutil
from sky_claw.local.mo2.vfs_job_identity import verificar_identidad_del_job
from sky_claw.local.mo2.vfs_proceso_del_job import ProcesoVigilado

nombre, go, juego = sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])

def decir(hito, **datos):
    print(json.dumps({"hito": hito, **datos}), flush=True)

decir("listo")
while not go.exists():
    time.sleep(0.02)
vigia = ProcesoVigilado(verificar_identidad_del_job(nombre), juego)
previa = vigia.buscar()
decir("previa", encontrado=previa.encontrado, completa=previa.completa)
loader = subprocess.Popen([str(juego.with_name("skse64_loader.exe"))], cwd=str(juego.parent), creationflags=0x08000000)
fotos = 0
limite = time.monotonic() + 30
while time.monotonic() < limite:
    foto = vigia.buscar()
    fotos += 1
    if foto.encontrado:
        break
    time.sleep(0.01)
decir(
    "reconocido",
    encontrado=foto.encontrado,
    pid=vigia.pid,
    create_time=vigia.create_time,
    psutil=psutil.Process(vigia.pid).create_time(),
    loader=loader.wait(timeout=30),
)
while (codigo := vigia.esperar_salida(0.2)) is None:
    pass
vigia.cerrar()
decir("salida", codigo=codigo)
"""


class _Worker:
    def __init__(self, tmp_path: pathlib.Path, nombre: str, juego: pathlib.Path) -> None:
        self._go = tmp_path / "go"
        self._hitos: list[dict[str, Any]] = []
        self._cambio = threading.Condition()
        self.proceso = subprocess.Popen(  # noqa: S603 - argv fijo del test
            [_PYTHON, "-c", _WORKER, nombre, str(self._go), str(juego)],
            env=_ENTORNO,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self._hilo = threading.Thread(target=self._leer, daemon=True)
        self._hilo.start()

    def _leer(self) -> None:
        assert self.proceso.stdout is not None
        for linea in self.proceso.stdout:
            with self._cambio:
                try:
                    self._hitos.append(json.loads(linea))
                except json.JSONDecodeError:
                    self._hitos.append({"hito": "texto", "linea": linea})
                self._cambio.notify_all()

    def soltar(self) -> None:
        self._go.write_text("go", encoding="utf-8")

    def esperar(self, hito: str, *, segundos: float = 60.0) -> dict[str, Any]:
        limite = time.monotonic() + segundos
        with self._cambio:
            while True:
                for visto in self._hitos:
                    if visto["hito"] == hito:
                        return visto
                if time.monotonic() >= limite or (self.proceso.poll() is not None and not self._hilo.is_alive()):
                    raise AssertionError(f"no llegó {hito!r}: {self._hitos}")
                self._cambio.wait(timeout=0.2)

    def cerrar(self) -> None:
        if self.proceso.poll() is None:
            self.proceso.kill()
        self.proceso.wait(timeout=10)
        self._hilo.join(timeout=10)
        if self.proceso.stdout is not None:
            self.proceso.stdout.close()


@pytest.fixture(scope="module")
def compilados(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    return _skyrim_falso.compilar(tmp_path_factory.mktemp("compilados"))


@pytest.fixture
def workers() -> Iterator[list[_Worker]]:
    creados: list[_Worker] = []
    yield creados
    for worker in creados:
        worker.cerrar()


def _lanzar(workers: list[_Worker], tmp_path: pathlib.Path, job: Win32JobObject, nombre: str, juego: pathlib.Path):  # noqa: ANN202
    worker = _Worker(tmp_path, nombre, juego)
    workers.append(worker)
    worker.esperar("listo")
    job.assign(int(worker.proceso._handle))  # type: ignore[attr-defined]
    worker.soltar()
    return worker


@pytest.mark.parametrize(
    ("codigo", "esperado"), [(0, 0), (7, 7), (-1073741819, 0xC0000005)], ids=["cero", "siete", "violacion_de_acceso"]
)
def test_reconoce_al_juego_que_dejo_el_loader_y_lee_su_codigo_real(
    tmp_path: pathlib.Path, compilados: pathlib.Path, workers: list[_Worker], codigo: int, esperado: int
) -> None:
    # Arrange
    juego = _skyrim_falso.instalar(compilados, tmp_path / "juego", codigo=codigo)
    nombre = generar_nombre_de_job()
    job = Win32JobObject(nombre)
    try:
        # Act
        worker = _lanzar(workers, tmp_path, job, nombre, juego)
        # Assert
        assert worker.esperar("previa") == {"hito": "previa", "encontrado": False, "completa": True}
        reconocido = worker.esperar("reconocido")
        assert reconocido["encontrado"] is True
        assert reconocido["loader"] == 0
        # El fence compara la hora de creación por IGUALDAD contra ``psutil``: tiene que dar el mismo ``float``.
        assert reconocido["create_time"] == reconocido["psutil"]
        assert worker.esperar("salida")["codigo"] == esperado
    finally:
        job.close()


def test_el_skyrim_del_usuario_fuera_del_job_no_se_confunde_con_el_del_ritual(
    tmp_path: pathlib.Path, compilados: pathlib.Path, workers: list[_Worker]
) -> None:
    """Mismo ejecutable, misma ruta y ya abierto: lo único que los distingue es a qué Job pertenecen."""
    juego = _skyrim_falso.instalar(compilados, tmp_path / "juego", vive_ms=60_000)
    sin_leer = juego.with_name("sin_leer.txt")
    sin_leer.touch()
    del_usuario = subprocess.Popen([str(juego)], cwd=juego.parent, creationflags=0x08000000)  # noqa: S603
    nombre = generar_nombre_de_job()
    job = Win32JobObject(nombre)
    try:
        limite = time.monotonic() + 30
        while sin_leer.exists():  # recién con su plan leído se puede reescribir para el del ritual
            assert del_usuario.poll() is None and time.monotonic() < limite, "el juego no llegó a leer su plan"
            time.sleep(0.02)
        assert del_usuario.poll() is None, "el Skyrim del usuario tiene que seguir abierto durante toda la prueba"
        _skyrim_falso.instalar_plan(juego.parent, vive_ms=500, codigo=3)
        worker = _lanzar(workers, tmp_path, job, nombre, juego)

        assert worker.esperar("previa")["encontrado"] is False
        assert worker.esperar("reconocido")["pid"] != del_usuario.pid
        assert worker.esperar("salida")["codigo"] == 3
        assert del_usuario.poll() is None, "la salida que se informó no es la del Skyrim del usuario"
    finally:
        job.close()
        del_usuario.kill()
        del_usuario.wait(timeout=10)


def test_vigilar_al_juego_no_impide_que_cerrar_el_job_termine_todo_el_arbol(
    tmp_path: pathlib.Path, compilados: pathlib.Path, workers: list[_Worker]
) -> None:
    """``KILL_ON_JOB_CLOSE`` dispara al cerrarse el ÚLTIMO handle: si el vigía reteniera el suyo, Skyrim quedaría vivo."""
    juego = _skyrim_falso.instalar(compilados, tmp_path / "juego", vive_ms=60_000)
    nombre = generar_nombre_de_job()
    job = Win32JobObject(nombre)
    cerrado = False
    try:
        worker = _lanzar(workers, tmp_path, job, nombre, juego)
        skyrim = psutil.Process(worker.esperar("reconocido")["pid"])
        # Act: el worker sigue vivo, con el proceso reconocido y su handle abierto.
        job.close()
        cerrado = True
        # Assert
        assert worker.proceso.wait(timeout=10) is not None
        skyrim.wait(timeout=10)
        assert not skyrim.is_running()
    finally:
        if not cerrado:
            job.close()
