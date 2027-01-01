"""El Panel nunca transmite una capacidad de activación al dispatcher ni al store."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sky_claw.app.gui.controllers import ritual_runner as ritual
from sky_claw.app.gui.state import ReactiveStore
from sky_claw.local.local_config import persistir_campo
from sky_claw.local.mo2 import wb315_calculo_lectura as calculo
from sky_claw.local.mo2.wb315_externo import DiagnosticoIncompletoError
from tests.test_wb315_activacion_transaccion import calculada as calculada
from tests.test_wb315_activacion_transaccion import ingreso as ingreso


def _cliente():
    return SimpleNamespace(tab_id="pestaña", _socket_to_document_id={"primero": "documento"})


def _pendiente():
    return {
        "run_id": "calculada",
        "stage6_mode": "headless_experimental",
        "reason": "Stage6ActivacionPendiente",
        "success": False,
        "build_success": True,
        "artifact_verified": True,
        "patch_inactive": True,
        "terminal_state": "confirmed",
        "confirmed_terminal": True,
        "terminality_unknown": False,
        "rollback_forbidden": False,
        "pendiente": True,
    }


def _guardar(store, resultado, tab="pestaña"):
    ritual.publicar_resultado_de_ritual(store, tool_key="wrye_bash", resultado=resultado, tab_id=tab)


@pytest.mark.parametrize(
    "caso",
    [
        "sin dueño",
        "ajena",
        "sin socket",
        "otra corrida",
        "otra fase",
        "otro cliente",
        "modal recargado",
        "respuesta numérica",
        "falla",
        "cierre incierto",
        "cancelación",
        "aprobar",
    ],
)
async def test_solo_el_cliente_verificador_recibe_una_pregunta_independiente(caso):
    from sky_claw.app.gui.controllers import activacion_wb315_panel as panel

    store = ReactiveStore()
    cliente = _cliente()
    if caso == "sin socket":
        cliente._socket_to_document_id = {}
    ventana = panel.Ventana.capturar(cliente)
    previo = _pendiente()
    _guardar(store, previo, {"sin dueño": None, "ajena": "otra"}.get(caso, "pestaña"))
    payload = {"fase": "verificar", "run_id_esperado": "calculada"}
    if caso == "otra corrida":
        payload["run_id_esperado"] = "ajena"
    if caso == "otra fase":
        payload["fase"] = "preparar"
    ficha = object()
    servicio = SimpleNamespace(
        prever=AsyncMock(return_value=ficha),
        responder=AsyncMock(return_value={"success": True, "message": "Hecho", "patch_active": True}),
    )

    async def verificar():
        assert calculo.cliente_verificador.get() is ventana
        if caso == "falla":
            return None
        if caso == "cierre incierto":
            return {**previo, "terminality_unknown": True}
        if caso == "otro cliente":
            cliente.tab_id = "otra"
        return previo

    async def preguntar(vista, origen):
        assert vista is ficha and origen is ventana
        assert calculo.cliente_verificador.get() is None
        if caso == "modal recargado":
            cliente._socket_to_document_id = {"reconexion": "documento"}
        if caso == "cancelación":
            raise asyncio.CancelledError()
        return 1 if caso == "respuesta numérica" else True

    pregunta = AsyncMock(side_effect=preguntar)

    accion = panel.verificar_y_ofrecer(ventana, store, servicio, payload, verificar, pregunta)
    if caso == "cancelación":
        with pytest.raises(asyncio.CancelledError):
            await accion
    else:
        await accion

    assert calculo.cliente_verificador.get() is None
    if caso in {"aprobar", "modal recargado", "respuesta numérica", "cancelación"}:
        pregunta.assert_awaited_once()
        servicio.responder.assert_awaited_once_with(ficha, ventana, caso == "aprobar")
    else:
        servicio.prever.assert_not_awaited()
        pregunta.assert_not_awaited()
        servicio.responder.assert_not_awaited()


@pytest.mark.parametrize("caso", ["propio", "sin dueño", "sin socket", "dos conexiones"])
async def test_el_clic_siempre_relee_y_avisa_aunque_no_pueda_ofrecer_la_activacion(caso):
    """El Panel muestra el botón también para un resultado del agente, que no tiene pestaña."""
    from sky_claw.app.gui.controllers import activacion_wb315_panel as panel

    store = ReactiveStore()
    cliente = _cliente()
    if caso == "sin socket":
        cliente._socket_to_document_id = {}
    elif caso == "dos conexiones":
        cliente._socket_to_document_id["segundo"] = "documento"
    ventana = panel.Ventana.capturar(cliente)
    _guardar(store, _pendiente(), None if caso == "sin dueño" else "pestaña")
    payload = ritual.resolve_ritual_resume_action(store, "pestaña")["payload"]
    servicio = SimpleNamespace(prever=AsyncMock(return_value="ficha"), responder=AsyncMock())
    servicio.responder.return_value = {"success": False, "message": "Activación cancelada."}
    pregunta = AsyncMock(return_value=False)
    vistos = []

    async def enviar(nombre, args):
        vistos.append((nombre, args, calculo.cliente_verificador.get()))
        return _pendiente()

    async def verificar():
        return await ritual.run_ritual_resume(
            "wrye_bash",
            payload=payload,
            supervisor=SimpleNamespace(dispatch_tool=enviar),
            store=store,
            tab_id="pestaña",
        )

    await panel.verificar_y_ofrecer(ventana, store, servicio, payload, verificar, pregunta)

    assert vistos == [("generate_bashed_patch", {"fase": "verificar"}, ventana)]
    assert store.get(ritual.STORE_KEY_RITUAL_FEEDBACK)["text"]
    # La lectura ya es de esta pestaña. Sólo una ventana con una única conexión puede activar.
    propia = ritual.resolve_ritual_resume_action(store, "pestaña", exigir_propietario=True)
    assert propia["payload"] == payload
    if caso in {"propio", "sin dueño"}:
        servicio.prever.assert_awaited_once_with("calculada", ventana)
        pregunta.assert_awaited_once_with("ficha", ventana)
        servicio.responder.assert_awaited_once_with("ficha", ventana, False)
    else:
        servicio.prever.assert_not_awaited()
        pregunta.assert_not_awaited()
        servicio.responder.assert_not_awaited()


@pytest.mark.parametrize(
    "falla, texto",
    [
        (DiagnosticoIncompletoError("Cerrá el Panel."), "El parche sigue inactivo. Cerrá el Panel."),
        (ValueError("detalle interno"), "Comprobá la copia y volvé a verificar."),
        (OSError("detalle interno"), "Comprobá la copia y volvé a verificar."),
    ],
)
async def test_si_no_se_puede_ofrecer_la_activacion_dice_como_seguir(falla, texto):
    from sky_claw.app.gui.controllers import activacion_wb315_panel as panel

    store = ReactiveStore()
    _guardar(store, _pendiente())
    servicio = SimpleNamespace(prever=AsyncMock(side_effect=falla), responder=AsyncMock())
    pregunta = AsyncMock()
    payload = {"fase": "verificar", "run_id_esperado": "calculada"}
    ventana = panel.Ventana.capturar(_cliente())
    await panel.verificar_y_ofrecer(ventana, store, servicio, payload, AsyncMock(return_value=_pendiente()), pregunta)
    aviso = store.get(ritual.STORE_KEY_RITUAL_FEEDBACK)
    assert aviso["type"] == "warning" and aviso["text"].startswith("El parche sigue inactivo.")
    assert aviso["text"].endswith(texto) and "detalle interno" not in aviso["text"]
    pregunta.assert_not_awaited()
    servicio.responder.assert_not_awaited()


async def test_cambiar_los_ajustes_no_impide_activar_y_otro_cambio_explica_como_seguir(calculada):
    """Los Ajustes tienen su propio archivo. Queda este control para lo demás, como instalar una herramienta."""
    from sky_claw.app.gui.controllers import activacion_wb315_panel as panel
    from sky_claw.app.gui.controllers.mo2_wb315 import ajustes_de_este_panel

    d = calculada
    config = d.raiz / "WB315/control/home/.sky_claw/config.toml"
    original = config.read_bytes()
    store = ReactiveStore()
    _guardar(store, d.resultado)
    payload = ritual.resolve_ritual_resume_action(store, "pestaña")["payload"]
    pregunta = AsyncMock(return_value=False)

    async def enviar(_nombre, args):
        return await d.servicio.ejecutar_fase_asistida(profile=d.perfil, **args)

    async def verificar():
        supervisor = SimpleNamespace(dispatch_tool=enviar)
        return await ritual.run_ritual_resume(
            "wrye_bash", payload=payload, supervisor=supervisor, store=store, tab_id="pestaña"
        )

    async def ofrecer():
        ventana = panel.Ventana.capturar(_cliente())
        await panel.verificar_y_ofrecer(ventana, store, d.activacion, payload, verificar, pregunta)
        return store.get(ritual.STORE_KEY_RITUAL_FEEDBACK)["text"]

    contexto = SimpleNamespace(mo2_install_dir=d.mo, auxiliar_lectura_wb315=d.auxiliar)
    persistir_campo(ajustes_de_este_panel(contexto, config), "tema_gui", "hielo_fuego")
    assert "cancelada" in (await ofrecer()).lower() and pregunta.await_count == 1

    persistir_campo(config, "pandora_exe", str(d.raiz / "Pandora.exe"))
    aviso = await ofrecer()
    assert "Cambió la configuración" in aviso and "volvé a abrirla" in aviso
    assert not d.qt.destino.exists() and pregunta.await_count == 1
    config.write_bytes(original)
    assert "cancelada" in (await ofrecer()).lower() and pregunta.await_count == 2


async def test_autorizacion_del_panel_y_relectura_viva_sin_otra_publicacion(calculada):
    from sky_claw.app.gui.controllers import activacion_wb315_panel as panel

    d = calculada
    store = ReactiveStore()
    _guardar(store, d.resultado)
    ventana = panel.Ventana.capturar(_cliente())
    payload = ritual.resolve_ritual_resume_action(store, "pestaña")["payload"]
    vistos = []

    async def enviar(nombre, args):
        vistos.append((nombre, args))
        return await d.servicio.ejecutar_fase_asistida(profile=d.perfil, **args)

    async def verificar():
        return await ritual.run_ritual_resume(
            "wrye_bash",
            payload=payload,
            supervisor=SimpleNamespace(dispatch_tool=enviar),
            store=store,
            auto_approve=True,
            tab_id="pestaña",
        )

    async def preguntar(ficha, origen):
        assert origen is ventana and ficha.corrida == d.id
        assert not d.qt.destino.exists() and not d.broker.trabajo_en_curso
        return True

    r = await panel.verificar_y_ofrecer(ventana, store, d.activacion, payload, verificar, preguntar)

    assert r["success"] and r["patch_active"]
    assert vistos == [("generate_bashed_patch", {"fase": "verificar"})]
    assert ritual.resolve_ritual_resume_action(store, "pestaña") is None
    d.backend.lectura.ultimo = None
    d.broker.orden_lectura_wb315 = None
    a = d.act.ActivacionWB315(d.backend)
    antes = d.a.ruta.read_bytes()
    for _ in range(2):
        actual = await a.consultar()
        assert actual["success"] and actual["tx_activacion"] == r["tx_id"] and actual["sha256"] == r["sha256"], actual
        assert d.a.ruta.read_bytes() == antes
    assert d.qt.pasos == [False, "activar", True] and d.trabajos == [d.id]
    d.org.profileName = lambda: "otro"
    assert not (await a.consultar())["success"]


def test_los_dialogos_de_wb315_usan_el_layout_estable_con_titulo_accesible():
    from sky_claw.app.gui.views import activacion_wb315_dialogos as vista
    from sky_claw.app.gui.views import forge_dashboard as forja

    arbol = ast.parse(Path(vista.__file__).read_text(encoding="utf-8"))
    titulos = {
        funcion.name: [
            ast.literal_eval(nodo.args[0])
            for nodo in ast.walk(funcion)
            if isinstance(nodo, ast.Call) and ast.unparse(nodo.func) == "_dialogo_fuera_de_paneles"
        ]
        for funcion in arbol.body
        if isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef))
        and funcion.name in {"confirmar", "mostrar_control"}
    }

    assert titulos == {"confirmar": ["Activar Bashed Patch"], "mostrar_control": ["Comprobación del Bashed Patch"]}
    assert vista._dialogo_fuera_de_paneles is forja._dialogo_fuera_de_paneles
    assert [n.id for n in ast.walk(arbol) if isinstance(n, ast.Name) and n.id == "_TARJETA_MODAL"] == [
        "_TARJETA_MODAL"
    ] * 2


def test_el_agente_y_el_supervisor_no_reciben_la_capacidad_de_activar():
    raiz = Path(__file__).resolve().parents[1] / "sky_claw"
    for p in (raiz / "app/agent", raiz / "app/orchestrator"):
        for archivo in p.rglob("*.py"):
            arbol = ast.parse(archivo.read_text(encoding="utf-8"))
            for n in ast.walk(arbol):
                if isinstance(n, ast.Attribute):
                    assert n.attr != "activacion_wb315"
                if isinstance(n, ast.ImportFrom):
                    assert not (n.module or "").endswith(("wb315_activacion", "activacion_wb315_panel"))
