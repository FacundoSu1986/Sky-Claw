"""«Nueva charla»: borrar lo hablado y seguir de cero, desde cualquier superficie (#1271, punto 2).

Cuatro propiedades:

- *el comando lo reconoce el router*, así que toda superficie que llega a ``LLMRouter.chat`` lo tiene sin
  cablear nada: Telegram, ``/api/chat``, la consola y el gateway Node;
- *un turno cuyo mensaje ya no está guardado no guarda nada más*: la respuesta de la charla anterior que
  llega tarde no entra en la nueva;
- *toda escritura del historial pasa por un solo lugar* (``_escribir_historial``), que es el que tiene el
  lock de la conexión y el boundary del lifecycle;
- *lo viejo se borra solo* al abrir la base, sin que una falla de esa limpieza impida arrancar.
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest

from sky_claw.app.agent import router as router_mod
from sky_claw.app.agent.nueva_charla import (
    AVISO_CHARLA_LLENA,
    AVISO_NO_SE_PUDO_BORRAR,
    COMANDO_NUEVA_CHARLA,
    RESPUESTA_NUEVA_CHARLA,
    es_comando_nueva_charla,
)
from sky_claw.app.agent.router import DIAS_DE_HISTORIAL, LLMRouter
from sky_claw.app.agent.token_budget import TokenBudgetConfig, TokenBudgetManager
from sky_claw.app.comms.telegram import TelegramWebhook
from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager
from sky_claw.app.web.app import WebApp

_ROUTER_PY = pathlib.Path(router_mod.__file__)


class _Proveedor:
    """Proveedor de mentira: guarda los mensajes que recibió y corre un gancho en el medio del turno."""

    def __init__(self, gancho: Any = None) -> None:
        self.recibidos: list[list[dict[str, Any]]] = []
        self._gancho = gancho

    async def chat(self, *, messages: list[dict[str, Any]], **_: Any) -> dict[str, Any]:
        self.recibidos.append([dict(m) for m in messages])
        if self._gancho is not None:
            await self._gancho()
        return {"stop_reason": "end_turn", "content": [{"type": "text", "text": f"respuesta {len(self.recibidos)}"}]}


@pytest.fixture(params=["propia", "lifecycle"])
async def abrir(request: pytest.FixtureRequest, tmp_path: pathlib.Path):
    """Fábrica de routers sobre la MISMA base, con conexión propia o a través del lifecycle."""
    abiertos: list[tuple[LLMRouter, DatabaseLifecycleManager | None]] = []
    base = tmp_path / "historial.db"

    async def _abrir(proveedor: Any = None) -> LLMRouter:
        lifecycle = DatabaseLifecycleManager([base]) if request.param == "lifecycle" else None
        router = LLMRouter(
            provider=proveedor if proveedor is not None else _Proveedor(),
            db_path=str(base),
            lifecycle=lifecycle,
            registry_db=str(tmp_path / "registro.db"),
        )
        await router.open()
        abiertos.append((router, lifecycle))
        return router

    _abrir.base = base  # type: ignore[attr-defined]
    yield _abrir
    for router, lifecycle in abiertos:
        await router.close()
        if lifecycle is not None:
            await lifecycle.shutdown_all()


async def _filas(base: pathlib.Path) -> list[tuple[str, str, str]]:
    async with (
        aiosqlite.connect(base) as conn,
        conn.execute("SELECT chat_id, role, content FROM chat_history ORDER BY id") as cur,
    ):
        return [(str(f[0]), str(f[1]), str(f[2])) for f in await cur.fetchall()]


# ── El comando ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "texto", ["/nueva", "  /NUEVA ", "/nueva_charla", "nueva charla", "Nueva  Charla", "/nueva charla"]
)
def test_reconoce_el_comando(texto: str) -> None:
    assert es_comando_nueva_charla(texto)


@pytest.mark.parametrize(
    "texto", ["", "nueva", "/nuevas", "nueva charla sobre SkyUI", "empezá una nueva charla", "/nueva armadura"]
)
def test_una_frase_para_el_agente_no_es_el_comando(texto: str) -> None:
    assert not es_comando_nueva_charla(texto)


async def test_el_comando_borra_solo_esa_charla_y_no_llama_al_modelo(abrir: Any) -> None:
    proveedor = _Proveedor()
    router = await abrir(proveedor)
    await router.chat("instalá SkyUI", MagicMock(), chat_id="a")
    await router.chat("hola", MagicMock(), chat_id="b")

    respuesta = await router.chat(COMANDO_NUEVA_CHARLA, MagicMock(), chat_id="a")

    assert respuesta == RESPUESTA_NUEVA_CHARLA
    assert len(proveedor.recibidos) == 2, "el comando no es una pregunta para el modelo"
    assert {chat for chat, _, _ in await _filas(abrir.base)} == {"b"}


async def test_despues_del_comando_el_modelo_no_ve_lo_anterior(abrir: Any) -> None:
    proveedor = _Proveedor()
    router = await abrir(proveedor)
    await router.chat("instalá SkyUI", MagicMock(), chat_id="a")
    await router.nueva_charla("a")

    await router.chat("hola", MagicMock(), chat_id="a")

    assert [m["content"] for m in proveedor.recibidos[-1]] == ["hola"]


async def test_sin_proveedor_tambien_se_puede_borrar(abrir: Any) -> None:
    router = await abrir()
    await router._save_message("a", "user", "hola")
    router._provider = None

    assert await router.chat(COMANDO_NUEVA_CHARLA, MagicMock(), chat_id="a") == RESPUESTA_NUEVA_CHARLA
    assert await _filas(abrir.base) == []


async def test_si_la_base_no_deja_borrar_lo_dice_y_no_borra_nada(abrir: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    router = await abrir()
    await router._save_message("a", "user", "hola")

    async def _trabada(*_a: Any, **_k: Any) -> int:
        raise aiosqlite.OperationalError("database is locked")

    monkeypatch.setattr(router, "_escribir_historial", _trabada)

    assert await router.chat(COMANDO_NUEVA_CHARLA, MagicMock(), chat_id="a") == AVISO_NO_SE_PUDO_BORRAR
    assert len(await _filas(abrir.base)) == 1


async def test_la_charla_llena_dice_como_empezar_otra_y_funciona(abrir: Any) -> None:
    proveedor = _Proveedor()
    router = await abrir(proveedor)
    presupuesto = router._token_budget
    router._token_budget = TokenBudgetManager(config=TokenBudgetConfig(max_context_tokens=10))
    assert await router.chat("x" * 400, MagicMock(), chat_id="a") == AVISO_CHARLA_LLENA
    assert COMANDO_NUEVA_CHARLA in AVISO_CHARLA_LLENA
    assert "«Nueva charla»" in AVISO_CHARLA_LLENA

    router._token_budget = presupuesto
    await router.chat(COMANDO_NUEVA_CHARLA, MagicMock(), chat_id="a")

    assert await router.chat("hola", MagicMock(), chat_id="a") == "respuesta 1"
    assert [m["content"] for m in proveedor.recibidos[-1]] == ["hola"]


# ── Las superficies ─────────────────────────────────────────────────────────────


async def test_telegram_y_la_api_web_borran_su_propia_charla(abrir: Any) -> None:
    """De punta a punta y con el router real: el comando llega por la misma puerta que un mensaje cualquiera."""
    router = await abrir()
    await router._save_message("123", "user", "desde telegram")
    await router._save_message("web-session", "user", "desde la ventana")

    sender = MagicMock()
    sender.send = AsyncMock()
    telegram = TelegramWebhook(router=router, sender=sender, session=MagicMock(), authorized_user_id=123)
    await telegram.process_update(
        {"update_id": 1, "message": {"text": "/nueva", "chat": {"id": 123}, "from": {"id": 123}}}
    )
    await asyncio.gather(*telegram._tasks)
    sender.send.assert_awaited_once_with(123, RESPUESTA_NUEVA_CHARLA)
    assert [chat for chat, _, _ in await _filas(abrir.base)] == ["web-session"]

    pedido = MagicMock()
    pedido.json = AsyncMock(return_value={"message": "/nueva"})
    respuesta = await WebApp(router=router, session=MagicMock())._handle_chat(pedido)
    assert json.loads(respuesta.text or "") == {"response": RESPUESTA_NUEVA_CHARLA}
    assert await _filas(abrir.base) == []


def test_quienes_llegan_al_chat_estan_enumerados() -> None:
    """Una superficie nueva hereda el comando por ``chat``; acá se decide si además tiene algo que limpiar."""
    paquete = _ROUTER_PY.parents[2]
    llamadores: dict[str, int] = {}
    for ruta in sorted(paquete.rglob("*.py")):
        cantidad = sum(
            isinstance(n, ast.Call) and ast.unparse(n.func).endswith("router.chat")
            for n in ast.walk(ast.parse(ruta.read_text(encoding="utf-8")))
        )
        if cantidad:
            llamadores[ruta.relative_to(paquete).as_posix()] = cantidad
    assert llamadores == {
        "app/comms/frontend_bridge.py": 1,
        "app/comms/telegram.py": 1,
        "app/comms/ws_daemon.py": 1,
        "app/gui/_bootloader.py": 1,
        "app/modes/cli_mode.py": 2,
        "app/web/app.py": 2,
    }


# ── La respuesta que llega tarde ────────────────────────────────────────────────


async def test_la_respuesta_en_curso_no_entra_en_la_charla_nueva(abrir: Any) -> None:
    router: LLMRouter | None = None

    async def _nueva_a_mitad() -> None:
        assert router is not None
        await router.nueva_charla("a")

    router = await abrir(_Proveedor(gancho=_nueva_a_mitad))

    # El turno en curso termina y le contesta al usuario; solo deja de guardarse.
    assert await router.chat("ordená mis mods", MagicMock(), chat_id="a") == "respuesta 1"
    assert await _filas(abrir.base) == []


@pytest.mark.parametrize("espera", ["build_prompt_context", "before_model_callback", "_load_context"])
async def test_un_mensaje_que_se_estaba_preparando_tampoco_entra(
    abrir: Any, monkeypatch: pytest.MonkeyPatch, espera: str
) -> None:
    """La charla nueva llega en cada espera de ``chat`` anterior al modelo, con el mensaje guardado o sin guardar."""
    proveedor = _Proveedor()
    router = await abrir(proveedor)
    router._guardrail = MagicMock(limitar_salida=lambda texto: texto)
    router._guardrail.before_model_callback = AsyncMock(side_effect=lambda texto: texto)
    # SEC-02: router.chat invoca validate_messages_integrity antes del provider.
    router._guardrail.validate_messages_integrity = AsyncMock()
    router._guardrail.after_model_callback = AsyncMock(side_effect=lambda respuesta: respuesta)
    monkeypatch.setattr(router._semantic_router, "route", lambda _: {"intent": "CONSULTA_MODDING"})
    await router._save_message("a", "user", "lo anterior")

    duenio = {
        "build_prompt_context": router._context_manager,
        "before_model_callback": router._guardrail,
    }.get(espera, router)
    original = getattr(duenio, espera)

    async def _con_charla_nueva_antes(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(duenio, espera, original)
        assert await router.chat("/nueva", MagicMock(), chat_id="a") == RESPUESTA_NUEVA_CHARLA
        await router._save_message("a", "user", "ya es la nueva")
        return "" if espera == "build_prompt_context" else await original(*args, **kwargs)

    monkeypatch.setattr(duenio, espera, _con_charla_nueva_antes)

    # Le contesta al usuario por lo que preguntó, sin ver ni tocar la charla nueva.
    # SEC-02: en CONSULTA_MODDING el contexto RAG viaja adjunto al mensaje user (nunca en system_prompt).
    assert await router.chat("qué mod es SkyUI", MagicMock(), chat_id="a") == "respuesta 1"
    assert await _filas(abrir.base) == [("a", "user", "ya es la nueva")]
    enviados = [m["content"] for m in proveedor.recibidos[0]]
    assert len(enviados) == 1
    assert enviados[0].endswith("qué mod es SkyUI")
    assert "lo anterior" not in enviados[0]
    assert "ya es la nueva" not in enviados[0]


@pytest.mark.parametrize("primero", ["el mensaje", "el comando"])
async def test_mensaje_y_comando_esperando_la_base_a_la_vez(abrir: Any, primero: str) -> None:
    """En cualquier orden de llegada al lock, el mensaje de la charla anterior no queda guardado."""
    proveedor = _Proveedor()
    router = await abrir(proveedor)
    await router._save_message("a", "user", "lo anterior")

    textos = ["qué mod es SkyUI", "/nueva"] if primero == "el mensaje" else ["/nueva", "qué mod es SkyUI"]
    async with router._conn_lock:
        turnos = []
        for texto in textos:
            turnos.append(asyncio.create_task(router.chat(texto, MagicMock(), chat_id="a")))
            await asyncio.sleep(0.01)
    respuestas = dict(zip(textos, await asyncio.gather(*turnos), strict=True))

    assert respuestas == {"qué mod es SkyUI": "respuesta 1", "/nueva": RESPUESTA_NUEVA_CHARLA}
    assert [m["content"] for m in proveedor.recibidos[0]][-1] == "qué mod es SkyUI"
    if primero == "el mensaje":
        assert await _filas(abrir.base) == []
    else:  # Se mandó después de pedir la charla nueva: es su primer mensaje.
        assert [rol for _, rol, _ in await _filas(abrir.base)] == ["user", "assistant"]


async def test_el_comando_espera_la_base_mientras_el_mensaje_se_prepara(
    abrir: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El mensaje es anterior al comando pero llega al lock después: el borrado ya no lo alcanzaría."""
    router = await abrir()
    monkeypatch.setattr(router._semantic_router, "route", lambda _: {"intent": "CONSULTA_MODDING"})
    preparado = asyncio.Event()

    async def _preparar(_: str) -> str:
        await preparado.wait()
        return ""

    monkeypatch.setattr(router._context_manager, "build_prompt_context", _preparar)
    async with router._conn_lock:
        mensaje = asyncio.create_task(router.chat("qué mod es SkyUI", MagicMock(), chat_id="a"))
        await asyncio.sleep(0.01)
        comando = asyncio.create_task(router.chat("/nueva", MagicMock(), chat_id="a"))
        await asyncio.sleep(0.01)
        preparado.set()
        await asyncio.sleep(0.01)

    assert await asyncio.gather(mensaje, comando) == ["respuesta 1", RESPUESTA_NUEVA_CHARLA]
    assert await _filas(abrir.base) == []


@pytest.mark.parametrize("primero", ["el mensaje", "el comando"])
async def test_si_el_borrado_falla_el_mensaje_en_camino_sigue_en_la_charla(
    abrir: Any, monkeypatch: pytest.MonkeyPatch, primero: str
) -> None:
    """El aviso dice que la charla anterior sigue como estaba: el mensaje la ve completa y queda guardado."""
    proveedor = _Proveedor()
    router = await abrir(proveedor)
    await router._save_message("a", "user", "lo anterior")
    escribir = router._escribir_historial

    async def _sin_poder_borrar(sql: str, *args: Any, **kwargs: Any) -> int:
        return await escribir(sql.replace("DELETE FROM chat_history", "DELETE FROM no_existe"), *args, **kwargs)

    monkeypatch.setattr(router, "_escribir_historial", _sin_poder_borrar)
    textos = ["qué mod es SkyUI", "/nueva"] if primero == "el mensaje" else ["/nueva", "qué mod es SkyUI"]
    async with router._conn_lock:
        turnos = []
        for texto in textos:
            turnos.append(asyncio.create_task(router.chat(texto, MagicMock(), chat_id="a")))
            await asyncio.sleep(0.01)
    respuestas = dict(zip(textos, await asyncio.gather(*turnos), strict=True))

    assert respuestas == {"qué mod es SkyUI": "respuesta 1", "/nueva": AVISO_NO_SE_PUDO_BORRAR}
    assert [m["content"] for m in proveedor.recibidos[0]] == ["lo anterior", "qué mod es SkyUI"]
    assert [rol for _, rol, _ in await _filas(abrir.base)] == ["user", "user", "assistant"]


async def test_un_turno_vigente_guarda_todo(abrir: Any) -> None:
    router = await abrir()
    await router.chat("hola", MagicMock(), chat_id="a")
    esperado = json.dumps([{"type": "text", "text": "respuesta 1"}])
    assert await _filas(abrir.base) == [("a", "user", "hola"), ("a", "assistant", esperado)]


def test_en_chat_todo_guardado_menos_el_primero_nombra_su_turno() -> None:
    """Enumera: un ``_save_message`` nuevo dentro de ``chat`` sin ``turno=`` rompe acá."""
    chat = next(
        n
        for n in ast.walk(ast.parse(_ROUTER_PY.read_text(encoding="utf-8")))
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "chat"
    )
    guardados = sorted(
        (
            n
            for n in ast.walk(chat)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "_save_message"
        ),
        key=lambda n: n.lineno,
    )
    con_turno = [any(kw.arg == "turno" for kw in n.keywords) for n in guardados]
    assert con_turno == [False] + [True] * (len(guardados) - 1)
    assert len(guardados) == 6


def test_toda_escritura_del_historial_pasa_por_un_solo_lugar() -> None:
    """Enumera: quién escribe en ``chat_history`` (INSERT/DELETE/UPDATE) y a través de qué."""
    arbol = ast.parse(_ROUTER_PY.read_text(encoding="utf-8"))
    clase = next(n for n in ast.walk(arbol) if isinstance(n, ast.ClassDef) and n.name == "LLMRouter")
    escritores = {
        metodo.name
        for metodo in clase.body
        if isinstance(metodo, ast.AsyncFunctionDef)
        and any(
            isinstance(c, ast.Constant)
            and isinstance(c.value, str)
            and c.value.startswith(("INSERT INTO chat_history", "DELETE FROM chat_history", "UPDATE chat_history"))
            for c in ast.walk(metodo)
        )
    }
    assert escritores == {"_save_message", "nueva_charla", "_borrar_historial_vencido"}
    for metodo in clase.body:
        if isinstance(metodo, ast.AsyncFunctionDef) and metodo.name in escritores:
            llamadas = {
                n.func.attr for n in ast.walk(metodo) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            }
            assert "_escribir_historial" in llamadas, metodo.name
            assert not llamadas & {"execute", "executescript", "executemany", "commit"}, metodo.name


# ── Lo viejo se borra solo ──────────────────────────────────────────────────────


async def test_al_abrir_se_borra_lo_vencido_y_queda_lo_reciente(abrir: Any) -> None:
    router = await abrir()
    await router._save_message("a", "user", "viejo")
    await router._save_message("a", "user", "reciente")
    dia = 24 * 3600
    async with aiosqlite.connect(abrir.base) as conn:
        ahora = time.time()
        await conn.execute(
            "UPDATE chat_history SET timestamp = ? WHERE content = 'viejo'", (ahora - (DIAS_DE_HISTORIAL + 1) * dia,)
        )
        await conn.execute(
            "UPDATE chat_history SET timestamp = ? WHERE content = 'reciente'",
            (ahora - (DIAS_DE_HISTORIAL - 1) * dia,),
        )
        await conn.commit()

    await abrir()

    assert [contenido for _, _, contenido in await _filas(abrir.base)] == ["reciente"]


async def test_si_la_limpieza_falla_el_chat_arranca_igual(abrir: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _rota(*_a: Any, **_k: Any) -> int:
        raise aiosqlite.OperationalError("database is locked")

    with monkeypatch.context() as parche:
        parche.setattr(LLMRouter, "_escribir_historial", _rota)
        router = await abrir()

    assert await router.chat("hola", MagicMock(), chat_id="a") == "respuesta 1"
