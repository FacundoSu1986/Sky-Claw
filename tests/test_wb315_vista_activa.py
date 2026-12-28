"""Consulta de sólo lectura por el canal de MO2 original. No cierra Qt ni lanza un worker."""

from __future__ import annotations

import ast
import json
import pathlib
import queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ID = "a39e9d761c2c49c286afa2a343e8968b"
PERFIL = "Prueba Ñ"
RUTAS = ["Datos.ini", "Datos.esp", "Inactivo.esp", "Idioma.bsa", "Strings/Datos_english.strings"]


def escenario(raiz):
    mo = raiz / "MO2"
    juego = raiz / "Juego"
    archivos = {n.lower(): str(mo / "mods/Correcto" / n) for n in RUTAS}
    orden = {"datos.esp": 0, "inactivo.esp": -1}
    organizador = simular(mo, juego, PERFIL, archivos, orden)
    return mo, juego, organizador, {"perfil": PERFIL, "archivos": archivos, "orden": orden}


def simular(mo, juego, perfil, archivos, orden):
    lista = SimpleNamespace(pluginNames=lambda: list(orden), loadOrder=orden.__getitem__)
    return SimpleNamespace(
        resolvePath=lambda r: archivos[r.lower()],
        profileName=lambda: perfil,
        profilePath=lambda: (mo / "profiles" / perfil).as_posix(),
        profile=lambda: SimpleNamespace(localSettingsEnabled=lambda: True),
        modsPath=lambda: (mo / "mods").as_posix(),
        overwritePath=lambda: (mo / "overwrite").as_posix(),
        managedGame=lambda: SimpleNamespace(gameDirectory=lambda: SimpleNamespace(absolutePath=juego.as_posix)),
        pluginList=lambda: lista,
    )


def test_solo_responde_con_la_huella_en_el_hilo_de_qt(tmp_path):
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa as viva

    mo, juego, org, vista = escenario(tmp_path)
    solicitud = viva.consulta(ID, PERFIL, RUTAS)
    assert set(solicitud) == {"protocol_version", "type", "wb315"}
    assert solicitud["type"] == "health" and solicitud["protocol_version"] == 1
    assert set(solicitud["wb315"]) == {"id", "perfil", "rutas"}
    salida = viva.responder(solicitud, mo, org)
    assert salida == {
        "protocol_version": 1,
        "type": "event",
        "event": "bridge_health",
        "wb315": {"id": ID, "huella": viva.huella(mo, juego, vista)},
    }
    assert all(nombre not in json.dumps(salida, ensure_ascii=False) for nombre in (str(mo), PERFIL, *RUTAS))
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize(
    "caso",
    [
        "inactivo",
        "activo",
        "orden",
        "ganador",
        "juego",
        "instancia",
        "mods",
        "overwrite",
        "perfil",
        "nombre",
        "settings",
        "sin_juego",
        "sin_ganador",
        "relativo",
        "salida",
        "orden_bool",
        "duplicado",
    ],
)
def test_no_acredita_otra_vista_ni_un_estado_incompleto(tmp_path, caso):
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa as viva

    mo, juego, org, vista = escenario(tmp_path)
    esperado = viva.huella(mo, juego, vista)
    if caso == "inactivo":
        vista["orden"]["inactivo.esp"] = 1
    if caso == "activo":
        vista["orden"]["datos.esp"] = -1
    if caso == "orden":
        vista["orden"]["otro.esp"] = 1
    if caso == "ganador":
        vista["archivos"]["datos.esp"] = str(mo / "mods/Incorrecto/Datos.esp")
    if caso == "juego":
        org.managedGame = lambda: SimpleNamespace(gameDirectory=lambda: SimpleNamespace(absolutePath=mo.as_posix))
    if caso == "instancia":
        mo = tmp_path / "Otro"
    if caso == "mods":
        org.modsPath = lambda: str(mo / "mods-equivocados")
    if caso == "overwrite":
        org.overwritePath = lambda: str(mo / "otro")
    if caso == "perfil":
        org.profilePath = lambda: str(mo / "profiles/Otro")
    if caso == "nombre":
        org.profileName = lambda: "Perfil no seleccionado"
    if caso == "settings":
        org.profile = lambda: SimpleNamespace(localSettingsEnabled=lambda: False)
    if caso == "sin_juego":
        org.managedGame = lambda: None
    if caso == "sin_ganador":
        org.resolvePath = lambda r: ""
    if caso == "relativo":
        org.resolvePath = lambda r: r
    if caso == "salida":
        org.resolvePath = lambda r: str(mo / "mods" / ".." / r)
    if caso == "orden_bool":
        vista["orden"]["datos.esp"] = False
    if caso == "duplicado":
        vista["orden"]["Datos.esp"] = 1
    evento = viva.responder(viva.consulta(ID, PERFIL, RUTAS), mo, org)
    assert evento["wb315"]["huella"] != esperado
    assert "Incorrecto" not in json.dumps(evento)


@pytest.mark.parametrize(
    "rutas",
    [
        [],
        [r"..\no.esp"],
        ["../no.esp"],
        ["carpeta/mod.esm"],
        ["x.exe"],
        ["x.py"],
        ["x.esp", "X.esp"],
        ["Strings/no.ini"],
        ["n.strings"],
        ["Strings/d/text.strings"],
        ["Loot.dat"],
        ["X.ghost"],
        [123],
        ["A/../../x.esp"],
        ["*.esp"],
        ["nul.esm"],
        ["A.esp "],
        ["a" * 237 + ".esp"],
        [f"{i}.esp" for i in range(2049)],
    ],
)
def test_no_consulta_nombres_fuera_del_contrato(tmp_path, rutas):
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa as viva

    org = Mock()
    with pytest.raises(ValueError):
        viva.consulta(ID, PERFIL, rutas)
    invalida = {"protocol_version": 1, "type": "health", "wb315": {"id": ID, "perfil": PERFIL, "rutas": rutas}}
    assert viva.responder(invalida, tmp_path, org)["wb315"]["huella"] is None
    assert org.mock_calls == []


@pytest.mark.parametrize("caso", ["campo", "extra", "numero", "clave", "sin_datos", "perfil", "id", "version", "tipo"])
def test_rechaza_mensaje_ambiguo_sin_consultar_organizador(tmp_path, caso):
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa as viva

    solicitud = viva.consulta(ID, PERFIL, RUTAS)
    if caso == "campo":
        solicitud["ruta"] = str(tmp_path)
    if caso == "extra":
        solicitud["wb315"]["otro"] = []
    if caso == "numero":
        solicitud["protocol_version"] = True
    if caso == "clave":
        solicitud["wb315"].pop("rutas")
    if caso == "sin_datos":
        solicitud["wb315"] = 23
    if caso == "perfil":
        solicitud["wb315"]["perfil"] = "Prueba//"
    if caso == "id":
        solicitud["wb315"]["id"] = "sin identificador"
    if caso == "version":
        solicitud["protocol_version"] = 3
    if caso == "tipo":
        solicitud["type"] = "otro"
    org = Mock()
    assert viva.responder(solicitud, tmp_path, org)["wb315"]["huella"] is None
    assert not org.mock_calls


def test_pagina_completa_no_se_trunca_y_rechaza_cambio_de_perfil_entre_lotes(tmp_path):
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa as viva

    mo, juego, org, vista = escenario(tmp_path)
    nombres = [f"Strings/Texto{i}.strings" for i in range(2046)] + ["Datos.esp", "Inactivo.esp"]
    vista["archivos"].update({n.lower(): str(mo / "mods/Correcto" / n) for n in nombres})
    elegidos = {n.lower(): vista["archivos"][n.lower()] for n in nombres}
    solicitud = viva.consulta(ID, PERFIL, nombres)
    d = viva.responder(solicitud, mo, org)
    assert d["wb315"]["huella"] == viva.huella(mo, juego, {**vista, "archivos": elegidos})
    org.profileName = Mock(side_effect=[PERFIL, PERFIL, "Otro"] + [PERFIL] * 10)
    assert viva.responder(solicitud, mo, org)["wb315"]["huella"] is None
    assert org.profileName.call_count >= 3


def consultar_en_qt(mo, org, solicitud, estado="listo"):
    """Invocar el consumidor real sin cargar Qt, iniciar un cliente ni montar una instancia."""
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import activar_wb315, runtime, vista_activa

    archivo = pathlib.Path(runtime.__file__).with_name("plugin.py")
    clase = next(
        n
        for n in ast.parse(archivo.read_text("utf8")).body
        if isinstance(n, ast.ClassDef) and n.name == "SkyClawBridgePlugin"
    )
    leer = next(f for f in clase.body if isinstance(f, ast.FunctionDef) and f.name == "_drain_commands")
    contexto = {
        "__file__": str(mo / "plugins/skyclaw_bridge/plugin.py"),
        "pathlib": pathlib,
        "queue": queue,
        "vista_activa": vista_activa,
        "activar_wb315": activar_wb315,
        "HandleAssignLauncher": runtime.HandleAssignLauncher,
        "PROTOCOL_VERSION": runtime.PROTOCOL_VERSION,
        "BridgeCommandError": runtime.BridgeCommandError,
        "verify_mo2_breakaway_allowed": Mock(side_effect=AssertionError("No se debe lanzar nada")),
        "BridgeLaunchController": Mock(side_effect=AssertionError("La lectura no requiere crear un controlador")),
    }
    exec(compile(ast.Module(body=[leer], type_ignores=[]), str(archivo), "exec"), contexto)
    hilo = SimpleNamespace(
        _commands=queue.Queue(),
        _outgoing=queue.Queue(),
        _salida=None if estado != "copia" else object(),
        _salir_si_inactivo=Mock(),
        _saliendo=False,
        _shutdown_thread=None if estado != "cierre" else object(),
        _native_launcher=runtime.HandleAssignLauncher() if estado != "otro" else object(),
        _startup_gate=SimpleNamespace(is_ready=estado != "inicio", require_ready=Mock()),
        _organizer=org,
        _controller=None if "wb315" in solicitud else Mock(),
        _bridge_config=(None, None, None, None),
    )
    hilo._commands.put({**solicitud, "_jobs_root": str(mo / "jobs")})
    contexto["_drain_commands"](hilo)
    if hilo._controller is not None:
        assert not hilo._controller.mock_calls
    assert hilo._commands.empty() and hilo._outgoing.qsize() == 1
    return hilo._outgoing.get_nowait()


@pytest.mark.parametrize("estado", ["listo", "inicio", "otro", "copia", "cierre"])
def test_canal_de_lectura_solo_en_instancia_original_lista_sin_salida(tmp_path, estado):
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa as viva

    mo, juego, org, vista = escenario(tmp_path)
    solicitud = viva.consulta(ID, PERFIL, RUTAS)
    if estado != "listo":
        org = Mock()
    respuesta = consultar_en_qt(mo, org, solicitud, estado)
    assert respuesta["wb315"] == {"id": ID, "huella": viva.huella(mo, juego, vista) if estado == "listo" else None}
    if estado != "listo":
        assert not org.mock_calls


def test_health_ordinario_conserva_su_evento_sin_consultar_rutas(tmp_path):
    org = Mock()
    respuesta = consultar_en_qt(tmp_path, org, {"protocol_version": 1, "type": "health"})
    assert respuesta == {"protocol_version": 1, "type": "event", "event": "bridge_health"}
    assert not org.mock_calls
