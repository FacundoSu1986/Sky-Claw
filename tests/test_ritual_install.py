"""Tests del Follow-up C — botón "Instalar" de los Rituales en estado "No instalado".

El estado ``missing`` de cada tarjeta de Ritual ahora cablea al ``ToolsInstaller``
existente (``ensure_loot``/``ensure_xedit``/``ensure_pandora``), reusando el patrón
single-flight + feedback de ``run_ritual``. La aprobación de descarga se enruta por el
puente HITL de la GUI con categoría propia ``download`` (parkeada en el modal y **nunca**
auto-aprobada por «Modo local»). Estos tests cubren las costuras puras (mapeo, flujo de
instalación, decisión del puente) sin un cliente NiceGUI vivo.
"""

from __future__ import annotations

import inspect
import os
import pathlib
import re
import tomllib
from dataclasses import dataclass

import pytest

from sky_claw.app.agent.tools import external_tools
from sky_claw.app.gui.controllers.ritual_runner import (
    RITUAL_INSTALL_ENV,
    RITUAL_INSTALLER_MAP,
    STORE_KEY_RITUAL_PREFLIGHT,
    make_gui_hitl_notify,
    ritual_installer_name,
    run_ritual_install,
)
from sky_claw.app.gui.state.reactive_store import ReactiveStore
from sky_claw.local.tools_installer import InstallVerification, ToolInstallError
from tests._candado_libre import GestorQueConcede


@dataclass
class _FakeReq:
    request_id: str
    category: str = "tool_execution"
    reason: str = "approval"
    detail: str = "payload: <empty>"
    url: str = ""


@dataclass
class _FakeInstallResult:
    exe_path: str
    already_existed: bool = False
    verification: InstallVerification = InstallVerification.VERIFIED


class _FakeInstaller:
    """Installer doble: registra qué ensure_* se llamó y devuelve/lanza lo configurado."""

    def __init__(
        self,
        *,
        exe_path: str = "C:/Modding/LOOT/loot.exe",
        error: Exception | None = None,
        cs_result: list | None = None,
        verification: InstallVerification = InstallVerification.VERIFIED,
        already_existed: bool = False,
    ) -> None:
        self.calls: list[tuple[str, object, object]] = []
        self._exe_path = exe_path
        self._error = error
        self._verification = verification
        self._already_existed = already_existed
        self._cs_result = cs_result or []
        self.cs_kwargs: dict[str, object] | None = None
        self.cs_downloader: object = None

    async def _ensure(self, name: str, install_dir: object, session: object) -> _FakeInstallResult:
        self.calls.append((name, install_dir, session))
        if self._error is not None:
            raise self._error
        return _FakeInstallResult(
            exe_path=self._exe_path, already_existed=self._already_existed, verification=self._verification
        )

    async def ensure_loot(self, install_dir: object, session: object) -> _FakeInstallResult:
        return await self._ensure("ensure_loot", install_dir, session)

    async def ensure_xedit(self, install_dir: object, session: object) -> _FakeInstallResult:
        return await self._ensure("ensure_xedit", install_dir, session)

    async def ensure_pandora(self, install_dir: object, session: object) -> _FakeInstallResult:
        return await self._ensure("ensure_pandora", install_dir, session)

    async def ensure_skse(self, install_dir: object, session: object) -> _FakeInstallResult:
        return await self._ensure("ensure_skse", install_dir, session)

    async def ensure_community_shaders(
        self, mods_dir: object, session: object, downloader: object = None, **kwargs: object
    ) -> list:
        self.calls.append(("ensure_community_shaders", mods_dir, session))
        self.cs_downloader = downloader
        self.cs_kwargs = kwargs
        if self._error is not None:
            raise self._error
        return self._cs_result


class _FakeMO2:
    """Doble mínimo de MO2Controller para activación en modlist."""

    def __init__(self) -> None:
        self.activated: list[tuple[str, str]] = []

    async def add_mod_to_modlist(self, mod_name: str, profile: str = "Default") -> None:
        self.activated.append((mod_name, profile))


class _FakeAppContext:
    def __init__(
        self,
        installer: object,
        *,
        install_dir: object = "C:/Modding",
        session: object = "sess",
        network: object = None,
        config_path: object = None,
        mo2: object | None = None,
        mo2_profile: str = "Default",
    ) -> None:
        self.tools_installer = installer
        self.install_dir = install_dir
        self.session = session
        self.network = network
        self.config_path = config_path
        self.mo2 = mo2 if mo2 is not None else _FakeMO2()
        self.mo2_profile = mo2_profile
        self.lock_manager = GestorQueConcede()


# ── Ritual → installer mapping ──────────────────────────────────────────────────
def test_ritual_installer_map_congela_las_tools_autoinstalables() -> None:
    # Wrye Bash y DynDOLOD siguen afuera (no están en GitHub releases). SKSE entra
    # por su propio origen oficial (skse.silverlock.org), habilitado en ALLOWED_HOSTS.
    # Community Shaders entra con su rama propia (firma ≠ ensure(install_dir, session)):
    # ver `run_ritual_install` — si la rama desaparece sin tocar este mapa, el botón
    # "Instalar" de la tarjeta degrada a "no tiene instalación automática" (ancla).
    assert RITUAL_INSTALLER_MAP == {
        "loot": "ensure_loot",
        "xedit": "ensure_xedit",
        "pandora": "ensure_pandora",
        "skse": "ensure_skse",
        "community_shaders": "ensure_community_shaders",
    }


def test_skse_es_gui_only_y_no_lo_alcanza_el_agente_llm() -> None:
    """Instalar SKSE escribe ejecutables en el directorio del juego tras un egress.

    Esa aprobación tiene que ser la del operador frente a la GUI, no una decisión del
    modelo. Se afirma por igualdad literal sobre el set de tools que ``setup_tools``
    despacha: agregar una rama nueva ahí rompe el ancla, que es exactamente el aviso
    que hace falta cuando la rama nueva es una mutación.

    ``community_shaders`` SÍ entra en el set a propósito: es la clase NGIO (mods de
    MO2 con gates de host), no la clase SKSE (ejecutables en el juego). No es un
    olvido — el recorte de SKSE sigue siendo exclusivo de SKSE.

    ``synthesis`` (PR-4b2) también entra: compila el CLI dentro de ``install_dir`` (no
    toca el directorio del juego), como trabajo en segundo plano, y cada egress de red
    pide su propia aprobación HITL dentro de ``ensure_synthesis_cli``. Es agent-only: ver
    ``tests/test_setup_tools_synthesis.py``.
    """
    fuente = inspect.getsource(external_tools.setup_tools)
    despachadas = set(re.findall(r'tool_name_lower == "(\w+)"', fuente))

    assert despachadas == {"loot", "xedit", "pandora", "bodyslide", "ngio", "community_shaders", "synthesis"}
    assert "skse" not in despachadas
    # …y sí está del lado de la GUI, para que el recorte sea una decisión visible y no
    # un olvido que deja la feature inalcanzable desde ambas superficies.
    assert RITUAL_INSTALLER_MAP["skse"] == "ensure_skse"


def test_ritual_installer_name_known_and_unmapped() -> None:
    assert ritual_installer_name("loot") == "ensure_loot"
    assert ritual_installer_name("xedit") == "ensure_xedit"
    assert ritual_installer_name("pandora") == "ensure_pandora"
    # Wrye Bash / DynDOLOD no tienen instalador automático (no están en GitHub releases).
    assert ritual_installer_name("wrye_bash") is None
    assert ritual_installer_name("dyndolod") is None


def test_install_env_map_matches_resolver_vars() -> None:
    assert RITUAL_INSTALL_ENV == {
        "loot": "LOOT_EXE",
        "xedit": "XEDIT_PATH",
        "pandora": "PANDORA_EXE",
    }


# ── run_ritual_install flujo ────────────────────────────────────────────────────
async def test_install_success_seeds_env_and_publishes_positive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # setenv (not delenv) so monkeypatch's teardown pops LOOT_EXE even though the
    # code under test sets it directly — otherwise the value leaks into later tests.
    monkeypatch.setenv("LOOT_EXE", "")
    store = ReactiveStore()
    installer = _FakeInstaller(exe_path="C:/Modding/LOOT/loot.exe")
    # Con config_path: desde P10d la GUI también registra `loot_exe` (sin archivo de config degrada a warning).
    config_path = tmp_path / "config.toml"
    config_path.write_text('llm_provider = "anthropic"\n', encoding="utf-8")
    ctx = _FakeAppContext(installer, config_path=config_path)

    await run_ritual_install("loot", app_context=ctx, store=store)

    assert installer.calls == [("ensure_loot", "C:/Modding", "sess")]
    assert os.environ.get("LOOT_EXE") == "C:/Modding/LOOT/loot.exe"
    assert tomllib.loads(config_path.read_text(encoding="utf-8"))["loot_exe"] == "C:/Modding/LOOT/loot.exe"
    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "positive"
    assert not store.get("ritual_in_flight")


async def test_install_sin_config_path_avisa_que_no_quedo_registrado(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sin archivo de config (arranque incompleto) la herramienta funciona en la sesión pero no queda registrada.

    El cartel verde mentiría: al reiniciar, la tarjeta volvería a ofrecer instalarla. Mismo criterio que la rama de
    Community Shaders sin ``config_path``.
    """
    monkeypatch.setenv("LOOT_EXE", "")
    store = ReactiveStore()
    ctx = _FakeAppContext(_FakeInstaller(exe_path="C:/Modding/LOOT/loot.exe"), config_path=None)

    await run_ritual_install("loot", app_context=ctx, store=store)

    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "warning"
    assert "loot_exe" in fb["text"]
    assert os.environ.get("LOOT_EXE") == "C:/Modding/LOOT/loot.exe"
    assert not store.get("ritual_in_flight")


async def test_install_skse_usa_la_ruta_del_juego_no_el_install_dir_generico() -> None:
    """SKSE se instala DENTRO del directorio del juego, no en `install_dir`.

    `install_dir` (`app_context.install_dir`) es el directorio genérico donde van
    LOOT/xEdit/Pandora — MO2 y los tools viven aparte de Skyrim. Sin este ruteo,
    `ensure_skse` recibe esa carpeta genérica, busca `SkyrimSE.exe` ahí adentro,
    no lo encuentra, y el botón "Instalar" de SKSE falla siempre.
    """
    from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV
    from sky_claw.local.discovery.environment import EnvironmentSnapshot, SkyrimEdition, SkyrimInfo

    game_path = pathlib.Path("D:/Steam/steamapps/common/Skyrim Special Edition")
    store = ReactiveStore()
    store.set(
        STORE_KEY_ENV,
        EnvironmentSnapshot(skyrim=SkyrimInfo(path=game_path, exe_name="SkyrimSE.exe", edition=SkyrimEdition.AE)),
    )
    installer = _FakeInstaller(exe_path=str(game_path / "skse64_loader.exe"))
    ctx = _FakeAppContext(installer, install_dir="C:/Modding")

    await run_ritual_install("skse", app_context=ctx, store=store)

    assert installer.calls == [("ensure_skse", game_path, "sess")]
    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "positive"


async def test_install_skse_sin_snapshot_de_skyrim_no_instala_en_install_dir() -> None:
    """Sin la carpeta del juego detectada, cortar es preferible a instalar en el
    directorio genérico (que llevaría al mismo fallo de siempre buscando el .exe
    donde no está, ya cubierto por `test_sin_ejecutable_del_juego_no_adivina_la_edicion`
    en tools_installer — acá se cubre que la GUI ni siquiera llega a intentarlo).
    """
    store = ReactiveStore()
    installer = _FakeInstaller()
    ctx = _FakeAppContext(installer, install_dir="C:/Modding")

    await run_ritual_install("skse", app_context=ctx, store=store)

    assert installer.calls == []
    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "negative"


async def test_install_unmapped_tool_does_not_install(monkeypatch: pytest.MonkeyPatch) -> None:
    store = ReactiveStore()
    installer = _FakeInstaller()
    ctx = _FakeAppContext(installer)

    await run_ritual_install("wrye_bash", app_context=ctx, store=store)

    assert installer.calls == []
    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "info"


async def test_install_without_installer_reports_error() -> None:
    store = ReactiveStore()
    ctx = _FakeAppContext(installer=None)

    await run_ritual_install("loot", app_context=ctx, store=store)

    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "negative"


async def test_install_denied_or_failed_is_negative() -> None:
    store = ReactiveStore()
    installer = _FakeInstaller(error=ToolInstallError("denied by operator"))
    ctx = _FakeAppContext(installer)

    await run_ritual_install("xedit", app_context=ctx, store=store)

    assert installer.calls == [("ensure_xedit", "C:/Modding", "sess")]
    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "negative"
    assert not store.get("ritual_in_flight")


async def test_install_unexpected_exception_is_negative_and_never_raises() -> None:
    store = ReactiveStore()
    installer = _FakeInstaller(error=RuntimeError("boom"))
    ctx = _FakeAppContext(installer)

    # Debe convertir la excepción en feedback, no propagar (fire-and-forget task).
    await run_ritual_install("pandora", app_context=ctx, store=store)

    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "negative"


async def test_install_single_flight_refuses_while_one_is_in_flight() -> None:
    store = ReactiveStore()
    store.set("ritual_in_flight", True)  # un ritual/instalación ya en curso
    installer = _FakeInstaller()
    ctx = _FakeAppContext(installer)

    await run_ritual_install("loot", app_context=ctx, store=store)

    assert installer.calls == []  # no debe instalar
    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "warning"


async def test_install_without_owned_request_preserves_existing_pending_prompt() -> None:
    store = ReactiveStore()
    existing = {"request_id": "install-loot-1"}  # no exact identity belongs to this install
    store.set("pending_hitl", existing)
    installer = _FakeInstaller()
    ctx = _FakeAppContext(installer)

    await run_ritual_install("loot", app_context=ctx, store=store)

    assert store.get("pending_hitl") == existing
    assert not store.get("ritual_in_flight")


# ── Puente HITL de la GUI: categoría download ───────────────────────────────────
async def test_bridge_parks_download_modal_and_never_auto_approves() -> None:
    responded: list[tuple[str, bool]] = []
    pending: list[dict] = []

    async def _respond(rid: str, approved: bool) -> None:  # pragma: no cover - no debe correr
        responded.append((rid, approved))

    # Modo local ON: una descarga de red SIEMPRE se confirma a mano (egress).
    notify = make_gui_hitl_notify(
        respond=_respond,
        set_pending=pending.append,
        auto_approve_getter=lambda: True,
        delegate=None,
    )
    await notify(
        _FakeReq("install-loot-1", category="download", reason="Install LOOT?", detail="Asset…", url="https://x/y.zip")
    )

    assert responded == []  # nunca auto-aprobado
    assert pending == [
        {
            "request_id": "install-loot-1",
            "reason": "Install LOOT?",
            "detail": "Asset…",
            "url": "https://x/y.zip",
            "category": "download",
            "owner_tab": None,
        }
    ]


async def test_install_skse_presente_sin_verificar_no_se_anuncia_como_compatible() -> None:
    """PRESENT_BUT_UNVERIFIED no puede mostrarse como "instalado y compatible".

    Es la mitad del contrato que vive en el caller: `ensure_skse` puede distinguir
    presencia de compatibilidad probada todo lo que quiera, pero si la GUI colapsa
    los dos estados en el mismo cartel verde, el operador termina igual de mal
    informado que con el falso positivo que este diseño rechazó — solo que una capa
    más arriba.

    El cartel tiene que decir lo que se sabe: SKSE está, la compatibilidad no se
    pudo verificar, y no se tocó nada. Se usa el mismo `type: warning` con el que
    la rama de Community Shaders ya reporta una operación que ocurrió a medias.
    """
    from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV
    from sky_claw.local.discovery.environment import EnvironmentSnapshot, SkyrimEdition, SkyrimInfo

    game_path = pathlib.Path("D:/Steam/steamapps/common/Skyrim Special Edition")
    store = ReactiveStore()
    store.set(
        STORE_KEY_ENV,
        EnvironmentSnapshot(skyrim=SkyrimInfo(path=game_path, exe_name="SkyrimSE.exe", edition=SkyrimEdition.AE)),
    )
    installer = _FakeInstaller(
        exe_path=str(game_path / "skse64_loader.exe"),
        verification=InstallVerification.PRESENT_BUT_UNVERIFIED,
        already_existed=True,  # el caso idempotente: se encontró, no se escribió
    )
    ctx = _FakeAppContext(installer, install_dir="C:/Modding")

    await run_ritual_install("skse", app_context=ctx, store=store)

    fb = store.get("ritual_feedback")
    assert fb is not None
    assert fb["type"] == "warning", "un estado no verificable no es un éxito verde"
    assert "instalado correctamente" not in fb["text"], "no se puede afirmar compatibilidad que no se probó"
    # Lo que el cartel SÍ tiene que transmitir: detectado, sin verificar, y sin cambios.
    assert "detect" in fb["text"].lower()
    assert "verific" in fb["text"].lower()
    # Contracara de la aserción positiva del hermano fresco: acá lo distintivo es que
    # NO se tocó nada, y perder ese dato manda al operador a auditar el directorio a
    # mano. Las dos ramas fijan su propio contenido, no sólo el del otro por ausencia.
    assert "no se descargó ni se modificó nada" in fb["text"].lower()
    assert "quedó instalado" not in fb["text"]
    assert not store.get("ritual_in_flight")


async def test_install_skse_verificado_sigue_siendo_un_exito_verde() -> None:
    """La contracara, para que el fix no se convierta en "avisar siempre".

    Con la compatibilidad PROBADA el cartel de advertencia sería ruido: degradar
    también el camino verificado destruiría la distinción que este PR agrega.
    """
    from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV
    from sky_claw.local.discovery.environment import EnvironmentSnapshot, SkyrimEdition, SkyrimInfo

    game_path = pathlib.Path("D:/Steam/steamapps/common/Skyrim Special Edition")
    store = ReactiveStore()
    store.set(
        STORE_KEY_ENV,
        EnvironmentSnapshot(skyrim=SkyrimInfo(path=game_path, exe_name="SkyrimSE.exe", edition=SkyrimEdition.AE)),
    )
    installer = _FakeInstaller(
        exe_path=str(game_path / "skse64_loader.exe"),
        verification=InstallVerification.VERIFIED,
    )
    ctx = _FakeAppContext(installer, install_dir="C:/Modding")

    await run_ritual_install("skse", app_context=ctx, store=store)

    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "positive"
    assert "instalado correctamente" in fb["text"]


async def test_install_skse_fresco_sin_verificar_no_niega_la_instalacion_que_acaba_de_hacer() -> None:
    """Un estado no verificado no implica que no se haya tocado nada.

    `ensure_skse` devuelve PRESENT_BUT_UNVERIFIED en dos situaciones distintas: la
    idempotente (encontró algo, no descargó ni escribió) y la fresca sin ejecutable
    (descargó y copió, pero no había runtime contra el cual probar el build). Un
    cartel único que afirme «No se descargó ni se modificó nada» le miente al
    operador en la segunda, y la mentira es de las caras: puede llevarlo a reintentar
    una instalación que ya ocurrió.

    `already_existed` es justamente la dimensión que las separa, y por eso vive
    aparte de `verification`: acá se usan las dos juntas, cada una respondiendo lo
    suyo.
    """
    from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV
    from sky_claw.local.discovery.environment import EnvironmentSnapshot, SkyrimEdition, SkyrimInfo

    game_path = pathlib.Path("D:/Steam/steamapps/common/Skyrim Special Edition")
    store = ReactiveStore()
    store.set(
        STORE_KEY_ENV,
        EnvironmentSnapshot(skyrim=SkyrimInfo(path=game_path, exe_name="SkyrimSE.exe", edition=SkyrimEdition.AE)),
    )
    installer = _FakeInstaller(
        exe_path=str(game_path / "skse64_loader.exe"),
        verification=InstallVerification.PRESENT_BUT_UNVERIFIED,
        already_existed=False,  # la copia SÍ ocurrió en esta corrida
    )
    ctx = _FakeAppContext(installer, install_dir="C:/Modding")

    await run_ritual_install("skse", app_context=ctx, store=store)

    fb = store.get("ritual_feedback")
    assert fb is not None
    assert fb["type"] == "warning", "sigue sin ser un éxito verde: la compatibilidad no se probó"
    assert "no se descargó" not in fb["text"].lower(), "niega una instalación que acaba de ocurrir"
    assert "no se modificó" not in fb["text"].lower()
    assert "verific" in fb["text"].lower()
    # Aserción POSITIVA, no sólo la ausencia de la negación: un texto genérico que ni
    # afirme ni niegue la copia («estado no verificable») pasaría todo lo de arriba y
    # dejaría al operador sin saber si se instaló algo. Lo que distingue esta rama de
    # la idempotente es precisamente que la copia ocurrió, así que eso es lo que hay
    # que fijar.
    assert "quedó instalado" in fb["text"], "la rama fresca tiene que AFIRMAR que se instaló"


# ── run_ritual_install: rama community_shaders ──────────────────────────────────
async def test_install_community_shaders_usa_mo2_y_juego_del_snapshot(tmp_path: pathlib.Path) -> None:
    """La rama GUI de CS resuelve mo2_root/mods + juego del snapshot y despacha con kwargs.

    `ensure_community_shaders` NO tiene la firma ensure(install_dir, session): recibe
    mods/ (bajo mo2_root), el NexusDownloader de app_context y edition/game_version/
    game_dir del snapshot — la misma fuente que decidió mostrar la tarjeta.
    """
    from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV
    from sky_claw.local.discovery.environment import EnvironmentSnapshot, MO2Info, SkyrimEdition, SkyrimInfo
    from sky_claw.local.tools_installer import ModInstallResult

    mo2_root = pathlib.Path("D:/Modding/MO2")
    game_path = pathlib.Path("D:/Steam/steamapps/common/Skyrim Special Edition")
    config_path = tmp_path / "config.toml"
    config_path.write_text('llm_provider = "anthropic"\n', encoding="utf-8")
    store = ReactiveStore()
    store.set(
        STORE_KEY_ENV,
        EnvironmentSnapshot(
            skyrim=SkyrimInfo(path=game_path, exe_name="SkyrimSE.exe", edition=SkyrimEdition.AE, version="1.6.1170"),
            mo2=MO2Info(path=mo2_root, profiles=["Default"]),
        ),
    )
    mods = [
        ModInstallResult(
            mod_name="Community Shaders",
            mod_dir=mo2_root / "mods" / "Community Shaders",
            version="v1.8.2",
            already_existed=False,
        )
    ]
    installer = _FakeInstaller(cs_result=mods)
    from types import SimpleNamespace

    ctx = _FakeAppContext(installer, network=SimpleNamespace(downloader="dl"), config_path=config_path)

    await run_ritual_install("community_shaders", app_context=ctx, store=store)

    assert installer.calls == [("ensure_community_shaders", mo2_root / "mods", "sess")]
    assert installer.cs_downloader == "dl"
    assert installer.cs_kwargs is not None
    assert installer.cs_kwargs["edition"] is SkyrimEdition.AE
    assert installer.cs_kwargs["game_version"] == "1.6.1170"
    assert installer.cs_kwargs["game_dir"] == game_path
    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "positive"
    assert "Community Shaders" in fb["text"]
    assert "activado" in fb["text"]
    assert not store.get("ritual_in_flight")


async def test_install_community_shaders_persiste_mods_en_config(tmp_path: pathlib.Path) -> None:
    """La GUI persiste community_shaders_mods y activa en modlist.txt (contrato NGIO).

    El `config_path` es un TOML **real**, no un JSON de conveniencia:
    `AppContext.config_path` es `Config.DEFAULT_CONFIG_FILE`
    (`~/.sky_claw/config.toml`) y con un fixture JSON este test pasaba en verde
    mientras producción reescribía el TOML del usuario con defaults. La segunda
    mitad de las aserciones —que lo que ya estaba sigue ahí— es el punto.
    """
    import tomllib

    from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV
    from sky_claw.local.discovery.environment import EnvironmentSnapshot, MO2Info, SkyrimEdition, SkyrimInfo
    from sky_claw.local.tools_installer import ModInstallResult

    mo2_root = tmp_path / "MO2"
    game_path = tmp_path / "Skyrim"
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        'llm_provider = "anthropic"\nmo2_root = "D:/Modding/MO2"\nskyrim_path = "D:/Skyrim"\n',
        encoding="utf-8",
    )
    store = ReactiveStore()
    store.set(
        STORE_KEY_ENV,
        EnvironmentSnapshot(
            skyrim=SkyrimInfo(path=game_path, exe_name="SkyrimSE.exe", edition=SkyrimEdition.SE, version="1.5.97"),
            mo2=MO2Info(path=mo2_root, profiles=["Default"]),
        ),
    )
    mods = [
        ModInstallResult(
            mod_name="Address Library for SKSE Plugins",
            mod_dir=mo2_root / "mods" / "Address Library for SKSE Plugins",
            version="v11",
            already_existed=False,
        )
    ]
    installer = _FakeInstaller(cs_result=mods)
    ctx = _FakeAppContext(installer, config_path=config_path)

    await run_ritual_install("community_shaders", app_context=ctx, store=store)

    assert ctx.mo2.activated == [("Address Library for SKSE Plugins", "Default")]
    persistido = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert persistido["community_shaders_mods"] == ["Address Library for SKSE Plugins"]
    # La config que ya existía sobrevive: persistir un campo no es reescribir todo.
    assert persistido["mo2_root"] == "D:/Modding/MO2"
    assert persistido["skyrim_path"] == "D:/Skyrim"
    assert persistido["llm_provider"] == "anthropic"


async def test_install_community_shaders_instala_en_la_misma_instancia_que_activa(tmp_path: pathlib.Path) -> None:
    """El payload va a la instancia del controlador que escribe el modlist.

    El snapshot del scanner puede estar viejo (el usuario cambió ``mo2_root``
    después del escaneo) y apuntar a la instancia B mientras ``app_context.mo2``
    —el que activa en ``modlist.txt``— es la A. Instalar en B y activar en A
    reportaría «instalado y activado» sobre un perfil sin el payload:
    ``add_mod_to_modlist`` no verifica que el mod exista en su ``mods_dir``.
    """
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.discovery.environment import MO2Info
    from sky_claw.local.mo2.vfs import MO2Controller
    from sky_claw.local.tools_installer import ModInstallResult

    mo2_root, _game, snap, key_env = _snapshot_cs(tmp_path)  # instancia B (snapshot viejo)
    # El scanner real siempre puebla `mods_dir` (scanner.py: MO2Info(..., mods_dir=mods_dir)).
    snap.mo2 = MO2Info(path=mo2_root, profiles=["Default"], mods_dir=mo2_root / "mods")
    activa = tmp_path / "InstanciaA"
    (activa / "profiles" / "Default").mkdir(parents=True)
    mo2 = MO2Controller(activa, path_validator=PathValidator(roots=[tmp_path]))
    assert mo2.mods_dir != mo2_root / "mods"

    store = ReactiveStore()
    store.set(key_env, snap)
    mods = [
        ModInstallResult(
            mod_name="Community Shaders",
            mod_dir=mo2.mods_dir / "Community Shaders",
            version="v1.8.3",
            already_existed=False,
        )
    ]
    installer = _FakeInstaller(cs_result=mods)
    config_path = tmp_path / "config.toml"
    config_path.write_text('llm_provider = "anthropic"\n', encoding="utf-8")
    ctx = _FakeAppContext(installer, config_path=config_path, mo2=mo2)

    await run_ritual_install("community_shaders", app_context=ctx, store=store)

    assert installer.calls == [("ensure_community_shaders", mo2.mods_dir, "sess")]
    modlist = activa / "profiles" / "Default" / "modlist.txt"
    assert "+Community Shaders" in modlist.read_text(encoding="utf-8-sig")


async def test_install_community_shaders_sin_mo2_devuelve_feedback_negativo() -> None:
    """Sin MO2 en el snapshot la rama corta antes de tocar el installer (misma
    fuente que la tarjeta: un sentinel sin mo2_root no se puede resolver)."""
    store = ReactiveStore()  # sin STORE_KEY_ENV → snapshot None
    installer = _FakeInstaller()
    ctx = _FakeAppContext(installer)

    await run_ritual_install("community_shaders", app_context=ctx, store=store)

    assert installer.calls == []
    fb = store.get("ritual_feedback")
    assert fb is not None and fb["type"] == "negative"
    assert "Mod Organizer" in fb["text"]


def _snapshot_cs(tmp_path: pathlib.Path):
    """Snapshot mínimo con MO2 + Skyrim AE válido para el install de CS."""
    from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV
    from sky_claw.local.discovery.environment import EnvironmentSnapshot, MO2Info, SkyrimEdition, SkyrimInfo

    mo2_root = tmp_path / "MO2"
    game_path = tmp_path / "Skyrim"
    snap = EnvironmentSnapshot(
        skyrim=SkyrimInfo(path=game_path, exe_name="SkyrimSE.exe", edition=SkyrimEdition.AE, version="1.6.1170"),
        mo2=MO2Info(path=mo2_root, profiles=["Default"]),
    )
    return mo2_root, game_path, snap, STORE_KEY_ENV


async def test_install_community_shaders_limpia_el_preflight_stale_de_un_ritual_previo(tmp_path: pathlib.Path) -> None:
    """run_ritual limpia ``STORE_KEY_RITUAL_PREFLIGHT`` al arrancar (solo LOOT lo
    produce). Su hermano run_ritual_install NO lo hacía: si un sort de LOOT dejaba
    un panel rojo y el operador instalaba Community Shaders, el panel rojo de LOOT
    seguía renderizándose, asociando visualmente la falla de LOOT al install de CS.
    Espejo exacto del clear de run_ritual (defecto #1 del repo: dos superficies).
    """
    mo2_root, _game, snap, key_env = _snapshot_cs(tmp_path)
    from sky_claw.local.tools_installer import ModInstallResult

    store = ReactiveStore()
    store.set(key_env, snap)
    # Preflight rojo remanente de un LOOT previo.
    store.set(STORE_KEY_RITUAL_PREFLIGHT, {"semaphore": "red", "checks": []})
    mods = [
        ModInstallResult(
            mod_name="Community Shaders",
            mod_dir=mo2_root / "mods" / "Community Shaders",
            version="v1.8.3",
            already_existed=False,
        )
    ]
    installer = _FakeInstaller(cs_result=mods)
    # Config real: el foco del test es el clear del preflight, no el camino
    # sin config_path (que tiene su propio test y degrada a warning).
    config_path = tmp_path / "config.toml"
    config_path.write_text('llm_provider = "anthropic"\n', encoding="utf-8")
    ctx = _FakeAppContext(installer, config_path=config_path)

    await run_ritual_install("community_shaders", app_context=ctx, store=store)

    assert store.get(STORE_KEY_RITUAL_PREFLIGHT) is None


async def test_install_community_shaders_avisa_si_falla_la_persistencia(tmp_path: pathlib.Path) -> None:
    """Si ``persistir_campo_bloqueante`` falla (config corrupta), el install en disco
    SÍ ocurrió pero el orquestador no verá los mods: reportarlo como ``positive``
    convierte una operación parcial en éxito visual (invariante GUI). Debe degradar
    a ``warning`` nombrando que la persistencia falló, sin perder el detalle de lo
    instalado. Y el fail-closed del lector deja el archivo corrupto intacto.
    """
    mo2_root, _game, snap, key_env = _snapshot_cs(tmp_path)
    from sky_claw.local.tools_installer import ModInstallResult

    config_path = tmp_path / "config.toml"
    config_path.write_text("[[[esto no es TOML válido", encoding="utf-8")

    store = ReactiveStore()
    store.set(key_env, snap)
    mods = [
        ModInstallResult(
            mod_name="Community Shaders",
            mod_dir=mo2_root / "mods" / "Community Shaders",
            version="v1.8.3",
            already_existed=False,
        )
    ]
    installer = _FakeInstaller(cs_result=mods)
    ctx = _FakeAppContext(installer, config_path=config_path)

    await run_ritual_install("community_shaders", app_context=ctx, store=store)

    fb = store.get("ritual_feedback")
    assert fb is not None
    assert fb["type"] == "warning"  # NO "positive": la persistencia falló
    assert "persist" in fb["text"].lower()
    # El fail-closed no reescribió la config corrupta.
    assert config_path.read_text(encoding="utf-8") == "[[[esto no es TOML válido"


async def test_install_community_shaders_sin_config_path_degrada_a_warning(tmp_path: pathlib.Path) -> None:
    """Hermano del caso con excepción (review adversarial del PR #445): sin
    ``config_path`` (boot incompleto), la persistencia NO puede correr — la
    operación también es parcial y el feedback debe decirlo. Cubrir solo el
    camino que lanza dejaba vivo el éxito visual que este fix vino a cerrar.
    """
    mo2_root, _game, snap, key_env = _snapshot_cs(tmp_path)
    from sky_claw.local.tools_installer import ModInstallResult

    store = ReactiveStore()
    store.set(key_env, snap)
    mods = [
        ModInstallResult(
            mod_name="Community Shaders",
            mod_dir=mo2_root / "mods" / "Community Shaders",
            version="v1.8.3",
            already_existed=False,
        )
    ]
    installer = _FakeInstaller(cs_result=mods)
    ctx = _FakeAppContext(installer, config_path=None)

    await run_ritual_install("community_shaders", app_context=ctx, store=store)

    fb = store.get("ritual_feedback")
    assert fb is not None
    assert fb["type"] == "warning"  # NO "positive": nada se persistió
    assert "persist" in fb["text"].lower()


async def test_install_community_shaders_usa_custom_mods_dir_con_trampas(tmp_path: pathlib.Path) -> None:
    """Demuestra que la GUI instala Community Shaders en MODS y el scanner lo detecta
    desde MODS cuando la topología es INSTALL != DATA != MODS, manteniendo las
    trampas <install>/mods y <data>/mods completamente intactas."""
    from unittest.mock import AsyncMock

    from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV
    from sky_claw.local.discovery.environment import EnvironmentSnapshot, MO2Info, SkyrimEdition, SkyrimInfo
    from sky_claw.local.discovery.scanner import EnvironmentScanner
    from sky_claw.local.tools_installer import COMMUNITY_SHADERS_MOD_NAME, ModInstallResult

    install_root = tmp_path / "Install"
    data_root = tmp_path / "Data"
    custom_mods = tmp_path / "CustomMods"
    game_path = tmp_path / "Skyrim"

    for p in (install_root, data_root, custom_mods, game_path):
        p.mkdir(parents=True, exist_ok=True)

    # Crear trampas
    trap_install_mods = install_root / "mods"
    trap_data_mods = data_root / "mods"
    trap_install_mods.mkdir()
    trap_data_mods.mkdir()

    # Stub Skyrim
    (game_path / "SkyrimSE.exe").write_bytes(b"MZ")

    # Configurar MO2 snapshot con split roots
    store = ReactiveStore()
    mo2_info = MO2Info(
        path=install_root,
        profiles=["Default"],
        data_root=data_root,
        mods_dir=custom_mods,
    )
    store.set(
        STORE_KEY_ENV,
        EnvironmentSnapshot(
            skyrim=SkyrimInfo(path=game_path, exe_name="SkyrimSE.exe", edition=SkyrimEdition.AE, version="1.6.1170"),
            mo2=mo2_info,
        ),
    )

    cs_mod_dir = custom_mods / COMMUNITY_SHADERS_MOD_NAME
    installer = _FakeInstaller(
        cs_result=[
            ModInstallResult(
                mod_name=COMMUNITY_SHADERS_MOD_NAME,
                mod_dir=cs_mod_dir,
                version="v1.8.2",
                already_existed=False,
            )
        ]
    )
    from types import SimpleNamespace

    config_path = tmp_path / "config.toml"
    config_path.write_text('llm_provider = "anthropic"\n', encoding="utf-8")
    ctx = _FakeAppContext(installer, network=SimpleNamespace(downloader="dl"), config_path=config_path)

    await run_ritual_install("community_shaders", app_context=ctx, store=store)

    # 1. GUI instala en MODS (custom_mods), NO en install/mods ni data/mods, y lo activa
    assert installer.calls == [("ensure_community_shaders", custom_mods, "sess")]
    assert store.get("ritual_feedback")["type"] == "positive", store.get("ritual_feedback")["text"]

    # Simular que el instalador dejó el mod en custom_mods
    cs_skse = cs_mod_dir / "SKSE" / "Plugins"
    cs_skse.mkdir(parents=True, exist_ok=True)
    (cs_skse / "CommunityShaders.dll").write_bytes(b"cs-dll")
    (cs_mod_dir / "Shaders").mkdir(parents=True, exist_ok=True)

    # 2. Scanner lo detecta desde MODS
    scanner = EnvironmentScanner(skyrim_path=game_path)
    scanner._find_mo2 = AsyncMock(return_value=install_root)
    scanner._resolve_mo2_instance_roots = lambda _root: (data_root, custom_mods)

    snap = await scanner.scan()
    assert "community_shaders" in snap.tools
    assert snap.tools["community_shaders"].exe_path == cs_skse / "CommunityShaders.dll"

    # 3. Las trampas en Install/mods y Data/mods permanecen intactas y vacías
    assert list(trap_install_mods.iterdir()) == []
    assert list(trap_data_mods.iterdir()) == []
