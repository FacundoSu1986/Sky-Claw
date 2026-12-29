"""Tests del hot-reload del proveedor LLM al guardar Ajustes.

El swap del proveedor vivía duplicado (``frontend_bridge._do_llm_reload`` con
keyring + acceso directo a ``router._provider``, y ``router.reload_provider``
con vault) y el Forge no lo disparaba: guardar Ajustes solo decía "aplica al
reiniciar". Este módulo centraliza el swap en:

- ``LLMRouter.set_provider`` — seam público, intercambio atómico bajo lock.
- ``AppContext.reload_llm_provider`` — resuelve clave (keyring, con fallback a
  la genérica) y modelo por-provider, arma el provider y llama a ``set_provider``.

El feedback del toast del GUI se decide en un seam puro (``_llm_reload_feedback``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import keyring.errors
import pytest


# ── LLMRouter.set_provider: seam público de swap atómico ─────────────────────────
class _FakeProvider:
    def __init__(self, name: str) -> None:
        self.name = name


def _make_router() -> Any:
    """Construye un LLMRouter mínimo sin abrir DB ni red (solo el lock + provider)."""
    from sky_claw.app.agent.router import LLMRouter

    router = LLMRouter.__new__(LLMRouter)
    router._provider = _FakeProvider("viejo")
    router._provider_lock = asyncio.Lock()
    return router


async def test_set_provider_intercambia_bajo_lock() -> None:
    router = _make_router()
    nuevo = _FakeProvider("nuevo")
    await router.set_provider(nuevo)
    assert router._provider is nuevo


# ── AppContext.reload_llm_provider ──────────────────────────────────────────────
def _make_ctx(monkeypatch: pytest.MonkeyPatch, *, router: Any, keys: dict[str, str], model: str = "") -> Any:
    """AppContext desnudo con router y config_path stubbeados + keyring/create_provider fake."""
    import sky_claw.app_context as ac

    ctx = ac.AppContext.__new__(ac.AppContext)
    ctx.router = router
    ctx.config_path = None  # forzamos la lectura de modelo por monkeypatch de Config

    monkeypatch.setattr(keyring, "get_password", lambda service, key: keys.get(key))

    created: dict[str, Any] = {}

    def _fake_create(*, provider_name: str, api_key: str = "", model: str = "") -> _FakeProvider:
        created["provider_name"] = provider_name
        created["api_key"] = api_key
        created["model"] = model
        return _FakeProvider(provider_name)

    monkeypatch.setattr(ac, "create_provider", _fake_create)
    return ctx, created


@pytest.mark.parametrize("proveedor", ["anthropic", "deepseek", "openai"])
@pytest.mark.parametrize("previa", [None, "del-entorno"], ids=["ausente", "existente"])
async def test_reload_usa_clave_del_provider_y_hace_swap(
    proveedor: str, previa: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El proveedor recibe la clave específica y el cambio de router no la publica en el entorno."""
    router = _make_router()
    claves = {f"{proveedor}_api_key": "especifica", "llm_api_key": "generica"}
    ctx, created = _make_ctx(monkeypatch, router=router, keys=claves)
    variable = f"{proveedor.upper()}_API_KEY"
    with patch.dict(os.environ):
        if previa is None:
            os.environ.pop(variable, None)
        else:
            os.environ[variable] = previa
        antes = dict(os.environ)
        assert await ctx.reload_llm_provider(proveedor) is True
        # Ante una diferencia, mostrar solo los nombres de las variables.
        cambios = {k for k in antes.keys() | os.environ.keys() if antes.get(k) != os.environ.get(k)}
        assert not cambios
    assert created["provider_name"] == proveedor
    assert created["api_key"] == "especifica"
    assert router._provider.name == proveedor


async def test_reload_api_key_explicita_tiene_prioridad(monkeypatch: pytest.MonkeyPatch) -> None:
    router = _make_router()
    ctx, created = _make_ctx(monkeypatch, router=router, keys={"anthropic_api_key": "vieja"})
    await ctx.reload_llm_provider("anthropic", api_key="tipeada-ahora")
    assert created["api_key"] == "tipeada-ahora"


async def test_reload_cae_a_llm_api_key_generica(monkeypatch: pytest.MonkeyPatch) -> None:
    router = _make_router()
    # Sin clave específica del provider; usa la genérica (comportamiento de _do_llm_reload).
    ctx, created = _make_ctx(monkeypatch, router=router, keys={"llm_api_key": "generica"})
    ok = await ctx.reload_llm_provider("deepseek")
    assert ok is True
    assert created["api_key"] == "generica"


async def test_reload_ollama_no_requiere_clave(monkeypatch: pytest.MonkeyPatch) -> None:
    router = _make_router()
    ctx, created = _make_ctx(monkeypatch, router=router, keys={})
    ok = await ctx.reload_llm_provider("ollama")
    assert ok is True
    assert created["provider_name"] == "ollama"


async def test_reload_ollama_no_sondea_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ollama no necesita secreto: no debe tocar keyring (que puede lanzar en headless) — Codex #225."""
    import sky_claw.app_context as ac

    router = _make_router()
    ctx = ac.AppContext.__new__(ac.AppContext)
    ctx.router = router
    ctx.config_path = None

    def _boom(*_: Any, **__: Any) -> Any:
        raise RuntimeError("no debería llamarse para ollama")

    monkeypatch.setattr(keyring, "get_password", _boom)
    monkeypatch.setattr(ac, "create_provider", lambda **_: _FakeProvider("ollama"))
    assert await ctx.reload_llm_provider("ollama") is True


async def test_reload_sin_clave_para_cloud_devuelve_false(monkeypatch: pytest.MonkeyPatch) -> None:
    router = _make_router()
    viejo = router._provider
    ctx, _ = _make_ctx(monkeypatch, router=router, keys={})
    ok = await ctx.reload_llm_provider("anthropic")
    assert ok is False
    assert router._provider is viejo  # no se tocó


async def test_reload_sin_router_devuelve_false(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _ = _make_ctx(monkeypatch, router=None, keys={"anthropic_api_key": "sk"})
    assert await ctx.reload_llm_provider("anthropic") is False


async def test_reload_provider_defectuoso_devuelve_false(monkeypatch: pytest.MonkeyPatch) -> None:
    import sky_claw.app_context as ac

    router = _make_router()
    viejo = router._provider
    ctx, _ = _make_ctx(monkeypatch, router=router, keys={"anthropic_api_key": "sk"})

    def _boom(**_: Any) -> Any:
        raise ac.ProviderConfigError("clave inválida")

    monkeypatch.setattr(ac, "create_provider", _boom)
    ok = await ctx.reload_llm_provider("anthropic")
    assert ok is False
    assert router._provider is viejo


async def test_reload_keyring_que_lanza_no_rompe_devuelve_false(monkeypatch: pytest.MonkeyPatch) -> None:
    """Algunos backends de keyring lanzan; el hot-reload debe caer a False, no explotar."""
    import sky_claw.app_context as ac

    router = _make_router()
    viejo = router._provider
    ctx = ac.AppContext.__new__(ac.AppContext)
    ctx.router = router
    ctx.config_path = None

    def _boom(*_: Any, **__: Any) -> Any:
        raise RuntimeError("keyring backend caído")

    monkeypatch.setattr(keyring, "get_password", _boom)
    ok = await ctx.reload_llm_provider("anthropic")
    assert ok is False
    assert router._provider is viejo


_CANARIO_KEYRING = "secreto-sintetico-que-no-debe-llegar-al-log"


@pytest.mark.parametrize("entrada", ["reload", "setup"])
@pytest.mark.parametrize(
    ("error", "nivel", "detalle"),
    [
        (None, None, ""),
        (keyring.errors.NoKeyringError(_CANARIO_KEYRING), logging.WARNING, "no hay backend"),
        (keyring.errors.KeyringError(_CANARIO_KEYRING), logging.WARNING, "KeyringError"),
        (OSError(_CANARIO_KEYRING), logging.WARNING, "OSError"),
        (RuntimeError(_CANARIO_KEYRING), logging.ERROR, "RuntimeError"),
    ],
    ids=["sin-clave", "sin-backend", "keyring-error", "os-error", "inesperado"],
)
async def test_app_context_distingue_fallos_de_keyring_sin_volcar_la_excepcion(
    entrada: str,
    error: Exception | None,
    nivel: int | None,
    detalle: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from sky_claw import app_context as ac

    router = _make_router()
    proveedor_original = router._provider
    ctx, creado = _make_ctx(monkeypatch, router=router, keys={})
    monkeypatch.setattr(
        ac, "Config", lambda _p: SimpleNamespace(_data={"first_run": False, "llm_provider": "anthropic"})
    )
    lecturas = []

    def leer(servicio: str, nombre: str) -> str | None:
        lecturas.append((servicio, nombre))
        if error is not None and nombre == "anthropic_api_key":
            raise error
        return None

    monkeypatch.setattr(keyring, "get_password", leer)
    if entrada == "reload":
        assert await ctx.reload_llm_provider("anthropic") is False
        assert router._provider is proveedor_original
        assert creado == {}
        assert lecturas == [("sky_claw", "anthropic_api_key"), ("sky_claw", "llm_api_key")]
    else:
        assert ac._is_configured(pathlib.Path("config.toml")) is False
        assert lecturas == [("sky_claw", "anthropic_api_key")]

    assert _CANARIO_KEYRING not in caplog.text
    registros = [r for r in caplog.records if r.getMessage().startswith("keyring:")]
    if nivel is None:
        assert registros == []
    else:
        assert len(registros) == 1
        assert registros[0].levelno == nivel
        assert detalle in registros[0].getMessage()
        assert registros[0].exc_info is None


async def test_reload_puede_usar_clave_generica_aunque_falle_la_lectura_especifica(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = _make_router()
    ctx, creado = _make_ctx(monkeypatch, router=router, keys={})

    def leer(_servicio: str, nombre: str) -> str:
        if nombre == "anthropic_api_key":
            raise keyring.errors.KeyringError("backend roto")
        assert nombre == "llm_api_key"
        return "generica"

    monkeypatch.setattr(keyring, "get_password", leer)

    assert await ctx.reload_llm_provider("anthropic") is True
    assert creado["api_key"] == "generica"


@pytest.mark.parametrize(
    ("first_run", "proveedor", "lee", "configurado"),
    [(True, "anthropic", False, False), (False, "ollama", False, True), (False, "anthropic", True, True)],
)
def test_setup_consulta_keyring_solo_para_proveedores_que_lo_necesitan(
    first_run: bool, proveedor: str, lee: bool, configurado: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw import app_context as ac

    monkeypatch.setattr(
        ac, "Config", lambda _p: SimpleNamespace(_data={"first_run": first_run, "llm_provider": proveedor})
    )
    lecturas = []

    def leer(servicio: str, nombre: str) -> str:
        lecturas.append((servicio, nombre))
        return "secreto-sintetico"

    monkeypatch.setattr(keyring, "get_password", leer)

    assert ac._is_configured(pathlib.Path("config.toml")) is configurado
    assert lecturas == ([("sky_claw", "anthropic_api_key")] if lee else [])


async def test_reload_respeta_el_modelo_por_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bug latente de _do_llm_reload: el swap perdía el modelo configurado."""
    import sky_claw.app_context as ac

    router = _make_router()
    ctx, created = _make_ctx(monkeypatch, router=router, keys={"anthropic_api_key": "sk"})
    ctx.config_path = "/fake/config.toml"
    monkeypatch.setattr(ac, "Config", lambda _p: SimpleNamespace(anthropic_model="claude-opus-4-8"))
    await ctx.reload_llm_provider("anthropic")
    assert created["model"] == "claude-opus-4-8"


# ── Seam puro del feedback del toast (GUI) ──────────────────────────────────────
def test_feedback_ok_es_positivo() -> None:
    from sky_claw.app.gui.sky_claw_gui import _llm_reload_feedback

    fb = _llm_reload_feedback(True, "anthropic")
    assert fb["type"] == "positive"
    assert "Anthropic" in fb["text"]


def test_feedback_fallo_es_warning_y_menciona_reinicio() -> None:
    from sky_claw.app.gui.sky_claw_gui import _llm_reload_feedback

    fb = _llm_reload_feedback(False, "deepseek")
    assert fb["type"] == "warning"
    assert "reiniciar" in fb["text"].lower()
