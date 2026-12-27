"""Contrato de xEdit Bridge 1.6. Las dos superficies comparten catálogo y restricciones."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.agent.tools.xedit_bridge_tools import GestorDeAdmisionesNativas
from sky_claw.app.orchestrator.tool_dispatcher import build_orchestration_dispatcher
from sky_claw.app.orchestrator.tool_strategies.middleware import HitlGateMiddleware
from sky_claw.app.security.hitl import Decision
from sky_claw.local.tools.xedit_bridge_service import XEditBridgeService
from tests._orchestration_dispatcher_dependencies import crear_dependencias_dispatcher
from tests.test_xedit_bridge_client import _raiz

CATALOGO = {
    "xedit_status",
    "xedit_job",
    "xedit_plugins",
    "xedit_plugin_contents",
    "xedit_query",
    "xedit_record",
    "xedit_element",
    "xedit_references",
    "xedit_check",
    "xedit_conflict",
    "xedit_conflicts",
    "xedit_snapshot",
    "xedit_proposal",
    "xedit_patch_preview",
    "xedit_patch_create",
    "xedit_refresh",
    "xedit_admit_snapshot",
}
ESCRITURAS = {"xedit_patch_create", "xedit_refresh", "xedit_admit_snapshot"}
PLAN = {
    "name": "Prueba.esp",
    "records": [{"record": "Skyrim.esm:012EB7", "edits": [{"path": "DATA - Game Data\\Damage", "value": 12}]}],
}


def _entorno(tmp_path: Path, escenario: str = "v16", decision: Decision = Decision.APPROVED):
    raiz = _raiz(tmp_path, escenario)
    rutas = MagicMock()
    rutas.get_xedit_bridge_root.return_value = raiz
    rutas.get_mo2_instance_ini_dir.return_value = tmp_path / "MO2"
    rutas.get_active_profile.return_value = "Perfil"
    guard = MagicMock()
    guard.request_approval = AsyncMock(return_value=decision)
    gestor = GestorDeAdmisionesNativas()
    agente = AsyncToolRegistry(
        registry=None, mo2=None, sync_engine=None, hitl=guard, path_resolver=rutas, admisiones_nativas=gestor
    )
    deps = crear_dependencias_dispatcher(xedit_bridge_service=XEditBridgeService(rutas))
    gui = build_orchestration_dispatcher(deps, hitl_gate=HitlGateMiddleware(guard))
    return agente, gui, guard, gestor, raiz, rutas


def test_catalogo_duplicado_sin_referencias_rotas(tmp_path: Path):
    agente, gui, *_ = _entorno(tmp_path)
    for nombres in (agente.tools, gui.registered_tools()):
        assert {n for n in nombres if n.startswith("xedit_")} == CATALOGO
    for nombre in CATALOGO:
        descriptor = agente.tools[nombre]
        assert descriptor.params_model
        assert '"$ref"' not in json.dumps(descriptor.input_schema)
        assert descriptor.input_schema["additionalProperties"] is False
        assert any(isinstance(m, HitlGateMiddleware) for m in gui._middleware[nombre]) == (nombre in ESCRITURAS)


@pytest.mark.parametrize(
    ("nombre", "argumentos"),
    [
        ("xedit_query", {"signature": "WEAP", "limit": False}),
        ("xedit_status", {"method": "clean"}),
        ("xedit_proposal", {"ident": "IronSword", "choices": [{"path": "Damage", "value": "7"}], "approve": True}),
        ("xedit_admit_snapshot", {"profile": "Otro"}),
        ("xedit_admit_snapshot", {"mo2": "otra"}),
        ("xedit_patch_create", {**PLAN, "output": "otra"}),
        ("xedit_patch_create", {**PLAN, "records": [{"op": "new", "pascal": "x"}]}),
        ("xedit_patch_preview", {**PLAN, "replace": True}),
        ("xedit_record", {"ident": "abc", "plugin": "../Mod.esp"}),
        ("xedit_conflict", {"ident": "abc", "snapshot_id": "../otro"}),
    ],
)
async def test_rechaza_antes_del_gate(tmp_path: Path, nombre, argumentos):
    agente, _, guard, _, raiz, _ = _entorno(tmp_path)
    with pytest.raises(ValidationError):
        await agente.execute(nombre, argumentos)
    guard.request_approval.assert_not_awaited()
    assert not (raiz / "recibido.json").exists()


async def test_consulta_hace_poll_en_el_mismo_proceso(tmp_path: Path):
    agente, _, _, _, raiz, _ = _entorno(tmp_path, "v16_lento")
    resultado = json.loads(await agente.execute("xedit_query", {"signature": "WEAP", "copia": "A.esp"}))
    assert resultado["success"] and resultado["untrusted_data"]["records"] == ["final"]
    assert json.loads((raiz / "recibido.json").read_text()) == {
        "name": "xedit_job",
        "arguments": {"job_id": "abc123def456"},
    }


@pytest.mark.parametrize("nombre", sorted(ESCRITURAS))
@pytest.mark.parametrize("via", ["agente", "gui"])
async def test_denegar_no_escribe(tmp_path: Path, nombre, via):
    agente, gui, guard, _, raiz, _ = _entorno(tmp_path, decision=Decision.DENIED)
    args = PLAN if nombre == "xedit_patch_create" else {}
    if via == "agente":
        r = json.loads(await agente.execute(nombre, args))
        assert not r["success"]
    else:
        r = await gui.dispatch(nombre, args)
        assert r["reason"] == "HITLApprovalDenied"
    guard.request_approval.assert_awaited_once()
    assert guard.request_approval.await_args.kwargs["category"] == "xedit_bridge_write"
    assert not (raiz / "admit_args.json").exists()
    if (raiz / "recibido.json").exists():
        assert json.loads((raiz / "recibido.json").read_text())["name"] not in ESCRITURAS


@pytest.mark.parametrize("via", ["agente", "gui"])
async def test_ejecutar_todo_el_catalogo(tmp_path: Path, via):
    agente, gui, guard, gestor, raiz, _ = _entorno(tmp_path)
    ident = {"ident": "IronSword"}
    firma = {"signature": "WEAP"}
    elegir = [{"path": "DATA - Game Data\\Damage", "value": "7"}]
    casos = {
        "xedit_status": {},
        "xedit_plugins": {"copia": "A.esp"},
        "xedit_plugin_contents": {"plugin": "A.esp"},
        "xedit_query": {**firma, "offset": 3, "limit": 7, "fields": ["EDID"]},
        "xedit_record": ident,
        "xedit_element": {**ident, "path": "EDID"},
        "xedit_references": ident,
        "xedit_check": {"plugin": "A.esp"},
        "xedit_conflict": ident,
        "xedit_conflicts": {**firma, "real_only": True},
        "xedit_snapshot": {"details": True},
        "xedit_proposal": {**ident, "choices": elegir},
        "xedit_patch_preview": PLAN,
        "xedit_patch_create": PLAN,
        "xedit_admit_snapshot": {"language": "spanish"},
        "xedit_refresh": {},
    }
    assert set(casos) == CATALOGO - {"xedit_job"}

    async def llamar(nombre, args):
        if via == "gui":
            return await gui.dispatch(nombre, args)
        return json.loads(await agente.execute(nombre, args))

    for nombre, args in casos.items():
        r = await llamar(nombre, args)
        assert r["success"] and r["message"] == "", (nombre, r)
        assert await llamar("xedit_job", {"job_id": r["job_id"]}) == r
        if nombre == "xedit_admit_snapshot":
            assert json.loads((raiz / "admit_args.json").read_text()) == [
                "--mo2",
                str(tmp_path / "MO2"),
                "--profile",
                "Perfil",
                "--snapshot",
                "--language",
                "spanish",
            ]
        else:
            recibido = json.loads((raiz / "recibido.json").read_text())
            esperado = {**args}
            if "copia" in esperado:
                esperado["profile"] = esperado.pop("copia")
            if nombre == "xedit_patch_create":
                esperado["replace"] = False
            assert recibido == {"name": nombre, "arguments": esperado}
    assert guard.request_approval.await_count == 3
    await gestor.cerrar()
    await gui.drain()


@pytest.mark.parametrize(
    ("escenario", "solicitudes"),
    [("v16_lectura", 0), ("v16_falla", 0), ("v16_huella", 1), ("v16_truncado", 0), ("limpio", 0)],
)
async def test_publicacion_falla_cerrada(tmp_path: Path, escenario, solicitudes):
    agente, _, guard, _, raiz, _ = _entorno(tmp_path, escenario)
    r = json.loads(await agente.execute("xedit_patch_create", PLAN))
    assert not r["success"] and r["message"]
    assert guard.request_approval.await_count == solicitudes
    if escenario != "v16_huella":
        assert not (raiz / "Parches" / "Prueba.esp").exists()


@pytest.mark.parametrize("via", ["agente", "gui"])
@pytest.mark.parametrize("nombre", sorted(ESCRITURAS))
async def test_cambiar_contexto_durante_aprobacion_impide_escribir(tmp_path: Path, via, nombre):
    agente, gui, guard, _, raiz, rutas = _entorno(tmp_path)

    async def cambiar(**kwargs):
        (raiz / "cambio").touch()
        rutas.get_active_profile.return_value = "Otro"
        return Decision.APPROVED

    guard.request_approval.side_effect = cambiar
    args = PLAN if nombre == "xedit_patch_create" else {}
    r = await gui.dispatch(nombre, args) if via == "gui" else json.loads(await agente.execute(nombre, args))
    assert not r["success"] and "cambió" in r["message"]
    assert not (raiz / "admit_args.json").exists()
    assert not (raiz / "Parches" / "Prueba.esp").exists()
    assert json.loads((raiz / "recibido.json").read_text())["name"] not in ESCRITURAS


async def test_resultado_grande_saneado_y_recuperable_por_paginas(tmp_path: Path):
    agente, *_ = _entorno(tmp_path, "v16_grande")
    pagina = await agente.execute("xedit_query", {"signature": "WEAP"})
    partes = []
    while True:
        assert len(pagina) <= 3500
        r = json.loads(pagina)
        partes.append(r["untrusted_json_fragment"])
        if r["next_offset"] is None:
            break
        pagina = await agente.execute("xedit_job", {"job_id": r["job_id"], "offset": r["next_offset"]})
    assert len(partes) > 1
    registros = json.loads("".join(partes))["untrusted_data"]["records"]
    assert len(registros) == 52 and "\u202e" not in registros[0] and "\x1b" not in registros[0]


async def test_trabajo_largo_se_recupera_y_el_cierre_cancela(tmp_path: Path, monkeypatch):
    from sky_claw.app import xedit_trabajos

    monkeypatch.setattr(xedit_trabajos, "ESPERA_S", 0.01)
    agente, _, _, gestor, _, _ = _entorno(tmp_path)
    fin = asyncio.Event()
    cancelado = asyncio.Event()

    async def operacion(*args):
        try:
            await fin.wait()
        except asyncio.CancelledError:
            cancelado.set()
            raise
        return {"success": True, "message": "", "resultado": 1}

    monkeypatch.setattr(XEditBridgeService, "operar", operacion)
    r = json.loads(await agente.execute("xedit_plugins", {}))
    assert r["status"] == "running"
    assert not json.loads(await agente.execute("xedit_query", {"signature": "WEAP"}))["success"]
    fin.set()
    assert json.loads(await agente.execute("xedit_job", {"job_id": r["job_id"]}))["resultado"] == 1
    fin.clear()
    await agente.execute("xedit_plugins", {})
    await gestor.cerrar()
    assert cancelado.is_set()


async def test_consola_exclusiva_del_operador(tmp_path: Path):
    import sys

    from sky_claw.local.tools.xedit_bridge_client import InstalacionBridge, ejecutar_consola

    raiz = _raiz(tmp_path, "v16")
    (raiz / "bridge.py").write_text(
        "import json,sys\nfrom pathlib import Path\nPath('consola.json').write_text(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    for orden in (
        "setup",
        "selftest",
        "propose",
        "proposal",
        "export",
        "enable-ai",
        "disable-ai",
        "patch",
        "refresh-snapshot",
        "admit-snapshot",
        "clean",
    ):
        args = [orden, "--help"]
        assert await ejecutar_consola(InstalacionBridge(Path(sys.executable), raiz), args) == 0
        assert json.loads((raiz / "consola.json").read_text()) == args


async def test_modo_local_no_autoriza_la_escritura_de_xedit():
    from sky_claw.app.gui.controllers.ritual_runner import make_gui_hitl_notify

    responder = AsyncMock()
    solicitudes = []
    notificar = make_gui_hitl_notify(
        respond=responder,
        set_pending=solicitudes.append,
        auto_approve_getter=lambda: True,
        tab_id_getter=lambda: "pestana",
        delegate=None,
    )
    await notificar(MagicMock(category="xedit_bridge_write", request_id="prueba", reason="parche", detail="Prueba.esp"))
    responder.assert_not_awaited()
    assert solicitudes[0]["detail"] == "Prueba.esp"


async def test_plugin_admitido_sigue_siendo_el_objetivo_en_16(tmp_path: Path):
    agente, _, _, _, raiz, _ = _entorno(tmp_path)
    await agente.execute("auditar_plugin_nativo", {"plugin": "Mod.esp"})
    assert json.loads((raiz / "recibido.json").read_text())["arguments"]["profile"] == "Mod.esp"


async def test_sin_permiso_no_se_lanza_ningun_mutador(tmp_path: Path):
    _, gui, _, _, raiz, _ = _entorno(tmp_path)
    for nombre in ESCRITURAS:
        estrategia = gui._strategies[nombre]
        r = await estrategia.execute(PLAN if nombre == "xedit_patch_create" else {})
        assert not r["success"] and "aprobación" in r["message"]
    assert not (raiz / "recibido.json").exists() and not (raiz / "admit_args.json").exists()


@pytest.fixture
async def operacion_larga(tmp_path, monkeypatch):
    """Un trabajo real del gestor de sesión cuyo final controla el test."""
    from sky_claw.app import xedit_trabajos

    agente, gui, _, gestor, _, _ = _entorno(tmp_path)
    fin = asyncio.Event()

    async def operar(*args):
        await fin.wait()
        return {"success": True, "message": "", "resultado": "final"}

    monkeypatch.setattr(xedit_trabajos, "ESPERA_S", 0.01)
    monkeypatch.setattr(XEditBridgeService, "operar", operar)
    try:
        yield agente, gui, fin
    finally:
        fin.set()
        await gestor.cerrar()
        await gui.drain()


@pytest.mark.parametrize("alternar", [False, True])
async def test_sondear_un_trabajo_vivo_no_abre_el_circuito(operacion_larga, alternar):
    _, gui, fin = operacion_larga
    trabajo = await gui.dispatch("xedit_plugins", {})
    consulta = {"job_id": trabajo["job_id"]}
    assert trabajo["status"] == "running"
    for i in range(5):
        assert await gui.dispatch("xedit_job", consulta) == trabajo
        if alternar and i < 2:
            estado = await gui.dispatch("xedit_status", {})
            assert estado["job_id"] == trabajo["job_id"]
    fin.set()
    assert (await gui.dispatch("xedit_job", consulta))["resultado"] == "final"
    assert (await gui.dispatch("xedit_plugins", {}))["success"]


@pytest.mark.parametrize("caso", ["ajeno", "terminado", "pagina", "invalido", "otra_tool"])
async def test_solo_el_sondeo_valido_y_activo_queda_fuera_del_detector(operacion_larga, caso):
    _, gui, fin = operacion_larga
    trabajo = await gui.dispatch("xedit_plugins", {})
    consulta = {"job_id": trabajo["job_id"]}
    nombre = "xedit_job"
    args = dict(consulta)
    if caso == "ajeno":
        args["job_id"] = "otro"
    elif caso == "terminado":
        fin.set()
        await asyncio.sleep(0)
    elif caso == "pagina":
        args["offset"] = 10
    elif caso == "invalido":
        args["extra"] = True
    else:
        nombre, args = "xedit_status", {}
    for _ in range(2):
        assert (await gui.dispatch(nombre, args)).get("reason") != "CircuitBreakerTripped"
    assert (await gui.dispatch(nombre, args))["reason"] == "CircuitBreakerTripped"
    # Una consulta legítima no rearma un circuito ya abierto.
    assert (await gui.dispatch("xedit_job", consulta))["reason"] == "CircuitBreakerTripped"


@pytest.mark.parametrize("xml", [False, True], ids=["nativo", "xml"])
@pytest.mark.parametrize("activo", [True, False], ids=["activo", "inexistente"])
async def test_router_solo_permite_repetir_sondeos_reales(operacion_larga, tmp_path, xml, activo):
    from sky_claw.app.agent.router import LLMRouter

    agente, _, fin = operacion_larga
    trabajo = json.loads(await agente.execute("xedit_plugins", {}))
    assert trabajo["status"] == "running"
    consulta = {"job_id": trabajo["job_id"] if activo else "ajeno"}

    async def proveedor(**kwargs):
        turno = modelo.chat.await_count
        if turno == 6:
            assert "final" in str(kwargs["messages"][-1])
            return {"content": [{"type": "text", "text": "listo"}]}
        if turno == 5:
            fin.set()
        if xml:
            orden = json.dumps({"name": "xedit_job", "arguments": consulta})
            return {"content": [{"type": "text", "text": f"<tool_call>{orden}</tool_call>"}]}
        return {
            "stop_reason": "tool_use",
            "content": [{"type": "tool_use", "id": str(turno), "name": "xedit_job", "input": consulta}],
        }

    modelo = MagicMock()
    modelo.chat = AsyncMock(side_effect=proveedor)
    router = LLMRouter(
        provider=modelo, tool_registry=agente, xml_tool_calling=xml, db_path=str(tmp_path / "historia.db")
    )
    await router.open()
    try:
        texto = await router.chat("hola", MagicMock(), chat_id="prueba")
        if activo:
            assert texto == "listo"
        else:
            assert "bucle" in texto and modelo.chat.await_count == 3
    finally:
        await router.close()


async def test_aprobacion_remota_de_xedit_sin_canal_se_deniega():
    from sky_claw.app.gui.controllers.ritual_runner import make_gui_hitl_notify

    responder = AsyncMock()
    solicitudes = []
    notificar = make_gui_hitl_notify(
        respond=responder, set_pending=solicitudes.append, auto_approve_getter=lambda: True, delegate=None
    )
    await notificar(MagicMock(category="xedit_bridge_write", request_id="remoto"))
    responder.assert_awaited_once_with("remoto", False)
    assert not solicitudes


@pytest.mark.parametrize("origen", ["ws_con_modo_local", "ws_sin_modo_local", "cola_gui", "api"])
async def test_origen_del_chat_de_xedit_sin_pestana(origen, monkeypatch):
    from sky_claw.app.gui import _bootloader
    from sky_claw.app.gui.controllers.ritual_runner import make_gui_hitl_notify
    from sky_claw.app.web.app import WebApp

    responder, telegram = AsyncMock(), AsyncMock()
    solicitudes = []
    notificar = make_gui_hitl_notify(
        respond=responder, set_pending=solicitudes.append, auto_approve_getter=lambda: True, delegate=telegram
    )
    req = MagicMock(category="xedit_bridge_write", request_id="chat", reason="parche", detail="Prueba.esp")

    async def chat(*args, **kwargs):
        # El gestor procesa el pedido en una task hija, sin tab_id de ritual.
        await asyncio.create_task(notificar(req))
        return "ok"

    router = MagicMock(chat=chat)
    web = WebApp(router=router, session=None)
    if origen == "cola_gui":
        monkeypatch.setattr(_bootloader.gui_event_bus, "publish", MagicMock())
        await _bootloader._dispatch_chat_to_router(MagicMock(router=router), "hola")
    elif origen == "api":
        # El JSON de la API no puede afirmar que viene del chat local.
        peticion = MagicMock(json=AsyncMock(return_value={"message": "hola", "modo_local": True}))
        await web._handle_chat(peticion)
    else:
        datos = {"text": "hola", "modo_local": origen == "ws_con_modo_local"}
        frame = json.dumps({"type": "command", "command": "chat", "payload": datos})
        await web._handle_ws_ui_message(AsyncMock(), frame)

    responder.assert_not_awaited()
    if origen == "api":
        telegram.assert_awaited_once_with(req)
        assert not solicitudes
    else:
        telegram.assert_not_awaited()
        assert [s["request_id"] for s in solicitudes] == ["chat"]
        # Al salir del turno ya no se debe enrutar a la GUI.
        await notificar(req)
        telegram.assert_awaited_once_with(req)
