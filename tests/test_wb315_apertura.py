"""Abrir una copia preparada con el programa que la preparó.

El «Sky-Claw de la copia» es un doble que corre en otro proceso. El ejecutable real, el cierre de este Sky-Claw y el
relevo de los puertos sólo se acreditan en Windows.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from sky_claw.local.mo2 import wb315_apertura as apertura
from sky_claw.local.mo2 import wb315_asistente as asistente
from sky_claw.local.mo2 import wb315_inicio as inicio
from sky_claw.local.mo2.wb315_taller import Avance, CanceladoError, PasoError
from tests.test_wb315_asistente import _al_ver
from tests.test_wb315_asistente import entorno as entorno
from tests.test_wb315_inicio import ingreso as ingreso

#: Deja lo que recibió en su propia carpeta privada y contesta como le indique «modo».
_PROGRAMA = """
import json, os, pathlib, sys, time

args = sys.argv[1:]
control = pathlib.Path.cwd()
(control / "recibido.json").write_text(json.dumps({"args": args, "env": dict(os.environ)}))
modo = (control / "modo.txt").read_text()
if modo == "muere":
    sys.exit(3)
if modo == "cuelga":
    time.sleep(60)
salida = pathlib.Path(args[args.index("--wb315-resultado") + 1])
datos = {"version": 1, "success": modo == "abre", "message": "" if modo == "abre" else "Falta algo.",
         "reconciliable": modo == "pendiente"}
datos.update({"otra version": {"version": 2}, "de mas": {"extra": 1}, "tipos": {"success": 1}}.get(modo, {}))
parcial = salida.with_suffix(".parcial")
parcial.write_text("{" if modo == "cortado" else json.dumps(datos))
os.replace(parcial, salida)
if modo == "abre" and args[2] == "panel":
    time.sleep(60)
"""


@pytest.fixture
def lista(entorno, tmp_path, monkeypatch):
    """La copia ya preparada y un doble del Sky-Claw que la preparó."""
    entorno.preparar()
    doble = tmp_path / "doble.py"
    doble.write_text(_PROGRAMA, encoding="utf8")
    monkeypatch.setattr(apertura, "_PULSO", 0.02)
    lanzar = apertura.sesion.lanzar_desacoplado
    procesos = []

    def lanzar_doble(comando, **opciones):
        assert Path(comando[0]) == inicio.preparada(str(entorno.raiz)).programa
        procesos.append(lanzar([sys._base_executable, "-I", str(doble), *comando[1:]], **opciones))
        return procesos[-1]

    monkeypatch.setattr(apertura.sesion, "lanzar_desacoplado", lanzar_doble)
    e = entorno
    e.control = e.raiz / "WB315/control"
    e.procesos = procesos
    e.modo = lambda valor: (e.control / "modo.txt").write_text(valor)
    e.recibido = lambda: json.loads((e.control / "recibido.json").read_text())
    e.abrir = lambda avance=None: apertura.abrir_panel(str(e.raiz), str(e.trabajo), avance or Avance())
    e.completar = lambda: apertura.completar(str(e.raiz), str(e.trabajo), Avance())
    yield e
    for proceso in procesos:
        proceso.kill()
        proceso.wait(timeout=10)


def _sin_restos(e):
    return not list((e.control / "temp").glob("asistente-*"))


def test_el_panel_lo_abre_el_programa_que_preparo_la_copia_y_espera_este_cierre(lista, monkeypatch):
    e = lista
    monkeypatch.setenv("NEXUS_API_KEY", "no propagar")
    e.modo("abre")
    assert e.abrir() is e.procesos[0]
    assert e.procesos[0].poll() is None, "El Panel sigue abierto cuando este Sky-Claw se cierra"
    recibido = e.recibido()
    assert recibido["args"][:3] == ["--mode", "wb315-copia", "panel"]
    assert recibido["args"][-2:] == ["--wait-pid", str(os.getpid())]
    assert Path(recibido["env"]["HOME"]) == e.control / "home" and "NEXUS_API_KEY" not in recibido["env"]
    assert _sin_restos(e)
    apertura.terminar(e.procesos[0])
    assert e.procesos[0].poll() is not None


@pytest.mark.parametrize(
    "modo, motivo",
    [
        ("falla", "Falta algo"),
        ("muere", "se cerró"),
        ("otra version", "se cerró"),
        ("de mas", "se cerró"),
        ("tipos", "se cerró"),
        ("cortado", "se cerró"),
    ],
)
def test_si_la_copia_no_abre_explica_el_motivo_y_no_deja_nada_corriendo(lista, modo, motivo):
    e = lista
    e.modo(modo)
    with pytest.raises(apertura.NoAbreError, match=motivo) as falla:
        e.abrir()
    assert falla.value.reconciliable is False and asistente.explicar(falla.value) == str(falla.value)
    assert e.procesos[0].poll() is not None and _sin_restos(e)


def test_una_activacion_pendiente_se_ofrece_completar(lista):
    e = lista
    e.modo("pendiente")
    with pytest.raises(apertura.NoAbreError) as falla:
        e.abrir()
    assert falla.value.reconciliable is True
    e.modo("abre")
    e.completar()
    assert e.recibido()["args"][2] == "reconciliar" and "--wait-pid" not in e.recibido()["args"]
    assert e.procesos[-1].poll() == 0


def test_cancelar_o_esperar_demasiado_termina_el_programa(lista, monkeypatch):
    e = lista
    e.modo("cuelga")
    avance = Avance()

    def cancelar_al_arrancar():
        while not (e.control / "recibido.json").exists():
            time.sleep(0.01)
        _al_ver(avance, "Abriendo el Panel", avance.cancelar)

    threading.Thread(target=cancelar_al_arrancar, daemon=True).start()
    with pytest.raises(CanceladoError):
        e.abrir(avance)
    monkeypatch.setattr(apertura, "_PLAZO", 0.2)
    with pytest.raises(PasoError, match="tardó"):
        e.abrir()
    assert all(p.poll() is not None for p in e.procesos) and len(e.procesos) == 2 and _sin_restos(e)


def test_un_comprobante_no_puede_elegir_que_programa_se_ejecuta(lista, tmp_path):
    """La copia puede venir de otra persona. Sólo corre este Sky-Claw o uno guardado por el asistente."""
    e = lista
    ruta = e.raiz / "WB315/sesion.json"
    original = json.loads(ruta.read_bytes())
    propio = next(k for k in original["archivos"] if k.endswith("SkyClawApp.exe"))
    for carpeta in (tmp_path, tmp_path / "programa-ajeno", e.trabajo / "otra", e.trabajo / "programa-1/adentro"):
        carpeta.mkdir(parents=True, exist_ok=True)
        ajeno = carpeta / "SkyClawApp.exe"
        ajeno.write_bytes(b"ajeno")
        archivos = {k: v for k, v in original["archivos"].items() if k != propio}
        archivos[str(ajeno)] = hashlib.sha256(b"ajeno").hexdigest()
        ruta.write_text(json.dumps({**original, "archivos": archivos}), encoding="utf8")
        with pytest.raises(PasoError, match="otro Sky-Claw"):
            e.abrir()
    assert not e.procesos


@pytest.mark.parametrize("caso", ["cambiado", "ausente"])
def test_sin_el_programa_original_no_se_abre(lista, caso):
    e = lista
    programa = inicio.preparada(str(e.raiz)).programa
    programa.unlink()
    if caso == "cambiado":
        programa.write_bytes(b"otro")
    with pytest.raises(PasoError, match="carpeta de trabajo"):
        e.abrir()
    assert not e.procesos


def test_una_copia_preparada_por_comandos_se_abre_con_ese_mismo_programa(entorno, ingreso, monkeypatch):
    invocar, *_ = ingreso
    assert invocar() == 0
    p = inicio.preparada(str(entorno.raiz))
    assert p.programa == entorno.programa
    apertura.exigir_programa(p, entorno.trabajo)
    monkeypatch.setattr(sys, "executable", str(entorno.trabajo / "SkyClawApp.exe"))
    with pytest.raises(PasoError, match="otro Sky-Claw"):
        apertura.exigir_programa(p, entorno.trabajo)


def test_abrir_exige_una_copia_preparada(entorno):
    with pytest.raises(PasoError, match="Todavía no está preparada"):
        apertura.abrir_panel(str(entorno.raiz), str(entorno.trabajo), Avance())


def test_abrir_recuerda_la_copia(lista):
    asistente.recordar(Path("/otra"), Path("/otra"))
    lista.modo("abre")
    lista.abrir()
    assert asistente.recordado() == (str(lista.raiz), str(lista.trabajo))


# ── El MO2 de la copia, desde su Panel ────────────────────────────────────────


@pytest.fixture
def desde_su_panel(entorno, monkeypatch):
    """El Panel de la copia corre con el programa que la preparó."""
    entorno.preparar()
    p = inicio.preparada(str(entorno.raiz))
    monkeypatch.setattr(sys, "executable", str(p.programa))
    lanzados = []
    monkeypatch.setattr(apertura.sesion, "lanzar_desacoplado", lambda cmd, **o: lanzados.append((cmd, o)))
    return entorno, lambda: apertura.abrir_mo2(entorno.raiz, p.perfil, Path(p.auxiliar)), lanzados


def test_abre_el_organizador_de_la_copia_con_sus_propias_carpetas(desde_su_panel, monkeypatch):
    e, abrir, lanzados = desde_su_panel
    monkeypatch.setenv("NEXUS_API_KEY", "no propagar")
    abrir()
    [(comando, opciones)] = lanzados
    assert comando == (str(e.raiz / "MO2/ModOrganizer.exe"),) and opciones["directorio"] == e.raiz / "MO2"
    privado = e.raiz / "WB315"
    assert Path(opciones["entorno"]["HOME"]) == privado / "organizador/home"
    assert "NEXUS_API_KEY" not in opciones["entorno"]
    assert opciones["registro"].parent == privado / "control/logs" and opciones["registro"].parent.is_dir()


def test_cambiar_un_ajuste_en_el_panel_no_impide_abrir_el_organizador(desde_su_panel):
    e, abrir, lanzados = desde_su_panel
    ajustes = e.raiz / "WB315/control/home/.sky_claw/config.toml"
    original = ajustes.read_bytes()
    ajustes.write_bytes(b'tema_gui = "hielo_fuego"\n' + original)
    abrir()
    assert len(lanzados) == 1 and ajustes.read_bytes() == original


def test_el_organizador_no_abre_si_la_copia_cambio(desde_su_panel):
    e, abrir, lanzados = desde_su_panel
    (e.raiz / "MO2/plugins/skyclaw_bridge/bridge_config.json").write_text("{}")
    with pytest.raises(ValueError, match="puente"):
        abrir()
    assert not lanzados
