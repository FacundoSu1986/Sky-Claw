"""Tests for sky_claw.app.scraper.nexus_downloader and the download_mod tool."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlparse

import aiohttp
import pytest
from tenacity import wait_none

from sky_claw.app.agent.tools import AsyncToolRegistry, DownloadModParams
from sky_claw.app.db.async_registry import AsyncModRegistry
from sky_claw.app.orchestrator.sync_engine import SyncEngine
from sky_claw.app.scraper.masterlist import MasterlistClient
from sky_claw.app.scraper.nexus_downloader import (
    DownloadError,
    DownloadProgress,
    DownloadSizeLimitError,
    FileInfo,
    HashValidationError,
    MD5ValidationError,  # Alias de compatibilidad hacia atrás
    NexusDownloader,
    _cleanup,
    validate_sha256_format,
)
from sky_claw.app.security.hitl import Decision, HITLGuard
from sky_claw.app.security.network_gateway import (
    EgressPolicy,
    EgressViolationError,
    NetworkGateway,
)
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.mo2.vfs import MO2Controller

if TYPE_CHECKING:
    import pathlib
    from collections.abc import AsyncGenerator

# ---------------------------------------------------------------------------
# Fixtures & helpers
# ---------------------------------------------------------------------------


def _make_gateway() -> NetworkGateway:
    return NetworkGateway(EgressPolicy(block_private_ips=False))


def _make_downloader(
    tmp_path: pathlib.Path,
    gateway: NetworkGateway | None = None,
    chunk_size: int = 1024,
    timeout: int = 60,
) -> NexusDownloader:
    return NexusDownloader(
        api_key="test-api-key",
        gateway=gateway or _make_gateway(),
        staging_dir=tmp_path / "staging",
        chunk_size=chunk_size,
        timeout=timeout,
        file_info_retry_wait=wait_none(),
        download_retry_wait=wait_none(),
    )


def _make_file_info(
    *,
    nexus_id: int = 100,
    file_id: int = 200,
    file_name: str = "TestMod-100-v1.zip",
    size_bytes: int = 1024,
    md5: str = "",
    sha256: str = "",
    download_url: str = "https://premium-files.nexusmods.com/file/100/200",
) -> FileInfo:
    return FileInfo(
        nexus_id=nexus_id,
        file_id=file_id,
        file_name=file_name,
        size_bytes=size_bytes,
        md5=md5,
        sha256=sha256,
        download_url=download_url,
    )


def _md5_of(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _sha256_of(data: bytes) -> str:
    """Helper para calcular SHA256 de bytes."""
    return hashlib.sha256(data).hexdigest()


def _assert_download_host(download_url: str, expected_host: str) -> None:
    parsed = urlparse(download_url)
    assert parsed.scheme == "https"
    assert parsed.hostname == expected_host


def _make_aiohttp_response(
    status: int = 200,
    json_data: Any = None,
    content: bytes = b"",
    headers: dict[str, str] | None = None,
) -> MagicMock:
    """Build a mock aiohttp response suitable for use as an async context manager."""
    resp = MagicMock()
    resp.status = status
    resp.headers = headers or {}
    resp.raise_for_status = MagicMock()
    if status >= 400:
        resp.raise_for_status.side_effect = aiohttp.ClientResponseError(
            request_info=MagicMock(), history=(), status=status
        )
    resp.json = AsyncMock(return_value=json_data)

    # Simulate iter_chunked as an async generator.
    async def _iter_chunked(size: int):
        for i in range(0, len(content), size):
            yield content[i : i + size]

    resp.content = MagicMock()
    resp.content.iter_chunked = _iter_chunked

    # Make response work as an async context manager.
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    return resp


def _make_session(*responses: MagicMock) -> AsyncMock:
    """Return a mock ClientSession whose .request() yields responses in order.

    El egress de NexusDownloader pasa por ``gateway.request()`` (F5b), que
    internamente hace ``await session.request(...)`` — por eso el harness sirve
    las respuestas por ``.request`` en lugar del viejo ``.get``.
    """
    session = AsyncMock(spec=aiohttp.ClientSession)
    session.request = AsyncMock(side_effect=list(responses))
    return session


@pytest.fixture()
async def adb(tmp_path: pathlib.Path) -> AsyncModRegistry:
    registry = AsyncModRegistry(db_path=tmp_path / "test_nexus.db")
    await registry.open()
    yield registry  # type: ignore[misc]
    await registry.close()


@pytest.fixture()
def mo2(tmp_path: pathlib.Path) -> MO2Controller:
    profile_dir = tmp_path / "profiles" / "Default"
    profile_dir.mkdir(parents=True)
    (profile_dir / "modlist.txt").write_text("+Mod-1001-v1\n", encoding="utf-8")
    validator = PathValidator(roots=[tmp_path])
    return MO2Controller(tmp_path, path_validator=validator)


@pytest.fixture()
async def sync_engine(mo2: MO2Controller, adb: AsyncModRegistry) -> AsyncGenerator[SyncEngine, None]:
    gw = _make_gateway()
    masterlist = MasterlistClient(gateway=gw, api_key="fake")
    engine = SyncEngine(mo2=mo2, masterlist=masterlist, registry=adb, fetch_retry_wait=wait_none())
    yield engine
    tasks = list(engine._download_tasks)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture()
def downloader(tmp_path: pathlib.Path) -> NexusDownloader:
    return _make_downloader(tmp_path)


@pytest.fixture()
def hitl_guard() -> HITLGuard:
    return HITLGuard(notify_fn=None, timeout=5)


@pytest.fixture()
def tool_registry(
    adb: AsyncModRegistry,
    mo2: MO2Controller,
    sync_engine: SyncEngine,
    downloader: NexusDownloader,
    hitl_guard: HITLGuard,
) -> AsyncToolRegistry:
    return AsyncToolRegistry(
        registry=adb,
        mo2=mo2,
        sync_engine=sync_engine,
        hitl=hitl_guard,
        downloader=downloader,
        gateway=_make_gateway(),  # TASK-013 P1: Zero-Trust requires gateway
    )


# ---------------------------------------------------------------------------
# FileInfo
# ---------------------------------------------------------------------------


class TestFileInfo:
    def test_fields_are_stored(self) -> None:
        fi = _make_file_info(nexus_id=1, file_id=2, file_name="a.zip", size_bytes=512, md5="abc")
        assert fi.nexus_id == 1
        assert fi.file_id == 2
        assert fi.file_name == "a.zip"
        assert fi.size_bytes == 512
        assert fi.md5 == "abc"

    def test_sha256_field_default_empty(self) -> None:
        """Verifica que sha256 tiene valor por defecto vacío."""
        fi = _make_file_info()
        assert fi.sha256 == ""

    def test_sha256_field_stored(self) -> None:
        """Verifica que sha256 se almacena correctamente."""
        sha256_hash = "a" * 64  # 64 chars hex simulado
        fi = _make_file_info(sha256=sha256_hash)
        assert fi.sha256 == sha256_hash

    def test_frozen(self) -> None:
        fi = _make_file_info()
        with pytest.raises((AttributeError, TypeError)):
            fi.nexus_id = 99  # type: ignore[misc]


# ---------------------------------------------------------------------------
# validate_sha256_format
# ---------------------------------------------------------------------------


class TestValidateSha256Format:
    """Tests para la función validate_sha256_format."""

    def test_valid_sha256_format(self) -> None:
        """Hash SHA256 válido de 64 caracteres hexadecimales."""
        valid_hash = "a" * 64
        assert validate_sha256_format(valid_hash) is True

    def test_valid_sha256_with_numbers(self) -> None:
        """Hash SHA256 válido con números y letras."""
        valid_hash = "0123456789abcdef" * 4
        assert validate_sha256_format(valid_hash) is True

    def test_valid_sha256_uppercase(self) -> None:
        """Hash SHA256 válido con mayúsculas."""
        valid_hash = "ABCDEF" + "0" * 58
        assert validate_sha256_format(valid_hash) is True

    def test_invalid_too_short(self) -> None:
        """Hash muy corto (menos de 64 chars)."""
        assert validate_sha256_format("a" * 63) is False

    def test_invalid_too_long(self) -> None:
        """Hash muy largo (más de 64 chars)."""
        assert validate_sha256_format("a" * 65) is False

    def test_invalid_empty(self) -> None:
        """Hash vacío."""
        assert validate_sha256_format("") is False

    def test_invalid_non_hex_chars(self) -> None:
        """Hash con caracteres no hexadecimales."""
        invalid_hash = "g" * 64  # 'g' no es hex válido
        assert validate_sha256_format(invalid_hash) is False

    def test_invalid_with_spaces(self) -> None:
        """Hash con espacios."""
        invalid_hash = "a" * 32 + " " + "a" * 32
        assert validate_sha256_format(invalid_hash) is False


# ---------------------------------------------------------------------------
# DownloadProgress
# ---------------------------------------------------------------------------


class TestDownloadProgress:
    def test_percent_zero_when_total_is_zero(self) -> None:
        p = DownloadProgress(file_name="f.zip", total_bytes=0)
        assert p.percent == 0.0

    def test_percent_half(self) -> None:
        p = DownloadProgress(file_name="f.zip", total_bytes=200, downloaded_bytes=100)
        assert p.percent == 50.0

    def test_percent_full(self) -> None:
        p = DownloadProgress(file_name="f.zip", total_bytes=100, downloaded_bytes=100)
        assert p.percent == 100.0

    def test_percent_capped_at_100(self) -> None:
        p = DownloadProgress(file_name="f.zip", total_bytes=100, downloaded_bytes=150)
        assert p.percent == 100.0

    def test_downloaded_bytes_default(self) -> None:
        p = DownloadProgress(file_name="f.zip", total_bytes=500)
        assert p.downloaded_bytes == 0


# ---------------------------------------------------------------------------
# NexusDownloader — construction & properties
# ---------------------------------------------------------------------------


class TestNexusDownloaderProperties:
    def test_staging_dir_property(self, tmp_path: pathlib.Path) -> None:
        d = _make_downloader(tmp_path)
        assert d.staging_dir == tmp_path / "staging"

    def test_timeout_property(self, tmp_path: pathlib.Path) -> None:
        d = NexusDownloader(
            api_key="k",
            gateway=_make_gateway(),
            staging_dir=tmp_path,
            timeout=120,
        )
        assert d.timeout == 120

    def test_custom_chunk_size(self, tmp_path: pathlib.Path) -> None:
        d = _make_downloader(tmp_path, chunk_size=512 * 1024)
        assert d._chunk_size == 512 * 1024


# ---------------------------------------------------------------------------
# NexusDownloader.get_file_info
# ---------------------------------------------------------------------------


class TestGetFileInfo:
    @pytest.mark.asyncio
    async def test_success(self, tmp_path: pathlib.Path) -> None:
        meta_resp = _make_aiohttp_response(
            json_data={
                "file_name": "mod.zip",
                "size_in_bytes": 2048,
                "md5": "deadbeef",
            }
        )
        link_resp = _make_aiohttp_response(json_data=[{"URI": "https://premium-files.nexusmods.com/f/mod.zip"}])
        session = _make_session(meta_resp, link_resp)
        d = _make_downloader(tmp_path)
        info = await d.get_file_info(42, 7, session)

        assert info.nexus_id == 42
        assert info.file_id == 7
        assert info.file_name == "mod.zip"
        assert info.size_bytes == 2048
        assert info.md5 == "deadbeef"
        _assert_download_host(info.download_url, "premium-files.nexusmods.com")

    @pytest.mark.asyncio
    async def test_size_falls_back_to_kb_field(self, tmp_path: pathlib.Path) -> None:
        meta_resp = _make_aiohttp_response(json_data={"file_name": "mod.zip", "size": 5, "md5": ""})
        link_resp = _make_aiohttp_response(json_data=[{"URI": "https://premium-files.nexusmods.com/f/mod.zip"}])
        session = _make_session(meta_resp, link_resp)
        d = _make_downloader(tmp_path)
        info = await d.get_file_info(1, 1, session)
        assert info.size_bytes == 5 * 1024

    @pytest.mark.asyncio
    async def test_401_raises_download_error(self, tmp_path: pathlib.Path) -> None:
        resp = _make_aiohttp_response(status=401)
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        with pytest.raises(DownloadError, match="Invalid or missing"):
            await d.get_file_info(1, 1, session)

    @pytest.mark.asyncio
    async def test_403_raises_download_error(self, tmp_path: pathlib.Path) -> None:
        resp = _make_aiohttp_response(status=403)
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        with pytest.raises(DownloadError, match="premium"):
            await d.get_file_info(1, 1, session)

    @pytest.mark.asyncio
    async def test_404_raises_download_error(self, tmp_path: pathlib.Path) -> None:
        resp = _make_aiohttp_response(status=404)
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        with pytest.raises(DownloadError, match="not found"):
            await d.get_file_info(1, 1, session)

    @pytest.mark.asyncio
    async def test_gateway_authorize_called(self, tmp_path: pathlib.Path) -> None:
        gw = _make_gateway()
        meta_resp = _make_aiohttp_response(json_data={"file_name": "f.zip", "size_in_bytes": 0, "md5": ""})
        link_resp = _make_aiohttp_response(json_data=[{"URI": "https://premium-files.nexusmods.com/f/f.zip"}])
        session = _make_session(meta_resp, link_resp)
        d = NexusDownloader(api_key="k", gateway=gw, staging_dir=tmp_path / "s")
        with patch.object(gw, "authorize", wraps=gw.authorize) as mock_auth:
            await d.get_file_info(1, 2, session)
        # Two GETs: metadata + download_link
        assert mock_auth.call_count == 2


# ---------------------------------------------------------------------------
# NexusDownloader._get_download_url
# ---------------------------------------------------------------------------


class TestGetDownloadUrl:
    @pytest.mark.asyncio
    async def test_returns_first_uri(self, tmp_path: pathlib.Path) -> None:
        resp = _make_aiohttp_response(
            json_data=[
                {"URI": "https://premium-files.nexusmods.com/primary"},
                {"URI": "https://cf-files.nexusmods.com/fallback"},
            ]
        )
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        url = await d._get_download_url(1, 1, session)
        assert url == "https://premium-files.nexusmods.com/primary"

    @pytest.mark.asyncio
    async def test_empty_links_raises(self, tmp_path: pathlib.Path) -> None:
        resp = _make_aiohttp_response(json_data=[])
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        with pytest.raises(DownloadError, match="No CDN"):
            await d._get_download_url(1, 1, session)

    @pytest.mark.asyncio
    async def test_401_raises(self, tmp_path: pathlib.Path) -> None:
        resp = _make_aiohttp_response(status=401)
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        with pytest.raises(DownloadError, match="Premium API key"):
            await d._get_download_url(1, 1, session)

    @pytest.mark.asyncio
    async def test_403_raises(self, tmp_path: pathlib.Path) -> None:
        resp = _make_aiohttp_response(status=403)
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        with pytest.raises(DownloadError, match="Premium API key"):
            await d._get_download_url(1, 1, session)

    @pytest.mark.asyncio
    async def test_404_raises(self, tmp_path: pathlib.Path) -> None:
        resp = _make_aiohttp_response(status=404)
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        with pytest.raises(DownloadError, match="not found"):
            await d._get_download_url(1, 1, session)


# ---------------------------------------------------------------------------
# NexusDownloader.download
# ---------------------------------------------------------------------------


class TestDownload:
    @pytest.mark.asyncio
    async def test_cuerpo_mas_largo_que_el_size_declarado_aborta_sin_escribirlo(self, tmp_path: pathlib.Path) -> None:
        """Techo de bytes durante el streaming: hermano de ``ToolsInstaller._download_asset``.

        Sin techo, un cuerpo más largo que el ``size_bytes`` de la API de Nexus
        (metadata stale, CDN mal configurado, respuesta re-servida) se escribía
        entero: la validación de hash recién corre al final, así que el disco se
        llenaba primero. Y el ``OSError`` de disco lleno *sí* es reintentable
        (``_should_retry_nexus``), así que la pasada se repetía hasta 5 veces.
        """
        declarado = 16
        resp = _make_aiohttp_response(content=b"x" * (declarado * 4))
        gateway = MagicMock()
        gateway.request = AsyncMock(return_value=resp)
        session = _make_session(resp)
        d = _make_downloader(tmp_path, gateway=gateway, chunk_size=8)
        fi = _make_file_info(file_name="Gordo.zip", size_bytes=declarado, md5="")

        with pytest.raises(DownloadError, match="excede el tamaño declarado"):
            await d.download(fi, session)

        # El parcial se limpia y NO queda nada del cuerpo excedente en disco.
        assert not (tmp_path / "staging" / "Gordo.zip").exists()
        # Un solo intento: el abort por techo no es reintentable (a diferencia
        # del OSError de disco lleno que provocaba antes).
        assert gateway.request.await_count == 1

    @pytest.mark.asyncio
    async def test_cuerpo_exacto_al_size_declarado_no_dispara_el_techo(self, tmp_path: pathlib.Path) -> None:
        """El límite es estricto (``>``), no ``>=``: el último chunk válido se escribe."""
        content = b"y" * 24
        resp = _make_aiohttp_response(content=content)
        gateway = MagicMock()
        gateway.request = AsyncMock(return_value=resp)
        session = _make_session(resp)
        d = _make_downloader(tmp_path, gateway=gateway, chunk_size=8)
        fi = _make_file_info(file_name="Justo.zip", size_bytes=len(content), md5="")

        dest = await d.download(fi, session)

        assert dest.read_bytes() == content

    @pytest.mark.asyncio
    async def test_size_desconocido_no_impone_techo(self, tmp_path: pathlib.Path) -> None:
        """``size_bytes == 0`` es "no declarado": rige el techo absoluto de respaldo
        (``_NEXUS_FALLBACK_MAX_BYTES``), no el tamaño declarado — que no existe. Un
        cuerpo chico pasa igual que antes; el respaldo solo muerde cuerpos que lo
        exceden (paridad con el hermano GitHub y su ``_GITHUB_ASSET_MAX_BYTES``)."""
        content = b"z" * 40
        resp = _make_aiohttp_response(content=content)
        gateway = MagicMock()
        gateway.request = AsyncMock(return_value=resp)
        session = _make_session(resp)
        d = _make_downloader(tmp_path, gateway=gateway, chunk_size=8)
        fi = _make_file_info(file_name="Sin size.zip", size_bytes=0, md5="")

        dest = await d.download(fi, session)

        assert dest.read_bytes() == content

    @pytest.mark.asyncio
    async def test_size_desconocido_tiene_techo_absoluto_de_respaldo(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Sin size publicado (metadata rota) el streaming NO es ilimitado.

        Antes del techo de respaldo, ``size_bytes == 0`` desactivaba cualquier
        acote: un CDN sirviendo un cuerpo sin fin llenaba el disco de staging
        hasta el timeout total de 600 s. El hermano GitHub resuelve esto con
        ``_GITHUB_ASSET_MAX_BYTES``; el comentario de la capa afirmaba una
        paridad ("igual que el hermano") que no existía. Este test la ancla:
        cuerpo mayor al respaldo → ``DownloadError`` no reintentable + cleanup.
        """
        import sky_claw.app.scraper.nexus_downloader as nexus_mod

        monkeypatch.setattr(nexus_mod, "_NEXUS_FALLBACK_MAX_BYTES", 32)
        resp = _make_aiohttp_response(content=b"q" * 64)
        gateway = MagicMock()
        gateway.request = AsyncMock(return_value=resp)
        session = _make_session(resp)
        d = _make_downloader(tmp_path, gateway=gateway, chunk_size=8)
        fi = _make_file_info(file_name="Sin size gordo.zip", size_bytes=0, md5="")

        with pytest.raises(DownloadError, match="techo absoluto de respaldo"):
            await d.download(fi, session)

        # El parcial se limpia y el abort por respaldo no se reintenta.
        assert not (tmp_path / "staging" / "Sin size gordo.zip").exists()
        assert gateway.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("file_name", ["mod-429.zip", "mod-502.zip", "mod-503.zip", "timeout-fix.zip"])
    async def test_exceso_del_techo_de_respaldo_no_se_reintenta_aunque_el_nombre_parezca_reintentable(
        self, tmp_path: pathlib.Path, file_name: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Propiedad anclada contra el caso adversarial (review del PR #445):
        exceso de techo ⇒ UN único intento, cualquiera sea el file_name.

        `_should_retry_nexus` clasificaba los ``DownloadError`` parseando
        sustratos del texto, y el mensaje del techo inserta el ``file_name``
        externo (validado solo como componente de ruta seguro): un nombre
        legítimo con ``429``/``502``/``503``/``timeout`` convertía un abort
        no recuperable en hasta 5 intentos del mismo tráfico descontrolado.
        La clasificación del exceso de tamaño es por TIPO
        (``DownloadSizeLimitError``), no por texto.
        """
        import sky_claw.app.scraper.nexus_downloader as nexus_mod

        monkeypatch.setattr(nexus_mod, "_NEXUS_FALLBACK_MAX_BYTES", 32)
        resp = _make_aiohttp_response(content=b"r" * 64)
        gateway = MagicMock()
        gateway.request = AsyncMock(return_value=resp)
        session = _make_session(resp)
        d = _make_downloader(tmp_path, gateway=gateway, chunk_size=8)
        fi = _make_file_info(file_name=file_name, size_bytes=0, md5="")

        with pytest.raises(DownloadSizeLimitError):
            await d.download(fi, session)

        assert gateway.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("file_name", ["mod-503-fix.zip", "timeout-fix.zip"])
    async def test_exceso_del_size_declarado_no_se_reintenta_aunque_el_nombre_parezca_reintentable(
        self, tmp_path: pathlib.Path, file_name: str
    ) -> None:
        """El mismo defecto potencial existía en el límite con size declarado:
        el mensaje también inserta el ``file_name`` externo. Exceso ⇒ 1 intento."""
        declarado = 16
        resp = _make_aiohttp_response(content=b"s" * (declarado * 4))
        gateway = MagicMock()
        gateway.request = AsyncMock(return_value=resp)
        session = _make_session(resp)
        d = _make_downloader(tmp_path, gateway=gateway, chunk_size=8)
        fi = _make_file_info(file_name=file_name, size_bytes=declarado, md5="")

        with pytest.raises(DownloadSizeLimitError):
            await d.download(fi, session)

        assert gateway.request.await_count == 1

    @pytest.mark.asyncio
    async def test_url_con_espacios_y_parentesis_se_encoda_antes_del_gateway(self, tmp_path: pathlib.Path) -> None:
        """El CDN de Nexus sirve el file_name crudo (espacios, paréntesis) en la URL.

        ``NetworkGateway`` rechaza URLs con whitespace a propósito (defensa contra
        header injection): el cliente debe URL-encodear antes de mandarla. Cazado
        en el smoke E2E premium (blueprint Fase 5): con key sin premium la ruta
        nunca llegaba al CDN (FREE_FALLBACK) y los mocks usaban URLs limpias.
        """
        content = b"payload real"
        resp = _make_aiohttp_response(content=content)
        gateway = MagicMock()
        gateway.request = AsyncMock(return_value=resp)
        session = _make_session(resp)
        d = _make_downloader(tmp_path, gateway=gateway)
        fi = _make_file_info(
            file_name="All in one (all game versions)-32444-11-1770897704.zip",
            size_bytes=len(content),
            md5="",
            download_url=(
                "https://cf-files.nexusmods.com/cdn/1704/32444/"
                "All in one (all game versions)-32444-11-1770897704.zip"
                "?expires=1786070177&md5=m_CiEYt07OgtSFtHOQdvsw&user_id=207416661"
            ),
        )

        dest = await d.download(fi, session)

        assert dest.exists()
        url_enviada = gateway.request.await_args_list[0].args[1]  # la 2.ª es md5_search
        assert " " not in url_enviada, url_enviada
        assert "(" not in url_enviada, url_enviada
        assert "%20" in url_enviada
        assert "%28" in url_enviada
        # Los parámetros de query sobreviven intactos (sin doble-encode).
        assert "expires=1786070177" in url_enviada
        assert "md5=m_CiEYt07OgtSFtHOQdvsw" in url_enviada
        assert urlparse(url_enviada).hostname == "cf-files.nexusmods.com"

    @pytest.mark.asyncio
    async def test_url_con_porcentaje_en_filename_se_encoda_y_query_intacta(self, tmp_path: pathlib.Path) -> None:
        """El % literal del filename (válido en Windows, caso real del smoke) se
        percent-encodes en el path; la query de firma del CDN sobrevive intacta.

        Límite documentado: '# ' y '?' son separadores de fragment/query para
        urlsplit — una URL del CDN con esos caracteres crudos en el path sería
        malformada DE ORIGEN (el CDN debe encodearlos al generarla); no se
        intenta reparar URLs rotas del servidor.
        """
        content = b"payload real"
        resp = _make_aiohttp_response(content=content)
        gateway = MagicMock()
        gateway.request = AsyncMock(return_value=resp)
        session = _make_session(resp)
        d = _make_downloader(tmp_path, gateway=gateway)
        fi = _make_file_info(
            file_name="100% Armor (v2)-42-1-0.zip",
            size_bytes=len(content),
            md5="",
            download_url=(
                "https://cf-files.nexusmods.com/cdn/1704/42/100% Armor (v2)-42-1-0.zip?expires=1786070177&md5=abc123"
            ),
        )

        dest = await d.download(fi, session)

        assert dest.exists()
        url_enviada = gateway.request.await_args_list[0].args[1]  # la 2.ª es md5_search
        assert "%25" in url_enviada, f"el % literal debe encodearse: {url_enviada}"
        assert "%28" in url_enviada, f"el ( debe encodearse: {url_enviada}"
        # La query sobrevive byte a byte (igualdad exacta, no fragmentos).
        assert urlparse(url_enviada).query == "expires=1786070177&md5=abc123", url_enviada

    @pytest.mark.asyncio
    async def test_url_con_escapes_preexistentes_no_se_doblan(self, tmp_path: pathlib.Path) -> None:
        """Escapes %HH ya válidos en el path del CDN (p.ej. %20) se preservan SIN
        doblarse (%20 → %2520 rompería la firma) — hallazgo de review del PR #442."""
        content = b"payload real"
        resp = _make_aiohttp_response(content=content)
        gateway = MagicMock()
        gateway.request = AsyncMock(return_value=resp)
        session = _make_session(resp)
        d = _make_downloader(tmp_path, gateway=gateway)
        fi = _make_file_info(
            file_name="Mod Con Espacios-42-1-0.zip",
            size_bytes=len(content),
            md5="",
            download_url=(
                "https://cf-files.nexusmods.com/cdn/1704/42/Mod%20Con%20Espacios-42-1-0.zip"
                "?expires=1786070177&md5=abc123"
            ),
        )

        dest = await d.download(fi, session)

        assert dest.exists()
        url_enviada = gateway.request.await_args_list[0].args[1]  # la 2.ª es md5_search
        partes = urlparse(url_enviada)
        assert partes.path == "/cdn/1704/42/Mod%20Con%20Espacios-42-1-0.zip", url_enviada
        assert "%2520" not in url_enviada, f"escape doblado: {url_enviada}"
        assert partes.query == "expires=1786070177&md5=abc123", url_enviada

    def test_quote_path_preservando_escapes_puro(self) -> None:
        """Función pura: segmentos crudos se encodan, %HH válidos se preservan,
        % literal se encodea a %25."""
        from sky_claw.app.scraper.nexus_downloader import _quote_path_preservando_escapes

        assert _quote_path_preservando_escapes("/a b/(c).zip") == "/a%20b/%28c%29.zip"
        assert _quote_path_preservando_escapes("/Mod%20Con%20Espacios.zip") == "/Mod%20Con%20Espacios.zip"
        assert _quote_path_preservando_escapes("/100% Armor.zip") == "/100%25%20Armor.zip"
        assert _quote_path_preservando_escapes("/x%2Fy") == "/x%2Fy"  # %2F válido preservado
        assert _quote_path_preservando_escapes("/a%zz") == "/a%25zz"  # %zz NO es escape válido

    @pytest.mark.asyncio
    async def test_url_con_autoridad_malformada_lanza_download_error(self, tmp_path: pathlib.Path) -> None:
        """urlsplit con autoridad malformada (p.ej. corchetes sin cerrar) → DownloadError
        claro con el file_name, sin la URL cruda en el mensaje."""
        resp = _make_aiohttp_response(content=b"x")
        gateway = MagicMock()
        gateway.request = AsyncMock(return_value=resp)
        session = _make_session(resp)
        d = _make_downloader(tmp_path, gateway=gateway)
        fi = _make_file_info(
            file_name="raro.zip",
            size_bytes=1,
            md5="",
            download_url="https://[malformada",
        )

        with pytest.raises(DownloadError, match="raro.zip"):
            await d.download(fi, session)
        assert gateway.request.await_count == 0

    @pytest.mark.parametrize("file_name", ["timeout-fix.zip", "mod-503-fix.zip"])
    def test_url_malformada_no_se_reintenta_por_substrings_del_nombre(self, file_name: str) -> None:
        """El nombre externo no puede reclasificar como transitorio un abort determinístico."""
        from sky_claw.app.scraper import nexus_downloader as downloader_module

        assert hasattr(downloader_module, "MalformedDownloadUrlError")
        error_type = downloader_module.MalformedDownloadUrlError
        exc = error_type(f"URL inválida para {file_name}")

        assert downloader_module._should_retry_nexus(exc) is False

    @pytest.mark.asyncio
    async def test_successful_download_no_md5(self, tmp_path: pathlib.Path) -> None:
        content = b"hello world data"
        resp = _make_aiohttp_response(content=content)
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="test.zip",
            size_bytes=len(content),
            md5="",
            download_url="https://premium-files.nexusmods.com/test.zip",
        )
        dest = await d.download(fi, session)
        assert dest.exists()
        assert dest.read_bytes() == content

    @pytest.mark.asyncio
    async def test_successful_download_md5_valid(self, tmp_path: pathlib.Path) -> None:
        content = b"skyrim mod data bytes"
        md5 = _md5_of(content)
        resp = _make_aiohttp_response(content=content)
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="mod.zip",
            size_bytes=len(content),
            md5=md5,
            download_url="https://premium-files.nexusmods.com/mod.zip",
        )
        dest = await d.download(fi, session)
        assert dest.exists()
        assert dest.read_bytes() == content

    @pytest.mark.asyncio
    async def test_md5_mismatch_raises_and_cleans_up(self, tmp_path: pathlib.Path) -> None:
        content = b"real data"
        # Provide 5 responses for 5 retry attempts (MD5ValidationError triggers retries)
        responses = [_make_aiohttp_response(content=content) for _ in range(5)]
        session = _make_session(*responses)
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="bad.zip",
            size_bytes=len(content),
            md5="0000000000000000000000000000000000",
            download_url="https://premium-files.nexusmods.com/bad.zip",
        )
        with pytest.raises(MD5ValidationError, match="MD5 mismatch"):
            await d.download(fi, session)
        # File must be cleaned up
        assert not (d.staging_dir / "bad.zip").exists()

    @pytest.mark.asyncio
    async def test_network_error_raises_download_error_and_cleans_up(self, tmp_path: pathlib.Path) -> None:
        resp = MagicMock()
        resp.status = 200
        resp.headers = {}
        resp.raise_for_status = MagicMock()
        resp.content = MagicMock()

        async def _bad_iter(size: int):
            yield b"partial"
            raise aiohttp.ClientError("connection reset")

        resp.content.iter_chunked = _bad_iter
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=False)
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="net_fail.zip",
            download_url="https://premium-files.nexusmods.com/net_fail.zip",
        )
        with pytest.raises(DownloadError):
            await d.download(fi, session)
        assert not (d.staging_dir / "net_fail.zip").exists()

    @pytest.mark.asyncio
    async def test_progress_callback_called(self, tmp_path: pathlib.Path) -> None:
        content = b"a" * 3000
        resp = _make_aiohttp_response(content=content)
        session = _make_session(resp)
        # Use a chunk size of 1000 so callback is called 3 times.
        d = _make_downloader(tmp_path, chunk_size=1000)
        fi = _make_file_info(
            file_name="prog.zip",
            size_bytes=3000,
            download_url="https://premium-files.nexusmods.com/prog.zip",
        )
        calls: list[float] = []

        async def cb(p: DownloadProgress) -> None:
            calls.append(p.percent)

        await d.download(fi, session, progress_cb=cb)
        assert len(calls) == 3
        assert calls[-1] == pytest.approx(100.0)

    @pytest.mark.asyncio
    async def test_content_length_used_when_size_zero(self, tmp_path: pathlib.Path) -> None:
        content = b"data"
        resp = _make_aiohttp_response(
            content=content,
            headers={"Content-Length": str(len(content))},
        )
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="cl.zip",
            size_bytes=0,
            download_url="https://premium-files.nexusmods.com/cl.zip",
        )
        progress_calls: list[DownloadProgress] = []

        async def cb(p: DownloadProgress) -> None:
            progress_calls.append(DownloadProgress(p.file_name, p.total_bytes, p.downloaded_bytes))

        await d.download(fi, session, progress_cb=cb)
        assert progress_calls[0].total_bytes == len(content)

    @pytest.mark.asyncio
    async def test_successful_download_sha256_valid(self, tmp_path: pathlib.Path) -> None:
        """Verifica que la validación SHA256 funciona correctamente."""
        content = b"skyrim mod data with sha256"
        sha256 = _sha256_of(content)
        resp = _make_aiohttp_response(content=content)
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="mod_sha256.zip",
            size_bytes=len(content),
            md5="",  # Sin MD5, solo SHA256
            sha256=sha256,
            download_url="https://premium-files.nexusmods.com/mod_sha256.zip",
        )
        dest = await d.download(fi, session)
        assert dest.exists()
        assert dest.read_bytes() == content

    @pytest.mark.asyncio
    async def test_sha256_mismatch_raises_and_cleans_up(self, tmp_path: pathlib.Path) -> None:
        """Verifica que SHA256 mismatch limpia el archivo y lanza HashValidationError."""
        content = b"real data for sha256"
        # Provide 5 responses for 5 retry attempts
        responses = [_make_aiohttp_response(content=content) for _ in range(5)]
        session = _make_session(*responses)
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="bad_sha256.zip",
            size_bytes=len(content),
            md5="",
            sha256="0" * 64,  # SHA256 incorrecto
            download_url="https://premium-files.nexusmods.com/bad_sha256.zip",
        )
        with pytest.raises(HashValidationError, match="SHA256 mismatch"):
            await d.download(fi, session)
        # File must be cleaned up
        assert not (d.staging_dir / "bad_sha256.zip").exists()

    @pytest.mark.asyncio
    async def test_hash_validation_error_is_alias_for_md5(self, tmp_path: pathlib.Path) -> None:
        """Verifica que HashValidationError es compatible con MD5ValidationError (alias hacia atrás)."""
        content = b"test alias"
        responses = [_make_aiohttp_response(content=content) for _ in range(5)]
        session = _make_session(*responses)
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="alias_test.zip",
            size_bytes=len(content),
            md5="wrongmd5hash00000000000000000",
            download_url="https://premium-files.nexusmods.com/alias_test.zip",
        )
        # Ambos deben funcionar: HashValidationError y MD5ValidationError
        with pytest.raises(HashValidationError):
            await d.download(fi, session)
        assert not (d.staging_dir / "alias_test.zip").exists()

    @pytest.mark.asyncio
    async def test_dual_hash_validation_md5_and_sha256(self, tmp_path: pathlib.Path) -> None:
        """Verifica cálculo dual de hashes MD5 y SHA256."""
        content = b"dual hash test content"
        md5 = _md5_of(content)
        sha256 = _sha256_of(content)
        resp = _make_aiohttp_response(content=content)
        session = _make_session(resp)
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="dual_hash.zip",
            size_bytes=len(content),
            md5=md5,
            sha256=sha256,
            download_url="https://premium-files.nexusmods.com/dual_hash.zip",
        )
        dest = await d.download(fi, session)
        assert dest.exists()
        assert dest.read_bytes() == content

    @pytest.mark.asyncio
    async def test_staging_dir_created_if_missing(self, tmp_path: pathlib.Path) -> None:
        staging = tmp_path / "deep" / "nested" / "staging"
        d = NexusDownloader(
            api_key="k",
            gateway=_make_gateway(),
            staging_dir=staging,
        )
        content = b"x"
        resp = _make_aiohttp_response(content=content)
        session = _make_session(resp)
        fi = _make_file_info(
            file_name="deep.zip",
            download_url="https://premium-files.nexusmods.com/deep.zip",
        )
        dest = await d.download(fi, session)
        assert dest.parent == staging
        assert dest.exists()

    @pytest.mark.asyncio
    async def test_gateway_authorize_called_before_download(self, tmp_path: pathlib.Path) -> None:
        gw = _make_gateway()
        content = b"bytes"
        resp = _make_aiohttp_response(content=content)
        session = _make_session(resp)
        d = NexusDownloader(api_key="k", gateway=gw, staging_dir=tmp_path / "s")
        fi = _make_file_info(
            file_name="gw.zip",
            md5=_md5_of(content),  # con md5 de Nexus no hay md5_search: sólo se autoriza el CDN
            download_url="https://premium-files.nexusmods.com/gw.zip",
        )
        with patch.object(gw, "authorize", wraps=gw.authorize) as mock_auth:
            await d.download(fi, session)
        mock_auth.assert_called_once_with("GET", fi.download_url)

    @pytest.mark.asyncio
    async def test_egress_violation_propagates(self, tmp_path: pathlib.Path) -> None:
        """A CDN URL not in the allow-list must raise EgressViolationError."""
        content = b"data"
        resp = _make_aiohttp_response(content=content)
        session = _make_session(resp)
        # Strict policy that blocks ALL hosts.
        strict_gw = NetworkGateway(EgressPolicy(allowed_hosts=frozenset(), block_private_ips=False))
        d = NexusDownloader(api_key="k", gateway=strict_gw, staging_dir=tmp_path / "s")
        fi = _make_file_info(
            file_name="blocked.zip",
            download_url="https://premium-files.nexusmods.com/blocked.zip",
        )
        with pytest.raises(EgressViolationError):
            await d.download(fi, session)


# ---------------------------------------------------------------------------
# _cleanup helper
# ---------------------------------------------------------------------------


class TestCleanup:
    @pytest.mark.asyncio
    async def test_deletes_existing_file(self, tmp_path: pathlib.Path) -> None:
        f = tmp_path / "del.zip"
        f.write_bytes(b"x")
        await _cleanup(f)
        assert not f.exists()

    @pytest.mark.asyncio
    async def test_noop_on_missing_file(self, tmp_path: pathlib.Path) -> None:
        await _cleanup(tmp_path / "nonexistent.zip")  # must not raise


# ---------------------------------------------------------------------------
# SyncEngine.enqueue_download
# ---------------------------------------------------------------------------


class TestEnqueueDownload:
    @pytest.mark.asyncio
    async def test_enqueue_runs_coroutine(self, sync_engine: SyncEngine) -> None:
        result: list[str] = []

        async def _coro() -> None:
            result.append("done")

        task = sync_engine.enqueue_download(_coro())
        assert isinstance(task, asyncio.Task)
        await task
        assert result == ["done"]

    @pytest.mark.asyncio
    async def test_multiple_downloads_enqueued(self, sync_engine: SyncEngine) -> None:
        results: list[int] = []

        async def _coro(n: int) -> None:
            results.append(n)

        tasks = [sync_engine.enqueue_download(_coro(i)) for i in range(3)]
        await asyncio.gather(*tasks)
        assert sorted(results) == [0, 1, 2]

    @pytest.mark.asyncio
    async def test_done_callback_removes_task(self, sync_engine: SyncEngine) -> None:
        async def _noop() -> None:
            pass

        task = sync_engine.enqueue_download(_noop())
        await task
        # After completion the task should be removed from _download_tasks.
        assert task not in sync_engine._download_tasks


# ---------------------------------------------------------------------------
# DownloadModParams (Pydantic)
# ---------------------------------------------------------------------------


class TestDownloadModParams:
    def test_valid(self) -> None:
        p = DownloadModParams(nexus_id=1, file_id=2)
        assert p.nexus_id == 1
        assert p.file_id == 2

    def test_nexus_id_must_be_positive(self) -> None:
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            DownloadModParams(nexus_id=0, file_id=1)

    def test_file_id_must_be_positive(self) -> None:
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            DownloadModParams(nexus_id=1, file_id=0)


# ---------------------------------------------------------------------------
# download_mod tool — schema registration
# ---------------------------------------------------------------------------


class TestDownloadModSchema:
    def test_tool_registered(self, tool_registry: AsyncToolRegistry) -> None:
        assert "download_mod" in tool_registry.tools

    def test_schema_has_required_fields(self, tool_registry: AsyncToolRegistry) -> None:
        schema = tool_registry.tools["download_mod"].input_schema
        assert "nexus_id" in schema["properties"]
        assert "file_id" in schema["properties"]
        assert schema["required"] == ["nexus_id"]

    def test_total_tools_count(self, tool_registry: AsyncToolRegistry) -> None:
        # search_mod, check_load_order, detect_conflicts, run_loot_sort,
        # install_mod, run_xedit_analysis, download_mod,
        # preview_mod_installer, install_mod_from_archive, setup_tools,
        # analyze_esp_conflicts = 11 + newly added tools.
        # Consolidation (obs #187): run_pandora_behavior / run_bodyslide_batch
        # duplicates removed (21 -> 19); run_pandora / run_bodyslide remain,
        # now backed by the M-02/M-03 runners.
        # search_nexus added (read-only NL Nexus discovery): 19 -> 20.
        # #661: generate_lods + lods_status (etapa 9 desde la superficie remota): 20 -> 22.
        # NP-A0h: diagnosticar_parallax_perfil (diagnóstico del perfil de MO2 para parallax nativo): 22 -> 23.
        # NP-A0k: evaluar_parallax_elegibilidad (elegibilidad de las salidas del generador nativo de parallax): 23 -> 24.
        # ADR 0018: auditar_plugin_nativo + admitir_plugin_nativo (xEdit Bridge): 24 -> 26.
        # PR 2c-2a: bodyslide_status (estado del trabajo de BodySlide en segundo plano): 26 -> 27.
        # PR-4b1 (ADR 0019 §2.6): run_synthesis + synthesis_status (Synthesis desde el agente): 27 -> 29.
        # PR-4b3 (ADR 0019 §2.6): fijar_preset_synthesis (SynthesisPreset del perfil activo): 29 -> 30.
        # BodySlide PR 4a: save_bodyslide_preset (preset elegido por el operador, con HITL): 30 -> 31.
        # BodySlide PR 4c-2: save_bodyslide_winner (ganador de un choque, con HITL): 31 -> 32.
        # Papelera de mods: restore_mod (deshacer de uninstall_mod): 32 -> 33.
        # diagnosticar_crash (por qué se cerró Skyrim, solo lee): 33 -> 34.
        # xEdit Bridge 1.6: 16 herramientas MCP y la captura del perfil activo.
        # xEdit Bridge 2.0: 16 herramientas nuevas del catálogo: 51 -> 67.
        # Etapa 8, estado, análisis, generación y ambos cambios de consumo.
        assert len(tool_registry.tools) == 72


# ---------------------------------------------------------------------------
# download_mod tool — missing configuration
# ---------------------------------------------------------------------------


class TestDownloadModMissingConfig:
    @pytest.mark.asyncio
    async def test_no_downloader_returns_error(
        self, adb: AsyncModRegistry, mo2: MO2Controller, sync_engine: SyncEngine
    ) -> None:
        registry = AsyncToolRegistry(
            registry=adb,
            mo2=mo2,
            sync_engine=sync_engine,
            hitl=HITLGuard(),
            downloader=None,
        )
        result = json.loads(await registry.execute("download_mod", {"nexus_id": 1, "file_id": 2}))
        assert "error" in result
        assert "downloader" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_no_hitl_returns_error(
        self,
        adb: AsyncModRegistry,
        mo2: MO2Controller,
        sync_engine: SyncEngine,
        downloader: NexusDownloader,
    ) -> None:
        registry = AsyncToolRegistry(
            registry=adb,
            mo2=mo2,
            sync_engine=sync_engine,
            hitl=None,
            downloader=downloader,
        )
        result = json.loads(await registry.execute("download_mod", {"nexus_id": 1, "file_id": 2}))
        assert "error" in result
        assert "hitl" in result["error"].lower()


# ---------------------------------------------------------------------------
# download_mod tool — get_file_info failure
# ---------------------------------------------------------------------------


class TestDownloadModMetadataFailure:
    @pytest.mark.asyncio
    async def test_metadata_error_returns_error_json(self, tool_registry: AsyncToolRegistry) -> None:
        with patch("sky_claw.app.agent.tools.nexus_tools.aiohttp.ClientSession") as mock_session_cls:
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=False)
            mock_session_cls.return_value = mock_session

            with patch.object(
                tool_registry._downloader,  # type: ignore[union-attr]
                "get_file_info",
                side_effect=DownloadError("API unreachable"),
            ):
                result = json.loads(await tool_registry.execute("download_mod", {"nexus_id": 99, "file_id": 1}))

        assert "error" in result
        assert result["nexus_id"] == 99


# ---------------------------------------------------------------------------
# download_mod tool — HITL denied / timeout
# ---------------------------------------------------------------------------


class TestDownloadModHITLDenied:
    @pytest.mark.asyncio
    async def test_denied_returns_denied_status(
        self,
        adb: AsyncModRegistry,
        mo2: MO2Controller,
        sync_engine: SyncEngine,
        downloader: NexusDownloader,
        tmp_path: pathlib.Path,
    ) -> None:
        guard = HITLGuard(notify_fn=None, timeout=5)

        registry = AsyncToolRegistry(
            registry=adb,
            mo2=mo2,
            sync_engine=sync_engine,
            hitl=guard,
            downloader=downloader,
            gateway=_make_gateway(),  # TASK-013 P1
        )

        fi = _make_file_info(nexus_id=10, file_id=20, file_name="denied.zip")

        with patch("sky_claw.app.agent.tools.nexus_tools.aiohttp.ClientSession") as mock_session_cls:
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=False)
            mock_session_cls.return_value = mock_session

            with (
                patch.object(downloader, "get_file_info", return_value=fi),
                patch.object(
                    guard,
                    "request_approval",
                    return_value=Decision.DENIED,
                ),
            ):
                result = json.loads(await registry.execute("download_mod", {"nexus_id": 10, "file_id": 20}))

        assert result["status"] == "denied"
        assert result["decision"] == "denied"
        assert result["file_name"] == "denied.zip"

    @pytest.mark.asyncio
    async def test_timeout_returns_denied_status(
        self,
        adb: AsyncModRegistry,
        mo2: MO2Controller,
        sync_engine: SyncEngine,
        downloader: NexusDownloader,
    ) -> None:
        guard = HITLGuard(notify_fn=None, timeout=5)

        registry = AsyncToolRegistry(
            registry=adb,
            mo2=mo2,
            sync_engine=sync_engine,
            hitl=guard,
            downloader=downloader,
            gateway=_make_gateway(),  # TASK-013 P1
        )
        fi = _make_file_info(nexus_id=11, file_id=21, file_name="timeout.zip")

        with patch("sky_claw.app.agent.tools.nexus_tools.aiohttp.ClientSession") as mock_session_cls:
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=False)
            mock_session_cls.return_value = mock_session

            with (
                patch.object(downloader, "get_file_info", return_value=fi),
                patch.object(
                    guard,
                    "request_approval",
                    return_value=Decision.TIMEOUT,
                ),
            ):
                result = json.loads(await registry.execute("download_mod", {"nexus_id": 11, "file_id": 21}))

        assert result["status"] == "denied"
        assert result["decision"] == "timeout"


# ---------------------------------------------------------------------------
# download_mod tool — HITL approved → enqueue
# ---------------------------------------------------------------------------


class TestDownloadModApproved:
    @pytest.mark.asyncio
    async def test_approved_enqueues_download(
        self,
        adb: AsyncModRegistry,
        mo2: MO2Controller,
        sync_engine: SyncEngine,
        downloader: NexusDownloader,
    ) -> None:
        guard = HITLGuard(notify_fn=None, timeout=5)
        registry = AsyncToolRegistry(
            registry=adb,
            mo2=mo2,
            sync_engine=sync_engine,
            hitl=guard,
            downloader=downloader,
            gateway=_make_gateway(),  # TASK-013 P1
        )
        fi = _make_file_info(
            nexus_id=55,
            file_id=77,
            file_name="approved.zip",
            size_bytes=4096,
        )

        enqueued: list[Any] = []

        def _fake_enqueue(coro: Any, context: str = "", al_completar: Any = None) -> MagicMock:
            # Este test verifica el enqueue, no la ejecución en background.
            # Cerrar la corutina dentro del mock evita que empiece después de
            # salir del patch de ClientSession y alcance la red real.
            enqueued.append(coro)
            coro.close()
            return MagicMock()

        with patch("sky_claw.app.agent.tools.nexus_tools.aiohttp.ClientSession") as mock_session_cls:
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=False)
            mock_session_cls.return_value = mock_session

            with (
                patch.object(downloader, "get_file_info", return_value=fi),
                patch.object(guard, "request_approval", return_value=Decision.APPROVED),
                patch.object(sync_engine, "enqueue_download", side_effect=_fake_enqueue),
            ):
                result = json.loads(await registry.execute("download_mod", {"nexus_id": 55, "file_id": 77}))

        assert result["status"] == "enqueued"
        assert result["nexus_id"] == 55
        assert result["file_id"] == 77
        assert result["file_name"] == "approved.zip"
        assert result["size_bytes"] == 4096
        assert len(enqueued) == 1

    @pytest.mark.asyncio
    async def test_approved_payload_incluye_el_destino_previsto(
        self,
        adb: AsyncModRegistry,
        mo2: MO2Controller,
        sync_engine: SyncEngine,
        downloader: NexusDownloader,
    ) -> None:
        guard = HITLGuard(notify_fn=None, timeout=5)
        registry = AsyncToolRegistry(
            registry=adb,
            mo2=mo2,
            sync_engine=sync_engine,
            hitl=guard,
            downloader=downloader,
            gateway=_make_gateway(),  # TASK-013 P1
        )
        fi = _make_file_info(nexus_id=1, file_id=1, file_name="f.zip")

        def _discard_enqueue(coro: Any, context: str = "", al_completar: Any = None) -> MagicMock:
            coro.close()
            return MagicMock()

        with patch("sky_claw.app.agent.tools.nexus_tools.aiohttp.ClientSession") as mock_session_cls:
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=False)
            mock_session_cls.return_value = mock_session

            with (
                patch.object(downloader, "get_file_info", return_value=fi),
                patch.object(guard, "request_approval", return_value=Decision.APPROVED),
                patch.object(sync_engine, "enqueue_download", side_effect=_discard_enqueue),
            ):
                result = json.loads(await registry.execute("download_mod", {"nexus_id": 1, "file_id": 1}))

        # Rig MVP 2026-12-07 (P14): la carpeta no es el resultado; va el destino previsto del archivo.
        assert "staging_dir" not in result
        assert result["destino_previsto"] == str(downloader.staging_dir / "f.zip")


# ---------------------------------------------------------------------------
# Config — CDN hosts in allow-list
# ---------------------------------------------------------------------------


class TestConfigCDNHosts:
    def test_premium_files_in_allowed_hosts(self) -> None:
        from sky_claw.config import ALLOWED_HOSTS

        assert ALLOWED_HOSTS.issuperset({"premium-files.nexusmods.com"})

    def test_cf_files_in_allowed_hosts(self) -> None:
        from sky_claw.config import ALLOWED_HOSTS

        assert ALLOWED_HOSTS.issuperset({"cf-files.nexusmods.com"})

    def test_premium_files_method_get_only(self) -> None:
        from sky_claw.config import ALLOWED_METHODS

        methods = ALLOWED_METHODS["premium-files.nexusmods.com"]
        assert methods == frozenset({"GET"})

    def test_cf_files_method_get_only(self) -> None:
        from sky_claw.config import ALLOWED_METHODS

        methods = ALLOWED_METHODS["cf-files.nexusmods.com"]
        assert methods == frozenset({"GET"})

    def test_download_chunk_size_constant(self) -> None:
        from sky_claw.config import NEXUS_DOWNLOAD_CHUNK_SIZE

        assert NEXUS_DOWNLOAD_CHUNK_SIZE == 1024 * 1024

    def test_download_timeout_constant(self) -> None:
        from sky_claw.config import NEXUS_DOWNLOAD_TIMEOUT_SECONDS

        assert NEXUS_DOWNLOAD_TIMEOUT_SECONDS == 600


# ---------------------------------------------------------------------------
# NetworkGateway — CDN host authorization
# ---------------------------------------------------------------------------


class TestNetworkGatewayCDN:
    @pytest.mark.asyncio
    async def test_premium_files_get_authorized(self) -> None:
        gw = NetworkGateway(EgressPolicy(block_private_ips=False))
        await gw.authorize("GET", "https://premium-files.nexusmods.com/file.zip")

    @pytest.mark.asyncio
    async def test_cf_files_get_authorized(self) -> None:
        gw = NetworkGateway(EgressPolicy(block_private_ips=False))
        await gw.authorize("GET", "https://cf-files.nexusmods.com/file.zip")

    @pytest.mark.asyncio
    async def test_premium_files_post_rejected(self) -> None:
        gw = NetworkGateway(EgressPolicy(block_private_ips=False))
        with pytest.raises(EgressViolationError):
            await gw.authorize("POST", "https://premium-files.nexusmods.com/file.zip")

    @pytest.mark.asyncio
    async def test_cf_files_post_rejected(self) -> None:
        gw = NetworkGateway(EgressPolicy(block_private_ips=False))
        with pytest.raises(EgressViolationError):
            await gw.authorize("POST", "https://cf-files.nexusmods.com/file.zip")


# ---------------------------------------------------------------------------
# F5b — todo el egress de Nexus pasa por gateway.request()
# ---------------------------------------------------------------------------


class TestGatewayRequestRouting:
    """F5b (auditoría Zero-Trust 2026-07-18): ``NexusDownloader`` enrutaba su
    egress con ``session.get()`` crudo (``allow_redirects=True`` por defecto),
    saltándose la re-autorización de host por salto y reenviando el header
    secreto ``apikey`` a cualquier host destino de un redirect. Debe pasar por
    ``gateway.request()`` — que fuerza ``allow_redirects=False``, re-autoriza
    cada ``Location`` y elimina las cabeceras sensibles en saltos cross-host.
    """

    @staticmethod
    def _routing_session(*responses: MagicMock) -> AsyncMock:
        """Sesión mock que sirve las respuestas tanto por ``request`` (camino
        nuevo, vía gateway) como por ``get`` (camino viejo), para que el test
        falle limpio en rojo antes del fix y en verde después."""
        session = AsyncMock(spec=aiohttp.ClientSession)
        session.request = AsyncMock(side_effect=list(responses))
        session.get = MagicMock(side_effect=list(responses))
        return session

    @pytest.mark.asyncio
    async def test_list_files_routes_through_gateway_request(self, tmp_path: pathlib.Path) -> None:
        resp = _make_aiohttp_response(json_data={"files": [{"file_id": 1}]})
        session = self._routing_session(resp)
        d = _make_downloader(tmp_path)
        await d.list_files(100, session)
        assert session.request.called
        assert not session.get.called

    @pytest.mark.asyncio
    async def test_get_file_info_routes_through_gateway_request(self, tmp_path: pathlib.Path) -> None:
        meta = _make_aiohttp_response(json_data={"file_name": "m.zip", "size_in_bytes": 1, "md5": ""})
        link = _make_aiohttp_response(json_data=[{"URI": "https://premium-files.nexusmods.com/m.zip"}])
        session = self._routing_session(meta, link)
        d = _make_downloader(tmp_path)
        await d.get_file_info(1, 2, session)
        assert session.request.call_count == 2
        assert not session.get.called

    @pytest.mark.asyncio
    async def test_get_download_url_routes_through_gateway_request(self, tmp_path: pathlib.Path) -> None:
        resp = _make_aiohttp_response(json_data=[{"URI": "https://premium-files.nexusmods.com/x"}])
        session = self._routing_session(resp)
        d = _make_downloader(tmp_path)
        await d._get_download_url(1, 2, session)
        assert session.request.called
        assert not session.get.called

    @pytest.mark.asyncio
    async def test_download_routes_through_gateway_request(self, tmp_path: pathlib.Path) -> None:
        content = b"payload"
        resp = _make_aiohttp_response(content=content)
        session = self._routing_session(resp)
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="r.zip",
            size_bytes=len(content),
            md5="",
            download_url="https://premium-files.nexusmods.com/r.zip",
        )
        await d.download(fi, session)
        assert session.request.called
        assert not session.get.called

    @pytest.mark.asyncio
    async def test_redirect_to_unlisted_host_is_blocked(self, tmp_path: pathlib.Path) -> None:
        """Corazón de F5b: un redirect del CDN a un host NO permitido debe
        cortarse porque el gateway re-autoriza cada salto. Con ``session.get``
        crudo, aiohttp seguía el redirect sin re-auth."""
        redirect = _make_aiohttp_response(status=302, headers={"Location": "https://evil.example.com/x"})
        session = self._routing_session(redirect)
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="r.zip",
            md5="",
            download_url="https://premium-files.nexusmods.com/r.zip",
        )
        with pytest.raises(EgressViolationError):
            await d.download(fi, session)

    @pytest.mark.asyncio
    async def test_apikey_stripped_on_cross_host_redirect(self, tmp_path: pathlib.Path) -> None:
        """La ``apikey`` no debe viajar a otro host tras un redirect, aunque el
        destino esté permitido. aiohttp no elimina headers custom; el gateway sí."""
        redirect = _make_aiohttp_response(status=302, headers={"Location": "https://cf-files.nexusmods.com/x"})
        final = _make_aiohttp_response(content=b"ok")
        seen: list[tuple[str, dict[str, str]]] = []

        async def _req(method: str, url: str, **kwargs: Any) -> MagicMock:
            seen.append((url, dict(kwargs.get("headers") or {})))
            return redirect if len(seen) == 1 else final

        session = AsyncMock(spec=aiohttp.ClientSession)
        session.request = AsyncMock(side_effect=_req)
        session.get = MagicMock(side_effect=[redirect, final])
        d = _make_downloader(tmp_path)
        fi = _make_file_info(
            file_name="r.zip",
            md5=_md5_of(b"ok"),  # con md5 de Nexus no hay md5_search: sólo los dos saltos del CDN
            size_bytes=2,
            download_url="https://premium-files.nexusmods.com/r.zip",
        )
        await d.download(fi, session)
        assert len(seen) == 2  # se re-emitió la request tras el redirect
        second_hop_headers = {k.lower() for k in seen[1][1]}
        assert "apikey" not in second_hop_headers


# ---------------------------------------------------------------------------
# Phase 1.3c — filename path-traversal hardening
# ---------------------------------------------------------------------------


from sky_claw.app.security.path_validator import PathViolationError  # noqa: E402


class TestDownloadFilenameHardening:
    """NexusDownloader must reject file_name values that escape staging_dir.

    Attack vector: MITM or rogue API response returns
    ``file_name: "../../Windows/System32/evil.dll"`` — without sanitization
    this would write outside the staging directory.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad_name",
        [
            "../../Windows/evil.dll",  # classic traversal
            "../config/settings.json",  # one-level traversal
            "sub/dir/file.zip",  # forward slash in component
            "sub\\dir\\file.zip",  # backslash separators
            "evil\x00.zip",  # NUL byte
            "evil\ninjected.zip",  # newline injection
        ],
    )
    async def test_download_hostile_filename_raises_before_io(self, tmp_path: pathlib.Path, bad_name: str) -> None:
        """PathViolationError must be raised before any filesystem or network I/O."""
        downloader = _make_downloader(tmp_path)
        file_info = _make_file_info(file_name=bad_name)

        session_mock = AsyncMock()  # must NOT be called

        with pytest.raises(PathViolationError):
            await downloader.download(file_info, session_mock)

        # No network call should have been made.
        session_mock.get.assert_not_called()

    @pytest.mark.asyncio
    async def test_download_normal_filename_resolves_inside_staging(self, tmp_path: pathlib.Path) -> None:
        """A legitimate filename must produce a path inside staging_dir."""

        downloader = _make_downloader(tmp_path)
        staging = tmp_path / "staging"
        content = b"MOD_CONTENT_BYTES"
        file_info = _make_file_info(
            file_name="SkyUI_5.2-SE.zip",
            md5=_md5_of(content),
            size_bytes=len(content),
            download_url="https://premium-files.nexusmods.com/SkyUI.zip",
        )

        session_mock = _make_session(_make_aiohttp_response(status=200, content=content))
        result = await downloader.download(file_info, session_mock)

        assert result.name == "SkyUI_5.2-SE.zip"
        assert result.is_relative_to(staging.resolve())

    @pytest.mark.asyncio
    async def test_get_file_info_strips_path_traversal_from_api_filename(self, tmp_path: pathlib.Path) -> None:
        """get_file_info must strip path components from API-returned file_name.

        A MITM returning ``file_name: "../../evil.dll"`` must end up as
        ``"evil.dll"`` in the resulting FileInfo, or raise DownloadError.
        """
        from sky_claw.app.scraper.nexus_downloader import DownloadError

        downloader = _make_downloader(tmp_path)

        # Craft a mock that returns a traversal filename from the Nexus metadata API.
        meta_resp = _make_aiohttp_response(
            status=200,
            json_data={
                "file_name": "../../evil.dll",
                "size_in_bytes": 1024,
                "md5": "",
            },
        )
        dl_link_resp = _make_aiohttp_response(
            status=200,
            json_data=[{"URI": "https://premium-files.nexusmods.com/file/100/200"}],
        )
        session_mock = _make_session(meta_resp, dl_link_resp)

        # Either the traversal is stripped to "evil.dll" (safe), OR a DownloadError
        # is raised because the sanitized name still fails validation.
        try:
            info = await downloader.get_file_info(100, 200, session_mock)
            # If we get here, the filename must have been sanitised to a safe component.
            # The result must contain no path separators and no traversal segments.
            assert "/" not in info.file_name
            assert "\\" not in info.file_name
            assert info.file_name not in (".", "..")
            parts = info.file_name.replace("\\", "/").split("/")
            assert all(p not in (".", "..") for p in parts)
        except DownloadError:
            pass  # Also acceptable — raised when the sanitised name is still unsafe


class TestManualFallbackHashValidation:
    """H-7: el fallback manual valida hash antes de aceptar el archivo."""

    async def test_validate_manual_hash_ok(self, tmp_path: pathlib.Path) -> None:
        d = _make_downloader(tmp_path)
        data = b"contenido correcto"
        f = tmp_path / "mod.zip"
        f.write_bytes(data)
        fi = _make_file_info(md5=_md5_of(data))

        # No debe lanzar; el archivo permanece.
        await d._validate_manual_hash(fi, f)
        assert f.exists()

    async def test_validate_manual_hash_mismatch_limpia_y_lanza(self, tmp_path: pathlib.Path) -> None:
        d = _make_downloader(tmp_path)
        f = tmp_path / "mod.zip"
        f.write_bytes(b"contenido corrupto")
        fi = _make_file_info(md5=_md5_of(b"contenido esperado"))

        with pytest.raises(HashValidationError, match="MD5 mismatch"):
            await d._validate_manual_hash(fi, f)
        # El archivo corrupto fue limpiado.
        assert not f.exists()

    async def test_validate_manual_hash_sin_hashes_no_lanza(self, tmp_path: pathlib.Path) -> None:
        d = _make_downloader(tmp_path)
        f = tmp_path / "mod.zip"
        f.write_bytes(b"lo que sea")
        fi = _make_file_info(md5="", sha256="")

        await d._validate_manual_hash(fi, f)  # sólo warning
        assert f.exists()

    async def test_sha256_invalido_sin_md5_avisa_y_no_valida_en_silencio(self, tmp_path: pathlib.Path, caplog) -> None:
        """Review copilot: sha256 de formato inválido + sin md5 no debe aceptar en silencio."""
        import logging

        d = _make_downloader(tmp_path)
        f = tmp_path / "mod.zip"
        f.write_bytes(b"lo que sea")
        fi = _make_file_info(md5="", sha256="no-es-un-sha256-valido")

        with caplog.at_level(logging.WARNING):
            await d._validate_manual_hash(fi, f)  # no lanza (política actual) pero avisa

        logs = "\n".join(r.getMessage() for r in caplog.records)
        assert "formato inválido" in logs
        assert "no se puede validar" in logs
        assert f.exists()

    async def test_sha256_invalido_pero_md5_valido_valida_por_md5(self, tmp_path: pathlib.Path) -> None:
        """Un sha256 malformado no anula la validación por md5: mismatch de md5 igual lanza."""
        d = _make_downloader(tmp_path)
        f = tmp_path / "mod.zip"
        f.write_bytes(b"corrupto")
        fi = _make_file_info(md5=_md5_of(b"esperado"), sha256="zz-invalido")

        with pytest.raises(HashValidationError, match="MD5 mismatch"):
            await d._validate_manual_hash(fi, f)
        assert not f.exists()

    async def test_sha256_valido_mismatch_lanza(self, tmp_path: pathlib.Path) -> None:
        """Regresión: un sha256 válido con contenido incorrecto sigue lanzando."""
        import hashlib

        d = _make_downloader(tmp_path)
        f = tmp_path / "mod.zip"
        f.write_bytes(b"corrupto")
        sha_esperado = hashlib.sha256(b"esperado").hexdigest()
        fi = _make_file_info(md5="", sha256=sha_esperado)

        with pytest.raises(HashValidationError, match="SHA256 mismatch"):
            await d._validate_manual_hash(fi, f)
        assert not f.exists()

    async def test_fallback_rechaza_archivo_corrupto_en_staging(self, tmp_path: pathlib.Path) -> None:
        """El fallback manual con un archivo de hash incorrecto en staging lanza."""
        d = _make_downloader(tmp_path)
        dest = d.staging_dir
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"corrupto")  # dest ES el path que el fallback vigila
        data_esperada = b"lo correcto"
        fi = _make_file_info(
            size_bytes=len(b"corrupto"),
            md5=_md5_of(data_esperada),
        )

        with (
            patch("webbrowser.open", return_value=True),
            pytest.raises(HashValidationError, match="MD5 mismatch"),
        ):
            await d._handle_manual_fallback(fi, dest, None)
