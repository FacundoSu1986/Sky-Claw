"""Botón «Cerrar Sky-Claw» (rig MVP 11/12, P21): cierre limpio desde la GUI, nunca a mitad de un ritual."""

from __future__ import annotations

import ast
import pathlib

from sky_claw.app.gui.controllers.cierre_controller import (
    MENSAJE_CERRANDO,
    pedir_cierre,
)
from sky_claw.app.gui.controllers.ritual_runner import (
    STORE_KEY_RITUAL_FEEDBACK,
    soltar_single_flight_de_rituales,
    tomar_single_flight_de_rituales,
)
from sky_claw.app.gui.state.reactive_store import ReactiveStore

_RAIZ = pathlib.Path(__file__).resolve().parents[1]


def test_sin_ritual_en_curso_pide_el_apagado_limpio() -> None:
    store = ReactiveStore()
    llamadas: list[str] = []

    assert pedir_cierre(store=store, apagar=lambda: llamadas.append("apagar")) is True

    assert llamadas == ["apagar"]
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["text"] == MENSAJE_CERRANDO
    # Mientras el apagado drena, ningún ritual de la GUI puede arrancar: el cierre se quedó con el single-flight.
    assert tomar_single_flight_de_rituales(store, "loot") is False


def test_si_el_agente_frena_el_cierre_la_gui_puede_seguir_lanzando_rituales() -> None:
    store = ReactiveStore()
    assert pedir_cierre(store=store, apagar=lambda: None, operacion_en_curso=lambda: "algo") is False
    assert tomar_single_flight_de_rituales(store, "loot") is True


def test_con_un_ritual_en_curso_no_apaga_y_dice_por_que() -> None:
    store = ReactiveStore()
    assert tomar_single_flight_de_rituales(store, "loot")
    llamadas: list[str] = []

    assert pedir_cierre(store=store, apagar=lambda: llamadas.append("apagar")) is False

    assert llamadas == []
    feedback = store.get(STORE_KEY_RITUAL_FEEDBACK)
    assert "ritual en curso" in feedback["text"]
    assert "loot" in feedback["text"]
    assert feedback["type"] == "warning"

    # Al terminar el ritual, el mismo botón ya cierra.
    soltar_single_flight_de_rituales(store)
    assert pedir_cierre(store=store, apagar=lambda: llamadas.append("apagar")) is True
    assert llamadas == ["apagar"]


def test_una_operacion_del_agente_en_curso_tambien_frena_el_cierre() -> None:
    """Superficie hermana: lo que lanzó el agente LLM no toma el single-flight de la GUI, pero igual frena."""
    store = ReactiveStore()
    llamadas: list[str] = []
    en_curso: list[str | None] = ["una herramienta corriendo dentro de MO2"]

    assert (
        pedir_cierre(store=store, apagar=lambda: llamadas.append("apagar"), operacion_en_curso=lambda: en_curso[0])
        is False
    )
    assert llamadas == []
    assert "herramienta corriendo dentro de MO2" in store.get(STORE_KEY_RITUAL_FEEDBACK)["text"]

    en_curso[0] = None
    assert (
        pedir_cierre(store=store, apagar=lambda: llamadas.append("apagar"), operacion_en_curso=lambda: en_curso[0])
        is True
    )
    assert llamadas == ["apagar"]


async def test_el_contexto_ve_el_lock_del_broker_y_las_mutaciones_de_load_order(monkeypatch) -> None:
    """``AppContext.operacion_externa_en_curso`` mira recursos, no superficies: un job del broker (de quien sea)."""
    import asyncio

    from sky_claw.app.db import load_order_coordination as coordinacion
    from sky_claw.app_context import AppContext

    class _Broker:
        def __init__(self) -> None:
            self._instance_lock = asyncio.Lock()

        trabajo_en_curso = property(lambda self: self._instance_lock.locked())

    contexto = AppContext.__new__(AppContext)
    contexto.golden_master_coordinator = None
    broker = _Broker()
    contexto.vfs_broker = broker
    contexto.servicio_de_etapa9 = None
    for atributo in ("lod_jobs", "grass_jobs", "synthesis_jobs", "bodyslide_jobs", "admisiones_nativas"):
        setattr(contexto, atributo, None)
    assert contexto.operacion_externa_en_curso() is None

    async with broker._instance_lock:
        assert contexto.operacion_externa_en_curso() == "una herramienta corriendo dentro de MO2"

    bloqueo = asyncio.Event()
    tarea = asyncio.create_task(bloqueo.wait())
    monkeypatch.setattr(coordinacion, "_MUTACIONES_LOCALES", {tarea})
    assert contexto.operacion_externa_en_curso() == "una escritura del orden de carga"
    bloqueo.set()
    await tarea
    assert contexto.operacion_externa_en_curso() is None


def test_el_broker_expone_el_lock_de_instancia_como_trabajo_en_curso() -> None:
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker

    fuente = ast.unparse(
        next(
            n
            for n in ast.walk(
                ast.parse(pathlib.Path(__import__("inspect").getfile(VfsExecutionBroker)).read_text(encoding="utf-8"))
            )
            if isinstance(n, ast.FunctionDef) and n.name == "trabajo_en_curso"
        )
    )
    assert "self._instance_lock.locked()" in fuente


def test_un_segundo_clic_mientras_cierra_no_habla_de_un_ritual() -> None:
    store = ReactiveStore()
    llamadas: list[str] = []
    assert pedir_cierre(store=store, apagar=lambda: llamadas.append("apagar")) is True
    assert pedir_cierre(store=store, apagar=lambda: llamadas.append("apagar")) is False
    assert llamadas == ["apagar"]
    assert "ya se está cerrando" in store.get(STORE_KEY_RITUAL_FEEDBACK)["text"]


def test_todo_job_y_sesion_del_broker_toman_el_lock_de_instancia() -> None:
    """Lo que ve ``trabajo_en_curso`` vale para cualquier superficie: las dos entradas del broker toman el lock.

    El agente LLM y la GUI llegan a MO2 sólo por ``submit``/``open_session``; si una dejara de tomar el lock, el
    cierre no vería sus corridas.
    """
    import inspect

    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker

    arbol = ast.parse(pathlib.Path(inspect.getfile(VfsExecutionBroker)).read_text(encoding="utf-8"))
    metodos = {
        n.name: ast.unparse(n)
        for n in ast.walk(arbol)
        if isinstance(n, ast.AsyncFunctionDef) and n.name in {"submit", "open_session"}
    }
    assert set(metodos) == {"submit", "open_session"}
    assert "self._instance_lock" in metodos["submit"]
    assert "self._instance_lock" in metodos["open_session"]


def test_si_el_pedido_de_apagado_falla_se_sueltan_los_rituales() -> None:
    import pytest

    store = ReactiveStore()

    def _falla() -> None:
        raise RuntimeError("sin server")

    with pytest.raises(RuntimeError):
        pedir_cierre(store=store, apagar=_falla)
    assert tomar_single_flight_de_rituales(store, "loot") is True


def test_el_cierre_consulta_todos_los_gestores_del_agente() -> None:
    """Ancla enumerante (review #1158): cada gestor de trabajos en segundo plano del agente frena el cierre.

    Se descubren por AST (toda clase ``GestorDe*`` de ``app/agent/tools``) y cada una debe tener su atributo en
    ``AppContext`` consultado por ``operacion_externa_en_curso``. Un gestor nuevo rompe el test hasta cablearlo.
    """
    herramientas = _RAIZ / "sky_claw" / "app" / "agent" / "tools"
    gestores = {
        nodo.name
        for ruta in sorted(herramientas.glob("*.py"))
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8")))
        if isinstance(nodo, ast.ClassDef) and nodo.name.startswith("GestorDe")
    }
    atributo_por_gestor = {
        "GestorDeTrabajosDeLods": "lod_jobs",
        "GestorDeTrabajosDeSynthesis": "synthesis_jobs",
        "GestorDeTrabajosDeGrass": "grass_jobs",
        "GestorDeTrabajosDeBodySlide": "bodyslide_jobs",
        "GestorDeAdmisionesNativas": "admisiones_nativas",
    }
    assert gestores == set(atributo_por_gestor)

    contexto = ast.parse((_RAIZ / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))
    consulta = ast.unparse(
        next(n for n in ast.walk(contexto) if isinstance(n, ast.FunctionDef) and n.name == "operacion_externa_en_curso")
    )
    for atributo in atributo_por_gestor.values():
        assert f"self.{atributo}" in consulta, atributo


def test_un_gestor_del_agente_con_trabajo_vivo_frena_el_cierre() -> None:
    from sky_claw.app_context import AppContext

    class _Gestor:
        def __init__(self, vivo: object) -> None:
            self._vivo = vivo

        def en_curso(self) -> object:
            return self._vivo

    contexto = AppContext.__new__(AppContext)
    contexto.golden_master_coordinator = None
    contexto.vfs_broker = None
    contexto.servicio_de_etapa9 = None
    for atributo in ("lod_jobs", "grass_jobs", "synthesis_jobs", "bodyslide_jobs", "admisiones_nativas"):
        setattr(contexto, atributo, _Gestor(None))
    assert contexto.operacion_externa_en_curso() is None

    contexto.lod_jobs = _Gestor(True)
    assert "LODs" in (contexto.operacion_externa_en_curso() or "")
    contexto.lod_jobs = _Gestor(False)
    contexto.bodyslide_jobs = _Gestor(object())
    assert "BodySlide" in (contexto.operacion_externa_en_curso() or "")
    contexto.bodyslide_jobs = _Gestor(None)
    contexto.grass_jobs = _Gestor(object())
    assert "pasto" in (contexto.operacion_externa_en_curso() or "")
    contexto.grass_jobs = _Gestor(None)

    class _Servicio:
        corrida_en_curso = True

    contexto.servicio_de_etapa9 = _Servicio()
    assert "LODs" in (contexto.operacion_externa_en_curso() or "")


def test_el_servicio_de_etapa9_expone_su_corrida_en_curso() -> None:
    """El cierre lee una property pública: si el servicio la renombra, este test rompe en vez de apagar a ciegas."""
    from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService

    servicio = DynDOLODPipelineService.__new__(DynDOLODPipelineService)
    servicio._corrida_en_curso = True
    assert servicio.corrida_en_curso is True
    servicio._corrida_en_curso = False
    assert servicio.corrida_en_curso is False


def _llamadas_a_shutdown(ruta: pathlib.Path) -> list[str]:
    """Función más interna que referencia ``app.shutdown`` en un módulo de la GUI."""
    encontradas: list[str] = []

    class _Visitante(ast.NodeVisitor):
        def __init__(self) -> None:
            self.pila: list[str] = ["<modulo>"]

        def _funcion(self, nodo: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            self.pila.append(nodo.name)
            self.generic_visit(nodo)
            self.pila.pop()

        def visit_FunctionDef(self, nodo: ast.FunctionDef) -> None:  # noqa: N802 - API de ast.NodeVisitor
            self._funcion(nodo)

        def visit_AsyncFunctionDef(self, nodo: ast.AsyncFunctionDef) -> None:  # noqa: N802 - API de ast.NodeVisitor
            self._funcion(nodo)

        def visit_Attribute(self, nodo: ast.Attribute) -> None:
            if nodo.attr == "shutdown" and isinstance(nodo.value, ast.Name) and nodo.value.id == "app":
                encontradas.append(self.pila[-1])
            self.generic_visit(nodo)

    _Visitante().visit(ast.parse(ruta.read_text(encoding="utf-8")))
    return encontradas


def test_solo_el_watchdog_y_el_boton_piden_el_apagado_de_la_gui() -> None:
    """Ancla enumerante: todo pedido de ``app.shutdown`` en la GUI es uno de estos dos.

    Un tercer camino tendría que decidir qué hace con un ritual en curso; el botón lo resuelve con
    ``pedir_cierre`` y el watchdog sólo apaga sin clientes. Si aparece otro, decidí su receta y sumalo acá.
    """
    gui = _RAIZ / "sky_claw" / "app" / "gui"
    usos = {
        f"{ruta.relative_to(_RAIZ).as_posix()}:{nombre}"
        for ruta in sorted(gui.rglob("*.py"))
        for nombre in _llamadas_a_shutdown(ruta)
    }
    assert usos == {
        "sky_claw/app/gui/_bootloader.py:run_nicegui",
        "sky_claw/app/gui/sky_claw_gui.py:_cerrar_sky_claw",
    }


def test_el_boton_del_sidebar_abre_la_confirmacion_y_llama_al_callback() -> None:
    fuente = (_RAIZ / "sky_claw" / "app" / "gui" / "views" / "forge_dashboard.py").read_text(encoding="utf-8")
    arbol = ast.parse(fuente)
    funciones = {n.name: ast.unparse(n) for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef)}
    sidebar = next(n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef) and n.name == "_sidebar")
    llamadas = [ast.unparse(n) for n in ast.walk(sidebar) if isinstance(n, ast.Call)]
    assert llamadas.count("traducir('nav.salir')") == 2  # Texto visible y nombre accesible.
    assert "_open_cerrar_dialog(on_cerrar)" in llamadas
    assert "_dialogo_fuera_de_paneles" in funciones["_open_cerrar_dialog"]
