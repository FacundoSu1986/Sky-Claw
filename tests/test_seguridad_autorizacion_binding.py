"""Regresión Lote 2 de seguridad: SEC-05 (binding de descarga), SEC-08 (HITL en setup_tools) y SEC-09 (partición).

Cada caso ancla el contrato verificado en la auditoría de seguridad del 2026-12-25:
- SEC-05: ``download_mod`` no descarga si ``file_name``, ``size_bytes``, ``md5``, ``sha256``,
  ``nexus_id``, ``file_id`` o el modo CDN/manual cambiaron respecto de lo aprobado por el operador;
  si ``file_id`` era ``None``, el segundo fetch reutiliza el ``file_id`` ya aprobado.
- SEC-08: ``setup_tools`` pide aprobación humana (sin atajo de «Modo local») antes de activar en
  ``modlist.txt`` tanto para ``ngio`` como para ``community_shaders``, incluso cuando los mods ya
  estaban instalados en disco.
- SEC-09: la partición del registry en ``test_aprobacion_corridas_agente`` rechaza una tool nueva
  sin clasificar.
"""

from __future__ import annotations

import json
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry, nexus_tools
from sky_claw.app.agent.tools.external_tools import setup_tools
from sky_claw.app.agent.tools.nexus_tools import download_mod
from sky_claw.app.scraper.nexus_downloader import FileInfo
from sky_claw.app.security.hitl import Decision, HITLGuard
from sky_claw.app.security.modo_local_del_pedido import modo_local_del_pedido
from sky_claw.app.security.network_gateway import EgressPolicy, NetworkGateway
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.discovery.scanner import SkyrimEdition
from sky_claw.local.local_config import LocalConfig
from sky_claw.local.mo2.vfs import MO2Controller
from sky_claw.local.tools_installer import (
    ADDRESS_LIBRARY_MOD_NAME,
    COMMUNITY_SHADERS_MOD_NAME,
    GRASS_CACHE_HELPER_MOD_NAME,
    NGIO_MOD_NAME,
    SSE_ENGINE_FIXES_MOD_NAME,
    ModInstallResult,
    ToolsInstaller,
)
from tests._candado_libre import GestorQueConcede

# ---------------------------------------------------------------------------
# Dobles compartidos
# ---------------------------------------------------------------------------


class _SesionFalsa:
    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        self.closed = False

    async def __aenter__(self) -> _SesionFalsa:
        return self

    async def __aexit__(self, *_exc: Any) -> bool:
        return False

    async def close(self) -> None:
        self.closed = True


class _ColaFalsa:
    def __init__(self) -> None:
        self.coro: Any = None
        self.kwargs: dict[str, Any] = {}

    def enqueue_download(self, coro: Any, **kwargs: Any) -> SimpleNamespace:
        self.coro = coro
        self.kwargs = kwargs
        return SimpleNamespace(done=lambda: False)


class _DescargadorDoble:
    def __init__(self, primero: FileInfo, segundo: FileInfo) -> None:
        self.primero = primero
        self.segundo = segundo
        self.fetches: list[tuple[int, int | None]] = []
        self.descargadas: list[FileInfo] = []
        self.staging_dir = pathlib.Path("/tmp/staging-sec05")

    async def get_file_info(self, nexus_id: int, file_id: int | None, _session: Any) -> FileInfo:
        self.fetches.append((nexus_id, file_id))
        return self.primero if len(self.fetches) == 1 else self.segundo

    def pagina_de_archivo(self, info: FileInfo) -> str:
        return f"https://www.nexusmods.com/skyrimspecialedition/mods/{info.nexus_id}?file_id={info.file_id}"

    async def descargar(self, info: FileInfo, _session: Any) -> SimpleNamespace:
        self.descargadas.append(info)
        return SimpleNamespace(ruta=self.staging_dir / info.file_name, validada=True, validacion="md5")


class _GuardEspia:
    def __init__(self, decision: Decision = Decision.APPROVED) -> None:
        self.decision = decision
        self.pedidos: list[dict[str, Any]] = []

    async def request_approval(self, **kwargs: Any) -> Decision:
        self.pedidos.append(kwargs)
        return self.decision


class _Mo2Espia:
    def __init__(self, base: pathlib.Path) -> None:
        self.mods_dir = base / "mods"
        self.data_root = base
        self.activados: list[tuple[str, str]] = []

    async def inspeccionar_cambio_de_estado(self, _name: str, _profile: str, _enable: bool) -> None:
        """``None``: el perfil no nombra al mod, así que activarlo sí cambia algo."""

    async def add_mod_to_modlist(self, name: str, *, profile: str) -> None:
        self.activados.append((name, profile))


def _file_info(**cambios: Any) -> FileInfo:
    base: dict[str, Any] = {
        "nexus_id": 123,
        "file_id": 456,
        "file_name": "good.zip",
        "size_bytes": 100,
        "md5": "a" * 32,
        "sha256": "1" * 64,
        "download_url": "https://cdn.nexusmods.com/good.zip?expires=1",
    }
    base.update(cambios)
    return FileInfo(**base)


async def _ejecutar_download_mod(
    primero: FileInfo,
    segundo: FileInfo,
    *,
    file_id_pedido: int | None = 456,
) -> tuple[dict[str, Any], _DescargadorDoble, _ColaFalsa]:
    descargador = _DescargadorDoble(primero, segundo)
    cola = _ColaFalsa()
    guard = HITLGuard(timeout=5)

    async def _notificar(req: Any) -> None:
        assert await guard.respond(req.request_id, True) is True

    guard._notify = _notificar

    with (
        patch.object(nexus_tools.aiohttp, "ClientSession", _SesionFalsa),
        patch.object(nexus_tools, "GatewayTCPConnector", lambda _gateway, limit=10: None),
    ):
        respuesta = json.loads(
            await download_mod(descargador, guard, cola, primero.nexus_id, file_id_pedido, gateway=object())  # type: ignore[arg-type]
        )
    return respuesta, descargador, cola


# ---------------------------------------------------------------------------
# SEC-05 — download_mod liga la identidad aprobada a la descarga
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("campo", "nuevo_valor"),
    [
        ("file_name", "other.zip"),
        ("md5", "b" * 32),
        ("md5", ""),
        ("size_bytes", 999),
        ("file_id", 789),
        ("nexus_id", 999),
        ("sha256", "2" * 64),
        ("sha256", ""),
        ("download_url", "FREE_FALLBACK"),
    ],
    ids=[
        "file_name",
        "md5_distinto",
        "md5_vacio",
        "size_bytes",
        "file_id",
        "nexus_id",
        "sha256_distinto",
        "sha256_vacio",
        "cambio_a_manual",
    ],
)
async def test_sec05_download_mod_aborta_si_cambia_identidad_tras_aprobar(campo: str, nuevo_valor: Any) -> None:
    primero = _file_info()
    segundo = _file_info(
        **{
            campo: nuevo_valor,
            **({"download_url": "https://cdn.nexusmods.com/good.zip?expires=2"} if campo != "download_url" else {}),
        }
    )

    respuesta, descargador, cola = await _ejecutar_download_mod(primero, segundo)
    assert respuesta["status"] == "enqueued"
    assert cola.coro is not None

    with (
        patch.object(nexus_tools.aiohttp, "ClientSession", _SesionFalsa),
        patch.object(nexus_tools, "GatewayTCPConnector", lambda _gateway, limit=10: None),
        pytest.raises(RuntimeError, match="identidad del archivo") as exc_info,
    ):
        await cola.coro

    assert campo in str(exc_info.value) or (campo == "download_url" and "modo" in str(exc_info.value))
    assert descargador.descargadas == []


async def test_sec05_download_mod_aborta_si_cambia_de_manual_a_cdn() -> None:
    primero = _file_info(download_url="FREE_FALLBACK")
    segundo = _file_info(download_url="https://cdn.nexusmods.com/good.zip?expires=2")

    _respuesta, descargador, cola = await _ejecutar_download_mod(primero, segundo)

    with (
        patch.object(nexus_tools.aiohttp, "ClientSession", _SesionFalsa),
        patch.object(nexus_tools, "GatewayTCPConnector", lambda _gateway, limit=10: None),
        pytest.raises(RuntimeError, match="identidad del archivo"),
    ):
        await cola.coro

    assert descargador.descargadas == []


async def test_sec05_download_mod_file_id_none_reconsulta_el_id_aprobado() -> None:
    primero = _file_info(file_id=456)
    segundo = _file_info(file_id=456, download_url="https://cdn.nexusmods.com/good.zip?expires=2")

    _respuesta, descargador, cola = await _ejecutar_download_mod(primero, segundo, file_id_pedido=None)

    with (
        patch.object(nexus_tools.aiohttp, "ClientSession", _SesionFalsa),
        patch.object(nexus_tools, "GatewayTCPConnector", lambda _gateway, limit=10: None),
    ):
        await cola.coro

    assert descargador.fetches == [(123, None), (123, 456)]
    assert descargador.descargadas == [segundo]


async def test_sec05_download_mod_permite_refresco_de_url_con_misma_identidad() -> None:
    primero = _file_info(md5="A" * 32, sha256="F" * 64)
    segundo = _file_info(
        md5=f" {'a' * 32} ",
        sha256=f" {'f' * 64} ",
        download_url="https://cdn.nexusmods.com/good.zip?expires=2",
    )

    _respuesta, descargador, cola = await _ejecutar_download_mod(primero, segundo)

    with (
        patch.object(nexus_tools.aiohttp, "ClientSession", _SesionFalsa),
        patch.object(nexus_tools, "GatewayTCPConnector", lambda _gateway, limit=10: None),
    ):
        await cola.coro

    assert descargador.descargadas == [segundo]


# ---------------------------------------------------------------------------
# SEC-08 — setup_tools pide HITL antes de activar mods en modlist.txt
# ---------------------------------------------------------------------------


#: Con qué empieza el ``message`` cuando el operador no aprueba la activación.
PREFIJO_SIN_ACTIVAR = "Instalado en disco pero no activado en el perfil (denegada): "

#: Las dos ramas de ``setup_tools`` que activan mods, con lo que instala cada una.
MODS_POR_RAMA: dict[str, tuple[str, ...]] = {
    "ngio": (ADDRESS_LIBRARY_MOD_NAME, NGIO_MOD_NAME),
    "community_shaders": (ADDRESS_LIBRARY_MOD_NAME, SSE_ENGINE_FIXES_MOD_NAME, COMMUNITY_SHADERS_MOD_NAME),
}


def _escenario_ngio_instalado(
    tmp_path: pathlib.Path,
) -> tuple[pathlib.Path, pathlib.Path, ToolsInstaller, NetworkGateway]:
    mods_dir = tmp_path / "mods"
    mods_dir.mkdir(parents=True)
    skyrim = tmp_path / "game"
    skyrim.mkdir()
    (skyrim / "SkyrimSE.exe").write_bytes(b"MZ")
    for nombre, archivo in (
        (NGIO_MOD_NAME, "NGIO.dll"),
        (ADDRESS_LIBRARY_MOD_NAME, "version-1-6-1-0.bin"),
        (GRASS_CACHE_HELPER_MOD_NAME, "GrassCacheHelperNG.dll"),
    ):
        carpeta = mods_dir / nombre / "SKSE" / "Plugins"
        carpeta.mkdir(parents=True)
        (carpeta / archivo).write_bytes(b"sentinel")
    gateway = NetworkGateway(EgressPolicy(block_private_ips=False))
    instalador = ToolsInstaller(
        hitl=_GuardEspia(Decision.APPROVED),  # type: ignore[arg-type]
        gateway=gateway,
        path_validator=PathValidator(roots=[tmp_path]),
        lock_manager=GestorQueConcede(),
        install_ttl=60.0,
    )
    return mods_dir, skyrim, instalador, gateway


async def _correr_ngio_ya_instalado(
    tmp_path: pathlib.Path,
    *,
    hitl: Any | None,
) -> tuple[dict[str, Any], _Mo2Espia, LocalConfig]:
    mods_dir, skyrim, instalador, gateway = _escenario_ngio_instalado(tmp_path)
    mo2 = _Mo2Espia(tmp_path)
    cfg = LocalConfig(mo2_root=str(tmp_path), skyrim_path=str(skyrim))

    async def _guardar_noop(*_a: Any, **_k: Any) -> None:
        return None

    with (
        patch("sky_claw.local.discovery.scanner.detect_skyrim_edition", return_value=SkyrimEdition.AE),
        patch("sky_claw.local.local_config.guardar_config_bloqueante", _guardar_noop),
    ):
        crudo = await setup_tools(
            tools_installer=instalador,
            install_dir=tmp_path / "tools",
            local_cfg=cfg,
            config_path=tmp_path / "config.json",
            downloader=object(),
            tools=["ngio"],
            gateway=gateway,
            session=MagicMock(spec=aiohttp.ClientSession),
            mods_dir=mods_dir,
            mo2=mo2,
            profile="Default",
            lock_manager=GestorQueConcede(),
            hitl=hitl,
        )
    return json.loads(crudo)["ngio"], mo2, cfg


@pytest.mark.parametrize(
    ("hitl_factory", "espera_pedido"),
    [
        (lambda: None, False),
        (lambda: _GuardEspia(Decision.DENIED), True),
        (lambda: _GuardEspia(Decision.TIMEOUT), True),
    ],
    ids=["sin_guard", "denegado", "timeout"],
)
async def test_sec08_setup_tools_ngio_ya_instalado_no_activa_sin_aprobacion(
    tmp_path: pathlib.Path,
    hitl_factory: Any,
    espera_pedido: bool,
) -> None:
    guard = hitl_factory()
    entrada, mo2, cfg = await _correr_ngio_ya_instalado(tmp_path, hitl=guard)

    assert entrada["success"] is False
    assert entrada["status"] == "denied"
    assert entrada["activacion"] == "denegada"
    # Los mods están en disco: lo que se frenó es la activación, no `setup_tools`.
    assert entrada["message"].startswith(PREFIJO_SIN_ACTIVAR)
    assert "no se ejecutó" not in entrada["message"]
    assert mo2.activados == []
    assert cfg.ngio_mods is None
    if espera_pedido:
        assert len(guard.pedidos) == 1
        assert guard.pedidos[0]["category"] == "tool_execution"


async def test_sec08_setup_tools_ngio_modo_local_no_autoaprueba(tmp_path: pathlib.Path) -> None:
    guard = _GuardEspia(Decision.DENIED)
    with modo_local_del_pedido(True):
        entrada, mo2, cfg = await _correr_ngio_ya_instalado(tmp_path, hitl=guard)

    assert entrada["success"] is False
    assert entrada["status"] == "denied"
    assert entrada["activacion"] == "denegada"
    assert mo2.activados == []
    assert cfg.ngio_mods is None
    assert len(guard.pedidos) == 1


async def test_sec08_setup_tools_ngio_aprobado_activa_excluyendo_gch(tmp_path: pathlib.Path) -> None:
    guard = _GuardEspia(Decision.APPROVED)
    entrada, mo2, cfg = await _correr_ngio_ya_instalado(tmp_path, hitl=guard)

    assert entrada["success"] is True
    assert entrada["activacion"] == "ok"
    assert len(guard.pedidos) == 1
    pedido = guard.pedidos[0]
    assert pedido["category"] == "tool_execution"
    assert NGIO_MOD_NAME in pedido["detail"]
    assert ADDRESS_LIBRARY_MOD_NAME in pedido["detail"]
    assert "Default" in pedido["detail"]
    assert mo2.activados == [(NGIO_MOD_NAME, "Default"), (ADDRESS_LIBRARY_MOD_NAME, "Default")]
    assert cfg.ngio_mods == [NGIO_MOD_NAME, ADDRESS_LIBRARY_MOD_NAME, GRASS_CACHE_HELPER_MOD_NAME]


@pytest.mark.parametrize("aprobar", [False, True], ids=["denegado", "aprobado"])
async def test_sec08_setup_tools_community_shaders_ya_instalado_exige_hitl(
    tmp_path: pathlib.Path,
    aprobar: bool,
) -> None:
    mods_dir = tmp_path / "mods"
    mods_dir.mkdir(parents=True)
    skyrim = tmp_path / "game"
    skyrim.mkdir()
    (skyrim / "SkyrimSE.exe").write_bytes(b"MZ")
    nombres = (ADDRESS_LIBRARY_MOD_NAME, SSE_ENGINE_FIXES_MOD_NAME, COMMUNITY_SHADERS_MOD_NAME)
    instalador = MagicMock()
    instalador.ensure_community_shaders = AsyncMock(
        return_value=[
            ModInstallResult(mod_name=n, mod_dir=mods_dir / n, version="v1", already_existed=True) for n in nombres
        ]
    )
    mo2 = _Mo2Espia(tmp_path)
    cfg = LocalConfig(mo2_root=str(tmp_path), skyrim_path=str(skyrim))
    guard = _GuardEspia(Decision.APPROVED if aprobar else Decision.DENIED)

    async def _guardar_noop(*_a: Any, **_k: Any) -> None:
        return None

    with (
        patch("sky_claw.local.discovery.scanner.detect_skyrim_edition", return_value=SkyrimEdition.SE),
        patch("sky_claw.local.discovery.scanner.read_skyrim_version", return_value="1.5.97"),
        patch("sky_claw.local.local_config.guardar_config_bloqueante", _guardar_noop),
    ):
        crudo = await setup_tools(
            tools_installer=instalador,
            install_dir=tmp_path / "tools",
            local_cfg=cfg,
            config_path=tmp_path / "config.json",
            downloader=object(),
            tools=["community_shaders"],
            gateway=NetworkGateway(EgressPolicy(block_private_ips=False)),
            session=MagicMock(spec=aiohttp.ClientSession),
            mods_dir=mods_dir,
            mo2=mo2,
            profile="Default",
            lock_manager=GestorQueConcede(),
            hitl=guard,
        )

    entrada = json.loads(crudo)["community_shaders"]
    assert len(guard.pedidos) == 1
    if aprobar:
        assert entrada["success"] is True
        assert entrada["activacion"] == "ok"
        assert mo2.activados == [(n, "Default") for n in nombres]
        assert cfg.community_shaders_mods == list(nombres)
    else:
        assert entrada["success"] is False
        assert entrada["status"] == "denied"
        assert entrada["activacion"] == "denegada"
        assert mo2.activados == []
        assert cfg.community_shaders_mods is None


async def test_sec08_setup_tools_nuevo_con_activacion_denegada_persiste_mods_sin_activar(
    tmp_path: pathlib.Path,
) -> None:
    mods_dir = tmp_path / "mods"
    mods_dir.mkdir(parents=True)
    skyrim = tmp_path / "game"
    skyrim.mkdir()
    (skyrim / "SkyrimSE.exe").write_bytes(b"MZ")
    instalador = MagicMock()
    instalador.ensure_community_shaders = AsyncMock(
        return_value=[
            ModInstallResult(
                mod_name=COMMUNITY_SHADERS_MOD_NAME,
                mod_dir=mods_dir / COMMUNITY_SHADERS_MOD_NAME,
                version="v1",
                already_existed=False,
            )
        ]
    )
    mo2 = _Mo2Espia(tmp_path)
    cfg = LocalConfig(mo2_root=str(tmp_path), skyrim_path=str(skyrim))
    guard = _GuardEspia(Decision.DENIED)

    async def _guardar_noop(*_a: Any, **_k: Any) -> None:
        return None

    with (
        patch("sky_claw.local.discovery.scanner.detect_skyrim_edition", return_value=SkyrimEdition.SE),
        patch("sky_claw.local.discovery.scanner.read_skyrim_version", return_value="1.5.97"),
        patch("sky_claw.local.local_config.guardar_config_bloqueante", _guardar_noop),
    ):
        crudo = await setup_tools(
            tools_installer=instalador,
            install_dir=tmp_path / "tools",
            local_cfg=cfg,
            config_path=tmp_path / "config.json",
            downloader=object(),
            tools=["community_shaders"],
            gateway=NetworkGateway(EgressPolicy(block_private_ips=False)),
            session=MagicMock(spec=aiohttp.ClientSession),
            mods_dir=mods_dir,
            mo2=mo2,
            profile="Default",
            lock_manager=GestorQueConcede(),
            hitl=guard,
        )

    entrada = json.loads(crudo)["community_shaders"]
    assert entrada["success"] is False
    assert entrada["status"] == "denied"
    assert entrada["activacion"] == "denegada"
    assert mo2.activados == []
    # Recién descargado: decir «no se ejecutó» negaría una instalación que sí ocurrió.
    assert entrada["message"].startswith(PREFIJO_SIN_ACTIVAR)
    assert "no se ejecutó" not in entrada["message"]
    # Como quedó recién descargado en disco, el registro *_mods sí refleja la instalación.
    assert cfg.community_shaders_mods == [COMMUNITY_SHADERS_MOD_NAME]


async def _correr_con_mo2_real(
    tmp_path: pathlib.Path, herramienta: str, modlist_inicial: str, hitl: Any | None
) -> tuple[dict[str, Any], pathlib.Path]:
    """``setup_tools`` de mods ya instalados, con un ``MO2Controller`` real sobre un perfil en disco."""
    perfil = tmp_path / "MO2" / "profiles" / "Default"
    perfil.mkdir(parents=True)
    modlist = perfil / "modlist.txt"
    modlist.write_text(modlist_inicial, encoding="utf-8-sig")
    mo2 = MO2Controller(tmp_path / "MO2", path_validator=PathValidator(roots=[tmp_path]))
    skyrim = tmp_path / "game"
    skyrim.mkdir()
    (skyrim / "SkyrimSE.exe").write_bytes(b"MZ")
    instalador = MagicMock()
    resultados = [
        ModInstallResult(mod_name=n, mod_dir=mo2.mods_dir / n, version="v1", already_existed=True)
        for n in MODS_POR_RAMA[herramienta]
    ]
    setattr(instalador, f"ensure_{herramienta}", AsyncMock(return_value=resultados))

    async def _guardar_noop(*_a: Any, **_k: Any) -> None:
        return None

    with (
        patch("sky_claw.local.discovery.scanner.detect_skyrim_edition", return_value=SkyrimEdition.SE),
        patch("sky_claw.local.discovery.scanner.read_skyrim_version", return_value="1.5.97"),
        patch("sky_claw.local.local_config.guardar_config_bloqueante", _guardar_noop),
    ):
        crudo = await setup_tools(
            tools_installer=instalador,
            install_dir=tmp_path / "tools",
            local_cfg=LocalConfig(mo2_root=str(tmp_path / "MO2"), skyrim_path=str(skyrim)),
            config_path=tmp_path / "config.json",
            downloader=object(),
            tools=[herramienta],
            gateway=NetworkGateway(EgressPolicy(block_private_ips=False)),
            session=MagicMock(spec=aiohttp.ClientSession),
            mods_dir=mo2.mods_dir,
            mo2=mo2,
            profile="Default",
            lock_manager=GestorQueConcede(),
            hitl=hitl,
        )
    return json.loads(crudo)[herramienta], modlist


@pytest.mark.parametrize("herramienta", sorted(MODS_POR_RAMA))
async def test_sec08_con_los_mods_ya_activos_no_pregunta(tmp_path: pathlib.Path, herramienta: str) -> None:
    """Mismo contrato que ``toggle_mod``: sin nada que cambiar no hay nada que aprobar.

    Preguntar igual hacía que repetir ``setup_tools`` (su lista por defecto trae ``ngio``) dijera «no
    activado» de mods que ya estaban activos, si el operador no contestaba a tiempo.
    """
    nombres = MODS_POR_RAMA[herramienta]
    guard = _GuardEspia(Decision.DENIED)
    entrada, modlist = await _correr_con_mo2_real(tmp_path, herramienta, "".join(f"+{n}\n" for n in nombres), guard)

    assert guard.pedidos == []
    assert (entrada["success"], entrada["activacion"], entrada["message"]) == (True, "ok", "")
    assert entrada["status"] == "already_installed"
    assert entrada["activados"] == list(nombres)
    assert modlist.read_text(encoding="utf-8-sig") == "".join(f"+{n}\n" for n in nombres)


@pytest.mark.parametrize("herramienta", sorted(MODS_POR_RAMA))
@pytest.mark.parametrize("aprobar", [True, False], ids=["aprobado", "denegado"])
async def test_sec08_solo_se_pregunta_por_lo_que_va_a_cambiar(
    tmp_path: pathlib.Path, herramienta: str, aprobar: bool
) -> None:
    """Con una parte ya activa, el pedido nombra solo lo que falta y el resultado no la da por inactiva."""
    activo, *faltan = MODS_POR_RAMA[herramienta]
    inicial = f"+{activo}\n-{faltan[0]}\n"
    guard = _GuardEspia(Decision.APPROVED if aprobar else Decision.DENIED)
    entrada, modlist = await _correr_con_mo2_real(tmp_path, herramienta, inicial, guard)

    (pedido,) = guard.pedidos
    assert activo not in pedido["detail"]
    assert all(n in pedido["detail"] for n in faltan)
    lineas = set(modlist.read_text(encoding="utf-8-sig").splitlines())
    if aprobar:
        assert entrada["success"] is True
        assert entrada["activados"] == [activo, *faltan]
        assert {f"+{n}" for n in (activo, *faltan)} <= lineas
    else:
        assert entrada["activacion"] == "denegada"
        assert entrada["activados"] == [activo]
        assert lineas == {f"+{activo}", f"-{faltan[0]}"}


async def test_sec08_registry_pasa_hitl_a_setup_tools(tmp_path: pathlib.Path) -> None:
    guard = _GuardEspia(Decision.APPROVED)
    mo2 = _Mo2Espia(tmp_path)
    reg = AsyncToolRegistry(
        registry=None,  # type: ignore[arg-type]
        mo2=mo2,
        sync_engine=None,  # type: ignore[arg-type]
        hitl=guard,  # type: ignore[arg-type]
        tools_installer=MagicMock(),
        install_dir=tmp_path / "tools",
        gateway=MagicMock(),
    )
    with patch("sky_claw.app.agent.tools.setup_tools", new_callable=AsyncMock, return_value="{}") as mock_setup:
        await reg.execute("setup_tools", {"tools": ["ngio"]})
        assert mock_setup.await_args is not None
        assert mock_setup.await_args.kwargs["hitl"] is guard


# ---------------------------------------------------------------------------
# SEC-09 — el ancla de partición rechaza una tool nueva sin clasificar
# ---------------------------------------------------------------------------


def test_sec09_validador_de_particion_rechaza_tool_sin_clasificar() -> None:
    import tests.test_aprobacion_corridas_agente as ancla

    mo2 = MagicMock()
    mo2.root = pathlib.Path(".")
    reg = AsyncToolRegistry(registry=MagicMock(), mo2=mo2, sync_engine=MagicMock())
    ancla._validar_particion_del_registry(set(reg.tools))
    with pytest.raises(AssertionError, match="mutante_sin_clasificar"):
        ancla._validar_particion_del_registry(set(reg.tools) | {"mutante_sin_clasificar"})


def test_sec09_ancla_de_ambito_rechaza_hermano_sin_request_approval() -> None:
    """P1-B2: que una función hermana llame ``request_approval`` no salva a la que no lo llama."""
    import ast

    import tests.test_aprobacion_corridas_agente as ancla

    arbol = ast.parse(
        "async def fn_a(hitl):\n    return await hitl.request_approval()\n\nasync def fn_b(hitl):\n    return True\n"
    )
    assert ancla._verificar_request_approval_en_objetivo(arbol, "fn_a") is True
    assert ancla._verificar_request_approval_en_objetivo(arbol, "fn_b") is False
    assert ancla._verificar_request_approval_en_objetivo(arbol, "inexistente") is False


# ---------------------------------------------------------------------------
# Regresiones de la revisión adversarial (P1-B1 y P2-B4)
# ---------------------------------------------------------------------------


async def test_p1_b1_download_mod_file_id_none_error_de_metadata_no_lanza_type_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    descargador = MagicMock()
    descargador.get_file_info = AsyncMock(side_effect=RuntimeError("boom"))
    cola = _ColaFalsa()
    guard = HITLGuard(timeout=5)

    with (
        caplog.at_level("ERROR", logger="sky_claw.app.agent.tools.nexus_tools"),
        patch.object(nexus_tools.aiohttp, "ClientSession", _SesionFalsa),
        patch.object(nexus_tools, "GatewayTCPConnector", lambda _gateway, limit=10: None),
    ):
        salida = json.loads(
            await download_mod(descargador, guard, cola, 123, None, gateway=object())  # type: ignore[arg-type]
        )

    assert "Could not retrieve file metadata" in salida["error"]
    assert salida["file_id"] is None
    assert any("mod=123 file=None" in rec.getMessage() for rec in caplog.records)


@pytest.mark.parametrize("aprobar", [True, False], ids=["aprobado", "denegado"])
async def test_p1_b1_download_mod_file_id_none_muestra_y_devuelve_id_resuelto(aprobar: bool) -> None:
    primero = _file_info(file_id=456)
    segundo = _file_info(file_id=456, download_url="https://cdn.nexusmods.com/good.zip?expires=2")
    descargador = _DescargadorDoble(primero, segundo)
    cola = _ColaFalsa()
    pedidos: list[Any] = []
    guard = HITLGuard(timeout=5)

    async def _notificar(req: Any) -> None:
        pedidos.append(req)
        assert await guard.respond(req.request_id, aprobar) is True

    guard._notify = _notificar

    with (
        patch.object(nexus_tools.aiohttp, "ClientSession", _SesionFalsa),
        patch.object(nexus_tools, "GatewayTCPConnector", lambda _gateway, limit=10: None),
    ):
        salida = json.loads(
            await download_mod(descargador, guard, cola, 123, None, gateway=object())  # type: ignore[arg-type]
        )

    [req] = pedidos
    assert "file 456" in req.reason
    assert "file None" not in req.reason
    assert salida["file_id"] == 456
    if cola.coro is not None:
        cola.coro.close()


@pytest.mark.parametrize("fallo_guardado", [False, True], ids=["sin_config_path", "error_de_guardado"])
async def test_p2_b4_setup_tools_ya_instalado_denegado_no_anexa_aviso_persistencia(
    tmp_path: pathlib.Path,
    fallo_guardado: bool,
) -> None:
    from sky_claw.app.agent.tools.external_tools import _AVISO_PERSISTENCIA

    mods_dir, skyrim, instalador, gateway = _escenario_ngio_instalado(tmp_path)
    mo2 = _Mo2Espia(tmp_path)
    cfg = LocalConfig(mo2_root=str(tmp_path), skyrim_path=str(skyrim))
    guard = _GuardEspia(Decision.DENIED)

    async def _falla_guardar(*_a: Any, **_k: Any) -> None:
        raise OSError("disco lleno")

    with (
        patch("sky_claw.local.discovery.scanner.detect_skyrim_edition", return_value=SkyrimEdition.AE),
        patch("sky_claw.local.local_config.guardar_config_bloqueante", _falla_guardar),
    ):
        crudo = await setup_tools(
            tools_installer=instalador,
            install_dir=tmp_path / "tools",
            local_cfg=cfg,
            config_path=(tmp_path / "config.json") if fallo_guardado else None,
            downloader=object(),
            tools=["ngio"],
            gateway=gateway,
            session=MagicMock(spec=aiohttp.ClientSession),
            mods_dir=mods_dir,
            mo2=mo2,
            profile="Default",
            lock_manager=GestorQueConcede(),
            hitl=guard,
        )

    entrada = json.loads(crudo)["ngio"]
    assert entrada["success"] is False
    assert entrada["status"] == "denied"
    assert entrada["activacion"] == "denegada"
    assert _AVISO_PERSISTENCIA not in entrada["message"]
    assert mo2.activados == []
    assert cfg.ngio_mods is None
