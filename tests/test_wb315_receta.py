"""Fuentes GPL del auxiliar que baja el asistente. La red se reemplaza por los archivos de este repositorio."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from sky_claw.local.mo2 import wb315_receta as receta
from sky_claw.local.mo2.wb315_taller import Avance, CanceladoError, PasoError, Taller

RAIZ = Path(__file__).resolve().parents[1]


def _sha(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def _publicado(nombre: str) -> bytes:
    """GitHub entrega los finales de línea del repositorio, aunque el checkout de Windows use otros."""
    return (RAIZ / nombre).read_bytes().replace(b"\r\n", b"\n")


@pytest.fixture
def taller(tmp_path):
    return Taller(tmp_path)


@pytest.fixture
def red():
    """Un servidor de mentira que anota lo que se le pide."""

    class Red:
        pedidos: list[str] = []
        cambios: dict[str, bytes] = {}

        def __call__(self, url: str) -> bytes:
            self.pedidos.append(url)
            nombre = url.split(receta.COMMIT + "/", 1)[1]
            return self.cambios.get(nombre, _publicado(nombre))

    servidor = Red()
    servidor.pedidos, servidor.cambios = [], {}
    return servidor


def test_la_tabla_describe_toda_la_receta_y_nada_mas():
    archivos = {
        p.relative_to(RAIZ).as_posix()
        for p in (RAIZ / "auxiliares").rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }
    assert {nombre: _sha(_publicado(nombre)) for nombre in archivos} == receta.ARCHIVOS
    assert {"auxiliares/wb315/LICENSE", receta.COMPILADOR} <= receta.ARCHIVOS.keys()


def test_cambiar_la_tabla_obliga_a_fijar_el_commit_que_la_publica():
    """El asistente baja de ese commit. Una tabla nueva con el commit viejo dejaría a todos sin poder compilar."""
    tabla = _sha(json.dumps(receta.ARCHIVOS, sort_keys=True).encode())
    assert (receta.COMMIT, tabla) == (
        "f0f77300af2ed1db7d10fecfd68c4495d2dbfa00",
        "1b318e1c2eb6f21353670c3ed7bf6f5a5b5c26d55269b389cd5755891c7bb294",
    )


def test_el_commit_fijado_contiene_exactamente_esas_fuentes():
    def git(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["git", *args], cwd=RAIZ, capture_output=True, check=False)

    if git("cat-file", "-e", receta.COMMIT + "^{commit}").returncode != 0:
        pytest.skip("Este clon no trae el commit fijado")
    nombres = git("ls-tree", "-r", "--name-only", receta.COMMIT, "--", "auxiliares").stdout.decode().split()
    assert {n: _sha(git("show", f"{receta.COMMIT}:{n}").stdout) for n in nombres} == receta.ARCHIVOS


def test_la_receta_corresponde_a_la_edicion_que_admite_sky_claw():
    from auxiliares.wb315_lectura import edicion

    from sky_claw.local.mo2 import wb315_externo as externo

    admitidos = ((edicion.EXE_SHA, edicion.ARBOL_SHA), (edicion.EXE_UNICO_SHA, edicion.ARBOL_UNICO_SHA))
    assert (edicion.VERSION, edicion.CANTIDAD, admitidos) == (externo.VERSION, externo._CANTIDAD, externo._ADMITIDOS)


def test_baja_cada_fuente_una_vez_de_ese_commit_y_devuelve_el_compilador(taller, red):
    avisos = []
    compilador = receta.obtener(taller, red, lambda *a: avisos.append(a))
    assert len(red.pedidos) == len(set(red.pedidos)) == len(receta.ARCHIVOS) == 28
    for url in red.pedidos:
        partes = urlsplit(url)
        assert (partes.scheme, partes.netloc) == ("https", "raw.githubusercontent.com")
        assert partes.path.startswith(f"/FacundoSu1986/Sky-Claw/{receta.COMMIT}/auxiliares/")
    raiz = compilador.parents[2]
    assert compilador == raiz / receta.COMPILADOR and raiz.parent == taller.raiz
    assert receta.COMMIT[:12] in raiz.name
    assert {p.relative_to(raiz).as_posix() for p in raiz.rglob("*") if p.is_file()} == receta.ARCHIVOS.keys()
    assert [(hecho, total) for _, hecho, total in avisos] == [(n, 28) for n in range(28)]


def test_el_origen_ya_estaba_permitido_por_el_control_de_red():
    from sky_claw.config import ALLOWED_HOSTS, ALLOWED_METHODS

    assert "raw.githubusercontent.com" in ALLOWED_HOSTS
    assert ALLOWED_METHODS["raw.githubusercontent.com"] == frozenset(["GET"])


def test_la_segunda_vez_no_usa_la_red(taller, red):
    primero = receta.obtener(taller, red, Avance())
    red.pedidos.clear()
    assert receta.obtener(taller, red, Avance()) == primero and red.pedidos == []


@pytest.mark.parametrize("caso", ["cambiado", "falta", "sobra", "modulo_ajeno"])
def test_unas_fuentes_alteradas_no_se_usan_y_se_vuelven_a_bajar(taller, red, caso):
    primero = receta.obtener(taller, red, Avance())
    raiz = primero.parents[2]
    if caso == "cambiado":
        primero.write_bytes(primero.read_bytes() + b"\n")
    if caso == "falta":
        (raiz / "auxiliares/wb315/LICENSE").unlink()
    if caso == "sobra":
        (raiz / "otra cosa.txt").write_bytes(b"")
    if caso == "modulo_ajeno":
        # El compilador importa por nombre, así que un archivo de más también podría ejecutarse.
        (raiz / "auxiliares/wb315/json.py").write_bytes(b"raise SystemExit\n")
    with pytest.raises(ValueError):
        receta.comprobar(raiz)
    red.pedidos.clear()
    segundo = receta.obtener(taller, red, Avance())
    assert segundo != primero and len(red.pedidos) == 28 and raiz.is_dir()
    assert receta.comprobar(segundo.parents[2]) == segundo


def test_una_descarga_distinta_se_rechaza_sin_dejar_restos(taller, red):
    red.cambios["auxiliares/wb315/compilar.py"] = b"print('otra cosa')\n"
    with pytest.raises(PasoError, match=r"compilar\.py"):
        receta.obtener(taller, red, Avance())
    assert list(taller.raiz.iterdir()) == []


@pytest.mark.parametrize("corte", [0, 13, 27])
def test_un_corte_de_red_o_una_cancelacion_se_puede_reintentar(taller, red, corte):
    avance = Avance()

    def se_corta(url: str) -> bytes:
        if len(red.pedidos) == corte:
            raise OSError("sin conexión")
        return red(url)

    def cancela(url: str) -> bytes:
        if len(red.pedidos) == corte:
            avance.cancelar()
        return red(url)

    with pytest.raises(OSError, match="sin conexión"):
        receta.obtener(taller, se_corta, Avance())
    assert list(taller.raiz.iterdir()) == []
    red.pedidos.clear()
    if corte < 27:
        with pytest.raises(CanceladoError):
            receta.obtener(taller, cancela, avance)
        assert list(taller.raiz.iterdir()) == []
    assert receta.obtener(taller, red, Avance()).is_file()


def test_el_modulo_mit_solo_conoce_nombres_y_huellas():
    """La separación con el auxiliar GPL. Ningún módulo del producto importa la receta ni lleva su código."""
    import ast

    for archivo in (RAIZ / "sky_claw").rglob("*.py"):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf8"))):
            modulos = [a.name for a in nodo.names] if isinstance(nodo, ast.Import) else []
            if isinstance(nodo, ast.ImportFrom):
                modulos = [nodo.module or ""]
            assert not any(m.split(".")[0] == "auxiliares" for m in modulos), archivo
