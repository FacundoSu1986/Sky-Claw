"""Copia del perfil desde el Panel. Aprobación exclusiva de la pestaña, sin despachar WB."""

from __future__ import annotations

import ast
import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from sky_claw.app.gui.controllers.copia_wb import Preparacion
from sky_claw.app.gui.controllers.ritual_runner import ritual_en_curso
from sky_claw.app.gui.state import ReactiveStore


class Puerto:
    DESTINOS = ("Principal", "Reconstrucciones")

    def __init__(self, raiz):
        self.raiz = raiz
        self.copias = []
        self.admitido = True

    def disponible(self):
        return self.admitido

    def origenes(self):
        return ("Colección",)

    def perfiles(self, origen):
        assert origen == "Colección"
        return ("Bosque de Ñire",)

    def prever(self, origen, perfil, destino):
        return SimpleNamespace(
            origen=origen,
            perfil=perfil,
            destino=destino,
            raiz=self.raiz,
            mods=4,
            activos=7,
            inactivos=2,
            bytes_totales=80,
            huella="a" * 64,
        )

    def preparar(self, plan):
        self.copias.append(plan)
        return self.raiz

    async def destinos_disponibles(self, tab_id):
        return self.destinos

    def registrar_biblioteca(self, nombre, ruta):
        return nombre

    def registrar_destino(self, nombre, ruta):
        return nombre


@pytest.fixture
def caso(tmp_path):
    puerto = Puerto(tmp_path / "copia")
    store = ReactiveStore()
    return Preparacion("A", store, puerto), puerto, store


OPCIONES = ("Colección", "Bosque de Ñire", "Principal")


async def test_prever_no_es_aprobar_y_no_hay_reuso(caso):
    s, p, store = caso
    assert await s.origenes("A") == ("Colección",)
    assert await s.perfiles("A", OPCIONES[0]) == ("Bosque de Ñire",)
    plan = await s.revisar("A", *OPCIONES)
    assert p.copias == []
    assert await s.aprobar("A", plan) == p.raiz
    with pytest.raises(ValueError):
        await s.aprobar("A", plan)
    assert p.copias == [plan]
    assert ritual_en_curso(store) is None


@pytest.mark.parametrize("tab", [None, "", "B"])
async def test_otra_pestana_o_sin_dueno_no_acepta(caso, tab):
    s, p, _ = caso
    plan = await s.revisar("A", *OPCIONES)
    with pytest.raises(ValueError):
        await s.aprobar(tab, plan)
    assert not p.copias


@pytest.mark.parametrize(
    "cambio", [("Otra", OPCIONES[1], "Principal"), (OPCIONES[0], "Otro", "Principal"), (*OPCIONES[:2], "Fuera")]
)
async def test_seleccion_fuera_del_catalogo_invalida_la_vista_previa(caso, cambio):
    s, p, _ = caso
    plan = await s.revisar("A", *OPCIONES)
    with pytest.raises(ValueError):
        await s.revisar("A", *cambio)
    with pytest.raises(ValueError):
        await s.aprobar("A", plan)
    assert not p.copias


async def test_copia_rechazada_o_cancelada_no_se_reintenta(caso):
    s, p, store = caso
    plan = await s.revisar("A", *OPCIONES)
    s.cancelar()
    with pytest.raises(ValueError):
        await s.aprobar("A", plan)
    plan = await s.revisar("A", *OPCIONES)
    p.admitido = False
    with pytest.raises(ValueError):
        await s.aprobar("A", plan)
    assert not p.copias and ritual_en_curso(store) is None


async def test_error_del_puerto_no_es_exito_y_se_libera_el_turno(caso, monkeypatch):
    s, p, store = caso

    def falla(plan):
        raise OSError("fallo simulado")

    monkeypatch.setattr(p, "preparar", falla)
    plan = await s.revisar("A", *OPCIONES)
    with pytest.raises(OSError):
        await s.aprobar("A", plan)
    assert ritual_en_curso(store) is None
    with pytest.raises(ValueError):
        await s.aprobar("A", plan)


async def test_single_flight_incluso_mientras_se_drena_una_cancelacion(caso, monkeypatch):
    s, p, store = caso
    otro = Preparacion("B", store, p)
    plan = await s.revisar("A", *OPCIONES)
    plan2 = await otro.revisar("B", *OPCIONES)
    entra = threading.Event()
    sale = threading.Event()

    def lenta(plan):
        entra.set()
        assert sale.wait(5)
        return plan.raiz

    monkeypatch.setattr(p, "preparar", lenta)
    tarea = asyncio.create_task(s.aprobar("A", plan))
    try:
        assert await asyncio.to_thread(entra.wait, 3)
        tarea.cancel()
        await asyncio.sleep(0)
        assert ritual_en_curso(store) is not None
        with pytest.raises(ValueError):
            await otro.aprobar("B", plan2)
    finally:
        sale.set()
    with pytest.raises(asyncio.CancelledError):
        await tarea
    assert ritual_en_curso(store) is None


async def test_plan_equivalente_de_otro_dialogo_no_es_la_vista_confirmada(caso):
    s, p, store = caso
    otra = Preparacion("A", store, p)
    primero = await s.revisar("A", *OPCIONES)
    segundo = await otra.revisar("A", *OPCIONES)
    assert primero == segundo and primero is not segundo
    with pytest.raises(ValueError):
        await s.aprobar("A", segundo)
    assert not p.copias


async def test_no_acepta_una_raiz_distinta_a_la_anunciada(caso, monkeypatch):
    s, p, store = caso
    plan = await s.revisar("A", *OPCIONES)
    monkeypatch.setattr(p, "preparar", lambda _: p.raiz / "otra")
    with pytest.raises(ValueError, match="destino aprobado"):
        await s.aprobar("A", plan)
    assert ritual_en_curso(store) is None


def test_cableado_de_la_copia_independiente_de_los_rituales():
    gui = Path(__file__).resolve().parents[1] / "sky_claw/app/gui"
    for archivo in ["sky_claw_gui.py", "views/forge_dashboard.py"]:
        tree = ast.parse((gui / archivo).read_text(encoding="utf8"))
        assert [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and n.value == "on_copia_wb"] == [
            "on_copia_wb"
        ]
    tree = ast.parse((gui / "views/sections/copia_wb.py").read_text(encoding="utf8"))
    llamadas = [n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    assert llamadas.count("aprobar") == 1 and llamadas.count("revisar") == 1
    assert not {"dispatch_tool", "run_ritual", "preparar"} & set(llamadas)


async def test_boton_copia_wb_captura_tab_id_sincrono_y_usa_fabrica_de_dialogo(tmp_path, monkeypatch):
    """Reproduce panel01: tab_id se pierde en asyncio.create_task y ui.dialog() no debe nacer en main_page."""
    from contextlib import nullcontext

    from sky_claw.app.gui.views.sections import copia_wb

    en_task = False
    handlers: dict[str, object] = {}
    eventos_dialogo: list[str] = []

    class FalsoElemento:
        def __init__(self, texto: str = "", on_click=None, on_change=None):
            self.texto = texto
            self.value = None
            self.visible = True
            self.enabled = True
            self.opciones: list[object] = []
            if on_click is not None:
                handlers[texto] = on_click
            self._on_change = on_change

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def props(self, *args):
            return self

        def classes(self, *args):
            return self

        def style(self, *args):
            return self

        def set_text(self, texto: str) -> None:
            self.texto = texto

        def set_visibility(self, visible: bool) -> None:
            self.visible = visible

        def disable(self) -> None:
            self.enabled = False

        def enable(self) -> None:
            self.enabled = True

        def set_options(self, opciones, value=None) -> None:
            self.opciones = list(opciones)
            self.value = value

        def on(self, evento: str, cb) -> None:
            eventos_dialogo.append(evento)

        def open(self) -> None:
            eventos_dialogo.append("open")

        def close(self) -> None:
            eventos_dialogo.append("close")

    def ui_dialog_prohibido():
        raise AssertionError("copia_wb no debe llamar a ui.dialog() directamente")

    falso_ui = SimpleNamespace(
        dialog=ui_dialog_prohibido,
        card=lambda: FalsoElemento(),
        label=lambda texto="": FalsoElemento(texto),
        column=lambda: FalsoElemento(),
        row=lambda: FalsoElemento(),
        element=lambda *args: FalsoElemento(),
        select=lambda opciones, label="", on_change=None: FalsoElemento(label, on_change=on_change),
        input=lambda label="": FalsoElemento(label),
        button=lambda texto, on_click=None: FalsoElemento(texto, on_click=on_click),
    )
    monkeypatch.setattr(copia_wb, "ui", falso_ui)

    tareas: list[asyncio.Task[object]] = []
    real_create = asyncio.create_task

    def rastrear(coro, *, name=""):
        nonlocal en_task
        prev = en_task

        async def envuelta():
            nonlocal en_task
            en_task = True
            try:
                return await coro
            finally:
                en_task = prev

        t = real_create(envuelta(), name=name)
        tareas.append(t)
        return t

    monkeypatch.setattr(copia_wb, "create_tracked_task", rastrear)

    def pestana() -> str | None:
        return None if en_task else "tab-real"

    puerto = Puerto(tmp_path / "copia-gui")
    store = ReactiveStore()
    sesiones: list[Preparacion] = []
    lanzadas: list[tuple[Path, int]] = []
    cierres: list[bool] = []

    def nueva() -> Preparacion:
        sesion = Preparacion(
            pestana(),
            store,
            puerto,
            cerrar=lambda: cierres.append(True),
            lanzador=lambda raiz, pid: (lanzadas.append((raiz, pid)), 4321)[1],
        )
        sesiones.append(sesion)
        return sesion

    dialogos_creados: list[FalsoElemento] = []
    titulos_recibidos: list[str] = []

    def crear_dialogo(titulo: str) -> FalsoElemento:
        titulos_recibidos.append(titulo)
        d = FalsoElemento("dialogo")
        dialogos_creados.append(d)
        return d

    with nullcontext():
        copia_wb.boton_copia_wb(nueva, pestana, crear_dialogo)

    assert "Preparar copia de perfil" in handlers
    assert dialogos_creados == []

    handlers["Preparar copia de perfil"]()
    await asyncio.gather(*tareas)
    tareas.clear()

    assert len(dialogos_creados) == 1
    assert titulos_recibidos == ["Preparar copia de perfil"]
    assert "open" in eventos_dialogo
    assert len(sesiones) == 1
    assert sesiones[0]._tab_id == "tab-real"
    assert "Revisar copia" in handlers

    handlers["Revisar copia"]()
    await asyncio.gather(*tareas)
    tareas.clear()

    assert "Aprobar copia" in handlers
    handlers["Aprobar copia"]()
    await asyncio.gather(*tareas)
    tareas.clear()
    assert len(puerto.copias) == 1
    assert ritual_en_curso(store) is None

    assert "Abrir sesión de la copia" in handlers
    handlers["Abrir sesión de la copia"]()
    await asyncio.gather(*tareas)
    assert len(lanzadas) == 1
    assert lanzadas[0][0] == tmp_path / "copia-gui"
    assert cierres == [True]


async def test_abrir_sesion_rechaza_si_no_puede_cerrar_sin_lanzar_hijo(tmp_path):
    """Codex P2: con ritual u operación externa activa, o si cerrar() devuelve False, no se finge traspaso."""
    from sky_claw.app.gui.controllers.ritual_runner import (
        soltar_single_flight_de_rituales,
        tomar_single_flight_de_rituales,
    )

    puerto = Puerto(tmp_path / "copia-guard")
    store = ReactiveStore()
    lanzadas: list[tuple[Path, int]] = []
    cierres: list[bool] = []
    motivo = ["un sort de LOOT"]
    respuesta_cierre = [False]

    sesion = Preparacion(
        "A",
        store,
        puerto,
        cerrar=lambda: (cierres.append(True), respuesta_cierre[0])[1],
        puede_cerrar=lambda: motivo[0],
        lanzador=lambda raiz, pid: (lanzadas.append((raiz, pid)), 7777)[1],
    )
    plan = await sesion.revisar("A", *OPCIONES)
    raiz = await sesion.aprobar("A", plan)

    # 1. Operación externa activa -> no lanza hijo ni llama cerrar().
    with pytest.raises(ValueError, match="un sort de LOOT"):
        await sesion.abrir_sesion("A", raiz)
    assert lanzadas == [] and cierres == []

    # 2. Ritual en curso -> no lanza hijo ni llama cerrar().
    motivo[0] = ""
    assert tomar_single_flight_de_rituales(store, "loot")
    try:
        with pytest.raises(ValueError, match="ritual en curso"):
            await sesion.abrir_sesion("A", raiz)
    finally:
        soltar_single_flight_de_rituales(store)
    assert lanzadas == [] and cierres == []

    # 3. cerrar() devuelve False -> propaga ValueError en vez de éxito silencioso.
    with pytest.raises(ValueError, match="No se pudo cerrar"):
        await sesion.abrir_sesion("A", raiz)
    assert len(lanzadas) == 1 and cierres == [True]
    assert ritual_en_curso(store) is None
