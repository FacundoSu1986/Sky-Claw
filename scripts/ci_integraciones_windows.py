"""Plugin optativo de pytest para el build base de Windows.

Prepara los insumos antes de que los módulos de prueba lean el entorno.
Las descargas quedan en el temporal de esta sesión. Solo el ejecutor de
producción puede lanzar texconv y vuelve a verificar su copia.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import tempfile
import urllib.request
from collections import Counter
from http.client import HTTPException
from pathlib import Path

import pytest
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_fixed

from scripts.registrar_sha256_ejecutable import verificar

RAIZ = Path(__file__).resolve().parents[1]
CASOS = (RAIZ / "tests/integraciones_windows.txt").read_text(encoding="utf-8").splitlines()


@retry(
    stop=stop_after_attempt(3),
    wait=wait_fixed(2),
    retry=retry_if_exception_type((OSError, HTTPException)),
    reraise=True,
)
def _descargar(url: str) -> bytes:
    # Solo los dos orígenes HTTPS fijados abajo. Cada insumo se comprueba por SHA-256 antes de usarlo.
    with urllib.request.urlopen(url, timeout=45) as respuesta:  # nosec B310
        datos: bytes = respuesta.read(2 * 1024 * 1024)
    return datos


def preparar_mopy(mopy: Path) -> None:
    from sky_claw.local.mo2.wb315_candidate_lab import INSTRUMENTED_FILES

    datos = json.loads((RAIZ / "auxiliares/wb315/procedencia.json").read_text(encoding="utf-8"))
    commit = datos["inventario"]["upstream_commit"]
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("Se requiere un commit fijo de Wrye Bash")
    for rel in INSTRUMENTED_FILES:
        fuente = _descargar(f"https://raw.githubusercontent.com/wrye-bash/wrye-bash/{commit}/Mopy/{rel}")
        if hashlib.sha256(fuente).hexdigest() != datos["oficiales"][f"Mopy/{rel}"]:
            raise ValueError(f"SHA-256 distinto del oficial de Wrye Bash para {rel}")
        ruta = mopy / rel
        ruta.parent.mkdir(parents=True, exist_ok=True)
        # La prueba coteja una segunda huella, la del paquete de Windows con CRLF.
        ruta.write_bytes(fuente.replace(b"\n", b"\r\n"))


def pytest_configure(config: pytest.Config) -> None:
    from sky_claw.local.native_parallax.export import TEXCONV_PIN_VIGENTE, verificar_texconv

    exe = RAIZ / "dist/SkyClawApp.exe"
    if verificar(RAIZ / "dist/build-evidence/exe_sha256.json", exe) != 0:
        raise pytest.UsageError("Se requiere el ejecutable verificado de este build")
    if TEXCONV_PIN_VIGENTE is None:
        raise pytest.UsageError("Falta el pin oficial de texconv")

    temporal = tempfile.TemporaryDirectory()
    config.add_cleanup(temporal.cleanup)
    raiz = Path(temporal.name).resolve()
    mopy = raiz / "Mopy"
    preparar_mopy(mopy)
    texconv = raiz / "texconv.exe"
    texconv.write_bytes(_descargar(TEXCONV_PIN_VIGENTE.origen))
    verificar_texconv(texconv)

    entorno = pytest.MonkeyPatch()
    config.add_cleanup(entorno.undo)
    entorno.setenv("WB315_TEST_MOPY", str(mopy))
    entorno.setenv("SKYCLAW_TEXCONV_EXE", str(texconv))
    entorno.setenv("SKYCLAW_FROZEN_EXE", str(exe))
    entorno.setenv("WB315_TEST_TRABAJO", str(raiz / "wb315"))
    config.pluginmanager.register(ControlDeCasos())


class ControlDeCasos:
    """Un skip también puede devolver código cero. Se exige cada caso una sola vez."""

    def __init__(self) -> None:
        self.aprobados: Counter[str] = Counter()
        self.invalidos: set[str] = set()

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if not report.passed or hasattr(report, "wasxfail"):
            self.invalidos.add(report.nodeid)
        elif report.when == "call":
            self.aprobados[report.nodeid] += 1

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if exitstatus != 0:
            return
        esperados = Counter(CASOS)
        if self.invalidos or self.aprobados != esperados:
            print(
                f"Integraciones incompletas. Faltan {esperados - self.aprobados}, "
                f"sobran {self.aprobados - esperados}, inválidos {self.invalidos}",
                file=sys.stderr,
            )
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
