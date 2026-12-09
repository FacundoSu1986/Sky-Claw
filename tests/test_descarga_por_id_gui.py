"""PR-10 (rig MVP 2026-12-07, P6b): pedir una descarga de Nexus por id desde la GUI.

La propiedad: *la GUI y el agente descargan por la MISMA puerta*. ``AppContext.descargar_mod_por_id`` llama a
``AsyncToolRegistry.execute("download_mod", ...)``, así que hereda la validación de parámetros, la lista de tools
permitidas de la sesión y la aprobación HITL obligatoria de ``nexus_tools.download_mod``. Ninguna pieza de la GUI llega al
descargador ni a la cola de descargas por su cuenta (ancla AST).
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from sky_claw.app.gui.controllers.ritual_runner import (
    STORE_KEY_DESCARGA_POR_ID_EN_CURSO,
    STORE_KEY_RITUAL_FEEDBACK,
    ritual_tab_id,
    run_descarga_por_id,
)
from sky_claw.app.gui.state.reactive_store import ReactiveStore
from sky_claw.app_context import AppContext

RAIZ = Path(__file__).resolve().parents[1]
GUI = RAIZ / "sky_claw" / "app" / "gui"


class _Registry:
    def __init__(self, respuesta: Any = None, error: BaseException | None = None) -> None:
        self.llamadas: list[tuple[str, dict[str, Any]]] = []
        self._respuesta = (
            respuesta if respuesta is not None else json.dumps({"status": "enqueued", "file_name": "a.7z"})
        )
        self._error = error

    async def execute(self, name: str, arguments: dict[str, Any]) -> str:
        self.llamadas.append((name, dict(arguments)))
        if self._error is not None:
            raise self._error
        return self._respuesta


def _ctx(registry: Any) -> AppContext:
    ctx = AppContext.__new__(AppContext)
    ctx.tool_registry = registry
    return ctx


# ── AppContext: la misma puerta que el agente ────────────────────────────────


async def test_el_contexto_descarga_por_la_tool_download_mod_del_registry() -> None:
    registry = _Registry()
    resultado = await _ctx(registry).descargar_mod_por_id(1234, 99)
    assert registry.llamadas == [("download_mod", {"nexus_id": 1234, "file_id": 99})]
    assert resultado["status"] == "enqueued"


async def test_sin_file_id_no_lo_manda() -> None:
    registry = _Registry()
    await _ctx(registry).descargar_mod_por_id(1234, None)
    assert registry.llamadas == [("download_mod", {"nexus_id": 1234})]


async def test_sin_registry_falla_cerrado() -> None:
    resultado = await _ctx(None).descargar_mod_por_id(1234, None)
    assert resultado["success"] is False
    assert "agente" in resultado["message"]


@pytest.mark.parametrize("error", [PermissionError("no permitida"), ValueError("id inválido")])
async def test_un_rechazo_del_registry_vuelve_como_error_sin_lanzar(error: BaseException) -> None:
    resultado = await _ctx(_Registry(error=error)).descargar_mod_por_id(1234, None)
    assert resultado["success"] is False
    assert str(error) in resultado["message"]


# ── Lanzador de la GUI ───────────────────────────────────────────────────────


class _CtxEspia:
    def __init__(self, respuesta: dict[str, Any]) -> None:
        self.llamadas: list[tuple[int, int | None]] = []
        self.pestanas: list[str | None] = []
        self._respuesta = respuesta

    async def descargar_mod_por_id(self, nexus_id: int, file_id: int | None) -> dict[str, Any]:
        self.llamadas.append((nexus_id, file_id))
        self.pestanas.append(ritual_tab_id())
        return self._respuesta


@pytest.mark.parametrize(
    ("texto_id", "texto_archivo", "esperado"),
    [
        ("1234", "", (1234, None)),
        (" 1234 ", "  ", (1234, None)),
        ("https://www.nexusmods.com/skyrimspecialedition/mods/1234?tab=files", "567", (1234, 567)),
        ("nexusmods.com/skyrimspecialedition/mods/1234", "", (1234, None)),
        ("https://www.nexusmods.com/skyrimspecialedition/mods/1234/", "", (1234, None)),
    ],
)
async def test_el_lanzador_acepta_id_o_enlace_y_archivo_opcional(
    texto_id: str, texto_archivo: str, esperado: tuple[int, int | None]
) -> None:
    ctx = _CtxEspia({"status": "enqueued", "file_name": "a.7z"})
    store = ReactiveStore()
    await run_descarga_por_id(texto_id, texto_archivo, app_context=ctx, store=store, tab_id="tab-A")
    assert ctx.llamadas == [esperado]
    assert ctx.pestanas == ["tab-A"], "la aprobación tiene que quedar a nombre de la pestaña que la pidió"
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "positive"


@pytest.mark.parametrize(
    ("texto_id", "texto_archivo"),
    [
        ("", ""),
        ("abc", ""),
        ("0", ""),
        ("-3", ""),
        ("https://www.nexusmods.com/fallout4/mods/12", ""),
        ("12", "x1"),
        # Review #1141: el host tiene que ser Nexus; un enlace de Nexus incrustado en otra URL no cuenta.
        ("https://evil.example/nexusmods.com/skyrimspecialedition/mods/9999", ""),
        ("https://nexusmods.com.evil.example/skyrimspecialedition/mods/9999", ""),
        ("https://evil.example/?u=https://www.nexusmods.com/skyrimspecialedition/mods/9999", ""),
        ("ftp://www.nexusmods.com/skyrimspecialedition/mods/9999", ""),
    ],
)
async def test_una_entrada_invalida_no_llega_a_nexus(texto_id: str, texto_archivo: str) -> None:
    ctx = _CtxEspia({"status": "enqueued"})
    store = ReactiveStore()
    await run_descarga_por_id(texto_id, texto_archivo, app_context=ctx, store=store, tab_id="tab-A")
    assert ctx.llamadas == []
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "negative"


@pytest.mark.parametrize(
    ("respuesta", "tipo"),
    [
        ({"status": "enqueued", "file_name": "a.7z"}, "positive"),
        ({"status": "denied", "decision": "denied", "file_name": "a.7z"}, "warning"),
        ({"error": "Could not retrieve file metadata: 404"}, "negative"),
        ({"success": False, "message": "sin agente"}, "negative"),
        # Review #1141: una clave legacy (``details``) también llega al operador, vía normalize_tool_result.
        ({"success": False, "details": "cuota de Nexus agotada"}, "negative"),
    ],
)
async def test_el_resultado_se_cuenta_tal_cual(respuesta: dict[str, Any], tipo: str) -> None:
    store = ReactiveStore()
    await run_descarga_por_id("12", "", app_context=_CtxEspia(respuesta), store=store, tab_id="tab-A")
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == tipo
    if "details" in respuesta:
        assert "cuota de Nexus agotada" in store.get(STORE_KEY_RITUAL_FEEDBACK)["text"]


async def test_sin_contexto_avisa_y_no_lanza() -> None:
    store = ReactiveStore()
    await run_descarga_por_id("12", "", app_context=None, store=store, tab_id="tab-A")
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "negative"


# ── Ancla: la GUI no tiene un camino propio de descarga ─────────────────────

#: Nombres que solo puede tocar la puerta compartida (registry → nexus_tools → downloader → cola de descargas).
_PRIMITIVAS_DE_DESCARGA = frozenset(
    {"download", "descargar", "enqueue_download", "download_mod", "_handle_manual_fallback"}
)
_MODULOS_DE_DESCARGA = ("sky_claw.app.scraper.nexus_downloader", "sky_claw.app.agent.tools.nexus_tools")


def test_ningun_modulo_de_la_gui_descarga_por_su_cuenta() -> None:
    hallazgos: list[str] = []
    for archivo in sorted(GUI.rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        rel = archivo.relative_to(RAIZ).as_posix()
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Attribute) and nodo.attr in _PRIMITIVAS_DE_DESCARGA:
                hallazgos.append(f"{rel}:{nodo.lineno} .{nodo.attr}")
            elif isinstance(nodo, ast.ImportFrom) and (nodo.module or "") in _MODULOS_DE_DESCARGA:
                hallazgos.append(f"{rel}:{nodo.lineno} import {nodo.module}")
            elif isinstance(nodo, ast.Import) and any(a.name in _MODULOS_DE_DESCARGA for a in nodo.names):
                hallazgos.append(f"{rel}:{nodo.lineno} import")
    assert hallazgos == []


def test_el_contexto_pasa_por_execute_del_registry() -> None:
    """El método del contexto no arma su propio download_mod: llama a ``execute`` con el nombre de la tool."""
    import inspect

    fuente = inspect.getsource(AppContext.descargar_mod_por_id)
    arbol = ast.parse(fuente.lstrip() if not fuente.startswith(" ") else "class _X:\n" + fuente)
    llamadas = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "execute"
    ]
    assert len(llamadas) == 1
    primer_argumento = llamadas[0].args[0]
    assert isinstance(primer_argumento, ast.Constant) and primer_argumento.value == "download_mod"


class _CtxBloqueado:
    """Contexto cuya descarga queda esperando (como una aprobación HITL abierta) hasta que se la suelta."""

    def __init__(self, *, falla: bool = False) -> None:
        self.llamadas = 0
        self.soltar = asyncio.Event()
        self.empezo = asyncio.Event()
        self._falla = falla

    async def descargar_mod_por_id(self, nexus_id: int, file_id: int | None) -> dict[str, Any]:
        self.llamadas += 1
        self.empezo.set()
        await self.soltar.wait()
        if self._falla:
            raise RuntimeError("se cayó la red")
        return {"status": "enqueued"}


@pytest.mark.parametrize("falla", [False, True])
async def test_una_sola_descarga_pedida_a_la_vez_y_se_suelta_al_terminar(falla: bool) -> None:
    """Review #1141: mientras una descarga espera aprobación, un segundo clic no llega a Nexus; al terminar (bien o
    con excepción) el single-flight se suelta y se puede volver a pedir."""
    ctx = _CtxBloqueado(falla=falla)
    store = ReactiveStore()
    primera = asyncio.create_task(run_descarga_por_id("12", "", app_context=ctx, store=store, tab_id="tab-A"))
    await ctx.empezo.wait()
    assert store.get(STORE_KEY_DESCARGA_POR_ID_EN_CURSO) is True

    # Con tiempo límite: si el single-flight se rompe, el segundo pedido queda esperando la aprobación y el test
    # falla en vez de colgarse.
    await asyncio.wait_for(run_descarga_por_id("13", "", app_context=ctx, store=store, tab_id="tab-B"), timeout=5)
    assert ctx.llamadas == 1
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "warning"

    ctx.soltar.set()
    await primera
    assert store.get(STORE_KEY_DESCARGA_POR_ID_EN_CURSO) is False

    await run_descarga_por_id("13", "", app_context=ctx, store=store, tab_id="tab-B")
    assert ctx.llamadas == 2
