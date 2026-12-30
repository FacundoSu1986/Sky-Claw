"""Compila de verdad el auxiliar de WB315, con los programas de esta PC y los mismos pasos que el asistente.

Baja las fuentes y las bibliotecas de Internet y tarda unos minutos. Corre en el trabajo Build de la CI, que define
WB315_TEST_TRABAJO. No usa MO2 ni construye ningún parche.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pefile
import pytest
from auxiliares.wb315 import compilar as receta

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
