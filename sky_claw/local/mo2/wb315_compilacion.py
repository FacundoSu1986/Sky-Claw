"""Compila el auxiliar de WB315 en esta PC desde las fuentes GPL ya comprobadas.

La receta corre como un programa aparte y Sky-Claw sólo admite el resultado si sus archivos son exactamente los de
la edición publicada. Por eso exige la misma versión de Python con la que se obtuvo.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sky_claw.local import auto_detect
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wb315_sesion as sesion
from sky_claw.local.mo2.wb315_candidate_lab import external_dll_search
from sky_claw.local.mo2.wb315_taller import Avance, PasoError, Taller
from sky_claw.sin_consola import creationflags_sin_consola

VERSION_PYTHON = "3.11.9"
_PRODUCTO = Path("build/dist/SkyClawWB315LL")
_RUEDAS = 21
#: Con este código la receta avisa que compiló, pero salió un auxiliar distinto de los publicados.
_OTRO_RESULTADO = 3
_ESPACIO = 2**30
_PULSO = 0.5
#: Cada paso de la receta ya tiene su propio límite. Este sólo evita una espera sin fin.
_PLAZO = 6000.0
_SONDA = (
    "import importlib.util as u, json, platform, struct, sys;"
    "print(json.dumps([platform.python_implementation(), platform.python_version(), struct.calcsize('P') * 8,"
    " all(u.find_spec(m) for m in ('pip', 'venv')), 'windowsapps' in sys.base_prefix.lower()]))"
)


@dataclass(frozen=True, slots=True)
class Requisito:
    """``detalle`` dice qué hacer cuando falta."""

    nombre: str
    cumple: bool
    detalle: str
    enlace: str = ""


def _entorno(hogar: Path) -> dict[str, str]:
    """Lo mínimo de Windows. No viajan claves, rutas de herramientas ni ajustes de Python de la persona."""
    env = {k: v for k in (*sesion._VARS_SISTEMA, "TEMP", "TMP") if (v := os.environ.get(k))}
    return {**env, "HOME": str(hogar), "USERPROFILE": str(hogar)}


def _sondear(python: Path) -> list[Any] | None:
    """Pregunta a un intérprete qué es. Ejecutarlo es más fiable que creerle al registro."""
    proceso: subprocess.Popen[bytes] | None = None
    try:
        with external_dll_search():
            proceso = subprocess.Popen(
                [str(python), "-I", "-B", "-c", _SONDA],
                env=_entorno(Path.home()),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags_sin_consola(),
            )
        salida, _ = proceso.communicate(timeout=30)
        respuesta = json.loads(salida)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    finally:
        if proceso is not None:
            with proceso:  # cierra su salida y espera a que termine
                proceso.kill()
    return respuesta if isinstance(respuesta, list) and len(respuesta) == 5 else None


def _objecion(respuesta: list[Any] | None) -> str:
    if respuesta is None:
        return "El que está instalado no respondió."
    implementacion, version, bits, completo, de_la_tienda = respuesta
    if de_la_tienda:
        return "El de Microsoft Store no sirve para esto."
    if implementacion != "CPython":
        return f"Encontré {implementacion}, que no sirve para esto."
    if version != VERSION_PYTHON:
        return f"Encontré la versión {version}."
    if bits != 64:
        return f"El que está instalado es de {bits} bits."
    return "" if completo else "Al que está instalado le falta pip. Reinstalalo con las opciones predeterminadas."


def python_para_compilar() -> tuple[Path | None, Requisito]:
    nombre = f"Python {VERSION_PYTHON} de 64 bits"
    motivo = "No está instalado."
    for python in auto_detect.pythons_registrados(VERSION_PYTHON.rpartition(".")[0]):
        objecion = _objecion(_sondear(python))
        if not objecion:
            return python, Requisito(nombre, True, "")
        motivo = objecion
    return None, Requisito(
        nombre,
        False,
        f"{motivo} Instalá la {VERSION_PYTHON} de python.org y volvé a comprobar.",
        f"https://www.python.org/ftp/python/{VERSION_PYTHON}/python-{VERSION_PYTHON}-amd64.exe",
    )


def visual_c() -> Requisito:
    """El auxiliar usa las bibliotecas de Microsoft que administra Windows. La receta no las incluye."""
    nombre = "Bibliotecas de Visual C++ de 64 bits"
    raiz = os.environ.get("SYSTEMROOT")
    if raiz and all((Path(raiz) / "System32" / n).is_file() for n in ("vcruntime140.dll", "vcruntime140_1.dll")):
        return Requisito(nombre, True, "")
    return Requisito(
        nombre,
        False,
        "Faltan. Instalá la versión X64 desde la página de Microsoft y volvé a comprobar.",
        "https://learn.microsoft.com/es-es/cpp/windows/latest-supported-vc-redist?view=msvc-170",
    )


def espacio(raiz: Path) -> Requisito:
    nombre = f"Espacio libre en {raiz.anchor}"
    try:
        libres = shutil.disk_usage(next(p for p in (raiz, *raiz.parents) if p.exists())).free
    except (OSError, StopIteration):
        return Requisito(nombre, False, "No se pudo medir. Revisá que la unidad esté conectada.")
    if libres < _ESPACIO:
        return Requisito(nombre, False, "Hace falta al menos 1 GB libre. Liberá espacio o elegí otra carpeta.")
    return Requisito(nombre, True, "")


def _admitir(carpeta: Path) -> Path:
    return externo.comprobar_auxiliar(carpeta / _PRODUCTO).parent


def vigente(taller: Taller) -> Path | None:
    """Un auxiliar ya compilado que conserva todos sus archivos."""
    return taller.vigente("auxiliar", _admitir)


def _fase(destino: Path) -> tuple[str, int, int]:
    """La receta no informa su avance. Se deduce de las carpetas que va creando."""
    if (destino / "build/verification.json").exists():
        return "Comprobando el resultado", 0, 0
    if (destino / "build").exists():
        return "Compilando el auxiliar. Puede tardar varios minutos", 0, 0
    if (destino / "src").exists():
        return "Preparando las herramientas de compilación", 0, 0
    if (destino / "ruedas").exists():
        return "Descargando las bibliotecas", sum(1 for _ in (destino / "ruedas").iterdir()), _RUEDAS
    return "Descargando Wrye Bash", 0, 0


def _motivo(registro: Path) -> str:
    lineas = registro.read_text(encoding="utf-8", errors="replace").split("No uses resultados parciales.")
    return f" Motivo: {lineas[-1].strip()[:300]}." if len(lineas) > 1 else ""


def compilar(taller: Taller, python: Path, compilador: Path, avance: Avance) -> Path:
    """Devuelve la carpeta del auxiliar ya comprobada. Cancelar termina el programa y borra ese intento."""
    registro = taller.registro("compilacion")
    with taller.intento("auxiliar") as destino:

        def latido() -> None:
            avance(*_fase(destino))
            avance.esperar(_PULSO)

        opciones = ("--lectura", "--descargar", "--pypi", "--destino", str(destino))
        codigo = taller.correr(
            [str(python), "-I", "-B", "-X", "utf8", str(compilador), *opciones],
            directorio=taller.raiz,
            entorno=_entorno(taller.raiz),
            registro=registro,
            plazo=_PLAZO,
            latido=latido,
        )
        if codigo == _OTRO_RESULTADO:
            raise PasoError(
                "El auxiliar se compiló, pero no es igual a los que admite Sky-Claw. Lo más probable es que el Python "
                f"{VERSION_PYTHON} de esta PC no sea el de python.org. Desinstalalo, instalá el de python.org y volvé a "
                f"intentar. El detalle quedó en {registro}"
            )
        if codigo != 0:
            raise PasoError(
                f"No se pudo compilar el auxiliar.{_motivo(registro)} Revisá la conexión a Internet y el antivirus, "
                f"y volvé a intentar. El detalle quedó en {registro}"
            )
        avance("Comprobando el resultado")
        return _admitir(destino)
