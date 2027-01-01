"""Compila de verdad el auxiliar de WB315, con los programas de esta PC y los mismos pasos que el asistente.

Después construye con él un parche de ejemplo. Baja las fuentes y las bibliotecas de Internet y tarda unos minutos.
Corre en el trabajo Build de la CI, que define WB315_TEST_TRABAJO. No usa el juego, MO2 ni LOOT.
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pefile
import pytest
from auxiliares.wb315 import compilar as receta

from sky_claw.local.mo2 import wb315_asistente as asistente
from sky_claw.local.mo2 import wb315_copia as copia
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wb315_inicio as inicio
from sky_claw.local.mo2.wb315_taller import Avance, CanceladoError, Taller
from sky_claw.local.tools.plugin_semantic_compare import comparar_plugins, leer_estructura
from tests.test_wb315_panel_lectura import _servicio
from tests.test_wb315_prevision import A, B, C, esperado
from tests.test_wb315_vigencia_lectura import _atender, _entradas, _ordenar_lectura
from tests.test_wb315_vigencia_lectura import autoridades as autoridades
from tests.test_wb315_vigencia_lectura import escenario as escenario

#: Las pruebas con un auxiliar de mentira reemplazan estos valores. Acá se usan los del producto.
_REALES = {"_ADMITIDOS": externo._ADMITIDOS, "_CANTIDAD": externo._CANTIDAD}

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


def _dejar_como_otra_pc(auxiliar: Path) -> Path:
    """Los mismos recursos con otra página de códigos, que Windows toma de cada PC. Devuelve la carpeta «build»."""
    exe, build = auxiliar / "SkyClawWB315LL.exe", auxiliar.parents[1]
    pe = pefile.PE(data=exe.read_bytes())
    for tipo in pe.DIRECTORY_ENTRY_RESOURCE.entries:
        for numero in tipo.directory.entries:
            for idioma in numero.directory.entries:
                idioma.data.struct.CodePage = 932
    exe.write_bytes(pe.write())
    informe = json.loads((build / "verification.json").read_bytes())
    informe["files"][exe.name] = hashlib.sha256(exe.read_bytes()).hexdigest()
    (build / "verification.json").write_text(json.dumps(informe), encoding="utf-8")
    return build


@pytest.mark.skipif("WB315_TEST_TRABAJO" not in os.environ, reason="Compila de verdad y necesita Windows e Internet")
@pytest.mark.timeout(900)
def test_se_compila_se_cancela_y_se_reutiliza_con_los_programas_de_esta_pc(taller):
    equipo = asistente.comprobar_equipo(taller)
    assert equipo.auxiliar is None and [r for r in equipo.requisitos if not r.cumple] == []

    def compilar(avance: Avance) -> Path:
        return asistente._compilado(taller, equipo, asistente._con_avance(avance), avance)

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

    # En otra PC el ejecutable puede salir con otros datos de Windows. La receta lo deja igual y Windows lo ejecuta.
    build = _dejar_como_otra_pc(auxiliar)
    assert asistente.comprobar_equipo(taller).auxiliar is None
    receta.igualar(build, receta._entorno(build.parent), lectura=True)
    assert "compiled_exe_sha256" in json.loads((build / "verification.json").read_bytes())
    assert asistente.comprobar_equipo(taller).auxiliar == auxiliar


def _bsa(tablas: dict[str, bytes]) -> bytes:
    """El archivo más chico de Skyrim SE que lee Wrye Bash. Las tablas van en marcos LZ4, como en los del juego."""
    carpeta, nombres = b"strings\0", b"".join(n.encode() + b"\0" for n in tablas)
    inicio_datos = 61 + len(carpeta) + 16 * len(tablas) + len(nombres)
    filas = datos = b""
    for i, tabla in enumerate(tablas.values()):
        marco = bytes.fromhex("04224d18604082") + struct.pack("<I", 1 << 31 | len(tabla)) + tabla + bytes(4)
        filas += struct.pack("<QII", i, 4 + len(marco), inicio_datos + len(datos))
        datos += struct.pack("<I", len(tabla)) + marco
    cabecera = struct.pack("<4s8I", b"BSA\0", 105, 36, 0b111, 1, len(tablas), len(carpeta), len(nombres), 0)
    registro = struct.pack("<QIIQ", 0, len(tablas), 0, 60 + len(nombres))
    return cabecera + registro + bytes([len(carpeta)]) + carpeta + filas + nombres + datos


@pytest.mark.skipif("WB315_TEST_TRABAJO" not in os.environ, reason="Usa el auxiliar que compila la prueba anterior")
@pytest.mark.timeout(600)
async def test_el_auxiliar_compilado_construye_el_parche_previsto(taller, escenario, monkeypatch, tmp_path):
    """MO2 y el orden de LOOT son dobles. El auxiliar, su Job, el cotejo y el historial son los del producto."""
    d = escenario
    for nombre, valor in _REALES.items():
        monkeypatch.setattr(externo, nombre, valor)
    d.auxiliar = asistente.comprobar_equipo(taller).auxiliar
    assert d.auxiliar is not None
    tablas = dict.fromkeys(copia.RECURSOS["tables"], bytes(8))
    archivo = d.mo / "mods/Mayor" / copia.RECURSOS["archive"]
    archivo.write_bytes(_bsa(tablas))
    monkeypatch.setitem(copia.RECURSOS, "sha256", hashlib.sha256(archivo.read_bytes()).hexdigest())
    monkeypatch.setitem(copia.RECURSOS, "tables", {n: hashlib.sha256(b).hexdigest() for n, b in tablas.items()})
    antes = _entradas(d)
    servicio = _servicio(d, salida=taller.raiz.with_name("Trabajos Ñ"))
    await _ordenar_lectura(d)

    async def aprobar(_perfil: str) -> None:
        return None

    comienzo = time.monotonic()
    async with _atender(d):
        resultado = await servicio.ejecutar_fase_asistida(profile=d.perfil, aprobar_construccion=aprobar)
    sys.stderr.write(f"[wb315 nativo] Parche de ejemplo en {time.monotonic() - comienzo:.0f} s\n")
    for informe in sorted(d.salida.glob("wb315-*/reports/*/motor.err")):
        sys.stderr.write(f"[wb315 nativo] {informe.name}\n{informe.read_text('utf-8', 'replace')[-1500:]}\n")
    assert resultado["reason"] == "Stage6ActivacionPendiente", resultado
    assert resultado["artifact_verified"] is True and resultado["patch_inactive"] is True
    referencia = tmp_path / "esperado.esp"
    referencia.write_bytes(esperado((A, B, C)))
    assert comparar_plugins(leer_estructura(referencia), leer_estructura(Path(resultado["artefacto"]))).equivalentes
    assert _entradas(d) == antes

    # Con la ruta más larga que admite el asistente, los archivos de una corrida entran en los límites de Windows.
    base = inicio._LARGO_MAXIMO + len("\\WB315\\salida\\")
    for ruta in d.salida.rglob("*"):
        assert base + len(str(ruta.relative_to(d.salida))) < (248 if ruta.is_dir() else 260), ruta
