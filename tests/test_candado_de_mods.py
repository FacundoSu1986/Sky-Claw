"""Mientras LOOT ordena, ningún camino de Sky-Claw cambia los mods.

LOOT lee el perfil y los mods al arrancar y recién al final escribe el orden. Si en el medio alguien
activa, desactiva, instala o desinstala un mod, el resultado describe un perfil que ya no existe: el
servicio lo detecta a la salida, descarta la corrida y el orden de carga queda **reservado** hasta una
recuperación a mano. El operador apagó un mod y terminó sin poder ordenar.

La propiedad: *el candado de ``mods/`` solo protege si TODOS los que cambian mods lo toman, o ya tienen
la reserva ``load-order`` que LOOT también toma*. Se prueba de tres formas:

- comportamiento: LOOT corriendo de verdad (solo el proceso es de mentira) y cada camino, del agente y de
  la GUI, intentando cambiar mods; y al revés, LOOT con un cambio de mods a medio hacer;
- censo por AST: cada llamada a un mutador de ``MO2Controller`` tiene que estar cubierta por el candado o
  por la reserva, en ella misma o en TODOS sus llamadores. No es una lista: un camino nuevo rompe el test
  sin que nadie se acuerde de anotarlo;
- cableado: ``AppContext`` les da a LOOT, al agente y a la GUI el mismo gestor y la misma carpeta.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import functools
import json
import pathlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.db.load_order_coordination import LoadOrderCoordination, estado_reserva, recuperar_reserva
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.gui.controllers.ritual_runner import run_ritual_install
from sky_claw.app.gui.state.reactive_store import ReactiveStore
from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV
from sky_claw.app.security.hitl import Decision
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.discovery.environment import EnvironmentSnapshot, MO2Info, SkyrimEdition, SkyrimInfo
from sky_claw.local.fomod.installer import InstallResult
from sky_claw.local.local_config import LocalConfig
from sky_claw.local.loot.parser import LOOTResult
from sky_claw.local.mo2.candado_de_mods import MODS_OCUPADOS, SIN_CANDADO, candado_de_mods
from sky_claw.local.mo2.vfs import MO2Controller
from sky_claw.local.tools.loot_service import LootSortingService
from sky_claw.local.tools_installer import ModInstallResult, install_lock_resource_id
from tests._aprobacion_agente import GuardQueAprueba
from tests.test_loot_orden_perfil import _Proceso
from tests.test_mo2_modlist_priority import MODLIST_MUTADORES

RAIZ = pathlib.Path(__file__).resolve().parents[1]
PERFIL = "Default"
ACTIVO = "Mod activo"
APAGADO = "Mod apagado"
EN_LA_PAPELERA = "Mod quitado"


# ── Infraestructura ──────────────────────────────────────────────────────────────
class _Loot(_Proceso):
    """El LOOT de ``test_loot_orden_perfil`` (perfil real, proceso de mentira) que además declara la carpeta
    de mods que monta y se puede frenar mientras ordena."""

    def __init__(self, raiz: pathlib.Path) -> None:
        super().__init__(raiz)
        self.mods_dir = raiz / "mo2" / "mods"
        for mod in (ACTIVO, APAGADO, EN_LA_PAPELERA):
            (self.mods_dir / mod).mkdir(parents=True)
            (self.mods_dir / mod / "leeme.txt").write_text(mod, encoding="utf-8")
        self.modlist.write_bytes(f"+{ACTIVO}\r\n-{APAGADO}\r\n".encode())
        self.ordenando = asyncio.Event()
        self.puede_terminar = asyncio.Event()
        self.puede_terminar.set()

    async def sort(self, *, update_masterlist: bool = False) -> LOOTResult:
        self.ordenando.set()
        await self.puede_terminar.wait()
        return await super().sort(update_masterlist=update_masterlist)


class _Fomod:
    """Instala de verdad (crea la carpeta), para que instalar también se vea en ``mods/``. Se puede frenar con
    la copia a medias."""

    file_state_provider = None

    def __init__(self) -> None:
        self.copiando = asyncio.Event()
        self.puede_terminar = asyncio.Event()
        self.puede_terminar.set()

    async def install(self, *, mo2_mods_dir: pathlib.Path, **_kwargs: Any) -> InstallResult:
        (mo2_mods_dir / "Mod nuevo").mkdir()
        self.copiando.set()
        await self.puede_terminar.wait()
        return InstallResult(mod_name="Mod nuevo", files_copied=["leeme.txt"], installed=True)


@dataclass(frozen=True)
class _Escenario:
    loot: _Loot
    fomod: _Fomod
    mo2: MO2Controller
    servicio: LootSortingService
    #: Gestor de quien cambia mods: otro objeto sobre la misma base, como otro proceso.
    candados: DistributedLockManager | None
    raiz: pathlib.Path

    def mods(self) -> tuple[bytes, frozenset[str]]:
        """Lo que LOOT está leyendo: la lista de mods del perfil y las carpetas instaladas."""
        return self.loot.modlist.read_bytes(), frozenset(p.name for p in self.loot.mods_dir.iterdir())


def _gestor(raiz: pathlib.Path) -> DistributedLockManager:
    return DistributedLockManager(raiz / "locks.db", max_retries=1, backoff_base=0.01, backoff_max=0.01)


@pytest.fixture
async def escenario(tmp_path: pathlib.Path) -> AsyncIterator[_Escenario]:
    loot = _Loot(tmp_path)
    snapshots = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots")
    await snapshots.initialize()
    preflight = MagicMock(loot_version=None)
    preflight.run = AsyncMock(return_value=MagicMock(blocks_mutations=False))
    de_loot, de_mods = _gestor(tmp_path), _gestor(tmp_path)
    await de_loot.initialize()
    await de_mods.initialize()
    servicio = LootSortingService(
        lock_manager=de_loot, snapshot_manager=snapshots, loot_runner=loot, preflight=preflight
    )
    mo2 = MO2Controller(tmp_path / "mo2", path_validator=PathValidator(roots=[tmp_path]))
    await mo2.desinstalar_mod(await mo2.inspeccionar_desinstalacion(EN_LA_PAPELERA))
    try:
        yield _Escenario(loot, _Fomod(), mo2, servicio, de_mods, tmp_path)
    finally:
        await de_mods.close()
        await de_loot.close()


# ── Los caminos que cambian mods, uno por superficie ─────────────────────────────
@dataclass(frozen=True)
class _Salida:
    exito: bool
    texto: str


def _instalador() -> MagicMock:
    """``ToolsInstaller`` con los componentes ya en disco: lo que se prueba es la activación."""
    ya_instalado = [ModInstallResult(mod_name=APAGADO, mod_dir=pathlib.Path("x"), version="v1", already_existed=True)]
    return MagicMock(
        ensure_ngio=AsyncMock(return_value=ya_instalado), ensure_community_shaders=AsyncMock(return_value=ya_instalado)
    )


def _juego(raiz: pathlib.Path) -> pathlib.Path:
    juego = raiz / "Skyrim"
    juego.mkdir(exist_ok=True)
    (juego / "SkyrimSE.exe").write_bytes(b"exe")
    return juego


def _por_el_agente(
    tool: str, argumentos: dict[str, Any], *, guard: Callable[[], Any] = GuardQueAprueba
) -> Callable[[_Escenario], Awaitable[_Salida]]:
    async def pedir(e: _Escenario) -> _Salida:
        registry = AsyncToolRegistry(
            registry=None,  # type: ignore[arg-type]
            mo2=e.mo2,
            sync_engine=None,  # type: ignore[arg-type]
            hitl=guard(),  # type: ignore[arg-type]
            fomod_installer=e.fomod,
            tools_installer=_instalador(),
            install_dir=e.raiz / "tools",
            local_cfg=LocalConfig(mo2_root=str(e.raiz / "mo2"), skyrim_path=str(_juego(e.raiz))),
            config_path=e.raiz / "config.json",
            downloader=MagicMock(),
            gateway=MagicMock(),
            lock_manager=e.candados,
            mo2_profile=PERFIL,
        )
        respuesta = json.loads(await registry.execute(tool, argumentos))
        if tool == "setup_tools":
            (respuesta,) = respuesta.values()
        fallo = respuesta.get("error") or respuesta.get("message", "")
        return _Salida(exito=not fallo, texto=fallo)

    return pedir


async def _por_la_gui(e: _Escenario) -> _Salida:
    store = ReactiveStore()
    store.set(
        STORE_KEY_ENV,
        EnvironmentSnapshot(
            skyrim=SkyrimInfo(path=_juego(e.raiz), exe_name="SkyrimSE.exe", edition=SkyrimEdition.SE, version="1.5.97"),
            mo2=MO2Info(path=e.raiz / "mo2", profiles=[PERFIL], mods_dir=e.loot.mods_dir),
        ),
    )
    config = e.raiz / "config.toml"
    config.write_text('llm_provider = "ollama"\n', encoding="utf-8")
    contexto = SimpleNamespace(
        tools_installer=_instalador(),
        install_dir=None,
        session="sess",
        network=SimpleNamespace(downloader="dl"),
        config_path=config,
        mo2=e.mo2,
        mo2_profile=PERFIL,
        lock_manager=e.candados,
    )
    await run_ritual_install("community_shaders", app_context=contexto, store=store)
    aviso = store.get("ritual_feedback")
    return _Salida(exito=aviso["type"] == "positive", texto=aviso["text"])


#: Las tools del agente que cambian mods, con argumentos que de verdad cambian algo.
PEDIDOS_DEL_AGENTE: dict[str, dict[str, Any]] = {
    "toggle_mod": {"mod_name": ACTIVO, "enable": False},
    "uninstall_mod": {"mod_name": ACTIVO},
    "restore_mod": {"mod_name": EN_LA_PAPELERA},
    "install_mod_from_archive": {"archive_path": str(pathlib.Path.home() / "Mod nuevo.zip"), "selections": {}},
    "setup_tools": {"tools": ["ngio"]},
}

#: Las que cambian mods sin preguntar. ``restore_mod`` solo deshace un ``uninstall_mod`` aprobado; ``setup_tools``
#: pregunta al descargar, pero reactiva sin preguntar sus componentes (NGIO, Community Shaders) si ya estaban.
#: Ninguna deja elegir un mod cualquiera. Una tercera rompe el test: que pregunte, no que se sume acá.
CAMBIAN_MODS_SIN_PREGUNTAR = frozenset({"restore_mod", "setup_tools"})

CAMINOS: dict[str, Callable[[_Escenario], Awaitable[_Salida]]] = {
    **{tool: _por_el_agente(tool, argumentos) for tool, argumentos in PEDIDOS_DEL_AGENTE.items()},
    "gui": _por_la_gui,
}


@pytest.fixture(autouse=True)
def _sin_red_ni_ejecutable_ni_procesos_reales(monkeypatch: pytest.MonkeyPatch) -> None:
    """``setup_tools`` abre una sesión HTTP y lee la edición del ``.exe``; desinstalar y restaurar miran si MO2 o
    Skyrim están abiertos en esta máquina: nada de eso se prueba acá."""
    sesion = MagicMock(spec=aiohttp.ClientSession)
    monkeypatch.setattr("aiohttp.ClientSession", lambda *_a, **_k: sesion)
    monkeypatch.setattr("sky_claw.local.discovery.scanner.detect_skyrim_edition", lambda _exe: SkyrimEdition.SE)
    monkeypatch.setattr("sky_claw.local.tools.grass_publicacion.listar_procesos", lambda: ())


# ── Comportamiento ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("tool", PEDIDOS_DEL_AGENTE)
async def test_el_agente_no_cambia_los_mods_si_el_operador_dice_que_no(escenario: _Escenario, tool: str) -> None:
    guard = MagicMock(request_approval=AsyncMock(return_value=Decision.DENIED))
    antes = escenario.mods()

    await _por_el_agente(tool, PEDIDOS_DEL_AGENTE[tool], guard=lambda: guard)(escenario)

    assert guard.request_approval.called is (tool not in CAMBIAN_MODS_SIN_PREGUNTAR)
    assert (escenario.mods() == antes) is (tool not in CAMBIAN_MODS_SIN_PREGUNTAR)


@pytest.mark.parametrize("camino", CAMINOS)
async def test_mientras_loot_ordena_nadie_cambia_los_mods(escenario: _Escenario, camino: str) -> None:
    antes = escenario.mods()
    escenario.loot.puede_terminar.clear()
    sort = asyncio.create_task(escenario.servicio.sort_load_order(update_masterlist=False))
    await asyncio.wait_for(escenario.loot.ordenando.wait(), timeout=10)

    pedido = await CAMINOS[camino](escenario)

    durante = escenario.mods()
    escenario.loot.puede_terminar.set()
    resultado = await sort

    assert durante == antes, "LOOT terminó leyendo unos mods distintos de los que tenía al arrancar"
    assert not pedido.exito
    assert "LOOT" in pedido.texto, "el mensaje dice por qué no se pudo"
    assert resultado["success"], resultado["message"]
    assert (await estado_reserva()).token is None, "el orden de carga quedó reservado"

    # «Volvé a pedirlo» tiene que ser verdad: con LOOT terminado, el mismo pedido anda.
    otra_vez = await CAMINOS[camino](escenario)
    assert otra_vez.exito, otra_vez.texto
    assert escenario.mods() != antes


async def test_loot_no_arranca_con_una_instalacion_a_medio_copiar(escenario: _Escenario) -> None:
    """La otra mitad: LOOT ordenaría mods que todavía no están enteros."""
    escenario.fomod.puede_terminar.clear()
    instalacion = asyncio.ensure_future(CAMINOS["install_mod_from_archive"](escenario))
    await asyncio.wait_for(escenario.fomod.copiando.wait(), timeout=10)

    rechazado = await escenario.servicio.sort_load_order(update_masterlist=False)
    escenario.fomod.puede_terminar.set()

    assert (rechazado["success"], rechazado["failure_reason"]) == (False, "precondition_failed")
    assert rechazado["message"] == MODS_OCUPADOS
    assert escenario.loot.llamadas == 0
    assert (await instalacion).exito, "la instalación que estaba en curso termina igual"

    # El rechazo no dejó nada tomado: terminada la instalación, LOOT ordena.
    otra_vez = await escenario.servicio.sort_load_order(update_masterlist=False)
    assert otra_vez["success"], otra_vez["message"]


@pytest.mark.parametrize("camino", CAMINOS)
async def test_sin_gestor_de_candados_no_se_cambia_nada(escenario: _Escenario, camino: str) -> None:
    """Sin gestor no hay forma de saber si LOOT está ordenando: se rechaza, no se prueba suerte."""
    antes = escenario.mods()

    pedido = await CAMINOS[camino](dataclasses.replace(escenario, candados=None))

    assert not pedido.exito
    assert SIN_CANDADO in pedido.texto
    assert escenario.mods() == antes


async def test_loot_sin_gestor_de_candados_no_arranca(escenario: _Escenario) -> None:
    escenario.servicio._lock_manager = None
    resultado = await escenario.servicio.sort_load_order(update_masterlist=False)

    assert (resultado["success"], resultado["message"]) == (False, SIN_CANDADO)
    assert escenario.loot.llamadas == 0


async def test_si_el_candado_se_pierde_mientras_ordena_loot_no_dice_que_salio_bien(
    escenario: _Escenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Con el candado perdido alguien pudo cambiar los mods: el resultado no se da por bueno."""
    monkeypatch.setattr(escenario.servicio._lock_manager, "renew_lock", AsyncMock(return_value=False))

    resultado = await escenario.servicio.sort_load_order(update_masterlist=False)

    assert escenario.loot.llamadas == 1
    assert not resultado["success"]
    assert "se perdió" in resultado["message"]


async def test_una_reserva_pendiente_se_sigue_informando_como_tal(escenario: _Escenario) -> None:
    """LOOT pide la reserva con el candado ya tomado. Ese rechazo tiene su propia salida (recuperarla): no se
    confunde con «hay otro cambio en curso» ni deja los mods trabados."""
    async with LoadOrderCoordination() as coordinacion:
        await coordinacion._reservar("otra-corrida", "token-viejo")

    resultado = await escenario.servicio.sort_load_order(update_masterlist=False)

    assert resultado["reserva_pendiente"] is True
    assert escenario.loot.llamadas == 0
    assert (await CAMINOS["toggle_mod"](escenario)).exito


async def test_si_no_consta_que_loot_termino_recuperar_el_orden_alcanza_para_volver_a_ordenar(
    escenario: _Escenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un LOOT que quizás sigue vivo deja reservado el orden, no los mods. Ese resultado ya se descartó: retener
    además el candado no protegería nada y haría esperar 10 minutos después de «Ya podés volver a usar «Ordenar
    Mods»», que es lo que la GUI promete al recuperar."""
    with monkeypatch.context() as sin_contacto:
        sin_contacto.setattr(escenario.loot, "sort", AsyncMock(side_effect=RuntimeError("se perdió el contacto")))
        perdido = await escenario.servicio.sort_load_order(update_masterlist=False)
    assert (perdido["success"], perdido["rollback_vetoed"]) == (False, True)

    rechazado = await escenario.servicio.sort_load_order(update_masterlist=False)
    assert rechazado["reserva_pendiente"] is True, rechazado["message"]
    assert escenario.loot.llamadas == 0

    pendiente = await estado_reserva()
    await recuperar_reserva(pendiente.token, "LOOT cerrado y perfil revisado")
    recuperado = await escenario.servicio.sort_load_order(update_masterlist=False)
    assert recuperado["success"], recuperado["message"]


async def test_el_candado_vence_cuando_dice_el_mensaje(escenario: _Escenario) -> None:
    """Si Sky-Claw se cierra de golpe nadie lo suelta: vence solo, en el plazo que se le promete al usuario."""
    async with candado_de_mods(escenario.candados, escenario.loot.mods_dir):
        tomado = await escenario.candados.get_lock_info(install_lock_resource_id(escenario.loot.mods_dir))

    assert f"en {tomado.remaining_ttl / 60:.0f} minutos" in MODS_OCUPADOS


# ── Censo: nadie cambia mods sin el candado ni la reserva ────────────────────────
#: Lo que cambia los mods de un perfil o de ``mods/`` en ``MO2Controller``. Está congelado junto con el resto
#: de su API pública: un método nuevo no entra ni queda afuera en silencio.
CAMBIAN_MODS = MODLIST_MUTADORES


@dataclass(frozen=True)
class _Mencion:
    """Un lugar que nombra a una función, y si ahí ya rige el candado de mods o la reserva."""

    archivo: str
    linea: int
    nombre: str
    dentro_de: str
    protegida: bool


class _Menciones(ast.NodeVisitor):
    """Junta las menciones de un archivo. Cuenta nombrar, no solo llamar: una función pasada a otra también corre."""

    def __init__(self, archivo: str) -> None:
        self.archivo = archivo
        self.halladas: list[_Mencion] = []
        self._funcion = ""
        self._protegida = False
        self._asignados: dict[str, ast.expr] = {}

    def _anotar(self, nodo: ast.expr, nombre: str) -> None:
        self.halladas.append(_Mencion(self.archivo, nodo.lineno, nombre, self._funcion, self._protegida))

    def _entrar(self, nodo: ast.AST, nombre: str) -> None:
        # Lo de afuera no protege al cuerpo: una función definida bajo el candado puede correr después.
        previo = self._funcion, self._protegida, self._asignados
        self._funcion, self._protegida, self._asignados = nombre, False, {}
        self.generic_visit(nodo)
        self._funcion, self._protegida, self._asignados = previo

    def visit_FunctionDef(self, nodo: ast.FunctionDef) -> None:
        self._entrar(nodo, nodo.name)

    def visit_AsyncFunctionDef(self, nodo: ast.AsyncFunctionDef) -> None:
        self._entrar(nodo, nodo.name)

    def visit_Lambda(self, nodo: ast.Lambda) -> None:
        self._entrar(nodo, "<lambda>")

    def visit_Assign(self, nodo: ast.Assign) -> None:
        self._asignados.update({d.id: nodo.value for d in nodo.targets if isinstance(d, ast.Name)})
        self.generic_visit(nodo)

    def visit_AsyncWith(self, nodo: ast.AsyncWith) -> None:
        for item in nodo.items:
            self.visit(item)
        previo = self._protegida
        self._protegida = previo or any(self._protege(item.context_expr) for item in nodo.items)
        for sentencia in nodo.body:
            self.visit(sentencia)
        self._protegida = previo

    def _protege(self, contexto: ast.expr) -> bool:
        """``candado_de_mods(...)`` o ``<LoadOrderCoordination>.transaccion(...)``, directo o por un nombre."""
        if isinstance(contexto, ast.Name):
            contexto = self._asignados.get(contexto.id, contexto)
        if not isinstance(contexto, ast.Call):
            return False
        if isinstance(contexto.func, ast.Name):
            return contexto.func.id == "candado_de_mods"
        return isinstance(contexto.func, ast.Attribute) and contexto.func.attr == "transaccion"

    def visit_Name(self, nodo: ast.Name) -> None:
        self._anotar(nodo, nodo.id)

    def visit_Attribute(self, nodo: ast.Attribute) -> None:
        self._anotar(nodo, nodo.attr)
        self.generic_visit(nodo)


@functools.cache
def _menciones(archivo: str, fuente: str) -> tuple[_Mencion, ...]:
    visita = _Menciones(archivo)
    visita.visit(ast.parse(fuente))
    return tuple(visita.halladas)


@functools.cache
def _fuentes() -> dict[str, str]:
    rutas = sorted((RAIZ / "sky_claw").rglob("*.py"))
    return {ruta.relative_to(RAIZ).as_posix(): ruta.read_text(encoding="utf-8") for ruta in rutas}


def _quienes_nombran(nombre: str, fuentes: dict[str, str]) -> list[_Mencion]:
    return [
        m
        for archivo, fuente in fuentes.items()
        if nombre in fuente
        for m in _menciones(archivo, fuente)
        if m.nombre == nombre
    ]


def _cambian_mods(fuentes: dict[str, str]) -> list[_Mencion]:
    """Un mutador que se apoya en otro no cuenta: a quien hay que mirar es a quien lo llama a él."""
    return [
        m
        for nombre in sorted(CAMBIAN_MODS)
        for m in _quienes_nombran(nombre, fuentes)
        if m.dentro_de not in CAMBIAN_MODS
    ]


def _sin_proteger(fuentes: dict[str, str]) -> list[str]:
    """Los lugares que cambian mods sin que rija el candado ni la reserva, ahí o en todos sus llamadores."""

    def protegida(m: _Mencion, camino: frozenset[str] = frozenset()) -> bool:
        if m.protegida:
            return True
        if not m.dentro_de or m.dentro_de in camino:
            return False
        # Un nombre privado se busca en su módulo; sin llamadores a la vista, nadie lo protege.
        donde = {m.archivo: fuentes[m.archivo]} if m.dentro_de.startswith("_") else fuentes
        llamadores = _quienes_nombran(m.dentro_de, donde)
        return bool(llamadores) and all(protegida(otra, camino | {m.dentro_de}) for otra in llamadores)

    return [
        f"{m.archivo}:{m.linea} {m.dentro_de or '<módulo>'} -> {m.nombre}"
        for m in _cambian_mods(fuentes)
        if not protegida(m)
    ]


def test_todo_el_que_cambia_mods_lo_hace_con_el_candado_o_la_reserva() -> None:
    faltan = _sin_proteger(_fuentes())
    assert not faltan, f"Cambian mods sin `candado_de_mods` (LOOT podría estar ordenando): {faltan}"


def test_lo_que_el_censo_cree_que_protege_es_una_sola_cosa() -> None:
    """Otra función con el mismo nombre pasaría por candado o por reserva sin serlo."""
    definen = {
        nombre: [archivo for archivo, fuente in _fuentes().items() if f"def {nombre}(" in fuente]
        for nombre in ("candado_de_mods", "transaccion")
    }
    assert definen == {
        "candado_de_mods": ["sky_claw/local/mo2/candado_de_mods.py"],
        "transaccion": ["sky_claw/app/db/load_order_coordination.py"],
    }


def test_el_censo_se_da_cuenta_si_un_archivo_deja_de_protegerse() -> None:
    """Sin esto el censo podría estar en verde por no mirar nada: se le saca la protección a cada archivo que
    cambia mods, de a uno, y tiene que marcarlo."""
    fuentes = _fuentes()
    protegen = {m.archivo for m in _cambian_mods(fuentes) if m.protegida}
    # Las tres superficies y Grass Cache, que cambia mods con la reserva.
    assert protegen >= {
        "sky_claw/app/agent/tools/external_tools.py",
        "sky_claw/app/agent/tools/system_tools.py",
        "sky_claw/app/gui/controllers/ritual_runner.py",
        "sky_claw/local/tools/grass_cache_service.py",
    }
    for archivo in sorted(protegen):
        intacto = fuentes[archivo]
        sin_proteccion = intacto.replace("candado_de_mods(", "otra_cosa(").replace(".transaccion(", ".otra_cosa(")
        assert not _sin_proteger({archivo: intacto}), archivo
        assert _sin_proteger({archivo: sin_proteccion}), archivo


@pytest.mark.parametrize(
    ("cuerpo", "marca"),
    [
        ("async def f(m):\n async with candado_de_mods(g, d):\n  await m.toggle_mod_in_modlist(n)", False),
        ("async def f(m):\n tx = c.transaccion()\n async with tx:\n  await m.toggle_mod_in_modlist(n)", False),
        ("async def f(m):\n await m.toggle_mod_in_modlist(n)", True),
        ("async def f(m):\n async with otro_candado(g, d):\n  await m.toggle_mod_in_modlist(n)", True),
        ("async def f(m):\n async with candado_de_mods(g, d):\n  pass\n await m.toggle_mod_in_modlist(n)", True),
        ("async def f(m):\n async with candado_de_mods(g, d):\n  return lambda: m.toggle_mod_in_modlist(n)", True),
        ("async def f(m):\n await correr(m.toggle_mod_in_modlist)", True),
        (
            "async def _a(m):\n await m.desinstalar_mod(n)\nasync def f(m):\n async with candado_de_mods(g, d):\n  await _a(m)",
            False,
        ),
        (
            "async def _a(m):\n await m.desinstalar_mod(n)\nasync def f(m):\n async with candado_de_mods(g, d):\n  await _a(m)\n await _a(m)",
            True,
        ),
        ("async def _a(m):\n await m.desinstalar_mod(n)\n await _a(m)", True),
    ],
    ids=[
        "con el candado",
        "con la reserva guardada en un nombre",
        "a secas",
        "con otro candado",
        "después de soltarlo",
        "en una función que corre después",
        "pasada a otra función",
        "todos sus llamadores lo toman",
        "un llamador no lo toma",
        "nadie más que ella la llama",
    ],
)
def test_que_ve_el_censo(cuerpo: str, marca: bool) -> None:
    assert bool(_sin_proteger({"x.py": cuerpo})) is marca


# ── Cableado: LOOT, el agente y la GUI comparten gestor y carpeta ────────────────
def test_app_context_les_da_a_todos_el_mismo_gestor_y_la_misma_carpeta() -> None:
    """El candado es una fila en una base, con la carpeta como clave: otro gestor sobre otra base, u otra
    carpeta, y LOOT y quien cambia mods tomarían candados distintos."""
    arbol = ast.parse(_fuentes()["sky_claw/app_context.py"])

    def recibe(constructor: str, argumento: str) -> list[str | None]:
        """Qué le pasa a *argumento* cada llamada a *constructor* (``None`` si no se lo pasa)."""
        return [
            next((ast.unparse(k.value) for k in nodo.keywords if k.arg == argumento), None)
            for nodo in ast.walk(arbol)
            if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == constructor
        ]

    assert recibe("LootSortingService", "lock_manager") == ["lock_manager"]
    assert recibe("AsyncToolRegistry", "lock_manager") == ["lock_manager"]
    # LOOT toma el candado de la carpeta que monta; los demás, el de la que cambian.
    assert recibe("build_vfs_loot_runner", "mods_dir") == ["mo2.mods_dir", "mo2.mods_dir"]
    assert recibe("AsyncToolRegistry", "mo2") == ["mo2"]
    # La GUI lo lee de AppContext.
    publicado = {
        ast.unparse(nodo.value)
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Assign) and ast.unparse(nodo.targets[0]) == "self.lock_manager"
    }
    assert publicado == {"None", "lock_manager"}
