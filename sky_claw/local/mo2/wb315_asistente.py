"""Prepara una copia de WB315 de principio a fin con un solo pedido de la persona.

Baja las fuentes GPL, las compila aparte, guarda este programa junto al auxiliar e instala el puente en la copia. No
construye ni activa ningún parche. Eso conserva su propia aprobación en el Panel de la copia.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import shutil
import sys
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from sky_claw.config import SystemPaths
from sky_claw.local.frozen_runtime.errors import FrozenRuntimeError
from sky_claw.local.frozen_runtime.state import write_json_atomic
from sky_claw.local.loot.masterlist_provision import GatewayMasterlistFetcher, LootMasterlistError, MasterlistFetcher
from sky_claw.local.mo2 import wb315_compilacion as compilacion
from sky_claw.local.mo2 import wb315_inicio as inicio
from sky_claw.local.mo2 import wb315_receta as receta
from sky_claw.local.mo2.wb315_candidate_lab import digest
from sky_claw.local.mo2.wb315_compilacion import Requisito
from sky_claw.local.mo2.wb315_taller import Avance, CanceladoError, PasoError, Taller, ruta_escrita
from sky_claw.local.mo2.wrye_bash_contract import _path

logger = logging.getLogger(__name__)

Descarga = Callable[[str], Coroutine[Any, Any, bytes]]

PROGRAMA = "SkyClawApp.exe"
PREFIJO_PROGRAMA = "programa-"
_MEMORIA = "wb315_asistente.json"
_PULSO = 0.5
_PLAZO_PUENTE = 600.0


class Instaladas(NamedTuple):
    """Lo que Sky-Claw administra siempre. ``datos`` tiene los perfiles y no siempre está donde se instaló MO2."""

    mo2: Path | None = None
    skyrim: Path | None = None
    datos: Path | None = None
    mods: Path | None = None


@dataclass(frozen=True, slots=True)
class Equipo:
    """Qué hay en esta PC. Python sólo hace falta mientras no haya un auxiliar compilado."""

    auxiliar: Path | None
    python: Path | None
    requisitos: tuple[Requisito, ...]


@dataclass(frozen=True, slots=True)
class Revisado:
    """``copia`` falta mientras haya un ``problema`` que corregir en ella."""

    copia: inicio.Revision | None
    problema: str = ""
    requisitos: tuple[Requisito, ...] = ()
    #: Se autoriza junto con lo demás. Otra carpeta de trabajo es otra revisión.
    trabajo: str = ""

    @property
    def lista(self) -> bool:
        return self.copia is not None and all(r.cumple for r in self.requisitos)


@dataclass(frozen=True, slots=True)
class Preparacion:
    """``apartado`` es la carpeta donde quedó un intento anterior, si había uno."""

    apartado: Path | None
    avisos: tuple[str, ...]


# ── Lo que rellena la pantalla ────────────────────────────────────────────────


def recordado() -> tuple[str, str]:
    """La copia y la carpeta de trabajo de la última vez. Todo se vuelve a comprobar."""
    try:
        datos = json.loads((SystemPaths.runtime_state_dir() / _MEMORIA).read_bytes())
        copia, trabajo = datos["copia"], datos["trabajo"]
    except (OSError, ValueError, KeyError, TypeError):
        return "", ""
    return (copia, trabajo) if isinstance(copia, str) and isinstance(trabajo, str) else ("", "")


def recordar(copia: Path, trabajo: Path) -> None:
    carpeta = SystemPaths.runtime_state_dir()
    try:
        carpeta.mkdir(parents=True, exist_ok=True)
        write_json_atomic(carpeta / _MEMORIA, {"copia": str(copia), "trabajo": str(trabajo)})
    except (OSError, FrozenRuntimeError) as exc:
        logger.warning("No se pudieron recordar las carpetas de WB315 (%s)", type(exc).__name__)


def sugerir_trabajo(copia: str) -> str:
    """En la unidad de la copia y con un nombre corto, porque la compilación crea rutas largas.

    Se llama mientras la persona escribe. Por eso mira sólo el texto y no el disco.
    """
    ruta = Path(copia.strip().strip('"').strip())
    return str(Path(ruta.anchor) / "SkyClaw-WB315") if ruta.is_absolute() and "\\\\" not in ruta.anchor else ""


# ── Revisar ───────────────────────────────────────────────────────────────────


def exigir_independiente(raiz: Path, instaladas: Iterable[Path | None]) -> None:
    """La instalación que Sky-Claw ya administra no puede ser la copia ni contenerla."""
    for instalada in instaladas:
        if instalada is None or not instalada.is_absolute():
            continue
        real = Path(os.path.realpath(instalada))
        if real.is_relative_to(raiz) or raiz.is_relative_to(real):
            raise PasoError("Esa carpeta contiene la instalación que ya usás. Elegí una copia aparte.")


def comprobar_equipo(taller: Taller) -> Equipo:
    if (auxiliar := compilacion.vigente(taller)) is not None:
        listo = Requisito("Auxiliar de WB315", True, "Ya está compilado.")
        return Equipo(auxiliar, None, (listo, compilacion.visual_c()))
    python, requisito = compilacion.python_para_compilar()
    return Equipo(None, python, (requisito, compilacion.visual_c(), compilacion.espacio(taller.raiz)))


def revisar(copia: str, trabajo: str, instaladas: Iterable[Path | None]) -> Revisado:
    """No escribe nada. Junta lo que falta en la copia y en el equipo para corregirlo de una sola vez."""
    try:
        raiz = ruta_escrita(copia)
    except PasoError as exc:
        return Revisado(None, str(exc))
    revision, problema = None, ""
    try:
        exigir_independiente(raiz, instaladas)
        revision = inicio.revisar(str(raiz))
    except Exception as exc:
        logger.warning("La copia de WB315 no se admitió (%s)", type(exc).__name__, exc_info=True)
        problema = explicar(exc)
    if revision is not None and revision.situacion == "preparada":
        return Revisado(revision, trabajo=trabajo)
    try:
        requisitos = comprobar_equipo(Taller.ubicar(trabajo, fuera_de=raiz)).requisitos
    except Exception as exc:
        logger.warning("No se pudo revisar el equipo para WB315 (%s)", type(exc).__name__, exc_info=True)
        requisitos = (Requisito("Carpeta de trabajo", False, explicar(exc)),)
    return Revisado(revision, problema, requisitos, trabajo)


# ── Preparar ──────────────────────────────────────────────────────────────────


def _descargador() -> MasterlistFetcher:
    from sky_claw.app.security.network_gateway import NetworkGateway

    return GatewayMasterlistFetcher(NetworkGateway())


def _con_avance(avance: Avance) -> Descarga:
    """Cancelar no espera a que termine la descarga en curso."""
    descargar = _descargador()

    async def bajar(url: str) -> bytes:
        tarea = asyncio.ensure_future(descargar(url))
        try:
            while not tarea.done():
                avance.esperar(0)
                await asyncio.wait({tarea}, timeout=_PULSO)
            return tarea.result()
        finally:
            tarea.cancel()

    return bajar


def _compilado(taller: Taller, equipo: Equipo, bajar: Descarga, avance: Avance) -> Path:
    if equipo.auxiliar is not None:
        return equipo.auxiliar
    assert equipo.python is not None  # sin él, los requisitos ya habrían detenido la preparación

    def fuente(url: str) -> bytes:
        try:
            return asyncio.run(bajar(url))
        except CanceladoError:
            raise
        except Exception as exc:
            raise PasoError(
                "No se pudieron descargar las fuentes del auxiliar. Revisá la conexión a Internet y volvé a intentar."
            ) from exc

    return compilacion.compilar(taller, equipo.python, receta.obtener(taller, fuente, avance), avance)


def _fijar_programa(taller: Taller) -> Path:
    """La copia queda ligada a este archivo. Guardarlo aparte permite actualizar Sky-Claw sin invalidarla."""
    actual = Path(sys.executable)
    huella = digest(actual)

    def admitir(carpeta: Path) -> Path:
        guardado = _path(carpeta / PROGRAMA)
        if digest(guardado) != huella:
            raise ValueError("El programa guardado es otro.")
        return guardado

    prefijo = PREFIJO_PROGRAMA + huella[:12]
    if (guardado := taller.vigente(prefijo, admitir)) is not None:
        return guardado
    with taller.intento(prefijo) as carpeta:
        carpeta.mkdir()
        shutil.copyfile(actual, carpeta / PROGRAMA)
        return admitir(carpeta)


def _preparar(revision: inicio.Revision, trabajo: str, avance: Avance) -> Preparacion:
    avance("Revisando la copia")
    if revision.situacion == "preparada":
        raise PasoError("Esta copia ya está preparada. Podés abrir su Panel.")
    if inicio.revisar(str(revision.raiz)) != revision:
        raise PasoError("La copia cambió después de revisarla. Volvé a revisarla antes de prepararla.")
    taller = Taller.abrir(trabajo, fuera_de=revision.raiz)
    recordar(revision.raiz, taller.raiz)
    avance("Revisando el equipo")
    equipo = comprobar_equipo(taller)
    if falta := next((r for r in equipo.requisitos if not r.cumple), None):
        raise PasoError(f"{falta.nombre}: {falta.detalle}")
    bajar = _con_avance(avance)
    auxiliar = _compilado(taller, equipo, bajar, avance)
    avance("Guardando una copia de este programa")
    programa = _fijar_programa(taller)
    avance("Creando la carpeta privada de la copia")
    apartado = inicio.apartar(str(revision.raiz))
    avisos: list[str] = []

    async def lista(url: str) -> bytes:
        avance("Descargando las listas de LOOT")
        return await bajar(url)

    def instalar(puente: inicio.Lanzamiento) -> int:
        registro = taller.registro("puente")

        def latido() -> None:
            avance("Instalando el puente en la copia de MO2")
            avance.esperar(_PULSO)

        codigo = taller.correr(
            puente.comando,
            directorio=puente.directorio,
            entorno=puente.entorno,
            registro=registro,
            plazo=_PLAZO_PUENTE,
            latido=latido,
        )
        if codigo != 0:
            raise PasoError(f"No se pudo instalar el puente en la copia de MO2. El detalle quedó en {registro}")
        return codigo

    inicio.preparar(
        inicio.Solicitud(str(revision.raiz), revision.perfil, str(programa), str(auxiliar)),
        instalar=instalar,
        listas=None,
        descargar=lista,
        avisar=avisos.append,
    )
    return Preparacion(apartado, tuple(avisos))


def preparar(revision: inicio.Revision, trabajo: str, avance: Avance) -> Preparacion:
    """Una preparación cortada se retoma con el mismo pedido. Lo que ya quedó completo no se repite."""
    try:
        return _preparar(revision, trabajo, avance)
    except Exception as exc:
        # La descarga de listas envuelve cualquier excepción. Decide lo que pidió la persona.
        if avance.cancelado and not isinstance(exc, CanceladoError):
            raise CanceladoError from exc
        raise


def explicar(exc: BaseException) -> str:
    """El motivo en palabras de la persona. El detalle técnico queda en el registro."""
    if isinstance(exc, LootMasterlistError):
        return f"No se pudieron obtener las listas de LOOT. Revisá la conexión a Internet y volvé a intentar. {exc}"
    # Los avisos propios son ``ValueError`` y ya están escritos para la persona. Los de Python, no.
    if isinstance(exc, ValueError) and str(exc) and not isinstance(exc, UnicodeError | json.JSONDecodeError):
        return str(exc)
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC:
            return "No hay espacio suficiente en la unidad. Liberá espacio y volvé a intentar."
        if isinstance(exc, FileNotFoundError) and exc.filename:
            return (
                f"No se encontró «{exc.filename}». Si es de la copia, abrí su MO2, elegí tu perfil y cerralo, o volvé "
                "a copiar ese archivo."
            )
        archivo = f" «{exc.filename}»" if exc.filename else " uno de los archivos"
        return f"Windows no permitió usar{archivo}. Cerrá MO2, LOOT y Skyrim, y volvé a intentar."
    return "Falló un paso que no se esperaba. Volvé a intentar. El detalle quedó en el registro de Sky-Claw."
