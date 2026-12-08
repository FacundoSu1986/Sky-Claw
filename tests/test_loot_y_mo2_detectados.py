"""LOOT y MO2 se detectan donde el operador ya los tiene (rig MVP del 2026-12-07: P10 y P15b).

En el rig, «Ordenar Mods» ofrecía INSTALAR LOOT aunque ya estaba instalado. Al instalar, GitHub respondía 403 y el
mensaje no decía qué hacer. El panel mostraba «MO2 No detectado» con la instancia configurada y viva. Cada caso es una
pieza distinta:

- **P10a**: las rutas comunes que escanea el arranque apuntaban a ARCHIVOS (``.../LOOT/loot.exe``), pero
  ``scan_common_paths`` espera CARPETAS. Nunca encontraba nada. La fuente única pasa a ser la de ``tools_installer``.
- **P10b**: la instancia MO2 ya declara su LOOT en ``[customExecutables]``. El arranque lo lee antes de escanear la
  máquina y descarta el LOOT interno de MO2, igual que el runner.
- **P10c**: un 403 por límite de la API de GitHub da un mensaje accionable: cuándo reintentar y cómo registrar el
  ejecutable que ya existe.
- **P10d**: la instalación desde la GUI persiste ``config_field`` igual que el agente. El runner de LOOT que el
  arranque dejó como guardia F8 por falta de rutas se rearma al ordenar, sin reiniciar.
- **P15b**: el escáner de la GUI prefiere la instancia MO2 configurada.
"""

from __future__ import annotations

import ast
import os
import pathlib
import time
import tomllib
from types import SimpleNamespace
from typing import Any

import pytest

from sky_claw.app.core.path_resolver import ini_de_la_instancia_mo2
from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK, run_ritual_install
from sky_claw.app.gui.state.reactive_store import ReactiveStore
from sky_claw.local.discovery.registry import iter_external_tool_specs
from sky_claw.local.discovery.scanner import EnvironmentScanner
from sky_claw.local.loot.cli import LOOTNotFoundError
from sky_claw.local.mo2.brokered_loot import VfsRequiredLootRunner, loot_registrado_en_la_instancia_mo2
from sky_claw.local.tools_installer import ToolInstallError, ToolsInstaller

RAIZ_DEL_REPO = pathlib.Path(__file__).resolve().parent.parent


def _mismo(a: pathlib.Path | str | None, b: pathlib.Path) -> bool:
    return a is not None and os.path.normcase(str(pathlib.Path(a).resolve())) == os.path.normcase(str(b.resolve()))


def _exe(ruta: pathlib.Path) -> pathlib.Path:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_bytes(b"MZ")
    return ruta


def _instancia_portable(raiz: pathlib.Path, *ejecutables: tuple[str, pathlib.Path]) -> pathlib.Path:
    """MO2 portable con ``[customExecutables]`` como lo escribe Qt (``size`` + ``N\\clave``, barras normales)."""
    _exe(raiz / "ModOrganizer.exe")
    lineas = ["[General]", "gameName=Skyrim Special Edition", "", "[customExecutables]", f"size={len(ejecutables)}"]
    for indice, (titulo, binario) in enumerate(ejecutables, start=1):
        lineas += [f"{indice}\\title={titulo}", f"{indice}\\binary={str(binario).replace(os.sep, '/')}"]
    lineas += ["", "[Settings]", ""]
    (raiz / "ModOrganizer.ini").write_text("\n".join(lineas), encoding="utf-8")
    return raiz


@pytest.fixture(autouse=True)
def _sin_instancias_globales(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata_vacio"))
    monkeypatch.delenv("SKYCLAW_ISOLATED", raising=False)
    monkeypatch.delenv("MO2_PATH", raising=False)
    monkeypatch.delenv("LOOT_EXE", raising=False)


# ── P10a: el arranque escanea CARPETAS ──────────────────────────────────────────


def _argumentos_de_scan_tool_paths() -> list[str]:
    arbol = ast.parse((RAIZ_DEL_REPO / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))
    return [
        ast.unparse(nodo.args[0])
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "_scan_tool_paths"
    ]


def test_el_arranque_escanea_las_carpetas_de_tools_installer() -> None:
    """Las rutas del escaneo son las CARPETAS de ``tools_installer``, sin una segunda lista que diverja."""
    from sky_claw import app_context, config
    from sky_claw.local import tools_installer

    assert sorted(_argumentos_de_scan_tool_paths()) == ["LOOT_COMMON_PATHS", "XEDIT_COMMON_PATHS"]
    assert app_context.LOOT_COMMON_PATHS is tools_installer.LOOT_COMMON_PATHS
    assert app_context.XEDIT_COMMON_PATHS is tools_installer.XEDIT_COMMON_PATHS
    for ruta in (*tools_installer.LOOT_COMMON_PATHS, *tools_installer.XEDIT_COMMON_PATHS):
        assert ruta.suffix == "", f"{ruta} es un archivo: scan_common_paths busca DENTRO de carpetas"
    # La lista de archivos de config era la que nunca encontraba nada: no puede volver.
    assert not hasattr(config, "LOOT_COMMON_PATHS")
    assert not hasattr(config, "XEDIT_COMMON_PATHS")


# ── P10b: el LOOT que declara la instancia ──────────────────────────────────────


class TestLootRegistradoEnLaInstancia:
    def test_el_loot_de_custom_executables_se_adopta(self, tmp_path: pathlib.Path) -> None:
        loot = _exe(tmp_path / "Herramientas" / "LOOT" / "LOOT.exe")
        mo2 = _instancia_portable(tmp_path / "mo2", ("SKSE", tmp_path / "juego" / "skse64_loader.exe"), ("LOOT", loot))

        assert _mismo(loot_registrado_en_la_instancia_mo2(mo2), loot)

    def test_el_loot_interno_de_mo2_no_se_adopta(self, tmp_path: pathlib.Path) -> None:
        mo2 = tmp_path / "mo2"
        interno = _exe(mo2 / "loot" / "LOOT.exe")
        _instancia_portable(mo2, ("LOOT", interno))

        assert loot_registrado_en_la_instancia_mo2(mo2) is None

    def test_lootcli_no_es_el_loot_del_operador(self, tmp_path: pathlib.Path) -> None:
        cli = _exe(tmp_path / "otra" / "lootcli.exe")
        mo2 = _instancia_portable(tmp_path / "mo2", ("LOOT", cli))

        assert loot_registrado_en_la_instancia_mo2(mo2) is None

    def test_un_binario_que_no_existe_no_se_adopta(self, tmp_path: pathlib.Path) -> None:
        mo2 = _instancia_portable(tmp_path / "mo2", ("LOOT", tmp_path / "borrado" / "LOOT.exe"))

        assert loot_registrado_en_la_instancia_mo2(mo2) is None

    def test_dos_loot_distintos_es_ambiguo_y_no_se_elige(self, tmp_path: pathlib.Path) -> None:
        uno = _exe(tmp_path / "a" / "LOOT.exe")
        otro = _exe(tmp_path / "b" / "LOOT.exe")
        mo2 = _instancia_portable(tmp_path / "mo2", ("LOOT", uno), ("LOOT viejo", otro))

        assert loot_registrado_en_la_instancia_mo2(mo2) is None

    def test_una_seccion_con_anomalias_falla_cerrado(self, tmp_path: pathlib.Path) -> None:
        loot = _exe(tmp_path / "LOOT" / "LOOT.exe")
        mo2 = _instancia_portable(tmp_path / "mo2", ("LOOT", loot))
        ini = mo2 / "ModOrganizer.ini"
        ini.write_text(ini.read_text(encoding="utf-8").replace("size=1", "size=7"), encoding="utf-8")

        assert loot_registrado_en_la_instancia_mo2(mo2) is None

    def test_sin_ini_no_hay_loot(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "mo2").mkdir()

        assert loot_registrado_en_la_instancia_mo2(tmp_path / "mo2") is None

    def test_perfil_aislado_lee_el_ini_portable(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        loot = _exe(tmp_path / "LOOT" / "LOOT.exe")
        mo2 = _instancia_portable(tmp_path / "mo2", ("LOOT", loot))
        monkeypatch.setenv("SKYCLAW_ISOLATED", "1")

        assert _mismo(loot_registrado_en_la_instancia_mo2(mo2), loot)


class TestIniDeLaInstancia:
    def _instancia_global(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
        """MO2 instalado sin INI portable; su instancia global vive en ``%LOCALAPPDATA%\\ModOrganizer``."""
        instalacion = tmp_path / "Mod Organizer 2"
        _exe(instalacion / "ModOrganizer.exe")
        global_dir = tmp_path / "localappdata" / "ModOrganizer" / "Skyrim Special Edition"
        global_dir.mkdir(parents=True)
        (global_dir / "ModOrganizer.ini").write_text("[General]\ngameName=Skyrim Special Edition\n", encoding="utf-8")
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
        return instalacion

    def test_portable(self, tmp_path: pathlib.Path) -> None:
        mo2 = _instancia_portable(tmp_path / "mo2")

        assert _mismo(ini_de_la_instancia_mo2(mo2), mo2 / "ModOrganizer.ini")

    def test_la_instancia_global_vale_fuera_de_un_perfil_aislado(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        instalacion = self._instancia_global(tmp_path, monkeypatch)

        ini = ini_de_la_instancia_mo2(instalacion)

        assert ini is not None and ini.name == "ModOrganizer.ini" and "localappdata" in str(ini)

    def test_bajo_perfil_aislado_la_instancia_global_es_la_maquina_real(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        instalacion = self._instancia_global(tmp_path, monkeypatch)
        monkeypatch.setenv("SKYCLAW_ISOLATED", "1")

        assert ini_de_la_instancia_mo2(instalacion) is None


def test_el_arranque_consulta_la_instancia_antes_de_escanear_la_maquina() -> None:
    """Propiedad: el LOOT que la instancia declara gana sobre el que aparezca en Program Files.

    Se ancla en el ORDEN de las llamadas de ``start_full``: un camino nuevo que escanee primero rompe acá.
    """
    fuente = (RAIZ_DEL_REPO / "sky_claw" / "app_context.py").read_text(encoding="utf-8")
    registrado = fuente.index("loot_registrado_en_la_instancia_mo2, mo2_root")
    escaneo = fuente.index('self._scan_tool_paths(LOOT_COMMON_PATHS, "loot.exe")')

    assert registrado < escaneo


# ── P15b: el escáner de la GUI y la instancia configurada ───────────────────────


class TestEscanerConMo2Configurado:
    async def test_prefiere_la_instancia_configurada(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sky_claw.local.discovery import scanner as scanner_mod

        monkeypatch.setattr(scanner_mod, "MO2_COMMON_PATHS", ())
        mo2 = _instancia_portable(tmp_path / "rig" / "mo2-portable")

        assert _mismo(await EnvironmentScanner(mo2_path=mo2)._find_mo2(), mo2)

    async def test_bajo_perfil_aislado_la_configurada_sigue_valiendo(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mo2 = _instancia_portable(tmp_path / "mo2")
        monkeypatch.setenv("SKYCLAW_ISOLATED", "1")

        assert _mismo(await EnvironmentScanner(mo2_path=mo2)._find_mo2(), mo2)

    async def test_una_configurada_sin_modorganizer_exe_no_se_inventa(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        vacia = tmp_path / "no-es-mo2"
        vacia.mkdir()
        monkeypatch.setenv("SKYCLAW_ISOLATED", "1")

        assert await EnvironmentScanner(mo2_path=vacia)._find_mo2() is None

    def test_el_bootloader_siembra_la_instancia_del_contexto(self, tmp_path: pathlib.Path) -> None:
        from sky_claw.app.gui._bootloader import _build_environment_scanner

        config_path = tmp_path / "config.toml"
        config_path.write_text("", encoding="utf-8")
        mo2 = _instancia_portable(tmp_path / "mo2")
        ctx = SimpleNamespace(config_path=config_path, mo2=SimpleNamespace(install_root=mo2))

        escaner = _build_environment_scanner(ctx)

        assert _mismo(escaner._configured_mo2_path, mo2)

    def test_sin_controlador_usa_el_mo2_root_de_la_config(self, tmp_path: pathlib.Path) -> None:
        from sky_claw.app.gui._bootloader import _build_environment_scanner

        mo2 = _instancia_portable(tmp_path / "mo2")
        config_path = tmp_path / "config.toml"
        config_path.write_text(f"mo2_root = '{mo2}'\n", encoding="utf-8")

        escaner = _build_environment_scanner(SimpleNamespace(config_path=config_path))

        assert _mismo(escaner._configured_mo2_path, mo2)


# ── P10c: el 403 de GitHub dice qué hacer ───────────────────────────────────────


class _RespuestaGitHub:
    def __init__(self, status: int, headers: dict[str, str]) -> None:
        self.status = status
        self.headers = headers

    async def json(self) -> dict[str, Any]:
        return {}

    def release(self) -> None:
        pass


def _instalador_con_respuesta(respuesta: _RespuestaGitHub) -> ToolsInstaller:
    instalador = object.__new__(ToolsInstaller)

    async def _request(*_a: object, **_k: object) -> _RespuestaGitHub:
        return respuesta

    instalador._gateway = SimpleNamespace(request=_request)
    return instalador


class TestMensajeDeGitHub:
    async def test_limite_de_la_api_dice_cuando_reintentar_y_como_registrar_el_exe(self) -> None:
        reset = int(time.time()) + 1800
        instalador = _instalador_con_respuesta(
            _RespuestaGitHub(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)})
        )

        with pytest.raises(ToolInstallError) as info:
            await instalador._find_github_asset(
                object(), "https://api.github.com/repos/loot/loot/releases/latest", keyword="loot"
            )

        mensaje = str(info.value)
        assert "límite" in mensaje
        assert time.strftime("%H:%M", time.localtime(reset)) in mensaje
        assert "ejecutable" in mensaje and "configuración" in mensaje

    async def test_429_con_limite_agotado_es_el_mismo_caso(self) -> None:
        instalador = _instalador_con_respuesta(_RespuestaGitHub(429, {"X-RateLimit-Remaining": "0"}))

        with pytest.raises(ToolInstallError, match="límite"):
            await instalador._find_github_asset(
                object(), "https://api.github.com/repos/loot/loot/releases/latest", keyword="loot"
            )

    async def test_403_sin_cabeceras_de_limite_tambien_orienta(self) -> None:
        instalador = _instalador_con_respuesta(_RespuestaGitHub(403, {"Retry-After": "60"}))

        with pytest.raises(ToolInstallError) as info:
            await instalador._find_github_asset(
                object(), "https://api.github.com/repos/loot/loot/releases/latest", keyword="loot"
            )

        mensaje = str(info.value)
        assert "403" in mensaje and "60" in mensaje and "ejecutable" in mensaje

    async def test_otro_estado_conserva_el_mensaje_de_siempre(self) -> None:
        instalador = _instalador_con_respuesta(_RespuestaGitHub(500, {}))

        with pytest.raises(ToolInstallError, match="GitHub API returned 500"):
            await instalador._find_github_asset(
                object(), "https://api.github.com/repos/loot/loot/releases/latest", keyword="loot"
            )


# ── P10d: lo que instala la GUI queda registrado, como en el agente ─────────────

#: Las herramientas que la GUI instala Y que tienen campo de config: igualdad literal contra el registro.
_INSTALABLES_CON_CAMPO = {
    spec.key: (spec.installer_method, spec.config_field)
    for spec in iter_external_tool_specs()
    if spec.installer_method is not None and spec.config_field is not None
}


def test_la_familia_de_instalables_con_campo_esta_congelada() -> None:
    assert _INSTALABLES_CON_CAMPO == {
        "loot": ("ensure_loot", "loot_exe"),
        "xedit": ("ensure_xedit", "xedit_exe"),
        "pandora": ("ensure_pandora", "pandora_exe"),
    }


@pytest.mark.parametrize("tool_key", sorted(_INSTALABLES_CON_CAMPO))
async def test_la_instalacion_desde_la_gui_persiste_el_campo(
    tool_key: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    metodo, campo = _INSTALABLES_CON_CAMPO[tool_key]
    exe = _exe(tmp_path / "tools" / tool_key / f"{tool_key}.exe")
    config_path = tmp_path / "config.toml"
    config_path.write_text("", encoding="utf-8")

    async def _ensure(_install_dir: object, _session: object) -> object:
        return SimpleNamespace(exe_path=exe, verification=None, already_existed=False)

    contexto = SimpleNamespace(
        tools_installer=SimpleNamespace(**{metodo: _ensure}),
        install_dir=tmp_path / "tools",
        session=None,
        config_path=config_path,
    )
    for spec in iter_external_tool_specs():
        if spec.install_env_var:
            monkeypatch.delenv(spec.install_env_var, raising=False)
    store = ReactiveStore()

    await run_ritual_install(tool_key, app_context=contexto, store=store)

    en_disco = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert _mismo(en_disco.get(campo), exe), f"la GUI instaló {tool_key} y no registró {campo}"
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "positive"


async def test_si_no_se_puede_registrar_la_gui_lo_dice(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw.local import local_config

    exe = _exe(tmp_path / "tools" / "LOOT" / "LOOT.exe")

    async def _ensure(_install_dir: object, _session: object) -> object:
        return SimpleNamespace(exe_path=exe, verification=None, already_existed=False)

    async def _falla(*_a: object, **_k: object) -> None:
        raise OSError("disco lleno")

    monkeypatch.setattr(local_config, "persistir_campo_bloqueante", _falla)
    monkeypatch.delenv("LOOT_EXE", raising=False)
    contexto = SimpleNamespace(
        tools_installer=SimpleNamespace(ensure_loot=_ensure),
        install_dir=tmp_path / "tools",
        session=None,
        config_path=tmp_path / "config.toml",
    )
    store = ReactiveStore()

    await run_ritual_install("loot", app_context=contexto, store=store)

    feedback = store.get(STORE_KEY_RITUAL_FEEDBACK)
    assert feedback["type"] == "warning"
    assert "loot_exe" in feedback["text"]


class _RunnerQueOrdena:
    def __init__(self) -> None:
        self.perfiles: list[str] = []
        self.llamadas = 0

    def for_profile(self, perfil: str) -> _RunnerQueOrdena:
        self.perfiles.append(perfil)
        return self

    async def sort(self, *, update_masterlist: bool = False) -> str:
        self.llamadas += 1
        return "ordenado"


class TestGuardiaQueSeRearma:
    async def test_sin_reconstructor_sigue_siendo_la_guardia_f8(self) -> None:
        guardia = VfsRequiredLootRunner("F8 guard: faltan rutas")

        assert guardia.for_profile("Rig") is guardia
        with pytest.raises(LOOTNotFoundError, match="F8 guard"):
            await guardia.sort()

    async def test_con_el_loot_ya_registrado_ordena_con_el_runner_nuevo(self) -> None:
        real = _RunnerQueOrdena()
        pedidos: list[str] = []

        def _reconstruir(perfil: str) -> _RunnerQueOrdena:
            pedidos.append(perfil)
            return real

        guardia = VfsRequiredLootRunner("F8 guard: faltan rutas", reconstruir=_reconstruir, perfil="Default")

        assert await guardia.for_profile("Rig").sort() == "ordenado"
        assert pedidos == ["Rig"]

    async def test_el_runner_reconstruido_se_reusa(self) -> None:
        real = _RunnerQueOrdena()
        pedidos: list[str] = []

        def _reconstruir(perfil: str) -> _RunnerQueOrdena:
            pedidos.append(perfil)
            return real

        guardia = VfsRequiredLootRunner("F8", reconstruir=_reconstruir, perfil="Rig")
        await guardia.sort()
        await guardia.sort()

        assert pedidos == ["Rig"] and real.llamadas == 2

    async def test_si_sigue_faltando_algo_falla_con_el_motivo_nuevo(self) -> None:
        guardia = VfsRequiredLootRunner(
            "F8 guard: faltan rutas",
            reconstruir=lambda _perfil: VfsRequiredLootRunner("F8 guard: falta LOOT"),
            perfil="Rig",
        )

        with pytest.raises(LOOTNotFoundError, match="falta LOOT"):
            await guardia.sort()

    async def test_un_error_al_reconstruir_no_escapa_como_otra_cosa(self) -> None:
        def _explota(_perfil: str) -> object:
            raise RuntimeError("instancia inconsistente")

        guardia = VfsRequiredLootRunner("F8 guard: faltan rutas", reconstruir=_explota, perfil="Rig")

        with pytest.raises(LOOTNotFoundError, match="instancia inconsistente"):
            await guardia.sort()

    async def test_un_rearme_colgado_tiene_techo_y_no_cuelga_el_sort(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Review Codex #1132: el rearme lee disco (INI de MO2, rutas). Un volumen lento o desconectado no puede colgar
        el sort ni el cierre: hilo *daemon* de ``run_off_loop`` con el techo de los detectores, nunca
        ``asyncio.to_thread`` (cuyos hilos ``asyncio.run`` joinea sin timeout al cerrar)."""
        import asyncio
        import inspect
        import threading

        from sky_claw import config

        monkeypatch.setattr(config, "SEARCH_TIMEOUT_SECONDS", 0.2)
        liberar = threading.Event()

        def _colgado(_perfil: str) -> object:
            liberar.wait(10)
            raise AssertionError("el rearme no debió esperar al disco colgado")

        guardia = VfsRequiredLootRunner("F8 guard: faltan rutas", reconstruir=_colgado, perfil="Rig")
        try:
            with pytest.raises(LOOTNotFoundError, match="superó"):
                await asyncio.wait_for(guardia.sort(), timeout=5)
        finally:
            liberar.set()

        import textwrap

        arbol = ast.parse(textwrap.dedent(inspect.getsource(VfsRequiredLootRunner._rearmar)))
        llamados = {
            n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", None)
            for n in ast.walk(arbol)
            if isinstance(n, ast.Call)
        }
        assert "run_off_loop" in llamados and "to_thread" not in llamados
