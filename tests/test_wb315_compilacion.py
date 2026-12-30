"""Compilación local del auxiliar. El compilador es un programa de prueba que corre de verdad en otro proceso.

Compilar Wrye Bash y leer el registro real sólo se puede comprobar en Windows.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from sky_claw.aislamiento import ENV_PERFIL_AISLADO
from sky_claw.local import auto_detect
from sky_claw.local.mo2 import wb315_compilacion as compilacion
from sky_claw.local.mo2.wb315_taller import Avance, CanceladoError, PasoError, Taller
from tests.test_wb315_externo import _ensayo

RAIZ = Path(__file__).resolve().parents[1]
_HKCU, _HKLM = 2, 1

#: Imita las carpetas que va creando la receta. «modo» elige dónde se detiene o qué hace mal.
_COMPILADOR = """
import argparse, os, pathlib, shutil, sys, time

cli = argparse.ArgumentParser()
for opcion in ("--lectura", "--descargar", "--pypi"):
    cli.add_argument(opcion, action="store_true", required=True)
cli.add_argument("--destino", type=pathlib.Path, required=True)
destino = cli.parse_args().destino
aqui = pathlib.Path(__file__).parent
modo = (aqui / "modo.txt").read_text()


def fase(nombre):
    if modo == nombre:
        time.sleep(60)


print("aislado", sys.flags.isolated, "sin_bytecode", sys.dont_write_bytecode)
print("entorno", sorted(os.environ))
print("hogar", ascii(os.environ["HOME"]), ascii(os.environ["USERPROFILE"]))
fase("fuentes")
if modo == "sin_red":
    sys.stderr.write("No se completó la entrega. No uses resultados parciales. sin conexión\\n")
    sys.exit(1)
if modo == "ajeno":
    sys.stderr.write("No se completó la entrega. No uses resultados parciales. El ejecutable difiere\\n")
    sys.exit(3)
destino.mkdir()
(destino / "ruedas").mkdir()
for n in range(5):
    (destino / "ruedas" / f"{n}.whl").write_bytes(b"")
fase("ruedas")
(destino / "src").mkdir()
fase("entorno")
(destino / "build").mkdir()
fase("build")
producto = destino / "build/dist/SkyClawWB315LL"
shutil.copytree(aqui / "producto", producto)
if modo == "adulterado":
    (producto / "sobra.dll").write_bytes(b"")
(destino / "build/verification.json").write_bytes(b"{}")
fase("verificacion")
if modo == "falla_al_final":
    sys.exit(2)
"""


@pytest.fixture
def ensayo(tmp_path, monkeypatch):
    """Un taller, el compilador de prueba y un auxiliar mínimo que Sky-Claw toma por el publicado."""
    _, producto = _ensayo(tmp_path, monkeypatch)
    monkeypatch.setattr(compilacion, "_PULSO", 0.02)
    fuentes = tmp_path / "fuentes/auxiliares/wb315"
    fuentes.mkdir(parents=True)
    compilador = fuentes / "compilar.py"
    compilador.write_text(_COMPILADOR, encoding="utf8")
    shutil.copytree(producto, fuentes / "producto")
    raiz = tmp_path / "Trabajo"
    raiz.mkdir()

    def compilar(modo="bien", avance=None):
        (fuentes / "modo.txt").write_text(modo)
        return compilacion.compilar(Taller(raiz), Path(sys.executable), compilador, avance or Avance())

    return SimpleNamespace(compilar=compilar, taller=Taller(raiz), compilador=compilador)


def _intentos(taller):
    return [p.name for p in taller.raiz.iterdir() if p.name != "registros"]


def _registros(taller):
    return sorted((taller.raiz / "registros").iterdir())


def test_compila_en_otro_proceso_aislado_y_sin_datos_de_la_persona(ensayo, monkeypatch):
    monkeypatch.setenv("NEXUS_API_KEY", "no propagar")
    monkeypatch.setenv("PYTHONPATH", "no propagar")
    auxiliar = ensayo.compilar()
    assert (auxiliar / "SkyClawWB315LL.exe").is_file()
    assert auxiliar.is_relative_to(ensayo.taller.raiz) and auxiliar.name == "SkyClawWB315LL"
    (registro,) = _registros(ensayo.taller)
    texto = registro.read_text(encoding="utf8")
    assert "aislado 1 sin_bytecode True" in texto
    assert "NEXUS_API_KEY" not in texto and "PYTHONPATH" not in texto
    hogar = ascii(str(ensayo.taller.raiz))
    assert f"hogar {hogar} {hogar}" in texto
    # Las fuentes quedan intactas para poder reutilizarlas.
    assert {p.name for p in ensayo.compilador.parent.iterdir()} == {"compilar.py", "modo.txt", "producto"}


def test_el_compilador_publicado_declara_las_opciones_que_recibe(ensayo, monkeypatch):
    """El de estas pruebas declara las suyas y aceptaría una inventada. Acá las lee el de verdad."""
    from auxiliares.wb315 import compilar as publicado

    comandos, leidas = [], []

    def correr(_, comando, *, registro, **_kw):
        registro.touch()
        comandos.append(comando)
        return 1

    monkeypatch.setattr(Taller, "correr", correr)
    with pytest.raises(PasoError):
        ensayo.compilar()
    [comando] = comandos
    leer = argparse.ArgumentParser.parse_args

    def hasta_aca(cli, argv=None, espacio=None):
        leidas.append(vars(leer(cli, argv, espacio)))
        raise SystemExit("Alcanza con haberlas leído.")

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", hasta_aca)
    with pytest.raises(SystemExit, match="Alcanza"):
        publicado.main(comando[comando.index(str(ensayo.compilador)) + 1 :])
    [opciones] = leidas
    assert opciones.pop("destino").parent == ensayo.taller.raiz
    assert {k for k, v in opciones.items() if v} == {"lectura", "descargar", "pypi"}


def test_un_auxiliar_valido_se_reutiliza_y_uno_alterado_no(ensayo):
    auxiliar = ensayo.compilar()
    assert compilacion.vigente(ensayo.taller) == auxiliar
    (auxiliar / "_internal/biblioteca").write_bytes(b"otra")
    assert compilacion.vigente(ensayo.taller) is None
    nuevo = ensayo.compilar()
    assert nuevo != auxiliar and compilacion.vigente(ensayo.taller) == nuevo


@pytest.mark.parametrize(
    "modo, aviso",
    [
        ("fuentes", "Descargando Wrye Bash"),
        ("ruedas", "Descargando las bibliotecas"),
        ("entorno", "Preparando"),
        ("build", "Compilando"),
        ("verificacion", "Comprobando"),
    ],
)
def test_se_puede_cancelar_en_cada_fase_y_empezar_de_nuevo(ensayo, modo, aviso):
    class CancelaAlVerla(Avance):
        vistos: list[tuple[str, int, int]] = []

        def __call__(self, texto, hecho=0, total=0):
            super().__call__(texto, hecho, total)
            self.vistos.append((texto, hecho, total))
            if texto.startswith(aviso) and (modo != "ruedas" or hecho == 5):
                self.cancelar()

    avance = CancelaAlVerla()
    avance.vistos = []
    with pytest.raises(CanceladoError):
        ensayo.compilar(modo, avance)
    assert avance.vistos[-1][0].startswith(aviso)
    assert modo != "ruedas" or avance.vistos[-1][1:] == (5, 21)
    assert _intentos(ensayo.taller) == [] and len(_registros(ensayo.taller)) == 1
    assert compilacion.vigente(ensayo.taller) is None
    assert ensayo.compilar().is_dir()


@pytest.mark.parametrize("modo", ["sin_red", "falla_al_final"])
def test_una_compilacion_fallida_explica_donde_mirar_y_no_deja_restos(ensayo, modo):
    with pytest.raises(PasoError) as error:
        ensayo.compilar(modo)
    (registro,) = _registros(ensayo.taller)
    assert str(registro) in str(error.value) and "volvé a intentar" in str(error.value)
    assert ("sin conexión" in str(error.value)) is (modo == "sin_red")
    assert _intentos(ensayo.taller) == []


def test_si_salio_otro_auxiliar_no_culpa_a_internet_y_dice_que_reinstalar(ensayo):
    with pytest.raises(PasoError) as error:
        ensayo.compilar("ajeno")
    (registro,) = _registros(ensayo.taller)
    texto = str(error.value)
    assert "no es igual" in texto and "python.org" in texto and str(registro) in texto
    assert "Internet" not in texto and "antivirus" not in texto
    assert _intentos(ensayo.taller) == []


def test_terminar_bien_no_alcanza_si_el_inventario_es_otro(ensayo):
    with pytest.raises(ValueError, match="inventario"):
        ensayo.compilar("adulterado")
    assert _intentos(ensayo.taller) == []


def test_un_intento_cortado_por_un_apagon_no_estorba(ensayo):
    a_medias = ensayo.taller.raiz / "auxiliar-0000aaaa/build/dist/SkyClawWB315LL"
    a_medias.mkdir(parents=True)
    (a_medias / "SkyClawWB315LL.exe").write_bytes(b"a medias")
    assert compilacion.vigente(ensayo.taller) is None
    assert ensayo.compilar().is_dir() and a_medias.is_dir()


def test_las_fases_y_el_total_salen_de_la_receta_publicada():
    texto = (RAIZ / "auxiliares/wb315/compilar.py").read_text(encoding="utf8")
    for carpeta in ('destino / "ruedas"', 'destino / "src"', 'destino / "build"', '"verification.json"'):
        assert carpeta in texto
    ruedas = json.loads((RAIZ / "auxiliares/wb315/procedencia.json").read_text(encoding="utf8"))["ruedas"]
    assert len(ruedas) == compilacion._RUEDAS
    assert "(3, 11, 9)" in texto and compilacion.VERSION_PYTHON == "3.11.9"
    assert Path("build/dist") / "SkyClawWB315LL" == compilacion._PRODUCTO and 'PRODUCTO = "SkyClawWB315LL"' in texto


# ── Qué Python sirve ──────────────────────────────────────────────────────────


@pytest.fixture
def registro_de_python(monkeypatch):
    """Registro de Windows simulado: ``(rama, valor)`` → dato de la clave de Python 3.11."""
    valores: dict[tuple[int, str], str] = {}

    def leer(hive, clave, nombre):
        assert clave == r"SOFTWARE\Python\PythonCore\3.11\InstallPath"
        return valores.get((hive, nombre))

    monkeypatch.delenv(ENV_PERFIL_AISLADO, raising=False)
    monkeypatch.setattr(auto_detect, "_HAS_WINREG", True)
    monkeypatch.setattr(
        auto_detect, "winreg", SimpleNamespace(HKEY_LOCAL_MACHINE=_HKLM, HKEY_CURRENT_USER=_HKCU), raising=False
    )
    monkeypatch.setattr(auto_detect, "_read_registry_value", leer)
    return valores


def _python(carpeta: Path) -> Path:
    carpeta.mkdir(parents=True)
    exe = carpeta / "python.exe"
    exe.touch()
    return exe


def test_encuentra_los_python_registrados_del_usuario_y_de_todos(registro_de_python, tmp_path):
    del_usuario, de_todos = _python(tmp_path / "usuario"), _python(tmp_path / "todos")
    registro_de_python[_HKCU, "ExecutablePath"] = str(del_usuario)
    registro_de_python[_HKLM, ""] = str(de_todos.parent)
    assert auto_detect.pythons_registrados("3.11") == [del_usuario, de_todos]
    de_todos.unlink()
    assert auto_detect.pythons_registrados("3.11") == [del_usuario]


def test_con_el_perfil_aislado_o_fuera_de_windows_no_busca_python(registro_de_python, tmp_path, monkeypatch):
    registro_de_python[_HKCU, "ExecutablePath"] = str(_python(tmp_path / "usuario"))
    monkeypatch.setenv(ENV_PERFIL_AISLADO, "1")
    assert auto_detect.pythons_registrados("3.11") == []
    monkeypatch.delenv(ENV_PERFIL_AISLADO)
    monkeypatch.setattr(auto_detect, "_HAS_WINREG", False)
    assert auto_detect.pythons_registrados("3.11") == []


_BUENO = ["CPython", "3.11.9", 64, True, False]


@pytest.mark.parametrize(
    "respuesta, detalle",
    [
        (["CPython", "3.11.8", 64, True, False], "3.11.8"),
        (["CPython", "3.11.9", 32, True, False], "32 bits"),
        (["PyPy", "3.11.9", 64, True, False], "PyPy"),
        (["CPython", "3.11.9", 64, False, False], "pip"),
        (["CPython", "3.11.9", 64, True, True], "Microsoft Store"),
        (None, "no respondió"),
    ],
)
def test_solo_sirve_exactamente_la_version_de_python_que_reproduce_la_compilacion(monkeypatch, respuesta, detalle):
    malo, bueno = Path("malo/python.exe"), Path("bueno/python.exe")
    monkeypatch.setattr(compilacion.auto_detect, "pythons_registrados", lambda _v: [malo])
    monkeypatch.setattr(compilacion, "_sondear", lambda p: respuesta if p == malo else _BUENO)
    python, requisito = compilacion.python_para_compilar()
    assert python is None and not requisito.cumple and detalle in requisito.detalle
    # «Esa versión» se leía como la que ya está instalada y no sirve.
    assert "Instalá la 3.11.9 de python.org" in requisito.detalle
    assert requisito.enlace.startswith("https://www.python.org/")
    # Un Python que no sirve no tapa al que sí.
    monkeypatch.setattr(compilacion.auto_detect, "pythons_registrados", lambda _v: [malo, bueno])
    python, requisito = compilacion.python_para_compilar()
    assert python == bueno and requisito.cumple and requisito.enlace == ""


def test_sin_ningun_python_indica_de_donde_bajarlo(monkeypatch):
    monkeypatch.setattr(compilacion.auto_detect, "pythons_registrados", lambda _v: [])
    python, requisito = compilacion.python_para_compilar()
    assert python is None and "3.11.9" in requisito.nombre and "3.11.9" in requisito.enlace


def test_la_consulta_a_python_corre_de_verdad(tmp_path):
    respuesta = compilacion._sondear(Path(sys.executable))
    assert respuesta is not None and len(respuesta) == len(_BUENO)
    assert respuesta[1] == ".".join(map(str, sys.version_info[:3])) and respuesta[2] in (32, 64)
    assert compilacion._sondear(tmp_path / "no existe.exe") is None


# ── El resto del equipo ───────────────────────────────────────────────────────


def test_las_bibliotecas_de_visual_c_se_buscan_en_windows(tmp_path, monkeypatch):
    system32 = tmp_path / "System32"
    system32.mkdir()
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    faltan = compilacion.visual_c()
    assert not faltan.cumple and faltan.enlace.startswith("https://learn.microsoft.com/")
    (system32 / "vcruntime140.dll").touch()
    assert not compilacion.visual_c().cumple
    (system32 / "vcruntime140_1.dll").touch()
    assert compilacion.visual_c().cumple and compilacion.visual_c().enlace == ""
    monkeypatch.delenv("SYSTEMROOT")
    assert not compilacion.visual_c().cumple


@pytest.mark.parametrize("libres, cumple", [(2**30, True), (2**30 - 1, False)])
def test_mide_el_espacio_aunque_la_carpeta_todavia_no_exista(tmp_path, monkeypatch, libres, cumple):
    medidas = []

    def medir(ruta):
        medidas.append(Path(ruta))
        return SimpleNamespace(free=libres)

    monkeypatch.setattr(compilacion.shutil, "disk_usage", medir)
    requisito = compilacion.espacio(tmp_path / "sin crear" / "todavia")
    assert requisito.cumple is cumple and medidas == [tmp_path]
    assert not (tmp_path / "sin crear").exists()


def test_si_no_se_puede_medir_el_espacio_no_lo_da_por_bueno(tmp_path, monkeypatch):
    def falla(_ruta):
        raise OSError("unidad desconectada")

    monkeypatch.setattr(compilacion.shutil, "disk_usage", falla)
    assert not compilacion.espacio(tmp_path).cumple
