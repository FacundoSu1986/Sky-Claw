"""Compila de verdad el auxiliar de WB315, con los programas de esta PC y los mismos pasos que el asistente.

Baja las fuentes y las bibliotecas de Internet y tarda unos minutos. Corre en el trabajo Build de la CI, que define
WB315_TEST_TRABAJO. No usa MO2 ni construye ningún parche.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from sky_claw.local.mo2 import wb315_asistente as asistente
from sky_claw.local.mo2.wb315_taller import Avance, CanceladoError, Taller

_COMPILANDO = "Compilando el auxiliar"
_FUENTES = "Descargando las fuentes del auxiliar"


class _Anotado(Avance):
    """Anota cuándo empieza cada etapa. Con ``corte`` cancela en esa vuelta de la compilación."""

    def __init__(self, corte: int = 0) -> None:
        super().__init__()
        self.etapas: dict[str, float] = {}
        self._vueltas = 0
        self._corte = corte

    def __call__(self, texto: str, hecho: int = 0, total: int = 0) -> None:
        super().__call__(texto, hecho, total)
        self.etapas.setdefault(texto, time.monotonic())
        if texto.startswith(_COMPILANDO):
            self._vueltas += 1
            if self._vueltas == self._corte:
                self.cancelar()

    def informar(self, titulo: str) -> None:
        inicio = min(self.etapas.values())
        pasos = ", ".join(f"{texto} a los {marca - inicio:.0f} s" for texto, marca in self.etapas.items())
        sys.stderr.write(f"[wb315 nativo] {titulo}. {pasos}. En total {time.monotonic() - inicio:.0f} s\n")


@pytest.fixture
def taller() -> Iterator[Taller]:
    carpeta = Path(os.environ["WB315_TEST_TRABAJO"])
    taller = Taller.abrir(str(carpeta), fuera_de=carpeta.with_name("Copia"))
    yield taller
    # El final de cada registro queda como evidencia y, si algo falla, dice por qué.
    for registro in sorted((taller.raiz / "registros").glob("*.log")):
        final = registro.read_text(encoding="utf-8", errors="replace")[-1500:]
        sys.stderr.write(f"[wb315 nativo] {registro.name}\n{final}\n")


def _python_org(taller: Taller) -> Path:
    """Diagnóstico temporal. Instala el Python de python.org por usuario, como lo haría una persona."""
    import hashlib
    import subprocess
    import urllib.request
    import winreg

    url = "https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe"
    with urllib.request.urlopen(url, timeout=120) as r:
        datos = r.read()
    assert hashlib.sha256(datos).hexdigest() == "5ee42c4eee1e6b4464bb23722f90b45303f79442df63083f05322f1785f5fdde"
    instalador = taller.raiz / "python-3.11.9-amd64.exe"
    instalador.write_bytes(datos)
    r = subprocess.run([str(instalador), "/quiet", "InstallAllUsers=0", "Include_launcher=0", "Shortcuts=0"])
    sys.stderr.write(f"[wb315 nota] el instalador sale con {r.returncode}\n")
    for orden in (["tzutil", "/s", "Argentina Standard Time"], ["pwsh", "-NoProfile", "-c", "Set-Culture es-AR"]):
        r = subprocess.run(orden, capture_output=True)
        sys.stderr.write(f"[wb315 nota] {orden[0]} sale con {r.returncode} {r.stderr[-200:]!r}\n")
    for raiz in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(raiz, r"SOFTWARE\Python\PythonCore\3.11\InstallPath") as k:
                sys.stderr.write(
                    f"[wb315 nota] registro {raiz == winreg.HKEY_CURRENT_USER} {winreg.QueryValue(k, None)}\n"
                )
        except OSError as e:
            sys.stderr.write(f"[wb315 nota] registro {e}\n")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"SOFTWARE\Python\PythonCore\3.11\InstallPath") as k:
        return Path(winreg.QueryValue(k, None)) / "python.exe"


def _describir(taller: Taller, python: Path, fuente, nombre: str) -> None:
    """Diagnóstico temporal. Escribe las huellas de cada pieza del resultado, sin publicar ningún binario."""
    import asyncio
    import base64
    import hashlib
    import json
    import marshal
    import struct
    import subprocess
    import zlib

    from sky_claw.local.mo2 import wb315_receta as receta

    def sha(b: bytes) -> str:
        return hashlib.sha256(b).hexdigest()

    destino = taller.raiz / nombre
    sonda = "import sys; print(sys.version, sys.base_prefix, sys.path)"
    r = subprocess.run([str(python), "-I", "-B", "-c", sonda], capture_output=True)
    sys.stderr.write(f"[wb315 nota] {nombre} {r.stdout!r}\n")
    compilador = receta.obtener(taller, lambda url: asyncio.run(fuente(url)), Avance())
    opciones = ("--lectura", "--descargar", "--pypi", "--destino", str(destino))
    r = subprocess.run([str(python), "-I", "-B", "-X", "utf8", str(compilador), *opciones], capture_output=True)
    sys.stderr.write(f"[wb315 nota] {nombre} sale con {r.returncode} {r.stderr[-300:]!r}\n")
    informe = json.loads((destino / "build/verification.json").read_bytes())
    datos = (destino / "build/dist/SkyClawWB315LL/SkyClawWB315LL.exe").read_bytes()
    nt = struct.unpack_from("<I", datos, 0x3C)[0]
    n, opt = struct.unpack_from("<H", datos, nt + 6)[0], struct.unpack_from("<H", datos, nt + 20)[0]
    secciones = []
    for i in range(n):
        s = struct.unpack_from("<8sIIIIIIHHI", datos, nt + 24 + opt + 40 * i)
        secciones.append([s[0].rstrip(b"\0").decode(), *s[1:], sha(datos[s[4] : s[4] + s[3]])])
    rsrc = next(s for s in secciones if s[0] == ".rsrc")
    crudo = datos[rsrc[4] : rsrc[4] + rsrc[3]]
    fin = datos.rfind(b"MEI\014\013\012\013\016")
    largo, toc, ltoc = struct.unpack_from("!III", datos, fin + 8)
    ini, piezas, modulos = fin + 88 - largo, [], {}
    q = ini + toc
    while q < ini + toc + ltoc:
        le, do, lc, lu, comp, tipo = struct.unpack_from("!IIIIBc", datos, q)
        b = datos[ini + do : ini + do + lc]
        nombre = datos[q + 18 : q + le].rstrip(b"\0").decode()
        piezas.append([nombre, tipo.decode(), comp, lc, lu, sha(b), sha(zlib.decompress(b)) if comp else ""])
        if tipo == b"z":
            for mod, (clase, o, tam) in marshal.loads(b[struct.unpack("!i", b[8:12])[0] :]):
                modulos[mod] = [clase, tam, sha(zlib.decompress(b[o : o + tam]))[:16]]
        q += le
    doc = {
        "windows": str(sys.getwindowsversion()),
        "archivos": {k: v for k, v in informe["files"].items() if not k.startswith("sources/")},
        "fuentes": sha(json.dumps({k: v for k, v in informe["files"].items() if k.startswith("sources/")}).encode()),
        "arbol": informe["inventory_sha256"],
        "cabecera": datos[:1024].hex(),
        "tam": len(datos),
        "secciones": secciones,
        "rsrc": [crudo[:1024].hex(), crudo[-1024:].hex()],
        "pkg": [ini, largo, sha(datos[ini:]), piezas],
        "modulos": modulos,
    }
    texto = base64.b64encode(zlib.compress(json.dumps(doc).encode(), 9)).decode()
    for i in range(0, len(texto), 180):
        sys.stderr.write(f"[wb315 {nombre}] {texto[i : i + 180]}\n")


@pytest.mark.skipif("WB315_TEST_TRABAJO" not in os.environ, reason="Compila de verdad y necesita Windows e Internet")
@pytest.mark.timeout(900)
def test_se_compila_se_cancela_y_se_reutiliza_con_los_programas_de_esta_pc(taller):
    equipo = asistente.comprobar_equipo(taller)
    assert equipo.auxiliar is None and [r for r in equipo.requisitos if not r.cumple] == []

    def compilar(avance: Avance) -> Path:
        return asistente._compilado(taller, equipo, asistente._con_avance(avance), avance)

    _describir(taller, equipo.python, asistente._con_avance(Avance()), "diag")
    _describir(taller, _python_org(taller), asistente._con_avance(Avance()), "oficial")

    # Diez vueltas son unos cinco segundos. A esa altura ya corren los programas que lanza la receta.
    cancelado = _Anotado(corte=10)
    with pytest.raises(CanceladoError):
        compilar(cancelado)
    cancelado.informar("Cancelado")
    # Windows no deja borrar un programa en marcha. Si no hay restos, tampoco quedó ninguno corriendo.
    assert list(taller.raiz.glob("auxiliar-*")) == []

    completo = _Anotado()
    auxiliar = compilar(completo)
    completo.informar("Completo")
    assert _FUENTES in cancelado.etapas and _FUENTES not in completo.etapas
    assert asistente.comprobar_equipo(taller).auxiliar == auxiliar
