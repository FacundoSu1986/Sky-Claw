"""Tests for P0-2 and P0-3: AsyncToolRegistry.

Verifies:
1. P0-2: Fresh URL fetch inside _download_mod closure
2. P0-3: Auto-initialize LOOTRunner from loot_exe
"""

from __future__ import annotations

import pathlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.scraper.nexus_downloader import FileInfo, NexusDownloader
from sky_claw.app.security.hitl import Decision, HITLGuard
from sky_claw.app.security.network_gateway import EgressPolicy, NetworkGateway

# P0-3 (auto-inicialización de ``LOOTRunner`` en el registry) se retiró a propósito:
# el agente ya no arma runners ni servicios de LOOT, recibe la instancia única que
# construye ``AppContext`` (la misma del Ritual de la GUI). El contrato opuesto —el
# registry no acepta ``loot_runner``/``loot_exe`` y sin servicio falla cerrado— lo
# anclan ``tests/test_loot_servicio_unico.py`` y ``tests/test_loot_exe_sandbox.py``.


class TestDownloadModFreshUrl:
    """Tests for P0-2: Fresh URL fetch in download closure."""

    @pytest.fixture
    def mock_registry(self):
        """Mock AsyncModRegistry."""
        return MagicMock()

    @pytest.fixture
    def mock_mo2(self):
        """Mock MO2Controller."""
        return MagicMock()

    @pytest.fixture
    def mock_sync_engine(self):
        """Mock SyncEngine."""
        engine = MagicMock()
        engine.enqueue_download = MagicMock()
        return engine

    @pytest.fixture
    def mock_downloader(self):
        """Mock NexusDownloader."""
        downloader = MagicMock(spec=NexusDownloader)
        downloader.get_file_info = AsyncMock(
            return_value=FileInfo(
                nexus_id=1234,
                file_id=5678,
                file_name="test_mod.7z",
                size_bytes=1024,
                md5="",
                download_url="https://cdn.nexus.com/file.7z",
            )
        )
        downloader.download = AsyncMock()
        downloader.descargar = AsyncMock()
        downloader.staging_dir = pathlib.Path("/tmp/downloads")
        return downloader

    @pytest.fixture
    def mock_hitl(self):
        """Mock HITLGuard."""
        hitl = MagicMock(spec=HITLGuard)
        hitl.request_approval = AsyncMock(return_value=Decision.APPROVED)
        return hitl

    @pytest.mark.asyncio
    async def test_p0_2_captures_mod_ids_not_url(
        self, mock_registry, mock_mo2, mock_sync_engine, mock_downloader, mock_hitl
    ):
        """P0-2 FIX: Should capture nexus_id/file_id, not the URL itself.

        Previously, the download closure captured file_info.download_url directly,
        which could expire before the download actually runs. Now it re-fetches
        the URL fresh when the download executes.
        """
        registry = AsyncToolRegistry(
            registry=mock_registry,
            mo2=mock_mo2,
            sync_engine=mock_sync_engine,
            hitl=mock_hitl,
            downloader=mock_downloader,
            gateway=NetworkGateway(EgressPolicy(block_private_ips=False)),  # TASK-013 P1
        )

        # Mock aiohttp.ClientSession to avoid creating real sessions that
        # generate RuntimeWarning when the event loop is closed.
        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)
        mock_session.closed = False

        with patch("sky_claw.app.agent.tools.nexus_tools.aiohttp.ClientSession", return_value=mock_session):
            # Call _download_mod
            await registry._download_mod(nexus_id=1234, file_id=5678)

        # Verify enqueue was called with a coroutine
        mock_sync_engine.enqueue_download.assert_called_once()

        # Get the enqueued coroutine
        enqueued_coro = mock_sync_engine.enqueue_download.call_args[0][0]

        # Run the coroutine to verify it works (mock session for the closure's own session)
        with patch("sky_claw.app.agent.tools.nexus_tools.aiohttp.ClientSession", return_value=mock_session):
            await enqueued_coro

        # Verify fresh URL was fetched (get_file_info called twice: once for HITL, once in closure)
        assert mock_downloader.get_file_info.call_count >= 2

        # Verify download was called with fresh info (``descargar``: devuelve también cómo se validó)
        mock_downloader.descargar.assert_called_once()

    @pytest.mark.asyncio
    async def test_p0_2_rejects_denied_download(
        self, mock_registry, mock_mo2, mock_sync_engine, mock_downloader, mock_hitl
    ):
        """P0-2: Should not enqueue download if HITL denies."""
        # Set up HITL to deny
        mock_hitl.request_approval = AsyncMock(return_value=Decision.DENIED)

        registry = AsyncToolRegistry(
            registry=mock_registry,
            mo2=mock_mo2,
            sync_engine=mock_sync_engine,
            hitl=mock_hitl,
            downloader=mock_downloader,
            gateway=NetworkGateway(EgressPolicy(block_private_ips=False)),  # TASK-013 P1
        )

        result = await registry._download_mod(nexus_id=1234, file_id=5678)

        # Should not enqueue
        mock_sync_engine.enqueue_download.assert_not_called()

        # Should return denied status
        assert "denied" in result
