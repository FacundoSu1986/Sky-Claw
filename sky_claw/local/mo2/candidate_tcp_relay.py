"""Relay loopback transparente para provocar una pérdida real de transporte."""

from __future__ import annotations

import asyncio
import contextlib


class TcpRelay:
    def __init__(self, host: str, port: int) -> None:
        if host != "127.0.0.1" or not 0 < port <= 65535:
            raise ValueError("el relay sólo admite loopback IPv4")
        self._upstream = (host, port)
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._blocked = False
        self._pause_new = False
        self._downstream_ready = asyncio.Event()
        self._downstream_ready.set()
        self.forwarded_bytes = 0

    @property
    def port(self) -> int:
        if self._server is None or not self._server.sockets:
            raise RuntimeError("relay no iniciado")
        return int(self._server.sockets[0].getsockname()[1])

    @property
    def pending_connections(self) -> int:
        # Una task terminada sigue registrada hasta que corre su callback de baja, y ``cut`` puede volver antes.
        return sum(not task.done() for task in self._tasks)

    async def start(self) -> None:
        if self._server is not None:
            raise RuntimeError("relay ya iniciado")
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)

    def pause_new_downstream(self) -> None:
        if self._blocked:
            raise RuntimeError("relay cortado")
        self._pause_new = True
        self._downstream_ready.clear()

    def resume_downstream(self) -> None:
        self._pause_new = False
        self._downstream_ready.set()

    async def _pipe(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, gate: asyncio.Event | None = None
    ) -> None:
        while data := await reader.read(65536):
            if gate is not None:
                await gate.wait()
            writer.write(data)
            await writer.drain()
            self.forwarded_bytes += len(data)

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("conexión sin task")
        self._tasks.add(task)
        # La baja va atada al fin de la task y no al ``finally``: ``cut`` puede cancelarla mientras espera a los sockets.
        task.add_done_callback(self._tasks.discard)
        # El bridge ya conectado sigue fluyendo; sólo los nuevos clientes
        # (worker real) esperan antes de recibir la autorización del broker.
        gate = self._downstream_ready if self._pause_new else None
        peers = [writer]
        pipes: list[asyncio.Task[None]] = []
        try:
            self._writers.add(writer)
            if self._blocked:
                return
            upstream, remote = await asyncio.open_connection(*self._upstream)
            peers.append(remote)
            self._writers.add(remote)
            if self._blocked:
                return
            pipes = [
                asyncio.create_task(self._pipe(reader, remote)),
                asyncio.create_task(self._pipe(upstream, writer, gate)),
            ]
            await asyncio.wait(pipes, return_when=asyncio.FIRST_COMPLETED)
        except (ConnectionError, OSError):
            # El corte intencional es pérdida de transporte, no un frame simulado.
            return
        finally:
            # Todo lo que cierra va antes del primer ``await``: una cancelación ya no puede dejar un socket sin cerrar.
            for pipe in pipes:
                pipe.cancel()
            for peer in peers:
                self._writers.discard(peer)
                peer.close()
            await asyncio.gather(*pipes, return_exceptions=True)
            for peer in peers:
                with contextlib.suppress(ConnectionError, OSError):
                    await peer.wait_closed()

    async def cut(self) -> None:
        self._blocked = True
        for writer in tuple(self._writers):
            writer.close()
        for task in tuple(self._tasks):
            task.cancel()
        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
        # Desde Python 3.12 ``wait_closed`` espera a las conexiones vivas: sin cortarlas antes no termina nunca.
        await self.cut()
        if self._server is not None:
            await self._server.wait_closed()
