"""El corte de socket del laboratorio debe ser TCP real y conservar los bytes."""

import asyncio

import pytest
from scripts.validation.joblist_integral.relay import TcpRelay


async def test_relay_transmite_bytes_incluidos_hmac_sin_modificarlos():
    async def echo(reader, writer):
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(echo, "127.0.0.1", 0)
    relay = TcpRelay("127.0.0.1", server.sockets[0].getsockname()[1])
    try:
        await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
        payload = bytes(range(256)) * 512
        writer.write(payload)
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(len(payload)), 2) == payload
        writer.close()
        await writer.wait_closed()
    finally:
        await relay.close()
        server.close()
        await server.wait_closed()
    assert relay.forwarded_bytes >= len(payload) * 2
    assert relay.pending_connections == 0


async def test_cortar_cierra_socket_existente_y_rechaza_reconexion():
    connections = []

    async def handler(reader, writer):
        connections.append(writer)
        try:
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    relay = TcpRelay("127.0.0.1", server.sockets[0].getsockname()[1])
    try:
        await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
        while not connections:
            await asyncio.sleep(0)
        await relay.cut()
        assert await asyncio.wait_for(reader.read(), 2) == b""
        writer.close()
        await writer.wait_closed()
        other, other_writer = await asyncio.open_connection("127.0.0.1", relay.port)
        assert await asyncio.wait_for(other.read(), 2) == b""
        other_writer.close()
        await other_writer.wait_closed()
        assert len(connections) == 1
    finally:
        await relay.close()
        server.close()
        await server.wait_closed()


async def test_cortar_durante_la_limpieza_no_deja_la_conexion_registrada(monkeypatch):
    """La limpieza espera a los sockets: una cancelación en ese punto no puede saltear la baja del registro.

    En Python 3.12 ocurría siempre al cerrar el relay, porque ``Server.wait_closed`` cede el loop justo ahí. Acá se
    fuerza el mismo punto en cualquier versión.
    """
    limpiando = asyncio.Event()

    async def handler(reader, writer):
        await reader.read()
        writer.close()

    async def espera_sin_fin(_writer):
        limpiando.set()
        await asyncio.Event().wait()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    relay = TcpRelay("127.0.0.1", server.sockets[0].getsockname()[1])
    try:
        await relay.start()
        _reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
        with monkeypatch.context() as parche:
            parche.setattr(asyncio.StreamWriter, "wait_closed", espera_sin_fin)
            writer.close()
            await asyncio.wait_for(limpiando.wait(), 2)
            assert relay.pending_connections == 1
            await asyncio.wait_for(relay.cut(), 2)
        assert relay.pending_connections == 0
        await asyncio.sleep(0)  # Dejar correr el callback de baja.
        assert not relay._tasks
    finally:
        await relay.close()
        server.close()
        await server.wait_closed()


async def test_una_conexion_terminada_no_cuenta_como_pendiente():
    """Entre que la task termina y corre su callback de baja sigue registrada, pero ya no hay conexión que esperar.

    En Python 3.12 ``cut`` puede volver sin ceder el loop en ese hueco, así que el contador no puede depender de él.
    """

    async def handler(reader, writer):
        await reader.read()
        writer.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    relay = TcpRelay("127.0.0.1", server.sockets[0].getsockname()[1])
    try:
        await relay.start()
        _reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
        while not relay.pending_connections:
            await asyncio.sleep(0)
        (conexion,) = relay._tasks
        writer.close()
        while not conexion.done():
            await asyncio.sleep(0)
        assert relay.pending_connections == 0
        await relay.cut()
        assert relay.pending_connections == 0
        await asyncio.sleep(0)  # Dejar correr el callback de baja.
        assert not relay._tasks
    finally:
        await relay.close()
        server.close()
        await server.wait_closed()


async def test_cerrar_con_un_cliente_conectado_corta_y_termina():
    """Desde Python 3.12 ``Server.wait_closed`` espera a las conexiones vivas: hay que cortarlas antes, no después."""

    async def handler(reader, writer):
        await reader.read()
        writer.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    relay = TcpRelay("127.0.0.1", server.sockets[0].getsockname()[1])
    writer = None
    try:
        await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
        while not relay.pending_connections:
            await asyncio.sleep(0)
        await asyncio.wait_for(relay.close(), 2)
        assert relay.pending_connections == 0
        assert await asyncio.wait_for(reader.read(), 2) == b""
    finally:
        if writer is not None:
            writer.close()
        server.close()
        await server.wait_closed()


def test_relay_no_permite_upstream_remoto():
    with pytest.raises(ValueError, match="loopback"):
        TcpRelay("example.com", 443)


async def test_barrera_de_nuevas_conexiones_conserva_bridge_y_hello_del_worker():
    received = asyncio.Queue()

    async def echo(reader, writer):
        try:
            while True:
                data = await reader.readexactly(4)
                await received.put(data)
                writer.write(data)
                await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(echo, "127.0.0.1", 0)
    relay = TcpRelay("127.0.0.1", server.sockets[0].getsockname()[1])
    writers = []
    try:
        await relay.start()
        old, old_writer = await asyncio.open_connection("127.0.0.1", relay.port)
        writers.append(old_writer)
        old_writer.write(b"INIT")
        assert await asyncio.wait_for(old.readexactly(4), 2) == b"INIT"
        assert await received.get() == b"INIT"
        relay.pause_new_downstream()
        new, new_writer = await asyncio.open_connection("127.0.0.1", relay.port)
        writers.append(new_writer)
        old_writer.write(b"OLD1")
        assert await asyncio.wait_for(old.readexactly(4), 2) == b"OLD1"
        assert await received.get() == b"OLD1"
        new_writer.write(b"NEW2")
        assert await asyncio.wait_for(received.get(), 2) == b"NEW2"
        reply = asyncio.create_task(new.readexactly(4))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(reply), 0.05)
        relay.resume_downstream()
        assert await asyncio.wait_for(reply, 2) == b"NEW2"
    finally:
        for writer in writers:
            writer.close()
            await writer.wait_closed()
        await relay.close()
        server.close()
        await server.wait_closed()
