"""Tests for sky_claw.app.orchestrator.sync_engine."""

from __future__ import annotations

import asyncio
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from tenacity import wait_none

from sky_claw.app.db.async_registry import AsyncModRegistry
from sky_claw.app.orchestrator.sync_engine import (
    SyncConfig,
    SyncEngine,
    SyncMetrics,
    SyncResult,
    _meta_de_mo2,
)
from sky_claw.app.scraper.masterlist import (
    CircuitOpenError,
    MasterlistClient,
    MasterlistFetchError,
    MasterlistHTTPError,
)
from sky_claw.app.security.hitl import Decision
from sky_claw.app.security.network_gateway import (
    NetworkGateway,
    NetworkGatewayTimeoutError,
)
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.mo2.version_de_mod import para_mostrar
from sky_claw.local.mo2.vfs import MO2Controller

# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def _make_mo2(tmp_path: pathlib.Path, lines: str) -> MO2Controller:
    """Create a minimal MO2 layout with the given modlist content."""
    profile_dir = tmp_path / "profiles" / "Default"
    profile_dir.mkdir(parents=True)
    (profile_dir / "modlist.txt").write_text(lines, encoding="utf-8")
    validator = PathValidator(roots=[tmp_path])
    return MO2Controller(tmp_path, path_validator=validator)


def _mo2_sin_carpetas() -> MagicMock:
    """Un MO2 sin ``meta.ini``: rige lo que dice la base."""
    return MagicMock(spec=MO2Controller, mods_dir=pathlib.Path("no-existe"))


def _fake_mod_info(mod_id: int, name: str = "TestMod") -> dict[str, Any]:
    """Dict compatible con la respuesta de ``MasterlistClient.fetch_mod_info``."""
    return {
        "mod_id": mod_id,
        "name": name,
        "version": "1.0",
        "author": "author",
        "category_id": "5",
    }


def _make_retry_engine(
    error: BaseException,
    *,
    max_retries: int = 3,
) -> tuple[SyncEngine, AsyncMock, MagicMock]:
    """Construye un engine sin esperas reales y expone sus observadores."""
    fetch = AsyncMock(side_effect=error)
    masterlist = MagicMock(spec=MasterlistClient)
    masterlist.fetch_mod_info = fetch
    wait_probe = MagicMock(return_value=0)
    engine = SyncEngine(
        mo2=MagicMock(spec=MO2Controller),
        masterlist=masterlist,
        registry=AsyncMock(spec=AsyncModRegistry),
        config=SyncConfig(max_retries=max_retries),
        fetch_retry_wait=wait_probe,
    )
    return engine, fetch, wait_probe


# ------------------------------------------------------------------
# _meta_de_mo2
# ------------------------------------------------------------------


class TestExtractNexusId:
    """Sin ``meta.ini``, el ID sale del nombre de la carpeta."""

    @pytest.mark.parametrize(
        ("nombre", "esperado"),
        [
            ("SkyUI-3863-v5-2", 3863),
            ("SKSE-30150-v2-2-6", 30150),
            ("Mod-12345", 12345),
            ("JustAName", None),
            # Un solo dígito no alcanza para ser un ID de Nexus.
            ("Mod-v1-0", None),
            # ``isdigit()`` acepta estos dígitos y ``int()`` no: no pueden cortar el import.
            ("Mod-²²", None),
            # No entra en un INTEGER de SQLite.
            ("Mod-99999999999999999999", None),
        ],
    )
    def test_id_desde_el_nombre(self, tmp_path: pathlib.Path, nombre: str, esperado: int | None) -> None:
        assert _meta_de_mo2(nombre, tmp_path).nexus_id == esperado


# ------------------------------------------------------------------
# _meta_de_mo2: meta.ini de MO2
# ------------------------------------------------------------------


#: ``meta.ini`` con la forma que escribe MO2: un valor con ``%``, otro binario y ``modid`` repetido en otra sección.
_META_INI_DE_MO2 = """[General]
gameName=SkyrimSE
modid={modid}
version=5.2.0.0
category="54,"
installationFile=Mi%20Mod.7z
nexusDescription="[b]100% compatible[/b]\\nSegunda l\xednea"
color=@Variant(\\0\\0\\0\\x43\\0\\xff\\xff\\0\\0)

[installedFiles]
1\\modid=77777
1\\fileid=35407
size=1
"""


def _instalar_mod(mods_dir: pathlib.Path, nombre: str, modid: int | str) -> None:
    carpeta = mods_dir / nombre
    carpeta.mkdir(parents=True)
    (carpeta / "meta.ini").write_text(_META_INI_DE_MO2.format(modid=modid), encoding="utf-8")


class TestExtractNexusIdMeta:
    """El ID que MO2 guardó en el ``meta.ini`` de la carpeta de mods de la instancia."""

    def test_lee_el_modid_de_un_meta_ini_de_mo2(self, tmp_path: pathlib.Path) -> None:
        _instalar_mod(tmp_path, "SkyUI", 12604)

        assert _meta_de_mo2("SkyUI", tmp_path).nexus_id == 12604

    def test_el_meta_ini_le_gana_a_un_numero_del_nombre(self, tmp_path: pathlib.Path) -> None:
        """Un año en el nombre no es un ID: usarlo traería los datos de otro mod."""
        _instalar_mod(tmp_path, "Texturas - 2024", 42001)

        assert _meta_de_mo2("Texturas - 2024", tmp_path).nexus_id == 42001

    @pytest.mark.parametrize(
        "contenido",
        [
            pytest.param(b"[General]\nmodid=0\n", id="modid-cero"),
            pytest.param(b"[General]\nmodid=-1\n", id="modid-negativo"),
            pytest.param(b"[General]\nmodid=\n", id="modid-vacio"),
            pytest.param(b"[General]\nmodid=99999999999999999999\n", id="no-entra-en-sqlite"),
            pytest.param(b"[OtraSeccion]\nmodid=5\n", id="sin-general"),
            pytest.param(b"clave = valor sin seccion\n", id="corrupto"),
            pytest.param(b"", id="archivo-vacio"),
        ],
    )
    def test_meta_ini_sin_id_util_usa_el_nombre(self, tmp_path: pathlib.Path, contenido: bytes) -> None:
        for nombre in ("SinNumero", "Mod-12345"):
            (tmp_path / nombre).mkdir()
            (tmp_path / nombre / "meta.ini").write_bytes(contenido)

        assert _meta_de_mo2("SinNumero", tmp_path).nexus_id is None
        assert _meta_de_mo2("Mod-12345", tmp_path).nexus_id == 12345

    def test_meta_ini_que_no_es_utf8_conserva_el_id(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "Viejo").mkdir()
        (tmp_path / "Viejo" / "meta.ini").write_bytes("[General]\ncomments=ñandú\nmodid=42001\n".encode("latin-1"))

        assert _meta_de_mo2("Viejo", tmp_path).nexus_id == 42001

    def test_meta_ini_que_no_se_puede_leer_no_corta(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "Raro" / "meta.ini").mkdir(parents=True)

        assert _meta_de_mo2("Raro", tmp_path).nexus_id is None


# ------------------------------------------------------------------
# Fixture: AsyncModRegistry con SQLite temporal
# ------------------------------------------------------------------


@pytest.fixture()
async def adb(tmp_path: pathlib.Path) -> AsyncModRegistry:
    registry = AsyncModRegistry(db_path=tmp_path / "sync_test.db")
    await registry.open()
    yield registry  # type: ignore[misc]
    await registry.close()


# ------------------------------------------------------------------
# SyncEngine — ciclo run() (producer-consumer)
# ------------------------------------------------------------------


class TestMasterlistRetryPolicy:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 403, 404])
    async def test_http_permanente_hace_un_intento_sin_backoff(self, status: int) -> None:
        error = MasterlistHTTPError(status=status, mod_id=42, body="permanente")
        engine, fetch, wait_probe = _make_retry_engine(error)

        with pytest.raises(MasterlistHTTPError):
            await engine._safe_fetch_info(
                42,
                MagicMock(spec=aiohttp.ClientSession),
                asyncio.Semaphore(1),
            )

        assert fetch.await_count == 1
        wait_probe.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [429, 500, 503])
    async def test_http_transitorio_respeta_max_retries(self, status: int) -> None:
        error = MasterlistHTTPError(status=status, mod_id=42, body="transitorio")
        engine, fetch, _ = _make_retry_engine(error, max_retries=3)

        with pytest.raises(MasterlistHTTPError):
            await engine._safe_fetch_info(
                42,
                MagicMock(spec=aiohttp.ClientSession),
                asyncio.Semaphore(1),
            )

        assert fetch.await_count == 3

    @pytest.mark.asyncio
    async def test_circuito_abierto_hace_un_intento_sin_backoff(self) -> None:
        engine, fetch, wait_probe = _make_retry_engine(CircuitOpenError("abierto"))

        with pytest.raises(CircuitOpenError):
            await engine._safe_fetch_info(
                42,
                MagicMock(spec=aiohttp.ClientSession),
                asyncio.Semaphore(1),
            )

        assert fetch.await_count == 1
        wait_probe.assert_not_called()

    @pytest.mark.asyncio
    async def test_timeout_gateway_hace_un_intento_sin_backoff(self) -> None:
        engine, fetch, wait_probe = _make_retry_engine(
            NetworkGatewayTimeoutError("timeout seguro"),
        )

        with pytest.raises(NetworkGatewayTimeoutError):
            await engine._safe_fetch_info(
                42,
                MagicMock(spec=aiohttp.ClientSession),
                asyncio.Semaphore(1),
            )

        assert fetch.await_count == 1
        wait_probe.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            aiohttp.ClientConnectionError("sin conexión"),
            OSError("fallo DNS"),
        ],
        ids=["conexion", "dns"],
    )
    async def test_transporte_transitorio_respeta_max_retries(self, error: BaseException) -> None:
        engine, fetch, _ = _make_retry_engine(error, max_retries=3)

        with pytest.raises(type(error)):
            await engine._safe_fetch_info(
                42,
                MagicMock(spec=aiohttp.ClientSession),
                asyncio.Semaphore(1),
            )

        assert fetch.await_count == 3


class TestSyncEngineRun:
    @pytest.mark.asyncio
    async def test_full_sync_processes_mods(self, tmp_path: pathlib.Path, adb: AsyncModRegistry) -> None:
        mo2 = _make_mo2(
            tmp_path,
            "+ModA-1001-v1\n+ModB-1002-v2\n-ModC-1003-v3\n",
        )
        gw = NetworkGateway()
        masterlist = MasterlistClient(gateway=gw, api_key="fake")

        async def fake_fetch(mod_id: int, session: aiohttp.ClientSession, **_: object) -> dict[str, Any]:
            return _fake_mod_info(mod_id, f"Mod-{mod_id}")

        engine = SyncEngine(
            mo2=mo2,
            masterlist=masterlist,
            registry=adb,
            config=SyncConfig(worker_count=2, batch_size=2, max_retries=1),
            fetch_retry_wait=wait_none(),
        )

        session = MagicMock(spec=aiohttp.ClientSession)
        with patch.object(masterlist, "fetch_mod_info", side_effect=fake_fetch):
            result = await engine.run(session, profile="Default")

        assert result.processed == 3
        assert result.failed == 0

    @pytest.mark.asyncio
    async def test_network_failure_skips_mod(self, tmp_path: pathlib.Path, adb: AsyncModRegistry) -> None:
        mo2 = _make_mo2(tmp_path, "+FailMod-2001-v1\n+GoodMod-2002-v1\n")
        gw = NetworkGateway()
        masterlist = MasterlistClient(gateway=gw, api_key="fake")

        async def flaky_fetch(mod_id: int, session: aiohttp.ClientSession, **_: object) -> dict[str, Any]:
            if mod_id == 2001:
                raise MasterlistFetchError("API 503")
            return _fake_mod_info(mod_id)

        engine = SyncEngine(
            mo2=mo2,
            masterlist=masterlist,
            registry=adb,
            config=SyncConfig(worker_count=1, batch_size=10, max_retries=1),
            fetch_retry_wait=wait_none(),
        )

        session = MagicMock(spec=aiohttp.ClientSession)
        with patch.object(masterlist, "fetch_mod_info", side_effect=flaky_fetch):
            result = await engine.run(session, profile="Default")

        assert result.processed == 1
        assert result.failed == 1
        assert len(result.errors) == 1

    @pytest.mark.asyncio
    async def test_no_extractable_id_skips(self, tmp_path: pathlib.Path, adb: AsyncModRegistry) -> None:
        mo2 = _make_mo2(tmp_path, "+NoIdMod\n")
        gw = NetworkGateway()
        masterlist = MasterlistClient(gateway=gw, api_key="fake")

        engine = SyncEngine(
            mo2=mo2,
            masterlist=masterlist,
            registry=adb,
            config=SyncConfig(worker_count=1, batch_size=10, max_retries=1),
            fetch_retry_wait=wait_none(),
        )

        mock_fetch = AsyncMock(side_effect=AssertionError("should not be called"))
        session = MagicMock(spec=aiohttp.ClientSession)
        with patch.object(masterlist, "fetch_mod_info", mock_fetch):
            result = await engine.run(session, profile="Default")
        assert result.skipped == 1
        assert result.processed == 0

    @pytest.mark.asyncio
    async def test_empty_modlist(self, tmp_path: pathlib.Path, adb: AsyncModRegistry) -> None:
        mo2 = _make_mo2(tmp_path, "")
        gw = NetworkGateway()
        masterlist = MasterlistClient(gateway=gw, api_key="fake")

        engine = SyncEngine(
            mo2=mo2,
            masterlist=masterlist,
            registry=adb,
            config=SyncConfig(worker_count=2, batch_size=5),
            fetch_retry_wait=wait_none(),
        )

        session = MagicMock(spec=aiohttp.ClientSession)
        result = await engine.run(session, profile="Default")
        assert result.processed == 0
        assert result.failed == 0

    @pytest.mark.asyncio
    async def test_info_missing_mod_id_skips_mod(self, tmp_path: pathlib.Path, adb: AsyncModRegistry) -> None:
        """Si fetch_mod_info retorna dict sin 'mod_id', el mod se marca como skipped."""
        mo2 = _make_mo2(tmp_path, "+SomeMod-7001-v1\n")
        gw = NetworkGateway()
        masterlist = MasterlistClient(gateway=gw, api_key="fake")

        async def fetch_without_mod_id(mod_id: int, session: aiohttp.ClientSession, **_: object) -> dict[str, Any]:
            return {"name": "SomeMod", "version": "1.0", "author": "auth"}

        engine = SyncEngine(
            mo2=mo2,
            masterlist=masterlist,
            registry=adb,
            config=SyncConfig(worker_count=1, batch_size=10, max_retries=1),
            fetch_retry_wait=wait_none(),
        )

        session = MagicMock(spec=aiohttp.ClientSession)
        with patch.object(masterlist, "fetch_mod_info", side_effect=fetch_without_mod_id):
            result = await engine.run(session, profile="Default")

        assert result.skipped == 1
        assert result.processed == 0

    @pytest.mark.asyncio
    async def test_network_error_degrades_gracefully(self, tmp_path: pathlib.Path, adb: AsyncModRegistry) -> None:
        """Errores de red en un mod no impiden el procesamiento de los demás.

        El mod 5001 agota 1 intento con ``wait_none()`` (reraise=True) →
        ``_process_batch`` lo captura por-mod → continúa con los siguientes.
        ``result.failed == 1``, ``result.processed == 2``.
        """
        mo2 = _make_mo2(
            tmp_path,
            "+FailMod-5001-v1\n+GoodMod-5002-v1\n+GoodMod-5003-v1\n",
        )
        gw = NetworkGateway()
        masterlist = MasterlistClient(gateway=gw, api_key="fake")

        async def selective_fetch(mod_id: int, session: aiohttp.ClientSession, **_: object) -> dict[str, Any]:
            if mod_id == 5001:
                raise aiohttp.ClientError("network failure")
            return _fake_mod_info(mod_id, f"Mod-{mod_id}")

        engine = SyncEngine(
            mo2=mo2,
            masterlist=masterlist,
            registry=adb,
            config=SyncConfig(worker_count=1, batch_size=10, max_retries=1),
            fetch_retry_wait=wait_none(),
        )

        session = MagicMock(spec=aiohttp.ClientSession)
        with patch.object(masterlist, "fetch_mod_info", side_effect=selective_fetch):
            result = await engine.run(session, profile="Default")

        assert result.failed == 1
        assert result.processed == 2
        assert len(result.errors) >= 1


class TestImportarLista:
    """La lista de mods sale de MO2, sin red; Nexus sólo la completa."""

    async def test_importa_los_mods_de_la_carpeta_que_usa_la_instancia(
        self,
        tmp_path: pathlib.Path,
        adb: AsyncModRegistry,
    ) -> None:
        """Los nombres de carpeta de MO2 casi nunca traen el ID: sin leer ESA carpeta, el panel mostraba 0 mods."""
        mods_dir = tmp_path / "otro_disco" / "Mis Mods"
        _instalar_mod(mods_dir, "SkyUI", 12604)
        _instalar_mod(mods_dir, "SkyUI - parche", 12604)
        _instalar_mod(mods_dir, "Static Mesh Improvement Mod", 659)
        _instalar_mod(mods_dir, "Salida de herramienta", 0)
        _instalar_mod(mods_dir, "01 - INTERFAZ_separator", 0)
        data_root = tmp_path / "instancia"
        (data_root / "profiles" / "Default").mkdir(parents=True)
        (data_root / "profiles" / "Default" / "modlist.txt").write_text(
            "+SkyUI\n+SkyUI - parche\n-01 - INTERFAZ_separator\n-Static Mesh Improvement Mod\n+Salida de herramienta\n",
            encoding="utf-8",
        )
        (tmp_path / "MO2").mkdir()
        mo2 = MO2Controller(
            tmp_path / "MO2",
            path_validator=PathValidator(roots=[tmp_path]),
            data_root=data_root,
            mods_dir=mods_dir,
        )
        masterlist = MasterlistClient(gateway=NetworkGateway(), api_key="fake")
        engine = SyncEngine(mo2=mo2, masterlist=masterlist, registry=adb)

        with patch.object(masterlist, "fetch_mod_info", AsyncMock(side_effect=AssertionError("no consulta a Nexus"))):
            await engine.importar_lista("Default")

        # Los mismos que cuenta MO2: también los que no son de Nexus, y no los separadores con los que agrupa la lista.
        assert {(m["nexus_id"], m["name"], m["installed"], m["enabled_in_vfs"]) for m in await adb.search_mods("")} == {
            (12604, "SkyUI", True, True),
            (12604, "SkyUI - parche", True, True),
            (659, "Static Mesh Improvement Mod", True, False),
            (None, "Salida de herramienta", True, True),
        }

    async def test_a_nexus_no_se_le_pregunta_por_un_separador(
        self, tmp_path: pathlib.Path, adb: AsyncModRegistry
    ) -> None:
        mo2 = _make_mo2(tmp_path, "-01 - INTERFAZ_separator\n+SkyUI-12604-5-2\n")
        masterlist = MasterlistClient(gateway=NetworkGateway(), api_key="fake")
        fetch = AsyncMock(return_value=_fake_mod_info(12604))
        engine = SyncEngine(mo2=mo2, masterlist=masterlist, registry=adb, fetch_retry_wait=wait_none())

        with patch.object(masterlist, "fetch_mod_info", fetch):
            await engine.run(MagicMock(spec=aiohttp.ClientSession), profile="Default")

        assert [llamada.args[0] for llamada in fetch.await_args_list] == [12604]
        assert [m["name"] for m in await adb.search_mods("")] == ["SkyUI-12604-5-2"]

    async def test_la_lista_sobrevive_a_un_fallo_de_nexus_y_se_completa_despues(
        self,
        tmp_path: pathlib.Path,
        adb: AsyncModRegistry,
    ) -> None:
        mo2 = _make_mo2(tmp_path, "+Reanudable-9101-v1\n")
        masterlist = MasterlistClient(gateway=NetworkGateway(), api_key="fake")
        engine = SyncEngine(
            mo2=mo2,
            masterlist=masterlist,
            registry=adb,
            config=SyncConfig(worker_count=1, batch_size=10, max_retries=1),
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        await engine.importar_lista("Default")

        with patch.object(masterlist, "fetch_mod_info", AsyncMock(side_effect=MasterlistFetchError("no disponible"))):
            assert (await engine.run(session, profile="Default")).failed == 1
        assert [(m["name"], m["version"]) for m in await adb.search_mods("")] == [("Reanudable-9101-v1", "")]

        respuesta = AsyncMock(return_value=_fake_mod_info(9101, "Reanudable remoto"))
        with patch.object(masterlist, "fetch_mod_info", respuesta):
            assert (await engine.run(session, profile="Default")).processed == 1
        # El nombre es el de la carpeta: con el título de Nexus, el panel y el agente no encuentran el mod en MO2.
        assert [(m["name"], m["version"]) for m in await adb.search_mods("")] == [("Reanudable-9101-v1", "")]
        assert dict(await adb.get_mod(9101))["author"] == "author"


class TestSyncEngineBatchError:
    """Verifica que errores en fetch son capturados al nivel de batch."""

    @pytest.mark.asyncio
    async def test_masterlist_error_in_fetch_counts_as_batch_failure(
        self, tmp_path: pathlib.Path, adb: AsyncModRegistry
    ) -> None:
        """MasterlistFetchError (network error) en fetch → contado en result.failed.

        ``MasterlistFetchError`` SÍ está en los except estrechos de
        ``_process_batch`` y ``_consume``.  Con ``max_retries=1`` y
        ``wait_none()``, tenacity agota 1 intento → ``RetryError`` →
        capturado en per-mod → ``result.failed += 1``.  El engine no crashea.
        """
        mo2 = _make_mo2(tmp_path, "+BugMod-6001-v1\n")
        gw = NetworkGateway()
        masterlist = MasterlistClient(gateway=gw, api_key="fake")

        async def bug_fetch(mod_id: int, session: aiohttp.ClientSession, **_: object) -> dict[str, Any]:
            raise MasterlistFetchError("network error in fetch")

        engine = SyncEngine(
            mo2=mo2,
            masterlist=masterlist,
            registry=adb,
            config=SyncConfig(worker_count=1, batch_size=10, max_retries=1),
            fetch_retry_wait=wait_none(),
        )

        session = MagicMock(spec=aiohttp.ClientSession)
        with patch.object(masterlist, "fetch_mod_info", side_effect=bug_fetch):
            result = await engine.run(session, profile="Default")

        assert result.failed == 1
        assert result.processed == 0


# ------------------------------------------------------------------
# _consume: batch-level exception handler (lines 766-777)
# ------------------------------------------------------------------


class TestConsumeExceptionHandling:
    @pytest.mark.asyncio
    async def test_aiohttp_client_error_caught_at_batch_level(
        self, tmp_path: pathlib.Path, adb: AsyncModRegistry
    ) -> None:
        """aiohttp.ClientError en fetch → capturado en _consume batch-level.

        ``aiohttp.ClientError`` SÍ está en el handler estrecho de ``_consume``.
        Cuando escapa de ``_process_batch`` (agotado de ``_safe_fetch_info``),
        el batch-level handler actualiza ``result.failed`` y métricas.
        El worker continúa procesando batches siguientes — no es fail-fast.
        """
        mo2 = _make_mo2(tmp_path, "+TimeoutMod-8001-v1\n")
        gw = NetworkGateway()
        masterlist = MasterlistClient(gateway=gw, api_key="fake")

        async def timeout_fetch(mod_id: int, session: aiohttp.ClientSession, **_: object) -> dict[str, Any]:
            raise aiohttp.ClientConnectionError("simulated connection error")

        engine = SyncEngine(
            mo2=mo2,
            masterlist=masterlist,
            registry=adb,
            config=SyncConfig(worker_count=1, batch_size=10, max_retries=1),
            fetch_retry_wait=wait_none(),
        )

        session = MagicMock(spec=aiohttp.ClientSession)
        with patch.object(masterlist, "fetch_mod_info", side_effect=timeout_fetch):
            result = await engine.run(session, profile="Default")

        # aiohttp.ClientError capturado en per-mod handler → result.failed incrementado
        assert result.failed == 1
        assert result.processed == 0


# ------------------------------------------------------------------
# check_for_updates: TaskGroup except*, task.exception(), updated status
# ------------------------------------------------------------------


class TestCheckForUpdates:
    """Cubre check_for_updates, _check_and_update_mod, y _do_update."""

    @pytest.mark.asyncio
    async def test_empty_registry_returns_empty_payload(self) -> None:
        """Sin mods instalados, check_for_updates retorna payload vacío (early return)."""
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = []

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=mock_registry,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        payload = await engine.check_for_updates(session)

        assert payload.total_checked == 0
        assert payload.up_to_date_mods == []

    @pytest.mark.asyncio
    async def test_non_installed_mods_excluded(self) -> None:
        """Mods con installed=False son excluidos del ciclo."""
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = [
            {"name": "UninstalledMod", "nexus_id": 99999, "version": "1.0", "installed": False},
        ]

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=mock_registry,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        payload = await engine.check_for_updates(session)

        assert payload.total_checked == 0

    async def test_por_un_mod_que_no_es_de_nexus_no_se_pregunta(self) -> None:
        """Las dos búsquedas de actualizaciones: la del panel y la automática."""
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = [
            {"name": "Mis texturas", "nexus_id": None, "version": "", "installed": True},
        ]
        mock_masterlist = AsyncMock()
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(), masterlist=mock_masterlist, registry=mock_registry, fetch_retry_wait=wait_none()
        )
        session = MagicMock(spec=aiohttp.ClientSession)

        assert (await engine.check_for_updates(session)).total_checked == 0
        assert (await engine.detect_pending_updates(session)).checked == 0
        mock_masterlist.fetch_mod_info.assert_not_called()

    @pytest.mark.asyncio
    async def test_up_to_date_mod_in_payload(self) -> None:
        """Mod con la misma versión en Nexus aparece en up_to_date_mods."""
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = [
            {"name": "SkyUI", "nexus_id": 12021, "version": "5.2", "installed": True},
        ]
        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = AsyncMock(
            return_value={
                "mod_id": 12021,
                "name": "SkyUI",
                "version": "5.2",
                "author": "schlangster",
                "category_id": "2",
                "download_url": None,
            }
        )

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        payload = await engine.check_for_updates(session)

        assert "SkyUI" in payload.up_to_date_mods
        assert payload.total_checked == 1

    @pytest.mark.asyncio
    async def test_mod_degradado_version_desconocida_no_se_actualiza(self) -> None:
        """Una fila degradada (version='') no debe descargarse en el ciclo
        completo ni pasar por al día: no se sabe qué hay instalado."""
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = [
            {"name": "SkyUI", "nexus_id": 12021, "version": "", "installed": True},
        ]
        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = AsyncMock(
            return_value={
                "mod_id": 12021,
                "name": "SkyUI",
                "version": "5.2",
                "author": "schlangster",
                "category_id": "2",
                "download_url": None,
            }
        )

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        payload = await engine.check_for_updates(session)

        assert payload.unknown_mods == ["SkyUI"]
        assert payload.up_to_date_mods == []
        assert payload.updated_mods == []
        assert payload.failed_mods == []

    @pytest.mark.asyncio
    async def test_newer_version_no_downloader_goes_to_failed(self) -> None:
        """Versión nueva sin downloader configurado → failed_mods."""
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = [
            {"name": "SKSE64", "nexus_id": 30150, "version": "2.1.5", "installed": True},
        ]
        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = AsyncMock(
            return_value={
                "mod_id": 30150,
                "name": "SKSE64",
                "version": "2.2.0",
                "author": "Ian Patterson",
                "category_id": "1",
                "download_url": None,
            }
        )

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        payload = await engine.check_for_updates(session)

        assert payload.total_checked == 1
        assert len(payload.failed_mods) == 1
        assert "Downloader not configured" in payload.failed_mods[0]["error"]

    @pytest.mark.asyncio
    async def test_taskgroup_propagates_bug_exception(self) -> None:
        """RuntimeError (bug inesperado) en _check_and_update_mod escapa al TaskGroup.

        ``_wrapped_worker`` solo captura errores esperados por-mod:
        ``MasterlistFetchError, CircuitOpenError, RetryError, aiohttp.ClientError,
        ValueError, OSError``.  Un ``RuntimeError`` (bug de programación) NO está en
        esa lista → escapa al ``asyncio.TaskGroup`` → ``ExceptionGroup`` propagada al
        llamador (fail-fast cooperativo).  Contrasta con ``ValueError`` que SÍ es
        capturado y aislado (otros mods siguen procesándose).
        """
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = [
            {"name": "BugMod", "nexus_id": 77777, "version": "1.0", "installed": True},
        ]

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=mock_registry,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)

        # Simular bug interno en _check_and_update_mod (no una excepción de red)
        engine._check_and_update_mod = AsyncMock(  # type: ignore[method-assign]
            side_effect=RuntimeError("Simulated internal programming bug")
        )

        # RuntimeError NO está en la lista de _wrapped_worker → TaskGroup lo propaga
        with pytest.raises(ExceptionGroup) as exc_info:
            await engine.check_for_updates(session)

        # El ExceptionGroup contiene el RuntimeError original
        assert any(isinstance(exc, RuntimeError) for exc in exc_info.value.exceptions)
        assert any("Simulated internal programming bug" in str(exc) for exc in exc_info.value.exceptions)

    @pytest.mark.asyncio
    async def test_network_error_degrades_gracefully_in_check(self) -> None:
        """aiohttp.ClientError escapando TaskGroup → except* (lines 413-417) + task.exception() (line 430).

        Sin rollback_manager, la excepción de red escapa de ``_check_and_update_mod``
        al TaskGroup, que la captura con ``except*``.  En el harvesting loop,
        ``task.exception() is not None`` → línea 430 cubierta.
        """
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = [
            {"name": "BrokenMod", "nexus_id": 11111, "version": "1.0", "installed": True},
        ]
        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = AsyncMock(side_effect=aiohttp.ClientError("network failure"))

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        payload = await engine.check_for_updates(session)

        assert payload.total_checked == 1
        assert len(payload.failed_mods) == 1
        assert "BrokenMod" in payload.failed_mods[0]["name"]

    @pytest.mark.asyncio
    async def test_null_metadata_goes_to_failed_mods(self) -> None:
        """fetch_mod_info retorna None → _check_and_update_mod regresa 'No metadata returned' (line 438)."""
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = [
            {"name": "NullMod", "nexus_id": 33333, "version": "1.0", "installed": True},
        ]
        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = AsyncMock(return_value=None)

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        payload = await engine.check_for_updates(session)

        assert payload.total_checked == 1
        assert len(payload.failed_mods) == 1
        assert "No metadata returned" in payload.failed_mods[0]["error"]

    @pytest.mark.asyncio
    async def test_hitl_rejection_goes_to_failed_mods(self) -> None:
        """HITL rechaza la descarga → _check_and_update_mod retorna error (lines 469-478)."""
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = [
            {"name": "HitlMod", "nexus_id": 44444, "version": "1.0", "installed": True},
        ]
        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = AsyncMock(
            return_value={
                "mod_id": 44444,
                "name": "HitlMod",
                "version": "2.0",
                "author": "dev",
                "category_id": "1",
                "download_url": "https://example.com/hitlmod.7z",
            }
        )
        mock_file_info = MagicMock()
        mock_file_info.download_url = "https://example.com/hitlmod.7z"

        mock_downloader = AsyncMock()
        mock_downloader.get_file_info = AsyncMock(return_value=mock_file_info)

        mock_hitl = AsyncMock()
        mock_hitl.request_approval = AsyncMock(return_value=Decision.DENIED)

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            downloader=mock_downloader,
            hitl=mock_hitl,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        payload = await engine.check_for_updates(session)

        assert payload.total_checked == 1
        assert len(payload.failed_mods) == 1
        assert "HITL" in payload.failed_mods[0]["error"]
        assert mock_hitl.request_approval.await_args.kwargs["category"] == "download"

    @pytest.mark.asyncio
    async def test_las_aprobaciones_hitl_no_se_solapan(self) -> None:
        """F7 (auditoría 2026-07-18): las aprobaciones HITL del ciclo de updates
        deben serializarse. Antes, Semaphore(15) dejaba hasta 15
        ``request_approval`` bloqueantes en vuelo a la vez, pero la GUI tiene un
        único slot pendiente: 14 prompts expiraban sin que nadie los viera. El
        fetch/descarga mantiene su concurrencia; solo la fase humana se serializa."""

        class _HitlConcurrenciaSpy:
            def __init__(self) -> None:
                self.en_vuelo = 0
                self.max_en_vuelo = 0

            async def request_approval(self, **kwargs: object) -> Decision:
                self.en_vuelo += 1
                self.max_en_vuelo = max(self.max_en_vuelo, self.en_vuelo)
                try:
                    # Ceder varias veces: si NO estuvieran serializadas, los otros
                    # lifecycles llegarían a este punto y en_vuelo subiría.
                    for _ in range(5):
                        await asyncio.sleep(0)
                finally:
                    self.en_vuelo -= 1
                return Decision.APPROVED

        mods = [{"name": f"Mod{i}", "nexus_id": 1000 + i, "version": "1.0", "installed": True} for i in range(3)]
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = mods
        mock_registry.upsert_mod = AsyncMock()
        mock_registry.log_tasks_batch = AsyncMock()

        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = AsyncMock(
            side_effect=lambda nexus_id, _session, **_: {
                "mod_id": nexus_id,
                "name": f"Mod{nexus_id - 1000}",
                "version": "2.0",
                "author": "dev",
                "category_id": "1",
                "download_url": f"https://example.com/{nexus_id}.7z",
            }
        )
        mock_downloader = AsyncMock()
        mock_downloader.get_file_info = AsyncMock(
            side_effect=lambda nexus_id, _v, _s: MagicMock(download_url=f"https://example.com/{nexus_id}.7z")
        )
        mock_downloader.download = AsyncMock(return_value=pathlib.Path("x.7z"))

        spy = _HitlConcurrenciaSpy()
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            downloader=mock_downloader,
            hitl=spy,  # type: ignore[arg-type]
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        payload = await engine.check_for_updates(session)

        assert payload.total_checked == 3
        assert len(payload.updated_mods) == 3  # los tres se aprueban y actualizan
        # Nunca dos prompts al operador a la vez.
        assert spy.max_en_vuelo == 1

    @pytest.mark.asyncio
    async def test_updated_mod_in_updated_mods(self) -> None:
        """Mod con versión nueva + downloader → updated_mods (line 439).

        Cubre ``if status == 'updated': payload.updated_mods.append(result)``
        y el path completo de descarga en ``_do_update`` (lines 553-593).
        """
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = [
            {"name": "OldMod", "nexus_id": 22222, "version": "1.0", "installed": True},
        ]
        mock_registry.upsert_mod = AsyncMock()
        mock_registry.log_tasks_batch = AsyncMock()

        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = AsyncMock(
            return_value={
                "mod_id": 22222,
                "name": "Título en Nexus",
                "version": "2.0",
                "author": "dev",
                "category_id": "1",
                "download_url": "https://example.com/oldmod.7z",
            }
        )

        mock_file_info = MagicMock()
        mock_file_info.download_url = "https://example.com/oldmod.7z"

        mock_downloader = AsyncMock()
        mock_downloader.get_file_info = AsyncMock(return_value=mock_file_info)
        mock_downloader.download = AsyncMock(return_value=pathlib.Path("OldMod-2.0.7z"))

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            downloader=mock_downloader,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        payload = await engine.check_for_updates(session)

        assert payload.total_checked == 1
        assert len(payload.updated_mods) == 1
        assert payload.updated_mods[0]["name"] == "OldMod"
        assert payload.updated_mods[0]["new_version"] == "2.0"
        # Sigue llamándose como su carpeta, no como la página de Nexus.
        assert mock_registry.upsert_mod.await_args.kwargs["name"] == "OldMod"

    @pytest.mark.asyncio
    async def test_orphan_download_removed_on_db_failure(self, tmp_path: pathlib.Path) -> None:
        """M-2: si la escritura en DB falla tras una descarga exitosa, el archivo se limpia."""
        import asyncio

        orphan = tmp_path / "OldMod-2.0.7z"
        orphan.write_bytes(b"descargado")

        mock_registry = AsyncMock()
        mock_registry.upsert_mod = AsyncMock(side_effect=RuntimeError("DB locked"))
        mock_registry.log_tasks_batch = AsyncMock()

        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = AsyncMock(
            return_value={"mod_id": 22222, "name": "OldMod", "version": "2.0", "author": "d", "category_id": "1"}
        )

        mock_downloader = AsyncMock()
        mock_downloader.get_file_info = AsyncMock(return_value=MagicMock(download_url="https://x/oldmod.7z"))
        mock_downloader.download = AsyncMock(return_value=orphan)

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            downloader=mock_downloader,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        mod = {"nexus_id": 22222, "version": "1.0", "name": "OldMod"}

        assert orphan.exists()
        with pytest.raises(RuntimeError, match="DB locked"):
            await engine._check_and_update_mod(mod, session, asyncio.Semaphore(1))

        # El archivo descargado no debe quedar huérfano en disco.
        assert not orphan.exists()

    @pytest.mark.asyncio
    async def test_download_kept_when_registry_already_committed(self, tmp_path: pathlib.Path) -> None:
        """T3: si upsert_mod commiteó y luego falla log_tasks_batch, NO se borra el archivo.

        upsert_mod commitea antes de log_tasks_batch; la DB ya referencia la
        descarga, así que borrarla dejaría al registry apuntando a un archivo
        ausente.
        """
        import asyncio

        downloaded = tmp_path / "Mod-2.0.7z"
        downloaded.write_bytes(b"descargado")

        mock_registry = AsyncMock()
        mock_registry.upsert_mod = AsyncMock()  # commitea OK
        mock_registry.log_tasks_batch = AsyncMock(side_effect=RuntimeError("log falló"))

        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = AsyncMock(
            return_value={"mod_id": 222, "name": "Mod", "version": "2.0", "author": "d", "category_id": "1"}
        )

        mock_downloader = AsyncMock()
        mock_downloader.get_file_info = AsyncMock(return_value=MagicMock(download_url="https://x/mod.7z"))
        mock_downloader.download = AsyncMock(return_value=downloaded)

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            downloader=mock_downloader,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        mod = {"nexus_id": 222, "version": "1.0", "name": "Mod"}

        with pytest.raises(RuntimeError, match="log falló"):
            await engine._check_and_update_mod(mod, session, asyncio.Semaphore(1))

        # La DB ya referencia el archivo → NO debe borrarse.
        assert downloaded.exists()

    @pytest.mark.asyncio
    async def test_success_no_rollback_performed_flag(self, tmp_path: pathlib.Path) -> None:
        """M-3: en el path de éxito NO se marca rollback_performed (no hubo rollback)."""
        import asyncio

        downloaded = tmp_path / "Ok-2.0.7z"
        downloaded.write_bytes(b"ok")

        mock_registry = AsyncMock()
        mock_registry.upsert_mod = AsyncMock()
        mock_registry.log_tasks_batch = AsyncMock()

        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = AsyncMock(
            return_value={"mod_id": 555, "name": "Ok", "version": "2.0", "author": "d", "category_id": "1"}
        )

        mock_downloader = AsyncMock()
        mock_downloader.get_file_info = AsyncMock(return_value=MagicMock(download_url="https://x/ok.7z"))
        mock_downloader.download = AsyncMock(return_value=downloaded)

        mock_rm = AsyncMock()

        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            downloader=mock_downloader,
            rollback_manager=mock_rm,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        mod = {"nexus_id": 555, "version": "1.0", "name": "Ok"}

        result = await engine._check_and_update_mod(mod, session, asyncio.Semaphore(1))

        assert result["status"] == "updated"
        assert result.get("rollback_performed") is not True


# ------------------------------------------------------------------
# Shutdown lifecycle (lines 234-245)
# ------------------------------------------------------------------


class TestShutdown:
    @pytest.mark.asyncio
    async def test_shutdown_no_tasks_completes_cleanly(self) -> None:
        """shutdown() con cero tareas pendientes completa sin error."""
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=AsyncMock(),
        )
        await engine.shutdown()
        assert engine._shutdown_event.is_set()

    @pytest.mark.asyncio
    async def test_shutdown_cancels_pending_download_tasks(self) -> None:
        """shutdown() cancela tareas de descarga pendientes."""
        registry = AsyncMock()
        registry.log_tasks_batch.return_value = None
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=registry,
        )

        async def long_download() -> None:
            await asyncio.sleep(9999)

        engine.enqueue_download(long_download(), context="slow-test")
        await asyncio.sleep(0)

        assert len(engine._download_tasks) > 0
        await engine.shutdown()
        assert len(engine._download_tasks) == 0


# ------------------------------------------------------------------
# execute_file_operation & _passive_pruning (sin rollback_manager)
# ------------------------------------------------------------------


class TestExecuteFileOperation:
    @pytest.mark.asyncio
    async def test_no_rollback_manager_runs_operation_directly(self, tmp_path: pathlib.Path) -> None:
        """Sin rollback_manager, execute_file_operation delega directo y retorna el resultado."""
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=AsyncMock(),
        )
        assert engine._rollback_manager is None

        async def simple_op() -> str:
            return "done"

        result = await engine.execute_file_operation(
            operation_type=None,  # type: ignore[arg-type]
            target_path=tmp_path / "dummy.txt",
            operation=simple_op(),
        )
        assert result == "done"

    @pytest.mark.asyncio
    async def test_passive_pruning_no_rollback_manager_noop(self) -> None:
        """_passive_pruning retorna inmediatamente cuando no hay rollback_manager."""
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=AsyncMock(),
        )
        await engine._passive_pruning()

    def test_get_max_backup_size_bytes_uses_config(self) -> None:
        """_get_max_backup_size_bytes retorna rollback_max_size_mb × 1024²."""
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=AsyncMock(),
            config=SyncConfig(rollback_max_size_mb=256),
        )
        assert engine._get_max_backup_size_bytes() == 256 * 1024 * 1024


# ------------------------------------------------------------------
# SyncMetrics: concurrencia y record_error
# ------------------------------------------------------------------


class TestSyncMetricsConcurrency:
    @pytest.mark.asyncio
    async def test_sync_metrics_is_thread_safe(self) -> None:
        """100 tareas concurrentes actualizan SyncMetrics sin pérdida de contadores.

        Todas las tareas compiten por el ``asyncio.Lock`` interno de
        ``increment_error_type``.  El contador final debe ser exactamente 100.
        """
        metrics = SyncMetrics()
        n = 100

        await asyncio.gather(*[metrics.increment_error_type("TestError") for _ in range(n)])

        total = await metrics.get_error_count()
        assert total == n, f"Contador esperado {n}, obtenido {total} (race condition)"
        error_types = await metrics.get_error_types()
        assert error_types.get("TestError", 0) == n

    @pytest.mark.asyncio
    async def test_record_error_increments_by_exception_type(self) -> None:
        """record_error incrementa por tipo de excepción real (lines 163-165)."""
        metrics = SyncMetrics()

        await metrics.record_error(ValueError("test"))
        await metrics.record_error(RuntimeError("other"))
        await metrics.record_error(ValueError("second"))

        assert await metrics.get_error_count() == 3
        types = await metrics.get_error_types()
        assert types["ValueError"] == 2
        assert types["RuntimeError"] == 1


# ------------------------------------------------------------------
# Model contracts (Pydantic v2 strict)
# ------------------------------------------------------------------


class TestEnqueueDownloadRegistry:
    """Cubre el handler de fallo del registry en enqueue_download (lines 752-753)."""

    @pytest.mark.asyncio
    async def test_registry_failure_is_logged_not_raised(self) -> None:
        """Si log_tasks_batch falla, el error se loguea pero no se propaga (lines 752-753)."""
        registry = AsyncMock()
        registry.log_tasks_batch = AsyncMock(side_effect=RuntimeError("DB unavailable"))
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=registry,
        )

        async def failing_download() -> None:
            raise ValueError("download error")

        engine.enqueue_download(failing_download(), context="registry-fail-test")
        # Esperar que la tarea corra
        await asyncio.sleep(0.1)

        # El engine sigue funcionando — no hubo excepción no capturada
        assert await engine.metrics.get_error_count() >= 1


class TestPassivePruningWithRollback:
    """Cubre _passive_pruning cuando rollback_manager está configurado (lines 310-331)."""

    @pytest.mark.asyncio
    async def test_passive_pruning_stats_under_limit_noop(self) -> None:
        """Si total_size_bytes <= max, no hay pruning."""
        mock_rm = MagicMock()
        stats = MagicMock()
        stats.total_size_bytes = 0
        # Use proxy method (get_snapshot_stats), not the private _snapshots attribute
        mock_rm.get_snapshot_stats = AsyncMock(return_value=stats)
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=AsyncMock(),
            rollback_manager=mock_rm,
        )
        await engine._passive_pruning()
        mock_rm.get_snapshot_stats.assert_called_once()

    @pytest.mark.asyncio
    async def test_passive_pruning_exception_is_logged_not_raised(self) -> None:
        """OSError en get_snapshot_stats es capturada y logueada."""
        mock_rm = MagicMock()
        mock_rm.get_snapshot_stats = AsyncMock(side_effect=OSError("disk error"))
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=AsyncMock(),
            rollback_manager=mock_rm,
        )
        await engine._passive_pruning()  # No debe levantar


class TestConsumeCancelledError:
    """Cubre la rama asyncio.CancelledError en _consume (line 800)."""

    @pytest.mark.asyncio
    async def test_cancelled_error_propagates_from_process_batch(self) -> None:
        """CancelledError en _process_batch se re-lanza inmediatamente (line 800)."""
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(),
            registry=AsyncMock(),
        )
        queue: asyncio.Queue[list[tuple[str, bool]] | None] = asyncio.Queue()
        await queue.put([("mod1", True)])  # batch real, no POISON
        semaphore = asyncio.Semaphore(2)
        result = SyncResult()
        session = MagicMock(spec=aiohttp.ClientSession)
        engine._process_batch = AsyncMock(side_effect=asyncio.CancelledError())  # type: ignore[method-assign]

        with pytest.raises(asyncio.CancelledError):
            await engine._consume(queue, session, semaphore, result)


class TestSyncResult:
    def test_defaults(self) -> None:
        r = SyncResult()
        assert r.processed == 0
        assert r.failed == 0
        assert r.skipped == 0
        assert r.errors == []

    def test_model_dump_json_serializable(self) -> None:
        """model_dump(mode='json') produce un dict serializable a JSON (Pydantic v2)."""
        import json

        r = SyncResult(processed=5, failed=1, errors=["mod: error"])
        dumped = r.model_dump(mode="json")
        json.dumps(dumped)
        assert dumped["processed"] == 5


class TestSyncConfig:
    def test_defaults(self) -> None:
        c = SyncConfig()
        assert c.worker_count == 4
        assert c.batch_size == 20
        assert c.max_retries == 5

    def test_custom(self) -> None:
        c = SyncConfig(worker_count=8, batch_size=50)
        assert c.worker_count == 8
        assert c.batch_size == 50

    def test_frozen_immutable(self) -> None:
        """SyncConfig es frozen=True — mutaciones lanzan ValidationError (Pydantic v2)."""
        from pydantic import ValidationError

        c = SyncConfig()
        with pytest.raises((ValidationError, TypeError, AttributeError)):
            c.worker_count = 99  # type: ignore[misc]


# ------------------------------------------------------------------
# Versión instalada + detect_pending_updates (read-only)
# ------------------------------------------------------------------


#: Lo que dicen las dos búsquedas de actualizaciones de un mod: la del panel y la automática de Telegram.
_BUSQUEDAS = ["panel", "telegram"]


class TestVersionInstalada:
    """Contra Nexus se compara la versión que MO2 tiene instalada (#1277, paso 3), en las dos búsquedas."""

    async def _buscar(
        self,
        busqueda: str,
        tmp_path: pathlib.Path,
        meta_ini: str,
        *,
        en_la_base: str = "9.9",
        en_nexus: Any = "9.9",
        id_en_la_base: int = 12604,
    ) -> tuple[str, AsyncMock]:
        """Qué se concluye del mod: ``pendiente``, ``al-dia`` o ``sin-comparar``."""
        (tmp_path / "SkyUI").mkdir()
        (tmp_path / "SkyUI" / "meta.ini").write_text(f"[General]\nmodid=12604\n{meta_ini}", encoding="utf-8")
        registro = AsyncMock()
        registro.search_mods.return_value = [
            {"name": "SkyUI", "nexus_id": id_en_la_base, "version": en_la_base, "installed": True}
        ]
        fetch = AsyncMock(return_value=_fake_mod_info(12604) | {"version": en_nexus})
        engine = SyncEngine(
            mo2=MagicMock(spec=MO2Controller, mods_dir=tmp_path),
            masterlist=AsyncMock(fetch_mod_info=fetch),
            registry=registro,
            fetch_retry_wait=wait_none(),
        )
        session = MagicMock(spec=aiohttp.ClientSession)
        if busqueda == "panel":
            pendientes = await engine.detect_pending_updates(session)
            listas = {
                "pendiente": pendientes.updates,
                "sin-comparar": pendientes.unknown,
                "al-dia": ["SkyUI"] * pendientes.up_to_date,
            }
            assert not pendientes.failed
        else:
            ciclo = await engine.check_for_updates(session)
            # Sin descargador, lo que falta actualizar sale como fallido, y no puede fallar por otra cosa.
            assert all(mod["error"] == "Downloader not configured" for mod in ciclo.failed_mods)
            listas = {
                "pendiente": ciclo.failed_mods,
                "sin-comparar": ciclo.unknown_mods,
                "al-dia": ciclo.up_to_date_mods,
            }
        conclusiones = [nombre for nombre, mods in listas.items() if mods]
        assert len(conclusiones) == 1
        return conclusiones[0], fetch

    @pytest.mark.parametrize("busqueda", _BUSQUEDAS)
    @pytest.mark.parametrize(
        ("meta_ini", "en_nexus", "conclusion"),
        [
            pytest.param("version=5.1.0.0\n", "5.2", "pendiente", id="ya-estaba-viejo-al-importar"),
            pytest.param("version=5.2.0.0\n", "5.2", "al-dia", id="la-misma-con-cuatro-numeros"),
            pytest.param("version=f1.05\n", "1.05", "al-dia", id="la-misma-con-prefijo"),
            pytest.param('version="1.0.0.0, hotfix"\n', "1.0, hotfix", "al-dia", id="la-misma-entre-comillas"),
            pytest.param("version=5.3.0.0\n", "5.2", "al-dia", id="mas-nueva-que-la-pagina"),
            pytest.param("version=5.1.0.0\n", None, "sin-comparar", id="nexus-no-dice-la-version"),
        ],
    )
    async def test_se_compara_con_la_que_dice_mo2_y_no_con_la_de_la_base(
        self, tmp_path: pathlib.Path, busqueda: str, meta_ini: str, en_nexus: Any, conclusion: str
    ) -> None:
        assert (await self._buscar(busqueda, tmp_path, meta_ini, en_nexus=en_nexus))[0] == conclusion

    @pytest.mark.parametrize("busqueda", _BUSQUEDAS)
    @pytest.mark.parametrize(
        "meta_ini",
        [
            pytest.param("version=d2024.3.15.0\n", id="mo2-no-sabe-la-version"),
            # Un parche en 1.0 no está atrasado porque la página del mod diga 5.2.
            pytest.param("version=1.0.0.0\nnexusFileStatus=3\n", id="archivo-opcional"),
            pytest.param("version=1.0.0.0\nnexusFileStatus=5\n", id="archivo-miscelaneo"),
            pytest.param("version=1.0.0.0\ngameName=Morrowind\n", id="otro-juego"),
        ],
    )
    async def test_por_lo_que_no_se_puede_comparar_no_se_pregunta(
        self, tmp_path: pathlib.Path, busqueda: str, meta_ini: str
    ) -> None:
        conclusion, fetch = await self._buscar(busqueda, tmp_path, meta_ini)

        assert conclusion == "sin-comparar"
        fetch.assert_not_awaited()

    @pytest.mark.parametrize("busqueda", _BUSQUEDAS)
    @pytest.mark.parametrize(
        ("id_en_la_base", "en_la_base", "conclusion"),
        [
            pytest.param(12604, "9.9", "al-dia", id="mismo-mod"),
            pytest.param(100, "9.9", "sin-comparar", id="la-carpeta-paso-a-otro-mod"),
            pytest.param(12604, para_mostrar("d2024.3.15.0"), "sin-comparar", id="se-habia-guardado-una-fecha"),
        ],
    )
    async def test_si_mo2_no_dice_la_version_vale_la_guardada_de_ese_mod(
        self, tmp_path: pathlib.Path, busqueda: str, id_en_la_base: int, en_la_base: str, conclusion: str
    ) -> None:
        resultado, _ = await self._buscar(busqueda, tmp_path, "", en_la_base=en_la_base, id_en_la_base=id_en_la_base)

        assert resultado == conclusion

    @pytest.mark.parametrize("busqueda", _BUSQUEDAS)
    @pytest.mark.parametrize(
        ("juego", "pagina"),
        [
            ("SkyrimSE", "skyrimspecialedition"),
            ("SkyrimVR", "skyrimspecialedition"),
            ("", "skyrimspecialedition"),
            ("Skyrim", "skyrim"),
            ("EnderalSE", "enderalspecialedition"),
            # Con el nombre largo, como aparece en un MO2 real.
            ("Skyrim Special Edition", "skyrimspecialedition"),
            ("Skyrim VR", "skyrimspecialedition"),
            ("Enderal Special Edition", "enderalspecialedition"),
        ],
    )
    async def test_se_pregunta_en_la_pagina_del_juego_del_mod(
        self, tmp_path: pathlib.Path, busqueda: str, juego: str, pagina: str
    ) -> None:
        """Cada juego numera aparte: el 12604 de Skyrim LE es otro mod que el 12604 de Special Edition."""
        _, fetch = await self._buscar(busqueda, tmp_path, f"version=1.0.0.0\ngameName={juego}\n")

        assert [llamada.kwargs["game_domain"] for llamada in fetch.await_args_list] == [pagina]

    async def test_al_completar_los_datos_tambien(self, tmp_path: pathlib.Path, adb: AsyncModRegistry) -> None:
        mo2 = _make_mo2(tmp_path, "+De LE\n+De SE\n+De otro\n")
        for nombre, juego in (("De LE", "Skyrim"), ("De SE", "SkyrimSE"), ("De otro", "Morrowind")):
            (tmp_path / "mods" / nombre).mkdir(parents=True)
            (tmp_path / "mods" / nombre / "meta.ini").write_text(
                f"[General]\nmodid=12604\nversion=1.0.0.0\ngameName={juego}\n", encoding="utf-8"
            )
        fetch = AsyncMock(return_value=_fake_mod_info(12604) | {"version": "9.9"})
        engine = SyncEngine(mo2=mo2, masterlist=AsyncMock(fetch_mod_info=fetch, circuit_state="closed"), registry=adb)

        await engine.run(MagicMock(spec=aiohttp.ClientSession), profile="Default")

        assert [llamada.kwargs["game_domain"] for llamada in fetch.await_args_list] == [
            "skyrim",
            "skyrimspecialedition",
        ]
        assert {m["name"]: m["version"] for m in await adb.search_mods("")} == {"De LE": "1.0", "De SE": "1.0"}

    async def test_un_mod_de_otro_juego_no_se_descarga_de_la_pagina_de_special_edition(self) -> None:
        descargador = AsyncMock()
        engine = SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=AsyncMock(fetch_mod_info=AsyncMock(return_value=_fake_mod_info(12604) | {"version": "2.0"})),
            registry=AsyncMock(),
            downloader=descargador,
            fetch_retry_wait=wait_none(),
        )
        mod = {"nexus_id": 12604, "version": "1.0", "name": "De LE", "game_domain": "skyrim"}

        resultado = await engine._check_and_update_mod(mod, MagicMock(spec=aiohttp.ClientSession), asyncio.Semaphore(1))

        assert resultado["status"] == "error"
        assert "2.0" in resultado["error"]
        assert descargador.method_calls == []


class TestDetectPendingUpdates:
    """Detección read-only de updates disponibles (sin descargar), para el badge."""

    def _engine(self, mods: list[dict[str, Any]], fetch: Any, downloader: Any = None) -> SyncEngine:
        mock_registry = AsyncMock()
        mock_registry.search_mods.return_value = mods
        mock_masterlist = AsyncMock()
        mock_masterlist.fetch_mod_info = fetch
        return SyncEngine(
            mo2=_mo2_sin_carpetas(),
            masterlist=mock_masterlist,
            registry=mock_registry,
            downloader=downloader,
            fetch_retry_wait=wait_none(),
        )

    @pytest.mark.asyncio
    async def test_sin_mods_trackeados_devuelve_vacio(self) -> None:
        engine = self._engine([], AsyncMock())
        result = await engine.detect_pending_updates(MagicMock(spec=aiohttp.ClientSession))
        assert result.checked == 0
        assert result.updates == []
        assert result.failed == []

    @pytest.mark.asyncio
    async def test_mod_con_version_nueva_aparece_en_updates(self) -> None:
        engine = self._engine(
            [{"name": "SkyUI", "nexus_id": 12021, "version": "5.1", "installed": True}],
            AsyncMock(return_value=_fake_mod_info(12021, "SkyUI") | {"version": "5.2"}),
        )
        result = await engine.detect_pending_updates(MagicMock(spec=aiohttp.ClientSession))
        assert result.checked == 1
        assert len(result.updates) == 1
        assert result.updates[0]["name"] == "SkyUI"
        assert result.updates[0]["local_version"] == "5.1"
        assert result.updates[0]["nexus_version"] == "5.2"
        assert result.failed == []

    @pytest.mark.asyncio
    async def test_mod_al_dia_no_aparece(self) -> None:
        engine = self._engine(
            [{"name": "SkyUI", "nexus_id": 12021, "version": "5.2", "installed": True}],
            AsyncMock(return_value=_fake_mod_info(12021, "SkyUI") | {"version": "5.2"}),
        )
        result = await engine.detect_pending_updates(MagicMock(spec=aiohttp.ClientSession))
        assert result.checked == 1
        assert result.updates == []

    @pytest.mark.asyncio
    async def test_solo_cuenta_installed(self) -> None:
        engine = self._engine(
            [
                {"name": "Activo", "nexus_id": 1, "version": "1.0", "installed": True},
                {"name": "Desinstalado", "nexus_id": 2, "version": "1.0", "installed": False},
            ],
            AsyncMock(return_value=_fake_mod_info(1, "Activo") | {"version": "2.0"}),
        )
        result = await engine.detect_pending_updates(MagicMock(spec=aiohttp.ClientSession))
        assert result.checked == 1
        assert [u["name"] for u in result.updates] == ["Activo"]

    @pytest.mark.asyncio
    async def test_nexus_version_null_no_es_update(self) -> None:
        """Si Nexus devuelve version: null, no inventar un update (str(None) sería truthy)."""
        engine = self._engine(
            [{"name": "SkyUI", "nexus_id": 12021, "version": "5.1", "installed": True}],
            AsyncMock(return_value={"mod_id": 12021, "name": "SkyUI", "version": None}),
        )
        result = await engine.detect_pending_updates(MagicMock(spec=aiohttp.ClientSession))
        assert result.checked == 1
        assert result.updates == []

    @pytest.mark.asyncio
    async def test_mod_degradado_version_desconocida_no_aparece_en_updates(self) -> None:
        """Una fila importada en modo degradado (version='') no debe reportarse
        como update aunque Nexus publique versión: sin versión local conocida no
        se puede afirmar que esté desactualizada."""
        engine = self._engine(
            [{"name": "SkyUI", "nexus_id": 12021, "version": "", "installed": True}],
            AsyncMock(return_value=_fake_mod_info(12021, "SkyUI") | {"version": "5.2"}),
        )
        result = await engine.detect_pending_updates(MagicMock(spec=aiohttp.ClientSession))
        assert result.checked == 0
        assert result.unknown == ["SkyUI"]
        assert result.updates == []

    @pytest.mark.asyncio
    async def test_fallo_de_fetch_se_aisla_en_failed(self) -> None:
        """Un mod que falla en Nexus va a `failed` sin abortar el resto."""

        async def _selective(nexus_id: int, session: Any, **_: object) -> dict[str, Any]:
            if nexus_id == 1:
                raise MasterlistFetchError("Nexus caído")
            return _fake_mod_info(nexus_id, "Bueno") | {"version": "9.9"}

        engine = self._engine(
            [
                {"name": "Roto", "nexus_id": 1, "version": "1.0", "installed": True},
                {"name": "Bueno", "nexus_id": 2, "version": "1.0", "installed": True},
            ],
            AsyncMock(side_effect=_selective),
        )
        result = await engine.detect_pending_updates(MagicMock(spec=aiohttp.ClientSession))
        assert result.checked == 2
        assert [u["name"] for u in result.updates] == ["Bueno"]
        assert len(result.failed) == 1
        assert result.failed[0]["nexus_id"] == 1

    @pytest.mark.asyncio
    async def test_timeout_gateway_se_aisla_como_fallo_del_mod(self) -> None:
        engine = self._engine(
            [{"name": "SinRed", "nexus_id": 77, "version": "1.0", "installed": True}],
            AsyncMock(side_effect=NetworkGatewayTimeoutError("timeout seguro")),
        )

        result = await engine.detect_pending_updates(MagicMock(spec=aiohttp.ClientSession))

        assert result.checked == 1
        assert result.updates == []
        assert len(result.failed) == 1
        assert result.failed[0]["nexus_id"] == 77
        assert result.failed[0]["error"] == "timeout seguro"

    def test_set_nexus_api_key_propaga_al_masterlist(self) -> None:
        """Refrescar la key la delega al MasterlistClient (review Codex #228)."""
        ml = MagicMock()
        engine = SyncEngine(mo2=_mo2_sin_carpetas(), masterlist=ml, registry=AsyncMock())
        engine.set_nexus_api_key("clave-fresca")
        ml.set_api_key.assert_called_once_with("clave-fresca")

    @pytest.mark.asyncio
    async def test_nunca_descarga(self) -> None:
        """La detección es read-only: el downloader jamás se toca."""
        downloader = MagicMock()
        engine = self._engine(
            [{"name": "SkyUI", "nexus_id": 12021, "version": "5.1", "installed": True}],
            AsyncMock(return_value=_fake_mod_info(12021, "SkyUI") | {"version": "5.2"}),
            downloader=downloader,
        )
        await engine.detect_pending_updates(MagicMock(spec=aiohttp.ClientSession))
        assert downloader.method_calls == []
