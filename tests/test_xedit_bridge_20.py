"""Contrato de xEdit Bridge 2.0. Las dos superficies comparten catálogo y restricciones."""

from __future__ import annotations

import asyncio
import hashlib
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
from sky_claw.local.tools.xedit_bridge_catalogo import NO_EXPUESTAS, VISTAS_PREVIAS
from sky_claw.local.tools.xedit_bridge_service import XEditBridgeService
from tests._orchestration_dispatcher_dependencies import crear_dependencias_dispatcher
from tests.test_xedit_bridge_client import _raiz

CATALOGO = {
    "xedit_status",
    "xedit_job",
    "xedit_capabilities",
    "xedit_resolve",
    "xedit_schema",
    "xedit_scan",
    "xedit_batch_read",
    "xedit_compare",
    "xedit_dependencies",
    "xedit_snapshot_diff",
    "xedit_list_cycles",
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
    "xedit_merge",
    "xedit_redirect",
    "xedit_translate",
    "xedit_leveled_list",
    "xedit_recipe",
    "xedit_patch_commit",
    "xedit_verify_patch",
    "xedit_patch_create",
    "xedit_refresh",
    "xedit_admit_snapshot",
}
#: El resto de las 37 herramientas MCP de la 2.0.0: Sky-Claw no las ofrece y por qué está en el catálogo.
NO_EXPUESTAS_ESPERADAS = {
    "xedit_session",
    "xedit_jobs",
    "xedit_cancel_job",
    "xedit_result",
    "xedit_patch_details",
}
ESCRITURAS = {"xedit_patch_create", "xedit_patch_commit", "xedit_refresh", "xedit_admit_snapshot"}
VISTA = {"preview_id": "d" * 16}
#: Lo único que Sky-Claw manda a publicar: las huellas de la vista que aprobó el operador.
PEDIDO = {
    "preview_id": "d" * 16,
    "snapshot_id": "a" * 16,
    "artifact_sha256": hashlib.sha256(b"TEST").hexdigest(),
    "expected_target_sha256": None,
    "review_token": "f" * 64,
    "idempotency_key": "sky-claw-" + "d" * 16,
}
PLAN = {
    "name": "Prueba.esp",
    "records": [{"record": "Skyrim.esm:012EB7", "edits": [{"path": "DATA - Game Data\\Damage", "value": 12}]}],
}
ARGUMENTOS = {"xedit_patch_create": PLAN, "xedit_patch_commit": VISTA}


async def _con_vista(agente) -> None:
    """Deja una vista previa hecha, que es lo que publica ``xedit_patch_commit``."""
    r = json.loads(await agente.execute("xedit_patch_preview", PLAN))
    assert r["success"], r


def _llamadas(raiz: Path) -> list[str]:
    registro = raiz / "llamadas.txt"
    return registro.read_text(encoding="utf-8").split() if registro.exists() else []


def _entorno(tmp_path: Path, escenario: str = "v20", decision: Decision = Decision.APPROVED):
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
    assert NO_EXPUESTAS == NO_EXPUESTAS_ESPERADAS
    assert not NO_EXPUESTAS & CATALOGO
    # 37 herramientas MCP del bridge, más la captura, que no es MCP sino run_admit.py.
    assert len(CATALOGO | NO_EXPUESTAS) == 37 + 1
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
        ("xedit_patch_preview", {**PLAN, "replace": "si"}),
        # Las huellas las pone Sky-Claw: el modelo no puede proponer otras.
        ("xedit_patch_commit", {**VISTA, "artifact_sha256": "0" * 64}),
        ("xedit_patch_commit", {"preview_id": "../otra"}),
        ("xedit_query", {"signature": "WEAP", "offset": 3, "cursor": f"{'a' * 16}.3.{'b' * 64}"}),
        ("xedit_scan", {"where": {"pascal": True}}),
        ("xedit_batch_read", {"requests": [{"op": "patch_commit"}]}),
        ("xedit_batch_read", {"requests": []}),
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
    agente, _, _, _, raiz, _ = _entorno(tmp_path, "v20_lento")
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
    await _con_vista(agente)
    args = ARGUMENTOS.get(nombre, {})
    if via == "agente":
        r = json.loads(await agente.execute(nombre, args))
        assert not r["success"]
    else:
        r = await gui.dispatch(nombre, args)
        assert r["reason"] == "HITLApprovalDenied"
    guard.request_approval.assert_awaited_once()
    assert guard.request_approval.await_args.kwargs["category"] == "xedit_bridge_write"
    assert not (raiz / "admit_args.json").exists()
    assert not set(_llamadas(raiz)) & ESCRITURAS


@pytest.mark.parametrize("via", ["agente", "gui"])
async def test_ejecutar_todo_el_catalogo(tmp_path: Path, via):
    agente, gui, guard, gestor, raiz, _ = _entorno(tmp_path)
    ident = {"ident": "IronSword"}
    firma = {"signature": "WEAP"}
    elegir = [{"path": "DATA - Game Data\\Damage", "value": "7"}]
    casos = {
        "xedit_status": {},
        "xedit_capabilities": {},
        "xedit_resolve": ident,
        "xedit_schema": {"signature": "WEAP"},
        "xedit_scan": {
            "parent": "Skyrim.esm:00003C",
            "where": {"grid": {"x": -1, "y": 1}, "fields": [{"path": "EDID", "op": "exists"}]},
        },
        "xedit_batch_read": {"requests": [{"op": "element", **ident, "path": "EDID"}, {"op": "plugins"}]},
        "xedit_compare": {"left": ident, "right": {**ident, "plugin": "A.esp"}},
        "xedit_dependencies": {"plugin": "A.esp"},
        "xedit_snapshot_diff": {"base_snapshot_id": "b" * 16},
        "xedit_list_cycles": {"limit": 20},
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
        "xedit_merge": {"name": "F.esp", "changes": [{"record": "IronSword", "path": "FULL", "from": "A.esp"}]},
        "xedit_redirect": {
            "name": "R.esp",
            "changes": [{"record": "A.esp:1", "path": "CNAM", "expected_ref": "A.esp:2", "ref": "A.esp:3"}],
        },
        "xedit_translate": {
            "name": "T.esp",
            "translations": [{"record": "IronSword", "path": "FULL", "expected": "Iron", "text": "Hierro"}],
        },
        "xedit_leveled_list": {
            "name": "L.esp",
            "entries": [{"record": "LItemSword", "item": "IronSword", "level": 4, "count": 1}],
        },
        "xedit_recipe": {
            "name": "C.esp",
            "recipes": [
                {
                    "editor_id": "Receta",
                    "product": "IronSword",
                    "workbench": "CraftingSmithingForge",
                    "count": 1,
                    "ingredients": [{"item": "IngotIron", "count": 2}],
                }
            ],
        },
        "xedit_patch_preview": PLAN,
        "xedit_patch_commit": VISTA,
        "xedit_verify_patch": {"name": "Prueba.esp"},
        # Otro destino: el anterior ya quedó publicado y sin ``replace`` no se pisa.
        "xedit_patch_create": {**PLAN, "name": "Directa.esp"},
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
            if nombre in VISTAS_PREVIAS:
                esperado["replace"] = False
            if nombre in ("xedit_patch_create", "xedit_patch_commit"):
                assert recibido == {"name": "xedit_patch_commit", "arguments": PEDIDO}
            else:
                assert recibido == {"name": nombre, "arguments": esperado}
    assert guard.request_approval.await_count == len(ESCRITURAS)
    # El bridge no vio nunca el alias con un plan: se publica solo lo verificado.
    assert "xedit_patch_create" not in _llamadas(raiz)
    await gestor.cerrar()
    await gui.drain()


@pytest.mark.parametrize("via", ["agente", "gui"])
@pytest.mark.parametrize("nombre", ["xedit_patch_create", "xedit_patch_commit"])
@pytest.mark.parametrize(
    ("escenario", "solicitudes"),
    [
        ("v20_lectura", 0),
        ("v20_ensayo", 0),
        ("v20_falla", 0),
        ("v20_otro_destino", 0),
        ("v20_truncado", 0),
        ("v20_version_16", 0),
        ("limpio", 0),
        ("v20_huella", 1),
    ],
)
async def test_publicacion_falla_cerrada(tmp_path: Path, escenario, solicitudes, nombre, via):
    agente, gui, guard, _, raiz, _ = _entorno(tmp_path, escenario)
    # Sin esto, publicar por ID fallaría por falta de vista y no por el motivo del escenario.
    await agente.execute("xedit_patch_preview", PLAN)
    args = ARGUMENTOS[nombre]
    r = await gui.dispatch(nombre, args) if via == "gui" else json.loads(await agente.execute(nombre, args))
    assert not r["success"] and r["message"]
    assert guard.request_approval.await_count == solicitudes
    if escenario != "v20_huella":
        assert not (raiz / "Parches" / "Prueba.esp").exists()


async def test_aprobacion_en_consola_deja_un_solo_camino(tmp_path: Path):
    """Con --require-approval, crear de una vez siempre fallaría después de preguntar: se avisa antes."""
    agente, _, guard, _, raiz, _ = _entorno(tmp_path, "v20_consola")
    r = json.loads(await agente.execute("xedit_patch_create", PLAN))
    assert not r["success"] and "approve-preview" in r["message"]
    guard.request_approval.assert_not_awaited()
    await _con_vista(agente)
    # La aprobación de Sky-Claw no reemplaza a la de la consola.
    r = json.loads(await agente.execute("xedit_patch_commit", VISTA))
    assert not r["success"] and "approve-preview" in r["message"]
    guard.request_approval.assert_awaited_once()
    assert not (raiz / "Parches" / "Prueba.esp").exists()
    # Lo que deja ``bridge.py approve-preview``: el token del informe revisado.
    (raiz / "approved.json").write_text(json.dumps({"review_token": PEDIDO["review_token"]}))
    assert json.loads(await agente.execute("xedit_patch_commit", VISTA))["success"]
    assert (raiz / "Parches" / "Prueba.esp").read_bytes() == b"TEST"


@pytest.mark.parametrize("nombre", ["xedit_patch_create", "xedit_patch_commit"])
async def test_no_pisa_un_archivo_aparecido_durante_la_aprobacion(tmp_path: Path, nombre):
    agente, _, guard, _, raiz, _ = _entorno(tmp_path)
    await _con_vista(agente)
    destino = raiz / "Parches" / "Prueba.esp"

    async def aparecer(**kwargs):
        destino.parent.mkdir(exist_ok=True)
        destino.write_bytes(b"AJENO")
        return Decision.APPROVED

    guard.request_approval.side_effect = aparecer
    r = json.loads(await agente.execute(nombre, ARGUMENTOS[nombre]))
    assert not r["success"] and r["message"]
    guard.request_approval.assert_awaited_once()
    assert destino.read_bytes() == b"AJENO"


async def test_vista_desconocida_no_llega_al_operador(tmp_path: Path):
    agente, _, guard, *_ = _entorno(tmp_path)
    r = json.loads(await agente.execute("xedit_patch_commit", VISTA))
    assert not r["success"] and "desconocida" in r["message"]
    guard.request_approval.assert_not_awaited()


async def test_el_operador_ve_que_reemplaza_y_que_bytes_aprueba(tmp_path: Path):
    agente, _, guard, _, raiz, _ = _entorno(tmp_path)
    destino = raiz / "Parches" / "Prueba.esp"
    destino.parent.mkdir()
    destino.write_bytes(b"ANTERIOR")
    assert json.loads(await agente.execute("xedit_patch_create", {**PLAN, "replace": True}))["success"]
    assert destino.read_bytes() == b"TEST"
    detalle = guard.request_approval.await_args.kwargs["detail"]
    assert detalle.startswith("REEMPLAZAR") and PEDIDO["artifact_sha256"] in detalle
    recibido = json.loads((raiz / "recibido.json").read_text())["arguments"]
    assert recibido == {**PEDIDO, "expected_target_sha256": hashlib.sha256(b"ANTERIOR").hexdigest()}


async def test_recaptura_tiene_su_propio_permiso(tmp_path: Path):
    agente, _, guard, _, raiz, _ = _entorno(tmp_path, "v20_sin_recaptura")
    r = json.loads(await agente.execute("xedit_refresh", {}))
    assert not r["success"] and "enable-refresh" in r["message"]
    guard.request_approval.assert_not_awaited()
    assert "xedit_refresh" not in _llamadas(raiz)


async def test_habilitar_la_poda_durante_la_aprobacion_impide_recapturar(tmp_path: Path):
    """Se aprobó una recaptura que conserva todo: si mientras tanto pasa a borrar, no corre."""
    agente, _, guard, _, raiz, _ = _entorno(tmp_path, "v20_poda")

    async def cambiar(**kwargs):
        assert "Se conservan todas" in kwargs["detail"]
        (raiz / "cambio").touch()
        return Decision.APPROVED

    guard.request_approval.side_effect = cambiar
    r = json.loads(await agente.execute("xedit_refresh", {}))
    assert not r["success"] and "cambió" in r["message"]
    assert "xedit_refresh" not in _llamadas(raiz)


async def test_respuesta_recortada_se_recupera_entera(tmp_path: Path):
    agente, _, _, _, raiz, _ = _entorno(tmp_path, "v20_recortado")
    r = json.loads(await agente.execute("xedit_query", {"signature": "WEAP"}))
    assert r["success"] and r["untrusted_data"]["records"] == [f"registro {i}" for i in range(200)]
    llamadas = _llamadas(raiz)
    assert llamadas[0] == "xedit_query" and set(llamadas[1:]) == {"xedit_result"} and len(llamadas) > 3


async def test_paginas_que_no_cierran_no_se_entregan(tmp_path: Path):
    agente, *_ = _entorno(tmp_path, "v20_paginas_rotas")
    r = json.loads(await agente.execute("xedit_query", {"signature": "WEAP"}))
    assert not r["success"] and "untrusted_data" not in r


async def test_vista_recortada_se_publica_con_el_informe_completo(tmp_path: Path):
    agente, _, guard, _, raiz, _ = _entorno(tmp_path, "v20_vista_recortada")
    r = json.loads(await agente.execute("xedit_patch_create", PLAN))
    assert r["success"], r
    assert "Registros: 1." in guard.request_approval.await_args.kwargs["detail"]
    assert json.loads((raiz / "recibido.json").read_text())["arguments"] == PEDIDO


@pytest.mark.parametrize("via", ["agente", "gui"])
@pytest.mark.parametrize("nombre", sorted(ESCRITURAS))
async def test_cambiar_contexto_durante_aprobacion_impide_escribir(tmp_path: Path, via, nombre):
    agente, gui, guard, _, raiz, rutas = _entorno(tmp_path)
    await _con_vista(agente)

    async def cambiar(**kwargs):
        (raiz / "cambio").touch()
        rutas.get_active_profile.return_value = "Otro"
        return Decision.APPROVED

    guard.request_approval.side_effect = cambiar
    args = ARGUMENTOS.get(nombre, {})
    r = await gui.dispatch(nombre, args) if via == "gui" else json.loads(await agente.execute(nombre, args))
    assert not r["success"] and "cambió" in r["message"]
    assert not (raiz / "admit_args.json").exists()
    assert not (raiz / "Parches" / "Prueba.esp").exists()
    assert not set(_llamadas(raiz)) & ESCRITURAS


async def test_resultado_grande_saneado_y_recuperable_por_paginas(tmp_path: Path):
    agente, *_ = _entorno(tmp_path, "v20_grande")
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

    raiz = _raiz(tmp_path, "v20")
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
        "enable-refresh",
        "disable-refresh",
        "preview-info",
        "approve-preview",
        "recover-publication",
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


async def test_plugin_admitido_sigue_siendo_el_objetivo_en_20(tmp_path: Path):
    agente, _, _, _, raiz, _ = _entorno(tmp_path)
    await agente.execute("auditar_plugin_nativo", {"plugin": "Mod.esp"})
    assert json.loads((raiz / "recibido.json").read_text())["arguments"]["profile"] == "Mod.esp"


async def test_sin_permiso_no_se_lanza_ningun_mutador(tmp_path: Path):
    _, gui, _, _, raiz, _ = _entorno(tmp_path)
    for nombre in ESCRITURAS:
        estrategia = gui._strategies[nombre]
        r = await estrategia.execute(ARGUMENTOS.get(nombre, {}))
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
