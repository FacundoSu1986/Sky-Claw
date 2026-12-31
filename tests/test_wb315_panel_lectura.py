"""Panel y servicio compartido de WB315 con sesión abierta. El motor y la API de MO2 son dobles."""

from __future__ import annotations

import errno
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sky_claw.app.db.load_order_coordination import estado_reserva
from sky_claw.local.mo2 import wb315_copia as copia
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wb315_job as job
from sky_claw.local.mo2 import wrye_bash_binding as binding
from sky_claw.local.mo2.wrye_bash_contract import MERGER_SHA256
from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService
from tests.test_wb315_contrato_lectura import _escribir, sha
from tests.test_wb315_prevision import A, B, C, esperado
from tests.test_wb315_vigencia_lectura import _atender, _entradas, _ordenar_lectura
from tests.test_wb315_vigencia_lectura import autoridades as autoridades
from tests.test_wb315_vigencia_lectura import escenario as escenario


def _servicio(d, *, agente=False, salida=None):
    d.salida = salida or d.mo.parent / "Trabajos Ñ"
    d.salida.mkdir(exist_ok=True)
    d.backend = binding.PreparedWryeBackend(
        install_root=d.mo,
        data_root=d.mo,
        mods_dir=d.mo / "mods",
        game_path=d.juego,
        selected_profile=d.perfil,
        broker=d.broker,
        lock_manager=d.grupo.lock_manager,
        snapshot_manager=d.grupo.snapshot_manager,
        journal=d.grupo.journal,
        lectura=binding.SesionLectura(d.auxiliar, d.salida),
    )
    return WryeBashPipelineService(
        path_resolver=SimpleNamespace(get_mo2_instance_data_root=lambda: d.mo),
        stage6_options={
            "mode": "headless_experimental",
            "operator_opt_in": True,
            "profile": d.perfil,
            "agent_opt_in": agente,
        },
        headless_backend=d.backend,
        journal=d.grupo.journal,
    )


def _motor(d, caso, cmd, destino, entorno, ident):
    # Sólo sustituir la frontera Win32. El lector, el prestatario, el cotejo y el diario son reales.
    d.trabajos.append(ident)
    assert d.aprobaciones == [d.perfil]
    assert d.broker.trabajo_en_curso
    raiz = d.salida / ("wb315-" + ident)
    exe = externo.comprobar_auxiliar(raiz / "candidate/gpl/SkyClawWB315LL")
    sitio = raiz / "runs" / ident / "snapshot"
    assert cmd == [str(exe), "--run-root", str(sitio)]
    assert entorno == copia.entorno(sitio)
    assert destino == raiz / "reports" / ident
    (destino / "motor.log").touch(exist_ok=False)
    (destino / "motor.err").touch(exist_ok=False)
    assert not list((sitio / "game/Data").iterdir()) and not list((sitio / "out").iterdir())
    datos = (sitio / "bridge-request.json").read_bytes()
    req = json.loads(datos)
    assert req["run_id"] == ident and req["profile"] == d.perfil
    assert req["view_sha256"] == sha((sitio / "vista.json").read_bytes())
    assert req["manifest_sha256"] == sha((sitio / "manifest.json").read_bytes())
    assert req["output_root"] == str(sitio / "out")
    assert _entradas(d) == d.antes
    lista = externo._capturar(d.mo, d.juego, d.perfil).lista
    parche = "Bashed Patch, 0.esp"
    bruto = esperado((A, C) if caso == "semantica" else (A, B, C))
    virtual, out = sitio / "game/Data" / parche, sitio / "out" / parche
    for p in (virtual, out):
        _escribir(p, bruto)
    informe = [
        "=== Date/Time",
        "=== Active Plugins",
        *[f"* {i:02X} {n}" for i, n in enumerate(lista.activos)],
        "",
        "= Leveled Lists",
        "=== Merged Item Lists",
    ]
    _escribir(sitio / "patch-log.txt", ("\n".join(informe) + "\n").encode())
    local = sitio / "local/Skyrim Special Edition/plugins.txt"
    _escribir(local.with_suffix(".txt.bak"), local.read_bytes())
    _escribir(local, copia._lineas((*lista.plugins(False), ("*" if caso == "activo" else "") + parche)))
    audit = {"path": str(sitio / "audit.json"), "events_count": 33, "violations": []}
    _escribir(sitio / "audit.json", audit)
    _escribir(sitio / "imports.json", ["bash", "portable315.motor"])
    _escribir(
        sitio / "result.json",
        {
            "schema": 1,
            "sidecar_version": "wb315-ll-read/1",
            "success": True,
            "message": "",
            "engine": "v315",
            "run_id": ident,
            "profile": d.perfil,
            "profile_fingerprint": req["profile_fingerprint"],
            "request_sha256": sha(datos),
            "merger_sha256": MERGER_SHA256,
            "patchers": ["LeveledListsPatcher"],
            "config": {
                "ListsMerger": {
                    "remove_empty_sublists": False,
                    "sources": {f["plugin"]: sorted(f["tags"]) for f in lista.fuentes},
                }
            },
            "load_order": req["load_order"],
            "inputs_sha256": req["inputs_sha256"],
            "view_sha256": req["view_sha256"],
            "audit": audit,
            "imports_path": str(sitio / "imports.json"),
            "artifact": {
                "snapshot_path": str(virtual),
                "physical_path": str(out),
                "size": len(bruto),
                "sha256": sha(bruto),
            },
            "resources": {
                "strings/" + n: {"source": copia.RECURSOS["archive"], "sha256": h}
                for n, h in copia.RECURSOS["tables"].items()
            },
        },
    )
    if caso == "ajeno":
        _escribir(sitio / "out/extra.txt", b"otro")
    if caso == "cierre":
        raise OSError("simulación de cierre incierto")
    return {
        "run": ident,
        "inicio": "al_crear",
        "pertenencia": True,
        "raices": 1,
        "activos": int(caso == "vivo"),
        "total": 1,
        "exit_code": 0,
        "espera": True,
        "cierre_natural": True,
    }


def _iniciar(d, monkeypatch, caso="normal", *, agente=False):
    d.trabajos, d.aprobaciones, d.antes = [], [], _entradas(d)
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setattr(job, "ejecutar", lambda *args: _motor(d, caso, *args))
    return _servicio(d, agente=agente)


@pytest.mark.parametrize("caso", ["normal", "agente"])
async def test_solo_el_calculo_privado_con_doble_cotejo_da_paso_a_verificar(escenario, monkeypatch, caso):
    d = escenario
    servicio = _iniciar(d, monkeypatch, agente=caso == "agente")
    sort = await _ordenar_lectura(d)

    async def aprobar(perfil):
        assert not d.broker.trabajo_en_curso
        assert (await estado_reserva()).token is None
        assert await d.grupo.lock_manager.get_lock_info("load-order") is None
        assert d.consultas == [(False, False)] * 2
        d.aprobaciones.append(perfil)

    async with _atender(d):
        resultado = await servicio.ejecutar_fase_asistida(
            profile=d.perfil, aprobar_construccion=aprobar, from_agent=caso == "agente"
        )
        assert resultado["reason"] == "Stage6ActivacionPendiente", resultado
        assert resultado["success"] is False and resultado["build_success"] is True
        assert resultado["patch_inactive"] is True and resultado["artifact_verified"] is True
        assert resultado["confirmed_terminal"] is True and resultado["pendiente"] is True
        assert d.trabajos == [resultado["run_id"]] and len(d.consultas) >= 6
        assert all(t == (True, True) for t in d.consultas[2:])
        copia_esp = Path(resultado["artefacto"])
        assert copia_esp.is_relative_to(d.salida) and copia_esp.read_bytes() == esperado((A, B, C))
        [raiz] = d.salida.iterdir()
        informe = json.loads((raiz / "reports" / resultado["run_id"] / "report.json").read_bytes())
        assert informe["tx_loot"] == sort and informe["journal_transaction_id"] != sort
        assert informe["patch_not_activated"] is True
        filas = await d.grupo.journal.get_operations_by_transaction(informe["journal_transaction_id"])
        assert len(filas) == 2
        assert all(f.metadata["files_touched"] == [str(raiz)] for f in filas)
        assert (await estado_reserva()).token is None
        segunda = await servicio.ejecutar_fase_asistida(profile=d.perfil, fase="verificar")
        assert segunda == resultado and d.trabajos == [resultado["run_id"]]
        copia_esp.write_bytes(b"modificacion externa")
        fallo = await servicio.ejecutar_fase_asistida(profile=d.perfil, fase="verificar")
        assert not fallo.get("build_success") and not fallo.get("success")
        assert (await estado_reserva()).token is None
    assert _entradas(d) == d.antes and d.aprobaciones == [d.perfil]


@pytest.mark.parametrize("caso", ["orden", "mod", "denegado", "sin_canal", "sin_orden", "agente", "otro_perfil"])
async def test_no_escribe_ante_cambio_o_falta_de_aprobacion(escenario, monkeypatch, caso):
    d = escenario
    servicio = _iniciar(d, monkeypatch)
    if caso != "sin_orden":
        await _ordenar_lectura(d)

    async def aprobar(perfil):
        d.aprobaciones.append(perfil)
        if caso == "orden":
            await _ordenar_lectura(d)
        if caso == "mod":
            (d.mo / "profiles" / perfil / "modlist.txt").write_bytes(b"+Menor\n+Mayor\n")
        return "rechazado" if caso == "denegado" else None

    async with _atender(d):
        salida = await servicio.ejecutar_fase_asistida(
            profile="Otro" if caso == "otro_perfil" else d.perfil,
            aprobar_construccion=None if caso == "sin_canal" else aprobar,
            from_agent=caso == "agente",
        )
    assert not salida.get("build_success") and not salida["success"]
    assert d.aprobaciones == ([d.perfil] if caso in {"orden", "mod", "denegado"} else [])
    assert d.trabajos == [] and not list(d.salida.iterdir())
    assert (await estado_reserva()).token is None
    if caso != "mod":
        assert _entradas(d) == d.antes


@pytest.mark.parametrize("caso", ["semantica", "activo", "ajeno", "vivo", "cierre"])
async def test_un_esp_solo_no_acredita_la_operacion_y_se_retiene_la_reserva(escenario, monkeypatch, caso):
    d = escenario
    servicio = _iniciar(d, monkeypatch, caso)
    await _ordenar_lectura(d)

    async def aprobar(perfil):
        d.aprobaciones.append(perfil)

    async with _atender(d):
        salida = await servicio.ejecutar_fase_asistida(profile=d.perfil, aprobar_construccion=aprobar)
    assert not salida["success"] and not salida.get("build_success") and salida["rollback_forbidden"]
    assert len(d.trabajos) == 1 and (await estado_reserva()).token is not None
    assert _entradas(d) == d.antes


async def test_el_backend_no_puede_sustituir_al_canal_del_operador(escenario):
    d = escenario
    servicio = _servicio(d)
    await _ordenar_lectura(d)
    enviados = []

    class NoEsElOperador:
        async def pedir_aprobacion(self, perfil, canal):
            return None

        async def __call__(self, **kwargs):
            pytest.fail("el operador rechazó la solicitud")

    servicio._headless_backend = NoEsElOperador()

    async def no(perfil):
        enviados.append(perfil)
        return "No autoricé la operación"

    res = await servicio.ejecutar_fase_asistida(profile=d.perfil, aprobar_construccion=no)
    assert res["reason"] == "HITLApprovalDenied" and enviados == [d.perfil]


async def test_la_presentacion_de_la_pregunta_corresponde_a_esta_seleccion(escenario, monkeypatch):
    from sky_claw.app.comandos.construir_bashed_patch import texto_de_aprobacion

    d = escenario
    servicio = _iniciar(d, monkeypatch)
    await _ordenar_lectura(d)
    previo = texto_de_aprobacion(d.perfil)
    vistos = []

    async def no(perfil):
        vistos.append(texto_de_aprobacion(perfil))
        assert texto_de_aprobacion("Otro") != vistos[0]
        return "No"

    async with _atender(d):
        res = await servicio.ejecutar_fase_asistida(profile=d.perfil, aprobar_construccion=no)
    assert res["reason"] == "HITLApprovalDenied"
    [detalle] = [p.detalle for p in vistos]
    assert "salida privada" in detalle and "inactivo" in detalle and "2 mods" in detalle
    assert "antes guarda una copia" not in detalle and str(d.mo) not in detalle
    assert texto_de_aprobacion(d.perfil) == previo
    assert not d.trabajos


@pytest.mark.parametrize("caso", ["denegar", "sin_preguntar", "reusar"])
async def test_una_consulta_sin_aprobacion_o_ya_consumida_no_autoriza_despacho(escenario, monkeypatch, caso):
    d = escenario
    _iniciar(d, monkeypatch)
    await _ordenar_lectura(d)

    async def decidir(perfil):
        return "no" if caso == "denegar" else None

    async with _atender(d):
        previo = await d.backend.para_aprobacion(d.perfil)
        if caso != "sin_preguntar":
            await previo.pregunta.pedir(d.perfil, decidir)
        if caso == "reusar":
            previo.pregunta.consumir()
        with pytest.raises(ValueError):
            await previo(profile=d.perfil, fase="preparar")
    assert not d.trabajos and not list(d.salida.iterdir())


@pytest.mark.parametrize("caso", ["extra", "vigencia", "auxiliar", "orden"])
async def test_la_ultima_lectura_y_su_entorno_preceden_al_job(escenario, monkeypatch, caso):
    from sky_claw.local.mo2 import wb315_contrato_lectura as contrato

    d = escenario
    servicio = _iniciar(d, monkeypatch)
    await _ordenar_lectura(d)
    comprobar = contrato.comprobar_inicio
    ocurrio = []

    def cambiar(raiz, ident, *args, **kwargs):
        inicial = comprobar(raiz, ident, *args, **kwargs)
        ocurrio.append(ident)
        if caso == "extra":
            (raiz / "ajeno.txt").write_bytes(b"otro")
        if caso == "vigencia":
            (d.mo / "profiles" / d.perfil / "modlist.txt").write_bytes(b"+Menor\n+Mayor\n")
        if caso == "auxiliar":
            (raiz / "candidate/gpl/SkyClawWB315LL/sources/LICENSE.md").write_bytes(b"otro")
        if caso == "orden":
            (d.mo / "profiles" / d.perfil / "loadorder.txt").write_bytes(b"otro")
        return inicial

    monkeypatch.setattr(contrato, "comprobar_inicio", cambiar)

    async def si(perfil):
        d.aprobaciones.append(perfil)

    async with _atender(d):
        res = await servicio.ejecutar_fase_asistida(profile=d.perfil, aprobar_construccion=si)
    assert len(ocurrio) == 1
    assert not d.trabajos and not res["success"] and not res.get("build_success")
    assert res["rollback_forbidden"] and (await estado_reserva()).token is not None


async def test_el_panel_distingue_el_auxiliar_verificado_del_wrye_bash_clasico(escenario):
    from sky_claw.app.gui._bootloader import _publicar_lector_wb315
    from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_LECTOR_WB315, _ritual_status

    d = escenario
    servicio = _servicio(d)
    store = {}
    vista = SimpleNamespace(set=store.__setitem__)

    async def estado(servicio_actual, clasico, auxiliar=None):
        contexto = SimpleNamespace(wrye_bash_service=servicio_actual, auxiliar_lectura_wb315=auxiliar)
        await _publicar_lector_wb315(contexto, vista)
        lector = store[STORE_KEY_LECTOR_WB315]
        snap = SimpleNamespace(has_tool=lambda k: clasico and k == "wrye_bash")
        assert _ritual_status(snap, "loot", lectura=lector) == "missing"
        return _ritual_status(snap, "wrye_bash", lectura=lector)

    assert await estado(None, True, d.auxiliar) == "missing"
    assert await estado(servicio, False, d.auxiliar) == "available"
    (d.auxiliar / "sources/LICENSE.md").write_bytes(b"distinto")
    assert await estado(servicio, True, d.auxiliar) == "missing"
    assert await estado(WryeBashPipelineService(), False) == "missing"
    assert await estado(WryeBashPipelineService(), True) == "available"
    assert not d.consultas and not list(d.salida.iterdir())


async def test_el_panel_distingue_reverificacion_sin_repetir_calculo_ni_ofrecer_activacion():
    from sky_claw.app.gui.controllers.ritual_runner import run_ritual
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

    store = ReactiveStore()
    evidencia = {
        "success": False,
        "pendiente": True,
        "reason": "Stage6ActivacionPendiente",
        "stage6_mode": "headless_experimental",
        "build_success": True,
        "artifact_verified": True,
        "patch_inactive": True,
        "terminal_state": "confirmed",
        "confirmed_terminal": True,
        "rollback_forbidden": False,
        "terminality_unknown": False,
        "message": "Parche construido y verificado. Permanece inactivo.",
    }

    async def aviso(fase, **cambios):
        datos = evidencia | cambios

        async def despachar(nombre, payload):
            assert payload == {"fase": fase}
            return datos.copy()

        salida = await run_ritual(
            "wrye_bash", supervisor=SimpleNamespace(dispatch_tool=despachar), store=store, payload={"fase": fase}
        )
        assert salida == datos
        return store.get("ritual_feedback")

    original = {"text": evidencia["message"], "type": "warning"}
    assert await aviso("preparar") == original
    verificar = await aviso("verificar")
    assert verificar["type"] == "warning" and "verificado e inactivo" in verificar["text"].lower()
    assert "sin volver a construir" in verificar["text"].lower() and "activación" in verificar["text"].lower()
    for cambio in (
        {"artifact_verified": False},
        {"patch_inactive": False},
        {"terminal_state": "unknown"},
        {"confirmed_terminal": False},
        {"rollback_forbidden": True},
        {"terminality_unknown": True},
        {"build_success": False},
        {"reason": "EtapaAsistida"},
        {"stage6_mode": "assisted"},
    ):
        assert (await aviso("verificar", **cambio))["text"] != verificar["text"]


async def test_dos_pestanas_no_pueden_verificar_el_parche_de_la_otra(escenario, monkeypatch):
    from sky_claw.app.gui.controllers import ritual_runner as ritual
    from sky_claw.app.gui.state.reactive_store import ReactiveStore
    from sky_claw.app.orchestrator.tool_strategies.generate_bashed_patch import GenerateBashedPatchStrategy

    d = escenario
    servicio = _iniciar(d, monkeypatch)
    store = ReactiveStore()
    await _ordenar_lectura(d)

    async def aprobar(perfil):
        d.aprobaciones.append(perfil)

    async def pipeline(**kwargs):
        return await servicio.ejecutar_fase_asistida(profile=d.perfil, **kwargs)

    async def despachar(nombre, payload):
        assert nombre == "generate_bashed_patch" and payload == {"fase": "verificar"}
        return await GenerateBashedPatchStrategy(pipeline).execute(payload)

    async def verificar(tab):
        accion = ritual.resolve_ritual_resume_action(store, tab)
        assert accion and accion["tool_key"] == "wrye_bash"
        return await ritual.run_ritual(
            "wrye_bash",
            supervisor=SimpleNamespace(dispatch_tool=despachar),
            store=store,
            payload=accion["payload"],
            tab_id=tab,
        )

    async with _atender(d):
        parches = []
        for tab in ("uno", "dos"):
            d.aprobaciones.clear()
            resultado = await pipeline(aprobar_construccion=aprobar)
            assert resultado["build_success"] and resultado["patch_inactive"], resultado
            parches.append(resultado)
            ritual.publicar_resultado_de_ritual(store, tool_key="wrye_bash", resultado=resultado, tab_id=tab)
        a, b = parches
        assert a["run_id"] != b["run_id"] and a["artefacto"] != b["artefacto"]
        Path(a["artefacto"]).write_bytes(b"modificacion ajena")
        rechazo = await verificar("uno")
        assert rechazo and not rechazo.get("build_success") and not rechazo.get("artifact_verified"), rechazo
        assert not rechazo.get("success") and b["run_id"] not in str(rechazo)
        assert rechazo["reason"] == "Stage6ConstruccionSustituida" and rechazo["terminal_state"] == "not_started"
        segunda = await verificar("dos")
        assert segunda == b and segunda["patch_inactive"]
        assert d.trabajos == [a["run_id"], b["run_id"]]
        assert (await estado_reserva()).token is None
    assert _entradas(d) == d.antes


@pytest.mark.parametrize("respuesta", ["distinta", "sin_id", "excepcion"])
async def test_el_panel_descarta_una_respuesta_ajena_y_libera_el_contexto(respuesta):
    from sky_claw.app.gui.controllers import ritual_runner as ritual
    from sky_claw.app.gui.state.reactive_store import ReactiveStore
    from sky_claw.local.mo2.wb315_calculo_lectura import verificacion_solicitada

    store = ReactiveStore()
    vistos = []

    async def despachar(nombre, payload):
        vistos.append((nombre, payload, verificacion_solicitada.get()))
        if respuesta == "excepcion":
            raise ValueError("error simulado")
        salida = {"success": False, "pendiente": True, "build_success": True, "artifact_verified": True}
        if respuesta == "distinta":
            salida["run_id"] = "otro"
        return salida

    payload = {"fase": "verificar", "run_id_esperado": "propio"}
    resultado = await ritual.run_ritual(
        "wrye_bash", supervisor=SimpleNamespace(dispatch_tool=despachar), store=store, payload=payload, tab_id="uno"
    )
    assert vistos == [("generate_bashed_patch", {"fase": "verificar"}, "propio")]
    assert verificacion_solicitada.get() is None and payload["run_id_esperado"] == "propio"
    if respuesta == "excepcion":
        assert resultado is None
    else:
        assert resultado["reason"] == "Stage6VerificacionAjena" and not resultado["success"]
    assert store.get(ritual.STORE_KEY_RITUAL_FEEDBACK)["type"] == "negative"
    assert ritual.resolve_ritual_resume_action(store, "uno") is None


@pytest.mark.parametrize("agente", [False, True])
@pytest.mark.parametrize("paso", ["_materializar", "_mantener_lectura", "_exigir_inicio", "entorno"])
async def test_fallo_de_preparacion_sin_job_permite_reintentar(escenario, monkeypatch, agente, paso, caplog):
    d = escenario
    servicio = _iniciar(d, monkeypatch, agente=agente)
    await _ordenar_lectura(d)

    modulo = copia if paso == "entorno" else binding.calculo
    original = getattr(modulo, paso)

    def fallar(*args):
        monkeypatch.setattr(modulo, paso, original)
        raise OSError(errno.ENOSPC, "dato privado", "ruta-privada")

    async def aprobar(perfil):
        d.aprobaciones.append(perfil)

    async def construir():
        return await servicio.ejecutar_fase_asistida(profile=d.perfil, aprobar_construccion=aprobar, from_agent=agente)

    async with _atender(d):
        monkeypatch.setattr(modulo, paso, fallar)
        caplog.set_level("INFO", logger="sky_claw.local.tools.wrye_bash_service")
        rechazo = await construir()
        (registro,) = [r for r in caplog.records if getattr(r, "pipeline_stage", None) == 6]
        (tx,) = [t for t in await d.grupo.journal.list_recent_transactions() if t.description == "wb315-native-stage6"]
        assert registro.tx_id == tx.transaction_id
        assert registro.resultado_asistido["causa"] == "OSError:ENOSPC"
        assert "ruta-privada" not in str(vars(registro)) and "dato privado" not in str(vars(registro))
        assert "causa" not in rechazo and "tx_id" not in rechazo
        caplog.clear()
        assert not rechazo["success"] and not d.trabajos and _entradas(d) == d.antes
        assert (await estado_reserva()).token is None
        assert rechazo["terminal_state"] == "not_started" and rechazo["terminality_unknown"] is False
        assert rechazo["rollback_forbidden"] is True
        assert d.aprobaciones == [d.perfil]
        d.aprobaciones.clear()
        assert (await construir())["build_success"] is True
        (nuevo,) = [r for r in caplog.records if getattr(r, "pipeline_stage", None) == 6]
        assert "causa" not in nuevo.resultado_asistido and nuevo.tx_id != tx.transaction_id
        assert d.aprobaciones == [d.perfil]


async def test_copia_parcial_sin_job_no_acredita_cierre(escenario, monkeypatch):
    d = escenario
    servicio = _iniciar(d, monkeypatch)
    await _ordenar_lectura(d)

    def interrumpir(trabajo, muestra):
        trabajo.revision.raiz.mkdir()
        (trabajo.revision.raiz / "parcial").touch()
        raise OSError("copia incompleta")

    async def aprobar(perfil):
        d.aprobaciones.append(perfil)

    monkeypatch.setattr(binding.calculo, "_materializar", interrumpir)
    async with _atender(d):
        rechazo = await servicio.ejecutar_fase_asistida(profile=d.perfil, aprobar_construccion=aprobar)
    assert not rechazo["success"] and not d.trabajos and _entradas(d) == d.antes
    assert rechazo["rollback_forbidden"] and (await estado_reserva()).token is not None
