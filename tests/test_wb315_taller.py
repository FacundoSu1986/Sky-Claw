"""Carpeta de trabajo del asistente de WB315. Los procesos de estas pruebas son reales; el Job de Windows no."""

from __future__ import annotations

import ast
import contextlib
import importlib
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from sky_claw.local.mo2.wb315_taller import Avance, CanceladoError, PasoError, Taller


@pytest.fixture
def taller(tmp_path):
    raiz = tmp_path / "Trabajo Ñ"
    raiz.mkdir()
    return Taller(raiz)


def _latido(avance):
    return lambda: avance.esperar(0.02)


def _correr(taller, codigo, *, avance=None, plazo=30.0, latido=None):
    registro = taller.registro("prueba")
    avance = avance or Avance()
    return (
        taller.correr(
            [sys.executable, "-I", "-B", "-c", codigo],
            directorio=taller.raiz,
            entorno=dict(os.environ),
            registro=registro,
            plazo=plazo,
            latido=latido or _latido(avance),
        ),
        registro,
    )


def test_un_intento_terminado_queda_y_uno_interrumpido_se_borra_solo_a_si_mismo(taller):
    with taller.intento("auxiliar") as primero:
        primero.mkdir()
        (primero / "listo").write_bytes(b"1")
    with pytest.raises(CanceladoError), taller.intento("auxiliar") as segundo:
        (segundo / "env").mkdir(parents=True)
        solo_lectura = segundo / "env/archivo"
        solo_lectura.write_bytes(b"2")
        solo_lectura.chmod(0o400)
        raise CanceladoError
    assert primero != segundo and not segundo.exists()
    assert [p.name for p in taller.raiz.iterdir()] == [primero.name]
    assert primero.name.startswith("auxiliar-") and primero.parent == taller.raiz


def test_al_cancelar_espera_a_que_windows_suelte_los_archivos(taller, monkeypatch):
    """Los programas que cierra el Job, y a veces el antivirus, los retienen un instante más."""
    from sky_claw.local.mo2 import wb315_taller as modulo

    monkeypatch.setattr("sky_claw.local.tools._dir_rollback._FS_BACKOFF_SECONDS", 0)
    vistos, borrar = [], modulo.rmtree_link_aware

    def ocupado_al_principio(ruta, **opciones):
        vistos.append(ruta)
        if len(vistos) < 3:
            raise PermissionError(13, "en uso")
        return borrar(ruta, **opciones)

    monkeypatch.setattr(modulo, "rmtree_link_aware", ocupado_al_principio)
    with pytest.raises(CanceladoError), taller.intento("auxiliar") as carpeta:
        (carpeta / "env").mkdir(parents=True)
        raise CanceladoError
    assert vistos == [carpeta] * 3 and not carpeta.exists()


def test_un_error_al_limpiar_no_tapa_el_motivo_original(taller, monkeypatch):
    from sky_claw.local.mo2 import wb315_taller as modulo

    def ocupado(*_a, **_k):
        raise PermissionError("el antivirus lo tiene abierto")

    monkeypatch.setattr(modulo, "rmtree_link_aware", ocupado)
    monkeypatch.setattr("sky_claw.local.tools._dir_rollback._FS_BACKOFF_SECONDS", 0)
    with pytest.raises(PasoError, match="motivo"), taller.intento("auxiliar") as carpeta:
        carpeta.mkdir()
        raise PasoError("motivo")


def test_reutiliza_el_primero_que_pasa_su_comprobacion_y_no_toca_los_demas(taller):
    for nombre, contenido in {"programa-a": b"viejo", "programa-b": b"bueno", "otro-c": b"bueno"}.items():
        (taller.raiz / nombre).mkdir()
        (taller.raiz / nombre / "x").write_bytes(contenido)

    def admitir(carpeta: Path) -> Path:
        if (carpeta / "x").read_bytes() != b"bueno":
            raise ValueError("no es")
        return carpeta / "x"

    assert taller.vigente("programa", admitir) == taller.raiz / "programa-b/x"
    assert taller.vigente("ausente", admitir) is None
    (taller.raiz / "programa-b/x").unlink()
    assert taller.vigente("programa", admitir) is None
    assert {p.name for p in taller.raiz.iterdir()} == {"programa-a", "programa-b", "otro-c"}


def test_sin_carpeta_de_trabajo_no_hay_nada_para_reutilizar(tmp_path):
    assert Taller(tmp_path / "no existe").vigente("auxiliar", lambda c: c) is None
    assert not (tmp_path / "no existe").exists()


def test_la_salida_del_programa_queda_en_un_registro_aunque_falle(taller):
    codigo, registro = _correr(taller, "import sys; print('línea útil'); sys.stderr.write('motivo\\n'); sys.exit(7)")
    assert codigo == 7
    texto = registro.read_text(encoding="utf8", errors="replace")
    assert "til" in texto and "motivo" in texto
    assert registro.parent == taller.raiz / "registros"
    assert taller.registro("prueba") != registro


def test_cancelar_detiene_el_programa_en_marcha(taller):
    avance = Avance()
    marca = taller.raiz / "arranco"
    codigo = f"import pathlib, time; pathlib.Path({str(marca)!r}).write_text('x'); time.sleep(60)"

    def cancelar_cuando_arranque() -> None:
        limite = time.monotonic() + 20
        while not marca.exists() and time.monotonic() < limite:
            time.sleep(0.02)
        avance.cancelar()

    hilo = threading.Thread(target=cancelar_cuando_arranque)
    hilo.start()
    inicio = time.monotonic()
    with pytest.raises(CanceladoError):
        _correr(taller, codigo, avance=avance)
    hilo.join()
    assert marca.exists() and time.monotonic() - inicio < 30


def test_un_programa_que_no_termina_se_detiene_al_vencer_el_plazo(taller):
    with pytest.raises(PasoError, match="tard"):
        _correr(taller, "import time; time.sleep(60)", plazo=0.2)


@pytest.mark.parametrize("motivo", [CanceladoError(), RuntimeError("inesperado")])
def test_ninguna_salida_deja_vivo_al_programa(taller, monkeypatch, motivo):
    from sky_claw.local.mo2 import wb315_taller as modulo

    vistos = []
    original = modulo.subprocess.Popen

    def observar(*a, **k):
        vistos.append(original(*a, **k))
        return vistos[-1]

    monkeypatch.setattr(modulo.subprocess, "Popen", observar)

    def latido() -> None:
        raise motivo

    with pytest.raises(type(motivo)):
        _correr(taller, "import time; time.sleep(60)", latido=latido)
    assert len(vistos) == 1 and vistos[0].returncode is not None


def test_en_windows_el_programa_no_corre_si_no_se_lo_puede_contener(taller, monkeypatch):
    """Simula la respuesta del Job. La contención real sólo se comprueba en Windows."""
    from sky_claw.local.mo2 import wb315_taller as modulo

    pedidos, cerrados = [], []

    def sin_job(pid, *, reanudar):
        pedidos.append((pid, reanudar))
        return None

    monkeypatch.setattr(modulo, "_WINDOWS", True)
    monkeypatch.setattr(modulo, "assign_kill_on_close_job", sin_job)
    monkeypatch.setattr(modulo, "close_job", cerrados.append)
    with pytest.raises(PasoError, match="Windows"):
        _correr(taller, "import time; time.sleep(60)")
    assert len(pedidos) == 1 and pedidos[0][1] is True and cerrados == [None]


def _lanzar_y_esperar(donde, carpeta, taller):
    """Lanza un programa que no termina solo. Devuelve el proceso que recibió quien lo pidió, si recibió uno."""
    from sky_claw.local.mo2 import wb315_compilacion, wb315_sesion

    if donde == "wb315_taller":
        _correr(taller, "import time; time.sleep(60)")
    elif donde == "wb315_compilacion":
        assert wb315_compilacion._sondear(Path(sys.executable)) is None
        raise OSError("no restauró")
    else:
        comando = [sys.executable, "-I", "-c", "import time; time.sleep(60)"]
        opciones = {"directorio": carpeta, "entorno": dict(os.environ), "registro": carpeta / "registro.log"}
        return wb315_sesion.lanzar_desacoplado(comando, **opciones)


@pytest.mark.parametrize("donde", ["wb315_taller", "wb315_compilacion", "wb315_sesion"])
def test_un_programa_que_arranco_nunca_queda_sin_dueno(taller, tmp_path, monkeypatch, donde):
    """Windows puede negar que se restauren las bibliotecas de Sky-Claw cuando el programa ya está corriendo."""
    modulo = importlib.import_module(f"sky_claw.local.mo2.{donde}")
    vistos, original = [], modulo.subprocess.Popen

    @contextlib.contextmanager
    def no_restaura():
        yield
        raise OSError("SetDllDirectoryW restore falló")

    def observar(*a, **k):
        vistos.append(original(*a, **k))
        return vistos[-1]

    monkeypatch.setattr(modulo, "external_dll_search", no_restaura)
    monkeypatch.setattr(modulo.subprocess, "Popen", observar)
    try:
        if donde == "wb315_sesion":
            # Sigue abierto a propósito. Quien lo pidió decide si lo corta.
            assert _lanzar_y_esperar(donde, tmp_path, taller) is vistos[0] and vistos[0].poll() is None
        else:
            with pytest.raises(OSError, match="restaur|restore"):
                _lanzar_y_esperar(donde, tmp_path, taller)
            assert len(vistos) == 1 and vistos[0].returncode is not None
    finally:
        for proceso in vistos:
            proceso.kill()
            proceso.wait(10)


def test_los_que_lanzan_programas_ajenos_estan_contados():
    """Uno nuevo tiene que sumarse a la prueba anterior o tener la suya."""
    paquete = Path(__file__).resolve().parents[1] / "sky_claw"
    usan = {
        ruta.stem
        for ruta in paquete.rglob("*.py")
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf8")))
        if isinstance(nodo, ast.Call) and ast.unparse(nodo.func).rpartition(".")[2] == "external_dll_search"
    }
    anteriores = {"wb315_candidate_lab", "wb315_job", "wb315_stock"}
    assert usan - anteriores == {"wb315_taller", "wb315_compilacion", "wb315_sesion"}


@pytest.mark.skipif(sys.platform != "win32", reason="Usa el Job de Windows")
@pytest.mark.parametrize("cancela", [True, False])
def test_en_windows_no_queda_ningun_programa_ni_sus_archivos(taller, cancela):
    """Sin simular nada. El programa lanza otro, que retiene un archivo y seguiría abierto por su cuenta."""
    with pytest.raises(CanceladoError if cancela else PasoError), taller.intento("auxiliar") as carpeta:
        carpeta.mkdir()
        abierto = carpeta / "abierto"
        otro = f"import time; f = open({str(abierto)!r}, 'w'); time.sleep(60)"
        codigo = f"""
import os, subprocess, sys, time
subprocess.Popen([sys.executable, "-I", "-c", {otro!r}])
while not os.path.exists({str(abierto)!r}):
    time.sleep(0.02)
time.sleep({60 if cancela else 0})
"""
        avance = Avance()

        def latido() -> None:
            avance.esperar(0.02)
            if cancela and abierto.exists():
                avance.cancelar()

        assert _correr(taller, codigo, latido=latido)[0] == 0
        raise PasoError("terminó, pero el resultado no se admite")
    assert not carpeta.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="El Job se simula")
def test_en_windows_cerrar_el_job_es_lo_que_termina_el_arbol(taller, monkeypatch):
    from sky_claw.local.mo2 import wb315_taller as modulo

    cerrados = []
    monkeypatch.setattr(modulo, "_WINDOWS", True)
    monkeypatch.setattr(modulo, "assign_kill_on_close_job", lambda _pid, *, reanudar: 77)
    monkeypatch.setattr(modulo, "close_job", cerrados.append)
    assert _correr(taller, "pass")[0] == 0
    assert cerrados == [77]


def test_el_avance_informa_y_cada_aviso_es_un_punto_de_cancelacion():
    avance = Avance()
    assert (avance.texto, avance.hecho, avance.total) == ("", 0, 0)
    avance("Descargando", 3, 21)
    assert (avance.texto, avance.hecho, avance.total) == ("Descargando", 3, 21)
    avance("Compilando")
    assert (avance.texto, avance.hecho, avance.total) == ("Compilando", 0, 0)
    avance.cancelar()
    with pytest.raises(CanceladoError):
        avance("no llega", 1, 2)
    with pytest.raises(CanceladoError):
        avance.esperar(60)
    assert avance.texto == "Compilando"


@pytest.mark.parametrize(
    "caso, motivo",
    [
        ("relativa", "ruta completa"),
        ("red", "ruta completa"),
        ("vacia", "ruta completa"),
        ("enlace", "ruta completa"),
        ("archivo", "No se pudo crear"),
        ("larga", "muy larga"),
    ],
)
def test_rechaza_una_carpeta_de_trabajo_que_no_sirve(tmp_path, monkeypatch, caso, motivo):
    from sky_claw.local.mo2 import wb315_taller as modulo

    if caso != "larga":
        monkeypatch.setattr(modulo, "_LARGO_MAXIMO", 4096)
    ruta = {
        "relativa": "trabajo",
        "red": "//servidor/compartida",
        "vacia": '  ""  ',
        "archivo": str(tmp_path / "archivo"),
        "enlace": str(tmp_path / "enlace"),
        "larga": str(tmp_path / ("x" * 100)),
    }[caso]
    if caso == "archivo":
        Path(ruta).write_bytes(b"")
    if caso == "enlace":
        (tmp_path / "real").mkdir()
        try:
            Path(ruta).symlink_to(tmp_path / "real", target_is_directory=True)
        except OSError:
            pytest.skip("El sistema no permite crear enlaces")
    with pytest.raises(PasoError, match=motivo):
        Taller.abrir(ruta, fuera_de=tmp_path / "copia")
    assert caso != "larga" or not Path(ruta).exists()


def test_la_carpeta_de_trabajo_se_crea_y_queda_separada_de_la_copia(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_taller as modulo

    # La ruta temporal de la máquina de prueba puede superar el límite que en Windows cuida MAX_PATH.
    monkeypatch.setattr(modulo, "_LARGO_MAXIMO", 4096)
    copia = tmp_path / "Copia"
    copia.mkdir()
    for dentro in (copia, copia / "Trabajo", tmp_path):
        with pytest.raises(PasoError, match="copia"):
            Taller.abrir(str(dentro), fuera_de=copia)
    assert list(copia.iterdir()) == []
    taller = Taller.abrir(f' "{tmp_path / "Trabajo"}" ', fuera_de=copia)
    assert taller.raiz == tmp_path / "Trabajo" and taller.raiz.is_dir()
    assert Taller.abrir(str(taller.raiz), fuera_de=copia).raiz == taller.raiz
