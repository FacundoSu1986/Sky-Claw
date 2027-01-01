"""Un MO2 mínimo que abre el worker REAL: broker, controlador del bridge, Job y worker son los de producción.

Lo único que no es real es USVFS: en vez de proyectar los mods, ``montar`` los copia a ``Data`` justo antes de lanzar y
los saca cuando terminó todo el árbol. Alcanza para que la attestation del worker vea lo que vería con MO2, y para lo
que se prueba acá: quién crea los procesos, a qué Job pertenecen y quién los termina.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import pathlib
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from typing import Any

from sky_claw.local.mo2.bridge_bundle import digest_del_bundle_del_producto
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import (
    BridgeCommandError,
    BridgeLaunchController,
    HandleAssignLauncher,
    bridge_error_event_for_command,
    close_process_handle,
)
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker
from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION
from sky_claw.local.mo2.vfs_ipc import read_authenticated_message, write_authenticated_message

_REPO = pathlib.Path(__file__).resolve().parents[1]


class OrganizerDeJuguete:
    """``startApplication`` y ``refresh`` como los de MO2 stock: el proceso nace suelto y se devuelve su HANDLE."""

    def __init__(self, home: pathlib.Path, *, montar: Callable[[str], None], desmontar: Callable[[], None]) -> None:
        self._montar = montar
        self._desmontar = desmontar
        self._entorno = {
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "PYTHONPATH": os.pathsep.join([str(_REPO), *(p for p in sys.path if p)]),
        }
        self.salidas = home.parent / "worker"
        self.salidas.mkdir(parents=True, exist_ok=True)
        self.procesos: list[subprocess.Popen[bytes]] = []
        self.refrescos: list[bool] = []

    def refresh(self, guardar: bool) -> None:
        self.refrescos.append(guardar)

    def startApplication(  # noqa: N802 - API de MO2
        self, ejecutable: str, argumentos: list[str], _cwd: str = "", perfil: str = "", *_resto: object
    ) -> int:
        import _winapi

        self._montar(perfil)
        with (self.salidas / f"{len(self.procesos)}.txt").open("wb") as salida:
            # MO2 no cita: junta el binario y los fragmentos con espacios (``spawn.cpp``). Acá se hace lo mismo.
            proceso = subprocess.Popen(  # noqa: S603 - comando armado por el bridge de producción
                f'"{ejecutable}" ' + " ".join(argumentos),
                cwd=_REPO,
                env=self._entorno,
                stdin=subprocess.DEVNULL,
                stdout=salida,
                stderr=subprocess.STDOUT,
            )
        self.procesos.append(proceso)
        yo = _winapi.GetCurrentProcess()
        # Duplicado del original: el bridge es dueño del suyo y lo cierra; el arnés conserva el propio.
        return _winapi.DuplicateHandle(yo, int(proceso._handle), yo, 0, False, _winapi.DUPLICATE_SAME_ACCESS)  # type: ignore[attr-defined]

    def esperar_worker(self, handle: int) -> tuple[bool, int]:
        try:
            return True, int(self.procesos[-1].wait())
        finally:
            self._desmontar()

    def lo_que_dijo_el_worker(self) -> str:
        return "\n".join(
            f"[{ruta.name}] {ruta.read_text(encoding='utf-8', errors='replace')}"
            for ruta in sorted(self.salidas.glob("*.txt"))
        )

    def limpiar(self) -> None:
        for proceso in self.procesos:
            if proceso.poll() is None:
                proceso.kill()
                proceso.wait(timeout=10)


def crear_broker(state_dir: pathlib.Path, *, instance_id: str = "portable-main") -> VfsExecutionBroker:
    """El broker de producción con los plazos de cierre acortados: un fallo no debe esperar medio minuto."""
    return VfsExecutionBroker(
        instance_id=instance_id,
        state_dir=state_dir,
        descriptor_hardener=lambda _ruta: None,
        fence_grace_seconds=1.0,
        connected_worker_exit_deadline_seconds=15.0,
    )


@contextlib.asynccontextmanager
async def mo2_abierto(
    broker: VfsExecutionBroker,
    home: pathlib.Path,
    *,
    montar: Callable[[str], None] = lambda _perfil: None,
    desmontar: Callable[[], None] = lambda: None,
) -> AsyncIterator[OrganizerDeJuguete]:
    """Conecta al broker (ya iniciado) un bridge con el controlador de producción y lo cierra con todo drenado."""
    home.mkdir(parents=True, exist_ok=True)
    descriptor = json.loads(broker.descriptor_path.read_text(encoding="utf-8"))
    secreto = base64.urlsafe_b64decode(descriptor["token"])
    organizer = OrganizerDeJuguete(home, montar=montar, desmontar=desmontar)
    lanzador = HandleAssignLauncher()
    bucle = asyncio.get_running_loop()
    cola: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    controlador = BridgeLaunchController(
        organizer=organizer,  # type: ignore[arg-type]
        worker_executable=pathlib.Path(getattr(sys, "_base_executable", sys.executable)),
        worker_prefix=("-m", "sky_claw.local.mo2.vfs_worker"),
        descriptor_path=broker.descriptor_path,
        jobs_root=broker._jobs_dir,
        send_event=lambda evento: bucle.call_soon_threadsafe(cola.put_nowait, dict(evento)),
        process_waiter=organizer.esperar_worker,
        process_handle_closer=close_process_handle,
        native_launcher=lanzador,
        # Este ``startApplication`` no pide CREATE_BREAKAWAY_FROM_JOB: el preflight real se prueba aparte.
        breakaway_checker=lambda: None,
    )
    lector, escritor = await asyncio.open_connection(descriptor["host"], descriptor["port"])
    await write_authenticated_message(
        escritor,
        {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "hello",
            "role": "bridge",
            "instance_id": descriptor["instance_id"],
            "session_id": descriptor["session_id"],
            "bundle_digest": digest_del_bundle_del_producto(),
            "launch_provider": lanzador.containment,
        },
        secreto,
    )
    await read_authenticated_message(lector, secreto)
    await broker.wait_until_ready(timeout=5)

    async def emisor() -> None:
        while True:
            evento = await cola.get()
            try:
                await write_authenticated_message(escritor, evento, secreto)
            finally:
                cola.task_done()

    async def receptor() -> None:
        while True:
            mensaje = await read_authenticated_message(lector, secreto)
            if mensaje.get("type") == "launch_worker":
                try:
                    await asyncio.to_thread(controlador.launch, mensaje)
                except BridgeCommandError as exc:
                    await cola.put(bridge_error_event_for_command(mensaje, exc))
            elif mensaje.get("type") == "cancel":
                await asyncio.to_thread(controlador.cancel, mensaje)

    tareas = [asyncio.create_task(emisor()), asyncio.create_task(receptor())]
    try:
        yield organizer
    finally:
        with contextlib.suppress(Exception):
            controlador.stop()
        drenado = await asyncio.to_thread(controlador.wait_for_monitors, timeout=20)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(cola.join(), timeout=3)
        for tarea in tareas:
            tarea.cancel()
        await asyncio.gather(*tareas, return_exceptions=True)
        escritor.close()
        with contextlib.suppress(Exception):
            await escritor.wait_closed()
        organizer.limpiar()
        assert drenado, "el loop no puede cerrarse mientras el bridge todavía publica eventos"
