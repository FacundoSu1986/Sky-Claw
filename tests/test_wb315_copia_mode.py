"""El Sky-Claw que preparó una copia, cuando el asistente de otro Sky-Claw le pide abrirla.

En las pruebas de punta a punta corre el programa real en otro proceso. Sólo se reemplazan las huellas de los archivos
de prueba, la lectura del PE de LOOT y la ventana. El ejecutable congelado, el cierre del primer Sky-Claw y el relevo
de los puertos se acreditan en Windows.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import sysconfig
import time
from pathlib import Path

import pytest

from sky_claw import __main__ as app
from sky_claw.app.db.load_order_coordination import LoadOrderCoordination, estado_reserva
from sky_claw.app.modes import wb315_copia_mode as modo
from sky_claw.local.local_config import persistir_campo
from sky_claw.local.mo2 import wb315_apertura as apertura
from sky_claw.local.mo2 import wb315_copia, wb315_externo
from sky_claw.local.mo2 import wb315_inicio as inicio
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock
from sky_claw.local.mo2.wb315_taller import Avance
from sky_claw.local.tools import etapa6_testigos as store
from tests.test_wb315_activacion_transaccion import _prever
from tests.test_wb315_activacion_transaccion import calculada as calculada
from tests.test_wb315_asistente import entorno as entorno
from tests.test_wb315_inicio import ingreso as ingreso

# En Windows el python.exe del venv puede ser un lanzador que deja el trabajo
# a otro PID. Como el ejecutable congelado, el hijo de prueba debe ser el proceso
# que atiende el panel. Capturamos ambos datos antes de que la fixture cambie sys.executable.
_PYTHON = sys._base_executable if sys.platform == "win32" else sys.executable
_PAQUETES = sysconfig.get_path("purelib")
_REPO = Path(__file__).resolve().parents[1]
_HIJO = """
import json, os, pathlib, sys, time

datos = json.loads(sys.argv[1])
sys.path[:0] = [datos["repo"], datos["paquetes"]]
from sky_claw import __main__ as app
from sky_claw.app.modes import gui_mode
from sky_claw.config import SystemPaths
from sky_claw.local.mo2 import wb315_copia, wb315_externo, wb315_inicio
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock

sys.executable = datos["programa"]
vista_stock.ORIGINALES.update(datos["originales"])
wb315_copia.RECURSOS["sha256"] = datos["bsa"]
wb315_externo._CANTIDAD = datos["cantidad"]
wb315_externo._ADMITIDOS = tuple(tuple(par) for par in datos["admitidos"])
wb315_inicio.read_loot_binary_version = lambda _ruta: "0.29.2"


def ventana(args):
    visto = {"pid": os.getpid(), "args": {k: str(v) for k, v in vars(args).items()}}
    visto["estado"] = str(SystemPaths.runtime_state_dir())
    parcial = pathlib.Path("parcial.json")
    parcial.write_text(json.dumps(visto), encoding="utf8")
    os.replace(parcial, "ventana.json")
    time.sleep(60)


gui_mode.run_gui_mode = ventana
app.main(sys.argv[2:])
"""


@pytest.fixture
def copia(entorno, tmp_path, monkeypatch):
    """La copia preparada por el asistente. ``abrir`` lanza el programa real y ``control`` es su carpeta privada."""
    entorno.preparar()
    e = entorno
    e.control = e.raiz / "WB315/control"
    e.preparada = inicio.preparada(str(e.raiz))
    hijo = tmp_path / "hijo.py"
    hijo.write_text(_HIJO, encoding="utf8")
    lanzar = apertura.sesion.lanzar_desacoplado
    e.procesos = []

    def lanzar_real(comando, **opciones):
        datos = {
            "repo": str(_REPO),
            "paquetes": _PAQUETES,
            "programa": comando[0],
            "originales": vista_stock.ORIGINALES,
            "bsa": wb315_copia.RECURSOS["sha256"],
            "cantidad": wb315_externo._CANTIDAD,
            "admitidos": wb315_externo._ADMITIDOS,
        }
        e.procesos.append(lanzar([_PYTHON, "-I", "-B", str(hijo), json.dumps(datos), *comando[1:]], **opciones))
        return e.procesos[-1]

    monkeypatch.setattr(apertura.sesion, "lanzar_desacoplado", lanzar_real)
    monkeypatch.setattr(apertura, "_PULSO", 0.02)
    e.abrir = lambda: apertura.abrir_panel(str(e.raiz), str(e.trabajo), Avance())
    yield e
    for proceso in e.procesos:
        proceso.kill()
        proceso.wait(timeout=10)


def _pedido(raiz: Path, accion: str = "panel", **opciones) -> inicio.Lanzamiento:
    """Lo mismo que envía el asistente."""
    archivo = raiz / "WB315/control/temp/asistente-1.json"
    return inicio.delegar(inicio.preparada(str(raiz)), accion, archivo, **opciones)


def _entrar(monkeypatch, pedido: inicio.Lanzamiento) -> Path:
    """Este proceso pasa a ser el que lanzó el asistente. Devuelve dónde contesta."""
    for clave, valor in pedido.entorno.items():
        monkeypatch.setenv(clave, valor)
    monkeypatch.chdir(pedido.directorio)
    monkeypatch.setattr(sys, "executable", pedido.comando[0])
    return Path(pedido.comando[pedido.comando.index("--wb315-resultado") + 1])


def _correr(pedido: inicio.Lanzamiento) -> list[str] | None:
    return modo.run_copia(app._parse_args(list(pedido.comando[1:])))


def test_el_asistente_abre_el_panel_y_el_mismo_proceso_sigue_como_la_sesion_privada(copia, monkeypatch):
    e = copia
    monkeypatch.setenv("NEXUS_API_KEY", "no propagar")
    proceso = e.abrir()
    limite = time.monotonic() + 30
    while not (visto := e.control / "ventana.json").exists():
        assert proceso.poll() is None and time.monotonic() < limite
        time.sleep(0.02)
    datos = json.loads(visto.read_text(encoding="utf8"))
    p = e.preparada
    panel = inicio.abrir(inicio.Solicitud(str(e.raiz), p.perfil, str(p.programa), p.auxiliar), "panel")
    esperado = {k: str(v) for k, v in vars(app._parse_args(list(panel.comando[1:]))).items()}
    recibido = datos["args"]
    # Los valores por defecto salen de la configuración de cada proceso. Lo demás lo decide la copia comprobada.
    for clave in ("mode", "mo2_root", "profile", "skyrim_path", "db_path", "staging_dir", "install_dir", "loot_exe"):
        assert recibido[clave] == esperado[clave]
    assert recibido["wb315_lectura"] == esperado["wb315_lectura"]
    assert recibido["wait_pid"] == str(os.getpid()) and datos["pid"] == proceso.pid
    assert Path(datos["estado"]) == e.control / "home/.sky_claw/state"


def test_si_la_copia_ya_no_sirve_el_asistente_muestra_el_motivo(copia):
    e = copia
    ajustes = e.raiz / "MO2/profiles" / e.perfil / "settings.ini"
    ajustes.write_bytes(ajustes.read_bytes().replace(b"LocalSettings=true", b"LocalSettings=false"))
    with pytest.raises(apertura.NoAbreError, match="El perfil de la copia necesita sus propios INI") as falla:
        e.abrir()
    assert falla.value.reconciliable is False
    assert e.procesos[0].poll() == 1 and not (e.control / "ventana.json").exists()


def test_al_abrir_se_repone_la_configuracion_que_acredita_el_comprobante(copia, monkeypatch):
    """Instalar una herramienta desde el Panel de la copia la cambia. Eso no puede dejar la copia sin abrir."""
    config, comprobante = copia.control / "home/.sky_claw/config.toml", copia.raiz / "WB315/sesion.json"
    original, acreditado = config.read_bytes(), comprobante.read_bytes()
    pedido = _pedido(copia.raiz)
    archivo = _entrar(monkeypatch, pedido)
    persistir_campo(config, "pandora_exe", str(copia.raiz / "Pandora.exe"))
    cambiada = config.read_bytes()
    assert cambiada != original
    assert _correr(pedido)[:2] == ["--mode", "gui"] and json.loads(archivo.read_bytes())["success"] is True
    assert config.read_bytes() == original and comprobante.read_bytes() == acreditado
    assert config.with_name("config.anterior.toml").read_bytes() == cambiada, "Lo cambiado no se pierde"


def test_reponer_la_configuracion_no_tapa_otro_cambio(copia, monkeypatch):
    pedido = _pedido(copia.raiz)
    archivo = _entrar(monkeypatch, pedido)
    persistir_campo(copia.control / "home/.sky_claw/config.toml", "pandora_exe", str(copia.raiz / "Pandora.exe"))
    (copia.raiz / "MO2/plugins/skyclaw_bridge/bridge_config.json").write_text("{}")
    with pytest.raises(SystemExit):
        _correr(pedido)
    respuesta = json.loads(archivo.read_bytes())
    assert respuesta["success"] is False and "puente" in respuesta["message"]


@pytest.mark.parametrize("caso", ["HOME", "SKYCLAW_ISOLATED", "PYTHON_KEYRING_BACKEND", "carpeta"])
def test_sin_su_entorno_privado_no_abre_nada(copia, monkeypatch, caso):
    pedido = _pedido(copia.raiz)
    archivo = _entrar(monkeypatch, pedido)
    if caso == "carpeta":
        monkeypatch.chdir(copia.raiz)
    else:
        monkeypatch.delenv(caso)
    with pytest.raises(SystemExit) as salida:
        _correr(pedido)
    assert salida.value.code == 1
    respuesta = json.loads(archivo.read_bytes())
    assert respuesta["success"] is False and "asistente" in respuesta["message"]


@pytest.mark.parametrize("caso", ["accion", "sin accion", "sin lectura", "sin respuesta", "respuesta ajena"])
def test_un_pedido_incompleto_no_escribe_nada(copia, tmp_path, monkeypatch, caso):
    pedido = _pedido(copia.raiz)
    archivo = _entrar(monkeypatch, pedido)
    args = app._parse_args(list(pedido.comando[1:]))
    if caso == "accion":
        args.command = "mo2"
    elif caso == "sin accion":
        args.command = None
    elif caso == "sin lectura":
        args.wb315_lectura = None
    elif caso == "sin respuesta":
        args.wb315_resultado = None
    else:
        args.wb315_resultado = archivo = tmp_path / "ajeno.json"
    with pytest.raises(ValueError):
        modo.run_copia(args)
    assert not archivo.exists()


def test_el_pedido_y_la_respuesta_son_un_contrato_entre_versiones(copia, monkeypatch):
    """Lo atiende el Sky-Claw que preparó la copia, que puede ser anterior. Cambiarlo deja sin abrir a esas copias."""
    raiz, p = copia.raiz, copia.preparada
    pedido = _pedido(raiz, wait_pid=77)
    control = raiz / "WB315/control"
    assert list(pedido.comando[1:]) == [
        *("--mode", "wb315-copia", "panel"),
        *("--mo2-root", str(raiz / "MO2")),
        *("--profile", p.perfil),
        *("--wb315-lectura", p.auxiliar, str(raiz / "WB315/salida")),
        *("--wb315-resultado", str(control / "temp/asistente-1.json")),
        *("--wait-pid", "77"),
    ]
    assert pedido.directorio == control
    propias = {k: v for k, v in pedido.entorno.items() if k not in inicio.sesion._VARS_SISTEMA and k != "PATH"}
    casa = control / "home"
    ident = inicio.vfs_instance_id(raiz / "MO2")
    assert propias == {
        "HOME": str(casa),
        "USERPROFILE": str(casa),
        "HOMEDRIVE": casa.drive,
        "HOMEPATH": str(casa)[len(casa.drive) :],
        "APPDATA": str(control / "roaming"),
        "LOCALAPPDATA": str(control / "local"),
        "TEMP": str(control / "temp"),
        "TMP": str(control / "temp"),
        "TMPDIR": str(control / "temp"),
        "XDG_CACHE_HOME": str(control / "cache"),
        "XDG_CONFIG_HOME": str(casa),
        "XDG_DATA_HOME": str(casa),
        "SKYCLAW_ISOLATED": "1",
        "SKYCLAW_ISOLATED_MACHINE_ID": ident,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
        "MO2_PATH": str(raiz / "MO2"),
        "MO2_MODS_PATH": str(raiz / "MO2/mods"),
        "SKYRIM_PATH": str(raiz / "Skyrim SE"),
        "LOOT_EXE": str(raiz / "LOOT/LOOT.exe"),
    }
    archivo = _entrar(monkeypatch, pedido)
    comando = _correr(pedido)
    assert comando[:2] == ["--mode", "gui"] and comando[-2:] == ["--wait-pid", "77"]
    assert json.loads(archivo.read_bytes()) == {"version": 1, "success": True, "message": "", "reconciliable": False}


async def test_una_activacion_pendiente_se_completa_y_recien_entonces_abre(calculada, monkeypatch):
    d = calculada
    ficha = await _prever(d)
    with monkeypatch.context() as m:
        m.setattr(store.AlmacenJSON, "confirmar_wb315", lambda *a: False)
        r = await d.activacion.responder(ficha, d.persona, True)
    assert r["recuperacion_pendiente"]
    pendiente = d.a.pendiente_wb315(d.clave)
    pedidos = {accion: _pedido(d.raiz, accion) for accion in ("panel", "reconciliar")}
    archivo = _entrar(monkeypatch, pedidos["panel"])

    async def pedir(accion):
        try:
            comando = await asyncio.to_thread(_correr, pedidos[accion])
        except SystemExit as salida:
            comando = salida.code
        return comando, json.loads(archivo.read_bytes())

    codigo, respuesta = await pedir("panel")
    assert codigo == 1 and (respuesta["success"], respuesta["reconciliable"]) == (False, True)
    assert d.a.pendiente_wb315(d.clave) == pendiente, "Abrir no completa nada por su cuenta"
    persistir_campo(d.raiz / "WB315/control/home/.sky_claw/config.toml", "tema_gui", "hielo_fuego")
    comando, respuesta = await pedir("reconciliar")
    assert comando is None and respuesta["success"] is True
    assert d.a.leer_recibo(d.clave).wb315 == pendiente
    comando, respuesta = await pedir("panel")
    assert comando[:2] == ["--mode", "gui"] and respuesta["success"] is True


async def test_una_reserva_en_uso_se_explica_y_no_se_retira(calculada, monkeypatch):
    """Es de otro intento que sigue trabajando o de un corte de luz. Desde acá no hay forma de distinguirlos."""
    d = calculada
    ficha = await _prever(d)
    with monkeypatch.context() as m:
        m.setattr(store.AlmacenJSON, "confirmar_wb315", lambda *a: False)
        await d.activacion.responder(ficha, d.persona, True)
    pendiente = d.a.pendiente_wb315(d.clave)
    estado = d.raiz / "WB315/control/home/.sky_claw/state"
    async with LoadOrderCoordination(estado) as coordinacion:
        await coordinacion._reservar("wb315-lectura", "de-otro-intento")
    pedido = _pedido(d.raiz, "reconciliar")
    archivo = _entrar(monkeypatch, pedido)
    with pytest.raises(SystemExit):
        await asyncio.to_thread(_correr, pedido)
    respuesta = json.loads(archivo.read_bytes())
    assert respuesta["success"] is False
    assert "Esperá unos minutos" in respuesta["message"] and "usá otra" in respuesta["message"]
    assert (await estado_reserva(state_root=estado)).token == "de-otro-intento"
    assert d.a.pendiente_wb315(d.clave) == pendiente


async def test_una_activacion_alterada_no_se_ofrece_completar(calculada, monkeypatch):
    d = calculada
    ficha = await _prever(d)
    with monkeypatch.context() as m:
        m.setattr(store.AlmacenJSON, "confirmar_wb315", lambda *a: False)
        await d.activacion.responder(ficha, d.persona, True)
    d.qt.destino.write_bytes(b"otro")
    pedido = _pedido(d.raiz)
    archivo = _entrar(monkeypatch, pedido)
    with pytest.raises(SystemExit):
        await asyncio.to_thread(_correr, pedido)
    respuesta = json.loads(archivo.read_bytes())
    assert (respuesta["success"], respuesta["reconciliable"]) == (False, False) and respuesta["message"]
