"""El gateway de red no pone credenciales de una URL en sus errores ni en el registro.

Prueba real del 2026-12-24: un timeout contra Telegram dejó el token del bot en ``sky_claw.log`` y ``crash.log``.
El filtro del registro es la segunda barrera; el texto de la excepción viaja también a la GUI, al chat y a las bases.
"""

from __future__ import annotations

import ast
import inspect
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.security import network_gateway
from sky_claw.app.security.network_gateway import (
    EgressViolationError,
    NetworkGateway,
    NetworkGatewayTimeoutError,
    url_sin_secretos,
)

_TOKEN = "".join(("123456789", ":", "AAH-", "x" * 31))
_URL_BOT = f"https://api.telegram.org/bot{_TOKEN}/getUpdates"


@pytest.mark.parametrize(
    ("url", "esperado"),
    [
        (_URL_BOT, "https://api.telegram.org/bot[REDACTED]/getUpdates"),
        (f"https://api.telegram.org/file/bot{_TOKEN}/a.txt", "https://api.telegram.org/file/bot[REDACTED]/a.txt"),
        ("https://x.nexusmods.com/a.7z?md5=firma&expires=1#f", "https://x.nexusmods.com/a.7z?[REDACTED]"),
        ("https://usuario:clave@ejemplo.com/a", "https://[REDACTED]@ejemplo.com/a"),
        ("https://github.com/a/b", "https://github.com/a/b"),
    ],
)
def test_url_sin_secretos(url: str, esperado: str) -> None:
    assert url_sin_secretos(url) == esperado


async def test_el_timeout_no_publica_el_token(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    gateway = NetworkGateway()
    monkeypatch.setattr(gateway, "authorize", AsyncMock())
    sesion = MagicMock()
    sesion.request = AsyncMock(side_effect=TimeoutError())

    with caplog.at_level(logging.DEBUG), pytest.raises(NetworkGatewayTimeoutError) as error:
        await gateway.request("GET", _URL_BOT, sesion)

    esperado = "La petición a https://api.telegram.org/bot[REDACTED]/getUpdates excedió el tiempo límite."
    assert str(error.value) == esperado
    assert _TOKEN not in caplog.text


async def test_un_rechazo_no_publica_el_token() -> None:
    gateway = NetworkGateway()
    with pytest.raises(EgressViolationError, match="control characters") as por_espacio:
        await gateway.authorize("GET", _URL_BOT + "/a b")
    with pytest.raises(EgressViolationError, match="Insecure scheme") as por_esquema:
        gateway._check_scheme_allowed(network_gateway.urlparse(_URL_BOT.replace("https", "http")))
    with pytest.raises(EgressViolationError, match="Telegram path") as por_ruta:
        gateway._check_telegram_path("api.telegram.org", f"/file/bot{_TOKEN}/a.txt")
    for error in (por_espacio, por_esquema, por_ruta):
        assert _TOKEN not in str(error.value)


def test_todo_mensaje_del_gateway_pasa_las_urls_por_el_filtro() -> None:
    """Ancla: recorre todos los ``raise`` y ``logger.*`` del módulo; uno nuevo con la URL cruda rompe acá."""
    crudas = {"url", "current_url", "redirect_url", "hop_url", "stripped", "path"}
    arbol = ast.parse(inspect.getsource(network_gateway))

    def fugas(nodo: ast.AST) -> list[str]:
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "url_sin_secretos":
            return []
        if isinstance(nodo, ast.Name) and nodo.id in crudas:
            return [f"{nodo.id}:{nodo.lineno}"]
        if isinstance(nodo, ast.Attribute) and nodo.attr in {"geturl", "path", "query", "netloc"}:
            return [f"{nodo.attr}:{nodo.lineno}"]
        return [fuga for hijo in ast.iter_child_nodes(nodo) for fuga in fugas(hijo)]

    mensajes = [n.exc for n in ast.walk(arbol) if isinstance(n, ast.Raise) and n.exc is not None]
    mensajes += [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "logger"
    ]
    assert len(mensajes) > 10
    assert [fuga for mensaje in mensajes for fuga in fugas(mensaje)] == []
