"""Lo que el chat cambia en MO2 se ve sin reiniciar: panel «Mods», contador, «ORDEN DE CARGA» y contexto del agente.

Los cuatro leen la base de mods, y la base solo se igualaba a MO2 al arrancar. Propiedad: *toda tool que instala,
activa o quita mods en MO2 vuelve a copiar la lista de MO2 a la base al terminar*. El botón «Instalar» de Community
Shaders activa mods con la misma primitiva y hace lo mismo.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import pathlib
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from sky_claw.app.agent.context_manager import ContextManager
from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.db.async_registry import AsyncModRegistry
from sky_claw.app.gui import _bootloader
from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_IN_FLIGHT, run_ritual_install
from sky_claw.app.gui.state.reactive_store import ReactiveStore
from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV
from sky_claw.app.orchestrator.sync_engine import SyncEngine
from sky_claw.app.scraper.masterlist import MasterlistClient
from sky_claw.app.security.hitl import Decision
from sky_claw.app.security.network_gateway import NetworkGateway
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.discovery.environment import EnvironmentSnapshot, MO2Info, SkyrimEdition, SkyrimInfo
from sky_claw.local.fomod.installer import InstallResult
from sky_claw.local.local_config import LocalConfig
from sky_claw.local.mo2 import vfs
from sky_claw.local.mo2.vfs import MO2Controller
from sky_claw.local.tools import grass_publicacion
from sky_claw.local.tools_installer import ModInstallResult
from tests._candado_libre import GestorQueConcede

PERFIL = "Mi perfil"
NUEVO = "Mod Nuevo"


@pytest.fixture(autouse=True)
def _sin_programas_de_modding(monkeypatch: pytest.MonkeyPatch) -> None:
    """Restaurar un mod exige MO2 cerrado: nunca se mira la máquina que corre los tests."""
    monkeypatch.setattr(grass_publicacion, "listar_procesos", lambda: ("explorer.exe",))


class _Sesion:
    """Una instancia de MO2 en disco y la base que la GUI y el agente leen, igualadas como al arrancar."""

    def __init__(self, raiz: pathlib.Path, registro: AsyncModRegistry, db: pathlib.Path) -> None:
        self.raiz = raiz
        self.registro = registro
        self.db = db
        self.mo2 = MO2Controller(raiz, path_validator=PathValidator(roots=[raiz]))
        self.motor = SyncEngine(mo2=self.mo2, masterlist=MagicMock(), registry=registro)

    async def en_mo2(self) -> dict[str, bool]:
        return {nombre: activo async for nombre, activo in self.mo2.read_modlist(PERFIL)}

    async def en_la_base(self) -> dict[str, bool]:
        return {m["name"]: m["enabled_in_vfs"] for m in await self.registro.search_mods("") if m["installed"]}


@pytest.fixture
async def sesion(tmp_path: pathlib.Path) -> AsyncIterator[_Sesion]:
    raiz = tmp_path / "MO2"
    perfil = raiz / "profiles" / PERFIL
    perfil.mkdir(parents=True)
    for mod in ("SkyUI", "USSEP"):
        (raiz / "mods" / mod).mkdir(parents=True)
    (perfil / "modlist.txt").write_text("+SkyUI\n+USSEP\n", encoding="utf-8")
    db = tmp_path / "mods.db"
    registro = AsyncModRegistry(db)
    await registro.open()
    try:
        actual = _Sesion(raiz, registro, db)
        await actual.motor.importar_lista(PERFIL)
        yield actual
    finally:
        await registro.close()


class _OperadorQueAprueba:
    async def request_approval(self, **_kwargs: Any) -> Decision:
        return Decision.APPROVED


def _herramientas(sesion: _Sesion, **extra: Any) -> AsyncToolRegistry:
    return AsyncToolRegistry(
        registry=sesion.registro,
        mo2=sesion.mo2,
        sync_engine=sesion.motor,
        hitl=_OperadorQueAprueba(),
        lock_manager=GestorQueConcede(),
        mo2_profile=PERFIL,
        **extra,
    )


async def _pedir(herramientas: AsyncToolRegistry, nombre: str, argumentos: dict[str, Any]) -> dict[str, Any]:
    respuesta: dict[str, Any] = json.loads(await herramientas.execute(nombre, argumentos))
    return respuesta


def _community_shaders_en_disco(sesion: _Sesion, tmp_path: pathlib.Path) -> tuple[pathlib.Path, AsyncMock]:
    """El juego de mentira y un instalador que deja el mod en ``mods/`` sin activarlo, como el real."""
    juego = tmp_path / "Skyrim"
    juego.mkdir()
    (juego / "SkyrimSE.exe").write_bytes(b"exe")
    carpeta = sesion.raiz / "mods" / NUEVO
    carpeta.mkdir()
    instalado = ModInstallResult(mod_name=NUEVO, mod_dir=carpeta, version="v1", already_existed=False)
    return juego, AsyncMock(return_value=[instalado])


# ── Una receta por tool: deja todo listo y devuelve (argumentos, piezas extra del registry) ──────────────
_Receta = Callable[[_Sesion, pathlib.Path, pytest.MonkeyPatch], Awaitable[tuple[dict[str, Any], dict[str, Any]]]]


async def _desactivar(sesion: _Sesion, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    return {"mod_name": "SkyUI", "enable": False}, {}


async def _desinstalar(sesion: _Sesion, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    return {"mod_name": "SkyUI"}, {}


async def _restaurar(sesion: _Sesion, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    await sesion.mo2.desinstalar_mod(await sesion.mo2.inspeccionar_desinstalacion("SkyUI"))
    await sesion.motor.importar_lista(PERFIL)
    return {"mod_name": "SkyUI"}, {}


async def _instalar_archivo(sesion: _Sesion, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    class _Instalador:
        async def install(self, *, mo2_mods_dir: pathlib.Path, **_kwargs: Any) -> InstallResult:
            (mo2_mods_dir / NUEVO).mkdir()
            return InstallResult(mod_name=NUEVO, installed=True)

    return {"archive_path": str(tmp_path / "mod.zip")}, {"fomod_installer": _Instalador()}


async def _instalar_herramienta(sesion: _Sesion, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    juego, ensure = _community_shaders_en_disco(sesion, tmp_path)
    monkeypatch.setattr("sky_claw.local.discovery.scanner.detect_skyrim_edition", lambda _: SimpleNamespace(value="SE"))
    monkeypatch.setattr("sky_claw.local.discovery.scanner.read_skyrim_version", lambda _: "1.5.97")
    return {"tools": ["community_shaders"]}, {
        "tools_installer": SimpleNamespace(ensure_community_shaders=ensure),
        "local_cfg": LocalConfig(mo2_root=str(sesion.raiz), skyrim_path=str(juego)),
        "config_path": tmp_path / "config.json",
        "downloader": MagicMock(),
        "gateway": MagicMock(),
    }


_RECETAS: dict[str, _Receta] = {
    "install_mod_from_archive": _instalar_archivo,
    "restore_mod": _restaurar,
    "setup_tools": _instalar_herramienta,
    "toggle_mod": _desactivar,
    "uninstall_mod": _desinstalar,
}


@pytest.mark.parametrize("tool", sorted(_RECETAS))
async def test_tras_la_tool_la_base_queda_como_mo2(
    tool: str, sesion: _Sesion, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argumentos, extra = await _RECETAS[tool](sesion, tmp_path, monkeypatch)
    antes = await sesion.en_la_base()

    respuesta = await _pedir(_herramientas(sesion, **extra), tool, argumentos)

    assert respuesta.get("community_shaders", respuesta)["success"] is True, respuesta
    assert await sesion.en_la_base() == await sesion.en_mo2()
    assert await sesion.en_la_base() != antes


async def test_tras_desactivar_por_chat_lo_ven_el_panel_el_contador_y_el_agente(
    sesion: _Sesion, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _pedir(_herramientas(sesion), "toggle_mod", {"mod_name": "SkyUI", "enable": False})

    contexto = await ContextManager(str(sesion.db), str(sesion.raiz / "profiles" / PERFIL)).build_prompt_context(
        "", ["SkyUI"]
    )
    store, activos = ReactiveStore(), MagicMock()

    async def _una_sola_vuelta(_segundos: float) -> None:
        raise asyncio.CancelledError

    with monkeypatch.context() as parche:
        parche.setattr(_bootloader, "get_state", lambda: SimpleNamespace(active_mods=activos))
        parche.setattr("sky_claw.app.gui.state.get_store", lambda: store)
        parche.setattr(_bootloader.asyncio, "sleep", _una_sola_vuelta)
        ciclo = SimpleNamespace(registry=sesion.registro, completando_mods=False)
        await _bootloader._gui_mod_update_loop(ciclo)  # type: ignore[arg-type]

    # «mods_list» alimenta el panel «Mods» y «ORDEN DE CARGA»; «active_mods», el contador.
    assert {m["name"]: m["enabled_in_vfs"] for m in store.get("mods_list")} == {"SkyUI": False, "USSEP": True}
    activos.set.assert_called_once_with(1)
    assert "⏳ Inactive" in contexto


async def test_si_la_tool_corta_a_mitad_la_base_igual_queda_como_mo2(sesion: _Sesion) -> None:
    herramientas = _herramientas(sesion)

    async def _cambia_y_corta(**_kwargs: Any) -> str:
        await sesion.mo2.toggle_mod_in_modlist("SkyUI", PERFIL, False)
        raise asyncio.CancelledError

    herramientas.tools["toggle_mod"].fn = _cambia_y_corta

    with pytest.raises(asyncio.CancelledError):
        await herramientas.execute("toggle_mod", {"mod_name": "SkyUI", "enable": False})

    assert await sesion.en_la_base() == await sesion.en_mo2() == {"SkyUI": False, "USSEP": True}


async def test_si_no_se_puede_releer_la_lista_el_cambio_sigue_valiendo(
    sesion: _Sesion, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(sesion.motor, "importar_lista", AsyncMock(side_effect=OSError("disco desconectado")))

    respuesta = await _pedir(_herramientas(sesion), "toggle_mod", {"mod_name": "SkyUI", "enable": False})

    assert respuesta["success"] is True
    assert (await sesion.en_mo2())["SkyUI"] is False
    assert "No se pudo releer la lista de mods de MO2" in caplog.text


async def _preparar_cambio(
    tool: str, sesion: _Sesion, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[], Awaitable[Any]]:
    if tool == "gui":
        contexto, store = _instalacion_gui(sesion, tmp_path)
        return lambda: run_ritual_install("community_shaders", app_context=contexto, store=store)
    argumentos, extra = await _RECETAS[tool](sesion, tmp_path, monkeypatch)
    return lambda: _herramientas(sesion, **extra).execute(tool, argumentos)


@pytest.mark.parametrize("tool", ["toggle_mod", "install_mod_from_archive", "setup_tools", "gui"])
@pytest.mark.parametrize("tardio", [False, True])
async def test_cancelar_durante_el_reemplazo_relee_el_archivo_definitivo(
    sesion: _Sesion, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, tardio: bool, tool: str
) -> None:
    inicio, soltar, fin = threading.Event(), threading.Event(), threading.Event()
    original = os.replace
    destino = sesion.raiz / "profiles" / PERFIL / "modlist.txt"

    def _reemplazar(src: Any, dst: Any, **kwargs: Any) -> None:
        if dst == destino:
            inicio.set()
            assert soltar.wait(10)
        original(src, dst, **kwargs)
        if dst == destino:
            fin.set()

    monkeypatch.setattr(os, "replace", _reemplazar)
    if tardio:
        monkeypatch.setattr("sky_claw.app.orchestrator.sync_engine._PLAZO_CANCELACION", 0.05)
    liberaciones: list[bool] = []

    async def _liberar(*args: Any, **kwargs: Any) -> bool:
        liberaciones.append(fin.is_set())
        return True

    monkeypatch.setattr(GestorQueConcede, "release_lock", _liberar)
    cambio = await _preparar_cambio(tool, sesion, tmp_path, monkeypatch)
    tarea = asyncio.ensure_future(cambio())
    try:
        assert await asyncio.to_thread(inicio.wait, 5)
        tarea.cancel("original")
        terminadas, _ = await asyncio.wait({tarea}, timeout=1 if tardio else 0.1)
        bajo_candado = sesion.mo2._modlist_lock.locked()
    finally:
        soltar.set()
    with pytest.raises(asyncio.CancelledError, match="original"):
        await tarea
    assert await asyncio.to_thread(fin.wait, 5)
    assert bajo_candado
    assert (tarea in terminadas) == tardio
    esperado = {"SkyUI": False, "USSEP": True} if tool == "toggle_mod" else {"SkyUI": True, "USSEP": True, NUEVO: True}
    if tardio:
        async with asyncio.timeout(5):
            while await sesion.en_la_base() != esperado:
                await asyncio.sleep(0.01)
    assert await sesion.en_la_base() == await sesion.en_mo2() == esperado
    assert liberaciones == [True]


@pytest.mark.parametrize("tool", [*sorted(_RECETAS), "gui"])
@pytest.mark.parametrize("tardio", [False, True])
async def test_cancelar_durante_la_relectura_no_la_interrumpe(
    sesion: _Sesion, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, tool: str, tardio: bool
) -> None:
    # La mutación terminó, pero otra importación aún tiene el candado de lectura.
    inicio, fin = asyncio.Event(), asyncio.Event()
    importar = sesion.motor.importar_lista

    async def _observar(perfil: str) -> Any:
        inicio.set()
        resultado = await importar(perfil)
        fin.set()
        return resultado

    cambio = await _preparar_cambio(tool, sesion, tmp_path, monkeypatch)
    monkeypatch.setattr(sesion.motor, "importar_lista", _observar)
    if tardio:
        monkeypatch.setattr("sky_claw.app.orchestrator.sync_engine._PLAZO_CANCELACION", 0.05)
    async with sesion.motor._candado_importacion:
        tarea = asyncio.ensure_future(cambio())
        await asyncio.wait_for(inicio.wait(), 5)
        assert await sesion.en_mo2() != await sesion.en_la_base()
        tarea.cancel("original")
        terminadas, _ = await asyncio.wait({tarea}, timeout=1 if tardio else 0.1)
    with pytest.raises(asyncio.CancelledError, match="original"):
        await tarea
    assert (tarea in terminadas) == tardio
    await asyncio.wait_for(fin.wait(), 5)
    assert await sesion.en_la_base() == await sesion.en_mo2()


async def test_cancelar_el_chat_no_espera_un_disco_colgado(sesion: _Sesion, monkeypatch: pytest.MonkeyPatch) -> None:
    herramientas = _herramientas(sesion)
    inicio = asyncio.Event()
    bloqueo = asyncio.Event()

    async def _esperar(**_kwargs: Any) -> str:
        inicio.set()
        await bloqueo.wait()
        return ""

    herramientas.tools["toggle_mod"].fn = _esperar
    monkeypatch.setattr("sky_claw.app.orchestrator.sync_engine._PLAZO_CANCELACION", 0.05, raising=False)
    with patch.object(sesion.motor, "importar_lista") as importar:

        async def _colgada(_perfil: str) -> None:
            await bloqueo.wait()

        importar.side_effect = _colgada
        tarea = asyncio.create_task(herramientas.execute("toggle_mod", {"mod_name": "SkyUI", "enable": False}))
        await asyncio.wait_for(inicio.wait(), 5)
        tarea.cancel("original")
        terminadas, _ = await asyncio.wait({tarea}, timeout=1)
        bloqueo.set()
        with pytest.raises(asyncio.CancelledError, match="original"):
            await tarea
        importar.assert_awaited_once_with(PERFIL)
        assert tarea in terminadas


async def test_una_lectura_lenta_no_pisa_el_cambio_siguiente(sesion: _Sesion) -> None:
    leyendo, soltar = asyncio.Event(), asyncio.Event()
    inicio_segunda = asyncio.Event()

    async def _metas(fn: Callable[[], Any]) -> Any:
        if not leyendo.is_set():
            leyendo.set()
            await soltar.wait()
        return fn()

    async def _segunda() -> None:
        inicio_segunda.set()
        await sesion.motor.importar_lista(PERFIL)

    with patch("sky_claw.app.orchestrator.sync_engine.run_off_loop", side_effect=_metas):
        primera = asyncio.create_task(sesion.motor.importar_lista(PERFIL))
        await asyncio.wait_for(leyendo.wait(), 5)
        await sesion.mo2.toggle_mod_in_modlist("SkyUI", PERFIL, False)
        segunda = asyncio.create_task(_segunda())
        await inicio_segunda.wait()
        await asyncio.wait({segunda}, timeout=0.2)
        soltar.set()
        await asyncio.gather(primera, segunda)
    assert await sesion.en_la_base() == await sesion.en_mo2()


def _instalacion_gui(sesion: _Sesion, tmp_path: pathlib.Path) -> tuple[SimpleNamespace, ReactiveStore]:
    juego, ensure = _community_shaders_en_disco(sesion, tmp_path)
    store = ReactiveStore()
    store.set(
        STORE_KEY_ENV,
        EnvironmentSnapshot(
            skyrim=SkyrimInfo(path=juego, exe_name="SkyrimSE.exe", edition=SkyrimEdition.SE, version="1.5.97"),
            mo2=MO2Info(path=sesion.raiz, profiles=[PERFIL], mods_dir=sesion.raiz / "mods"),
        ),
    )
    config_path = tmp_path / "config.toml"
    config_path.write_text('llm_provider = "anthropic"\n', encoding="utf-8")
    contexto = SimpleNamespace(
        tools_installer=SimpleNamespace(ensure_community_shaders=ensure),
        install_dir=None,
        session="sesion",
        network=SimpleNamespace(downloader="descargas"),
        config_path=config_path,
        mo2=sesion.mo2,
        mo2_profile=PERFIL,
        lock_manager=GestorQueConcede(),
        sync_engine=sesion.motor,
    )

    return contexto, store


@pytest.mark.parametrize("caso", ["chat", "error", "gui"])
async def test_relectura_bloqueada_no_retiene_resultado_error_ni_ritual(
    sesion: _Sesion,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caso: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr("sky_claw.app.orchestrator.sync_engine._PLAZO_RELECTURA", 0.05, raising=False)
    async with sesion.motor._candado_importacion, asyncio.timeout(5):
        if caso == "gui":
            contexto, store = _instalacion_gui(sesion, tmp_path)
            await run_ritual_install("community_shaders", app_context=contexto, store=store)
            assert store.get(STORE_KEY_RITUAL_IN_FLIGHT) is False
            assert store.get("ritual_feedback")["type"] == "positive"
        else:
            herramientas = _herramientas(sesion)
            args = {"mod_name": "SkyUI", "enable": False}
            if caso == "error":
                original = OSError("fallo original")
                herramientas.tools["toggle_mod"].fn = AsyncMock(side_effect=original)
                with pytest.raises(OSError) as error:
                    await herramientas.execute("toggle_mod", args)
                assert error.value is original
            else:
                assert (await _pedir(herramientas, "toggle_mod", args))["success"] is True
    assert "No se pudo releer la lista de mods de MO2" in caplog.text


@pytest.mark.parametrize("cancelar", [False, True])
async def test_el_boton_instalar_de_community_shaders_tambien_deja_la_base_como_mo2(
    sesion: _Sesion, tmp_path: pathlib.Path, cancelar: bool
) -> None:
    """El gemelo de la ventana: activa mods en el mismo ``modlist.txt``."""
    contexto, store = _instalacion_gui(sesion, tmp_path)
    if cancelar:
        agregar = sesion.mo2.add_mod_to_modlist

        async def _activar_y_cortar(nombre: str, *, profile: str) -> None:
            await agregar(nombre, profile=profile)
            raise asyncio.CancelledError

        with (
            patch.object(sesion.mo2, "add_mod_to_modlist", side_effect=_activar_y_cortar),
            pytest.raises(asyncio.CancelledError),
        ):
            await run_ritual_install("community_shaders", app_context=contexto, store=store)
    else:
        await run_ritual_install("community_shaders", app_context=contexto, store=store)
        assert store.get("ritual_feedback")["type"] == "positive"
    assert await sesion.en_la_base() == await sesion.en_mo2()
    assert NUEVO in await sesion.en_la_base()


async def test_completar_con_nexus_no_devuelve_un_mod_a_como_estaba(sesion: _Sesion) -> None:
    """Al arrancar, Nexus completa los datos durante minutos con la lista que leyó al empezar."""
    (sesion.raiz / "mods" / "SkyUI" / "meta.ini").write_text("[General]\nmodid=12604\n", encoding="utf-8")
    await sesion.motor.importar_lista(PERFIL)
    consultando, responder = asyncio.Event(), asyncio.Event()

    async def _nexus(mod_id: int, _session: object, **_kwargs: object) -> dict[str, Any]:
        consultando.set()
        await responder.wait()
        return {"mod_id": mod_id, "name": "SkyUI", "version": "5.2", "author": "Equipo SkyUI"}

    masterlist = MasterlistClient(gateway=NetworkGateway(), api_key="fake")
    motor = SyncEngine(mo2=sesion.mo2, masterlist=masterlist, registry=sesion.registro)
    with patch.object(masterlist, "fetch_mod_info", side_effect=_nexus):
        completando = asyncio.create_task(motor.run(MagicMock(spec=aiohttp.ClientSession), profile=PERFIL))
        await asyncio.wait_for(consultando.wait(), timeout=30)
        await _pedir(_herramientas(sesion), "toggle_mod", {"mod_name": "SkyUI", "enable": False})
        responder.set()
        await completando

    skyui = next(m for m in await sesion.registro.search_mods("") if m["name"] == "SkyUI")
    # ``author`` lo pone Nexus: confirma que la completación corrió.
    async with sesion.registro._conn.execute("SELECT author FROM mods WHERE name = ?", ("SkyUI",)) as cur:
        autor = (await cur.fetchone())[0]
    assert (skyui["enabled_in_vfs"], autor) == (False, "Equipo SkyUI")


# ── Anclas: la lista de tools que cambian mods se enumera, no se recuerda ────────────────────────────────
_TOOLS = pathlib.Path(__file__).resolve().parents[1] / "sky_claw" / "app" / "agent" / "tools"


def _funciones(arbol: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]


def _usa(nodo: ast.AST) -> set[str]:
    """Nombres y atributos que aparecen dentro del nodo."""
    nombres = {n.id for n in ast.walk(nodo) if isinstance(n, ast.Name)}
    return nombres | {n.attr for n in ast.walk(nodo) if isinstance(n, ast.Attribute)}


def _que_llegan_a(objetivos: set[str], usos: dict[str, set[str]]) -> set[str]:
    """``objetivos`` más toda función que los use, directa o indirectamente."""
    alcanzan = set(objetivos)
    while nuevas := {nombre for nombre, usa in usos.items() if usa & alcanzan} - alcanzan:
        alcanzan |= nuevas
    return alcanzan


def _primitivas_que_cambian_mods() -> set[str]:
    """Métodos públicos de ``MO2Controller`` que terminan escribiendo el ``modlist.txt``."""
    arbol = ast.parse(pathlib.Path(vfs.__file__).read_text(encoding="utf-8"))
    clase = next(n for n in ast.walk(arbol) if isinstance(n, ast.ClassDef) and n.name == "MO2Controller")
    usos = {f.name: _usa(f) for f in _funciones(clase)}
    return {n for n in _que_llegan_a({"_escribir_modlist"}, usos) if not n.startswith("_")}


def _tools_que_cambian_mods() -> set[str]:
    """Tools registradas cuyo ``fn`` llega a una de esas primitivas."""
    usos: dict[str, set[str]] = {}
    for ruta in _TOOLS.glob("*.py"):
        for funcion in _funciones(ast.parse(ruta.read_text(encoding="utf-8"))):
            usos.setdefault(funcion.name, set()).update(_usa(funcion))
    alcanzan = _que_llegan_a(_primitivas_que_cambian_mods(), usos)

    registro = ast.parse((_TOOLS / "__init__.py").read_text(encoding="utf-8"))
    registradas: dict[str, set[str]] = {}
    for nodo in ast.walk(registro):
        if isinstance(nodo, ast.Assign) and ast.unparse(nodo.targets[0]).startswith("self._tools["):
            clave = nodo.targets[0].slice  # type: ignore[attr-defined]
            fn = next(k.value for k in nodo.value.keywords if k.arg == "fn")  # type: ignore[attr-defined]
            registradas[getattr(clave, "value", ast.unparse(clave))] = _usa(fn)
    assert len(registradas) > 30, "el censo dejó de ver las registraciones"
    return {nombre for nombre, usa in registradas.items() if usa & alcanzan}


def test_las_primitivas_que_cambian_mods_se_ven() -> None:
    assert {"add_mod_to_modlist", "toggle_mod_in_modlist", "desinstalar_mod", "restaurar_mod"} <= (
        _primitivas_que_cambian_mods()
    )


def test_la_lista_de_tools_que_cambian_mods_esta_completa() -> None:
    from sky_claw.app.agent.tools import HERRAMIENTAS_QUE_CAMBIAN_MODS

    assert _tools_que_cambian_mods() == set(HERRAMIENTAS_QUE_CAMBIAN_MODS) == set(_RECETAS)


@pytest.mark.parametrize("tool", ["toggle_mod", "install_mod_from_archive", "gui"])
@pytest.mark.parametrize("agotado", [False, True])
async def test_apagar_tras_cancelar_espera_antes_de_cerrar_sqlite(
    sesion: _Sesion, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, tool: str, agotado: bool
) -> None:
    from sky_claw.app_context import AppContext

    contexto = AppContext(SimpleNamespace(db_path=sesion.db))
    contexto.sync_engine = sesion.motor
    contexto.database.registry = sesion.registro
    contexto._push_startup_cleanup(contexto.database.close)
    contexto._startup_shutdown_timeout_s = 0.2 if agotado else 5
    monkeypatch.setattr("sky_claw.app.orchestrator.sync_engine._PLAZO_CANCELACION", 0.05)
    inicio, soltar, fin = asyncio.Event(), asyncio.Event(), asyncio.Event()
    importar = sesion.motor.importar_lista

    async def _pausar(perfil: str) -> Any:
        inicio.set()
        try:
            await soltar.wait()
            return await importar(perfil)
        finally:
            fin.set()

    cambio = await _preparar_cambio(tool, sesion, tmp_path, monkeypatch)
    monkeypatch.setattr(sesion.motor, "importar_lista", _pausar)
    tarea = asyncio.ensure_future(cambio())
    await asyncio.wait_for(inicio.wait(), 5)
    tarea.cancel("original")
    with pytest.raises(asyncio.CancelledError, match="original"):
        await asyncio.wait_for(tarea, 1)
    cierre = asyncio.create_task(contexto.stop())
    try:
        if agotado:
            async with asyncio.timeout(2):
                with pytest.raises(TimeoutError, match="mods"):
                    await cierre
            assert contexto.database.registry is None
        else:
            hechas, _ = await asyncio.wait({cierre}, timeout=0.1)
            assert not hechas
            assert contexto.database.registry is sesion.registro
    finally:
        soltar.set()
        await asyncio.wait_for(fin.wait(), 5)
        await asyncio.gather(cierre, return_exceptions=True)
    if not agotado:
        await cierre
        assert contexto.database.registry is None
        await sesion.registro.open()
        assert await sesion.en_la_base() == await sesion.en_mo2()


async def test_shutdown_del_motor_espera_el_cambio_cancelado(sesion: _Sesion, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sky_claw.app.orchestrator.sync_engine._PLAZO_CANCELACION", 0.05)
    # No abrir modlist.txt en paralelo a os.replace: Windows puede denegar el reemplazo.
    leyendo = asyncio.Event()
    importar = sesion.motor.importar_lista

    async def _observar(perfil: str) -> Any:
        leyendo.set()
        return await importar(perfil)

    monkeypatch.setattr(sesion.motor, "importar_lista", _observar)
    async with sesion.motor._candado_importacion:
        tarea = asyncio.create_task(_herramientas(sesion).execute("toggle_mod", {"mod_name": "SkyUI", "enable": False}))
        await asyncio.wait_for(leyendo.wait(), 5)
        tarea.cancel("original")
        with pytest.raises(asyncio.CancelledError, match="original"):
            await asyncio.wait_for(tarea, 1)
        cierre = asyncio.create_task(sesion.motor.shutdown())
        hechas, _ = await asyncio.wait({cierre}, timeout=0.1)
        assert not hechas
    await asyncio.wait_for(cierre, 5)
    assert await sesion.en_la_base() == await sesion.en_mo2() == {"SkyUI": False, "USSEP": True}


async def test_cierre_rechaza_telegram_durante_el_drenaje(sesion: _Sesion, monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw import app_context
    from sky_claw.app.comms.telegram_polling import TelegramPolling

    ctx = app_context.AppContext(SimpleNamespace(db_path=sesion.db))
    ctx.sync_engine = sesion.motor
    ctx.database.registry = sesion.registro
    ctx._push_startup_cleanup(ctx.database.close)
    herramientas = _herramientas(sesion)
    respuesta = {}

    class _Handler:
        async def process_update(self, update: dict[str, Any]) -> None:
            respuesta.update(await _pedir(herramientas, "toggle_mod", {"mod_name": "SkyUI", "enable": False}))

    ctx.polling = TelegramPolling("simulado", _Handler(), None, authorized_chat_id=123)
    leyendo, soltar, drenando = asyncio.Event(), asyncio.Event(), asyncio.Event()
    importar = sesion.motor.importar_lista
    esperar = app_context.esperar_cambios_de_mods

    async def _leer(perfil: str) -> Any:
        if not leyendo.is_set():
            leyendo.set()
            await soltar.wait()
        return await importar(perfil)

    async def _esperar(*args: Any) -> Any:
        drenando.set()
        return await esperar(*args)

    monkeypatch.setattr(sesion.motor, "importar_lista", _leer)
    monkeypatch.setattr(app_context, "esperar_cambios_de_mods", _esperar)
    primera = asyncio.create_task(_pedir(herramientas, "toggle_mod", {"mod_name": "USSEP", "enable": False}))
    await asyncio.wait_for(leyendo.wait(), 5)
    cierre = asyncio.create_task(ctx.stop())
    try:
        await asyncio.wait_for(drenando.wait(), 5)
        await ctx.polling._process_raw_update({"message": {"chat": {"id": 123}}})
    finally:
        soltar.set()
        await cierre
    assert (await primera)["success"] is True
    assert respuesta["success"] is False
    assert not sesion.motor._cambios_pendientes
    await sesion.registro.open()
    assert await sesion.en_mo2() == await sesion.en_la_base() == {"SkyUI": True, "USSEP": False}


@pytest.mark.parametrize("tool", [*sorted(_RECETAS), "gui"])
async def test_motor_cerrado_no_admite_cambios(
    sesion: _Sesion, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    cambio = await _preparar_cambio(tool, sesion, tmp_path, monkeypatch)
    antes = await sesion.en_mo2()
    await sesion.motor.shutdown()
    resultado = await cambio()
    if tool != "gui":
        assert json.loads(resultado)["success"] is False
    assert await sesion.en_mo2() == antes
    assert not sesion.motor._cambios_pendientes


async def test_cierre_durante_descarga_no_activa_en_otra_sesion(sesion: _Sesion, tmp_path: pathlib.Path) -> None:
    from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK

    contexto, store = _instalacion_gui(sesion, tmp_path)
    ensure = contexto.tools_installer.ensure_community_shaders
    antes = contexto.config_path.read_bytes()

    async def _terminar_descarga(*args: Any, **kwargs: Any) -> Any:
        await sesion.motor.shutdown()
        contexto.sync_engine = None
        return ensure.return_value

    ensure.side_effect = _terminar_descarga
    await run_ritual_install("community_shaders", app_context=contexto, store=store)
    assert store.get(STORE_KEY_RITUAL_IN_FLIGHT) is False
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "warning"
    assert await sesion.en_mo2() == await sesion.en_la_base() == {"SkyUI": True, "USSEP": True}
    assert contexto.config_path.read_bytes() == antes
