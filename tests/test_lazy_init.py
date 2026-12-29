"""Tests for lazy initialization (fix/exe-config-definitive).

Verifies the two-phase startup pattern:
  Phase 1 — start_minimal(): HTTP session only (setup wizard works).
  Phase 2 — start_full(): full provider + router (chat works).
"""

from __future__ import annotations

import os
import pathlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.config import Config

# ---------------------------------------------------------------------------
# 1. AppContext.is_configured property
# ---------------------------------------------------------------------------


class TestIsConfigured:
    def test_false_before_start(self) -> None:
        """is_configured is False immediately after construction."""
        from sky_claw.__main__ import AppContext

        args = MagicMock()
        ctx = AppContext(args)
        assert ctx.is_configured is False

    def test_router_sin_commit_no_publica_contexto_configurado(self) -> None:
        """Un router parcial no publica readiness antes del commit full."""
        from sky_claw.__main__ import AppContext

        args = MagicMock()
        ctx = AppContext(args)
        ctx.router = MagicMock()
        assert ctx.is_configured is False

    def test_true_after_router_and_full_commit(self) -> None:
        from sky_claw.__main__ import AppContext

        args = MagicMock()
        ctx = AppContext(args)
        ctx.router = MagicMock()
        ctx._full_start_committed = True
        assert ctx.is_configured is True


# ---------------------------------------------------------------------------
# 2. start_minimal creates session but NOT router
# ---------------------------------------------------------------------------


class TestStartMinimal:
    @pytest.mark.asyncio
    async def test_start_minimal_creates_session(self) -> None:
        """start_minimal creates session and resolves config_path."""
        from sky_claw.__main__ import AppContext

        args = MagicMock()
        ctx = AppContext(args)
        await ctx.start_minimal()

        assert ctx.network.session is not None
        assert ctx.config_path is not None
        assert ctx.router is None  # NOT created yet
        assert ctx.is_configured is False

        # Cleanup.
        await ctx.network.session.close()

    @pytest.mark.asyncio
    async def test_config_path_resolved(self) -> None:
        """start_minimal sets config_path to sky_claw_config.json."""
        from sky_claw.__main__ import AppContext

        args = MagicMock()
        ctx = AppContext(args)
        await ctx.start_minimal()

        assert ctx.config_path is not None
        assert ctx.config_path.name == "config.toml"

        await ctx.network.session.close()


# ---------------------------------------------------------------------------
# 3. _resolve_config_path
# ---------------------------------------------------------------------------


class TestResolveConfigPath:
    def test_normal_mode(self) -> None:
        """In normal Python, config_path is CWD / sky_claw_config.json."""
        from sky_claw.__main__ import AppContext

        args = MagicMock()
        ctx = AppContext(args)
        ctx._resolve_config_path()

        assert ctx.config_path == Config.DEFAULT_CONFIG_FILE

    def test_frozen_mode(self) -> None:
        """When frozen, config_path is next to the .exe."""
        from sky_claw.__main__ import AppContext

        args = MagicMock()
        ctx = AppContext(args)

        with patch("sky_claw.__main__.sys") as mock_sys:
            mock_sys.frozen = True
            mock_sys.executable = "C:/dist/SkyClawApp.exe"
            ctx._resolve_config_path()

        assert ctx.config_path == Config.DEFAULT_CONFIG_FILE


# ---------------------------------------------------------------------------
# 4. Inicio con credenciales explícitas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("proveedor", ["anthropic", "deepseek", "openai"])
@pytest.mark.parametrize("previa", [None, "del-entorno"], ids=["ausente", "existente"])
async def test_arranque_entrega_la_clave_sin_publicarla_en_el_entorno(
    proveedor: str, previa: str | None, tmp_path: pathlib.Path
) -> None:
    """El arranque pasa la clave específica a la fábrica sin exponerla en el entorno."""
    from sky_claw import app_context

    class BaseAlcanzadaError(Exception):
        """Corta después de crear el proveedor, antes de abrir la base."""

    args = MagicMock(provider=proveedor, mo2_root=tmp_path, profile="Default", mode="gui", operator_chat_id=None)
    ctx = app_context.AppContext(args)
    ctx.config_path = tmp_path / "config.toml"
    ctx.config_path.write_text("skyrim_path = '.'\n", encoding="utf-8")
    claves = {"llm_api_key": "generica", f"{proveedor}_api_key": "de-configuracion"}
    variable = f"{proveedor.upper()}_API_KEY"

    # Restaurar también las variables que no existían, incluso si falla una aserción.
    with patch.dict(os.environ):
        if previa is None:
            os.environ.pop(variable, None)
        else:
            os.environ[variable] = previa
        antes = dict(os.environ)

        def comprobar_entorno() -> None:
            # Un fallo debe mostrar solo nombres, nunca los valores del entorno.
            cambios = {k for k in antes.keys() | os.environ.keys() if antes.get(k) != os.environ.get(k)}
            assert not cambios

        def crear_proveedor(**kwargs: str) -> MagicMock:
            comprobar_entorno()
            return MagicMock(model="modelo")

        with (
            patch("sky_claw.config.keyring.get_password", side_effect=lambda servicio, clave: claves.get(clave)),
            patch.object(app_context, "create_provider", side_effect=crear_proveedor) as crear,
            patch.object(ctx.database, "initialize", side_effect=BaseAlcanzadaError) as abrir,
            pytest.raises(BaseAlcanzadaError),
        ):
            await ctx._start_full_inner()

        crear.assert_called_once_with(provider_name=proveedor, model="", api_key="de-configuracion")
        abrir.assert_awaited_once_with()
        comprobar_entorno()


# ---------------------------------------------------------------------------
# 5. /api/chat returns 503 when router is None
# ---------------------------------------------------------------------------


class TestChatNotConfigured:
    @pytest.fixture(autouse=True)
    def _dev_auth_bypass(self, monkeypatch):
        """These tests exercise 503/200 logic, not auth — bypass via dev flag."""
        monkeypatch.setenv("SKY_CLAW_DEV_NO_AUTH", "1")

    @pytest.mark.asyncio
    async def test_chat_returns_503_without_router(self, aiohttp_client) -> None:
        """POST /api/chat returns 503 when router is None."""
        from sky_claw.app.web.app import WebApp

        web_app = WebApp(
            router=None,
            session=MagicMock(),
            config_path=pathlib.Path("/tmp/test_config.json"),
        )
        app = web_app.create_app()
        client = await aiohttp_client(app)

        resp = await client.post("/api/chat", json={"message": "hello"})
        assert resp.status == 503
        data = await resp.json()
        assert "no está configurado" in data["error"]

    @pytest.mark.asyncio
    async def test_chat_works_with_router(self, aiohttp_client) -> None:
        """POST /api/chat returns 200 when router is available."""
        from sky_claw.app.web.app import WebApp

        mock_router = AsyncMock()
        mock_router.chat = AsyncMock(return_value="Hola, soy Sky-Claw")

        web_app = WebApp(
            router=mock_router,
            session=MagicMock(),
            config_path=pathlib.Path("/tmp/test_config.json"),
        )
        app = web_app.create_app()
        client = await aiohttp_client(app)

        resp = await client.post("/api/chat", json={"message": "hello"})
        assert resp.status == 200
        data = await resp.json()
        assert data["response"] == "Hola, soy Sky-Claw"


# ---------------------------------------------------------------------------
# 6. WebApp accepts router=None constructor
# ---------------------------------------------------------------------------


class TestWebAppNullRouter:
    def test_constructor_accepts_none_router(self) -> None:
        """WebApp can be constructed with router=None."""
        from sky_claw.app.web.app import WebApp

        web_app = WebApp(
            router=None,
            session=MagicMock(),
        )
        assert web_app._router is None


# ---------------------------------------------------------------------------
# 8. start() is shortcut for start_minimal + start_full
# ---------------------------------------------------------------------------


class TestStartShortcut:
    @pytest.mark.asyncio
    async def test_start_calls_both_phases(self) -> None:
        """start() calls start_minimal() then start_full()."""
        from sky_claw.__main__ import AppContext

        args = MagicMock()
        ctx = AppContext(args)

        calls: list[str] = []

        async def mock_minimal():
            calls.append("minimal")
            ctx.config_path = pathlib.Path("/tmp/test.json")
            ctx.network.session = MagicMock()

        async def mock_full():
            calls.append("full")
            ctx.router = MagicMock()

        ctx.start_minimal = mock_minimal
        ctx.start_full = mock_full

        await ctx.start()

        assert calls == ["minimal", "full"]
        assert ctx.is_configured is True
