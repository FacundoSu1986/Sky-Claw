"""Panel de la etapa 8. El estado guía las acciones y cada aprobación conserva su dueño."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent.tools.grass_tools import ENTRADAS_GRASS, GestorDeTrabajosDeGrass
from sky_claw.app.gui.controllers.ritual_runner import (
    RITUAL_TOOL_MAP,
    ritual_en_curso,
    ritual_tab_id,
    run_grass,
    tomar_single_flight_de_rituales,
)
from sky_claw.app.gui.state.reactive_store import ReactiveStore
from sky_claw.app.gui.views.grass_panel import (
    ACCIONES_GRASS,
    _describir_perfil,
    acciones_disponibles,
    describir_trabajo,
)

OK = {"success": True, "message": ""}
GENERAR = "generate_grass_cache"
ESTADO = "grass_status"
ANALIZAR = "analyze_grass_prerequisites"
ACTIVAR = "activate_grass_cache"
APAGAR = "deactivate_grass_cache"


def test_la_vista_tiene_las_mismas_entradas_que_el_agente_sin_inventar_un_ejecutable():
    assert set(ACCIONES_GRASS) == ENTRADAS_GRASS == {GENERAR, ESTADO, ANALIZAR, ACTIVAR, APAGAR}
    assert not ENTRADAS_GRASS.intersection(RITUAL_TOOL_MAP.values())


@pytest.mark.parametrize("nombre", sorted(ENTRADAS_GRASS))
async def test_los_cinco_botones_llegan_al_dispatcher_con_su_pestana(nombre):
    store = ReactiveStore()
    entrada_remota = AsyncMock()
    gestor = GestorDeTrabajosDeGrass(proveedor_de_entrada=lambda: entrada_remota)
    supervisor = MagicMock()
    vistas = []

    async def despachar(tool, payload):
        vistas.append((tool, payload, ritual_tab_id(), ritual_en_curso(store)))
        return OK

    supervisor.dispatch_tool = AsyncMock(side_effect=despachar)
    respuesta = await run_grass(nombre, {}, supervisor=supervisor, gestor=gestor, store=store, tab_id="uno")
    assert respuesta["success"], respuesta
    if nombre != ESTADO:
        await asyncio.wait_for(gestor.actual.tarea, timeout=5)
    en_curso = None if nombre == ESTADO else {"tool_key": "grass_cache", "fase": "ejecutando"}
    esperado = {GENERAR: {"mode": "new"}, ANALIZAR: {"plugins": ["Skyrim.esm"]}}.get(nombre, {})
    assert vistas == [(nombre, esperado, "uno", en_curso)]
    assert ritual_tab_id() is None and ritual_en_curso(store) is None
    entrada_remota.assert_not_awaited()


@pytest.mark.parametrize("nombre", sorted(ENTRADAS_GRASS))
async def test_sin_identidad_de_pestana_no_se_inicia_ninguna_operacion(nombre):
    supervisor = MagicMock()
    entrada = AsyncMock()
    gestor = GestorDeTrabajosDeGrass(proveedor_de_entrada=lambda: entrada)
    for tab_id in (None, ""):
        resultado = await run_grass(
            nombre, {}, supervisor=supervisor, gestor=gestor, store=ReactiveStore(), tab_id=tab_id
        )
        assert resultado["success"] is False and resultado["message"]
    supervisor.dispatch_tool.assert_not_called()
    assert gestor.actual is None


async def test_el_panel_no_se_apropia_de_un_ritual_ajeno_y_rechaza_otros_nombres():
    store = ReactiveStore()
    assert tomar_single_flight_de_rituales(store, "loot")
    gestor = GestorDeTrabajosDeGrass(proveedor_de_entrada=lambda: AsyncMock())
    supervisor = MagicMock()
    for nombre in (GENERAR, APAGAR, "execute_loot_sorting"):
        respuesta = await run_grass(nombre, {}, supervisor=supervisor, gestor=gestor, store=store, tab_id="uno")
        assert respuesta["success"] is False
    assert ritual_en_curso(store)["tool_key"] == "loot"
    supervisor.dispatch_tool.assert_not_called()
    assert gestor.actual is None


async def test_la_cancelacion_drena_la_corrida_y_devuelve_el_turno_a_la_forja():
    store = ReactiveStore()
    gestor = GestorDeTrabajosDeGrass(proveedor_de_entrada=lambda: AsyncMock())
    inicio = asyncio.Event()

    async def despachar(*_):
        inicio.set()
        await asyncio.Event().wait()

    supervisor = MagicMock()
    supervisor.dispatch_tool = AsyncMock(side_effect=despachar)
    await run_grass(GENERAR, {}, supervisor=supervisor, gestor=gestor, store=store, tab_id="uno")
    await asyncio.wait_for(inicio.wait(), timeout=5)
    assert ritual_en_curso(store)
    await gestor.cerrar()
    assert ritual_en_curso(store) is None


def test_solo_ofrece_los_modos_del_servicio_y_rebuild_requiere_escribir_la_confirmacion():
    estado = {**OK, "generar": {"disponible": True, "modos": ["resume", "rebuild"]}, "puede_desactivar": True}
    assert acciones_disponibles(None) == {ESTADO}
    assert acciones_disponibles({"success": False}) == {ESTADO}
    assert acciones_disponibles(estado) == {ESTADO, ANALIZAR, "resume", APAGAR}
    assert acciones_disponibles(estado, confirmacion="rebuild") == {ESTADO, ANALIZAR, "resume", APAGAR}
    assert acciones_disponibles(estado, confirmacion="REBUILD") == {ESTADO, ANALIZAR, "resume", "rebuild", APAGAR}
    assert acciones_disponibles(estado, ocupado=True) == set()
    estado.update(generar={"disponible": False, "modos": ["new"]}, puede_activar=True)
    assert acciones_disponibles(estado) == {ESTADO, ANALIZAR, ACTIVAR, APAGAR}


@pytest.mark.parametrize(("mod", "gch", "componente"), [(True, False, "mod de caché"), (False, True, "GCH")])
def test_un_consumo_parcial_identifica_el_componente_que_sigue_activo(mod, gch, componente):
    texto = _describir_perfil({**OK, "perfil": "Prueba", "activa": False, "gch_habilitado": gch, "mod_habilitado": mod})
    assert componente in texto and "parcial" in texto
    assert "consumo desactivado" not in texto and "consumo habilitado" not in texto


def test_muestra_progreso_sin_inventar_porcentaje_y_no_confunde_publicable_con_activa():
    trabajo = {
        "estado": "en_curso",
        "nombre": GENERAR,
        "progreso": {
            "phase": "relaunching",
            "cgid_count": 77,
            "cache_size_mb": 4.25,
            "crash_count": 2,
            "elapsed_s": 3672,
        },
    }
    texto = describir_trabajo(trabajo)
    for fragmento in ("77", "2", "1 h", "4.2", "Reiniciando"):
        assert fragmento in texto
    assert "%" not in texto
    trabajo.update(
        estado="exitoso", resultado={**OK, "publicable": True, "aviso_historial": "No se guardó el historial."}
    )
    texto = describir_trabajo(trabajo)
    assert "activar" in texto and "MO2" in texto and "historial" in texto
    assert "activada" not in texto
    trabajo["resultado"]["alcance_certificado"] = "trabajo_de_la_corrida"
    assert "esta corrida" in describir_trabajo(trabajo)
    trabajo.update(estado="fallido", resultado={"success": False, "message": "Falta LOOT."})
    assert "Falta LOOT." in describir_trabajo(trabajo)


@pytest.mark.parametrize("estado", ["fallido", "cancelado"])
def test_la_forja_conserva_el_ultimo_avance_del_agente_si_el_cierre_solo_trae_un_mensaje(estado):
    trabajo = {
        "estado": estado,
        "nombre": GENERAR,
        "progreso": {"cgid_count": 19, "cache_size_mb": 5.5, "crash_count": 2, "elapsed_s": 3780},
        "resultado": {"success": False, "message": "La corrida quedó incompleta."},
    }
    texto = describir_trabajo(trabajo)
    assert "La corrida quedó incompleta." in texto
    assert "19 archivos · 5.5 MB · 2 caídas · 1 h 3 min" in texto
    assert "activada" not in texto

    # Un recuento terminal de cero sí es evidencia y reemplaza a la lectura parcial.
    trabajo["resultado"]["cgid_count"] = 0
    texto = describir_trabajo(trabajo)
    assert "0 archivos" in texto and "19 archivos" not in texto


def test_los_bloqueos_del_analisis_llegan_al_panel_aunque_el_diagnostico_haya_terminado():
    trabajo = {
        "estado": "exitoso",
        "nombre": ANALIZAR,
        "resultado": {**OK, "ready": False, "bloqueos": ["NGIO_AUSENTE"], "motivos": ["Instalá NGIO."]},
    }
    texto = describir_trabajo(trabajo)
    assert "NGIO_AUSENTE" in texto and "Instalá NGIO." in texto
