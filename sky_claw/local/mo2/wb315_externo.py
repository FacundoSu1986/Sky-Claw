"""Diagnóstico local de la edición de lectura de WB315.

No instala, inicia ni autoriza herramientas. El análisis del perfil en disco
no reemplaza el orden vigente de LOOT, la respuesta de MO2 ni la aprobación.
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sky_claw.local.mo2 import wb315_autoperfil as auto
from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_copia as copia
from sky_claw.local.mo2 import wb315_perfil as perfiles
from sky_claw.local.mo2 import wb315_primarios as primarios
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2 import wb315_vista as vista
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError
from sky_claw.local.mo2.wrye_bash_contract import _path

if TYPE_CHECKING:
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker

VERSION = "315.0.63.1"
_CANTIDAD = 327
# Ejecutable e inventario completo de cada resultado conocido de la misma receta. El primero salió de la PC donde se
# probó con MO2. El segundo sale en cualquier Windows con el Python de python.org.
_ADMITIDOS = (
    (
        "cd854c15d2ae0a8662aa29f9f863f7ce76a04d31a1be2d9a0a3f40f4b72c729a",
        "70a59563e81a0ddc4dd67a2303d715f942cb2da5f584833718ef31e8fb57dc99",
    ),
    (
        "5042704c130915e55b42d32827cfeab7830461ed789806eb9ea37c1ba955cf86",
        "aed8f0a0134cceda69c88dfc427c3d0ffa7a786d4899be92856d7454d0e06453",
    ),
)
_EXE = "SkyClawWB315LL.exe"
_EXT = (".esp", ".esm", ".esl")


class DiagnosticoIncompletoError(ValueError):
    """Mensaje para mostrar al operador sin exponer datos del perfil."""


def comprobar_auxiliar(directorio: Path) -> Path:
    """Comparar los archivos directamente, nunca confiar en un verification.json del usuario."""
    carpeta = _path(directorio)
    if not carpeta.is_dir() or not _path(carpeta / _EXE).is_file():
        raise DiagnosticoIncompletoError("Elegí la carpeta completa de SkyClawWB315LL.")
    censo = tx.inventory(carpeta)
    archivos = {k: v for k, v in censo.items() if not k.endswith("/")}
    esperados = {p.as_posix() + "/" for k in archivos for p in Path(k).parents if p != Path(".")}
    inventario = json.dumps(archivos, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    if (
        len(archivos) != _CANTIDAD
        or set(censo) - archivos.keys() != esperados
        or (archivos.get(_EXE), hashlib.sha256(inventario).hexdigest()) not in _ADMITIDOS
    ):
        raise DiagnosticoIncompletoError(f"El inventario del auxiliar no coincide con la edición {VERSION}.")
    return carpeta / _EXE


@dataclass(frozen=True, slots=True)
class Diagnostico:
    perfil: str
    mods: int
    activos: int
    inactivos: int
    archivos: int
    fuentes: int
    registros: int

    @property
    def sesion_acreditada(self) -> Literal[False]:
        return False


def _config_ini(p: Path) -> configparser.ConfigParser:
    cfg = configparser.ConfigParser(interpolation=None, strict=True)
    if p.stat().st_size > 2**20:
        raise DiagnosticoIncompletoError("Configuración de perfil demasiado grande.")
    datos = p.read_bytes()
    try:
        cfg.read_string(datos.decode("utf-8-sig"))
    except UnicodeDecodeError:
        cfg.read_string(datos.decode("cp1252"))
    return cfg


def ini_para_ordenar(mo: Path, perfil: str) -> bool:
    """MO2 2.5.2 puede completar la sección Launcher al abrir la primera herramienta."""
    try:
        cfg = _config_ini(_path(perfiles.carpeta(_path(mo), perfil) / "Skyrim.ini"))
    except (OSError, ValueError, configparser.Error):
        return False
    lanzadores = [s for s in cfg.sections() if s.casefold() == "launcher"]
    return (
        len(lanzadores) == 1
        and "benablefileselection" not in cfg.defaults()
        and cfg.get(lanzadores[0], "bEnableFileSelection", fallback="") == "1"
    )


def _inis(directorio: Path) -> tuple[Path, ...]:
    archivos = []
    for nombre in ("Skyrim.ini", "SkyrimCustom.ini", "SkyrimPrefs.ini"):
        p = _path(directorio / nombre)
        if not p.exists():
            continue
        cfg = _config_ini(p)
        for seccion in cfg.sections():
            if cfg.get(seccion, "sLanguage", fallback="english").strip().lower() != "english":
                raise DiagnosticoIncompletoError("Esta edición sólo ha sido probada con tablas en inglés.")
        archivos.append(p)
    return tuple(archivos)


def ini_del_perfil(mo: Path, perfil: str, entradas: dict[str, vista.Entrada]) -> bytes:
    """La vista indica disponibilidad. Sólo el perfil declara el archivo de interfaz."""
    from sky_claw.local.mo2.wb315_idioma import INTERFAZ
    from sky_claw.local.mo2.wb315_recursos import bsas_en_ini

    inis = _inis(perfiles.carpeta(_path(mo), perfil))
    salida = b"[General]\r\nsLanguage=ENGLISH\r\n"
    if INTERFAZ.lower() in entradas:
        if not any(INTERFAZ.lower() in bsas_en_ini(ini) for ini in inis):
            raise DiagnosticoIncompletoError("El BSA de interfaz no está declarado en los INI del perfil elegido.")
        salida += b"[Archive]\r\nsResourceArchiveList=" + INTERFAZ.encode("ascii") + b"\r\n"
    return salida


def _tablas_en_bsa(entradas: dict[str, vista.Entrada]) -> dict[str, dict[str, str]]:
    from sky_claw.local.mo2.wb315_idioma import BSA_INGLES

    resultado: dict[str, dict[str, str]] = {}
    for clave, entrada in entradas.items():
        if not clave.endswith(".bsa") or clave == str(copia.RECURSOS["archive"]).lower():
            continue
        conocido = BSA_INGLES.get(entrada.ruta)
        if conocido is None or conocido[0] != entrada.sha256:
            raise DiagnosticoIncompletoError("El BSA de idioma no corresponde a una edición verificada.")
        for nombre, huella in conocido[1].items():
            ruta = "strings/" + nombre
            if ruta in resultado:
                raise DiagnosticoIncompletoError("Se encontró una tabla de idioma ambigua.")
            resultado[ruta] = {"source": entrada.ruta, "sha256": huella}
    return resultado


def tablas_verificables(orden: tuple[str, ...], entradas: dict[str, vista.Entrada]) -> dict[str, dict[str, str]]:
    from sky_claw.local.mo2.wb315_recursos import plugin_es_localizado

    # No se aprende ninguna huella de la salida del motor que se está cotejando.
    archivo = str(copia.RECURSOS["archive"])
    bsa = entradas.get(archivo.lower())
    if bsa is None or bsa.ruta != archivo or bsa.sha256 != copia.RECURSOS["sha256"]:
        raise DiagnosticoIncompletoError("Se necesita el archivo de idioma admitido de Survival Mode.")
    tablas = copia.RECURSOS["tables"]
    if not isinstance(tablas, dict) or len(tablas) != 3:
        raise DiagnosticoIncompletoError("Inventario de tablas de idioma incorrecto")
    requeridos = {"strings/" + n: {"source": archivo, "sha256": h} for n, h in tablas.items()}
    comprimidas = _tablas_en_bsa(entradas)
    if requeridos.keys() & (entradas.keys() | comprimidas.keys()):
        raise DiagnosticoIncompletoError("Hay una segunda fuente para las tablas de idioma de Survival Mode.")
    for nombre in orden:
        if not plugin_es_localizado(entradas[nombre.lower()].archivo):
            continue
        for ext in (".strings", ".ilstrings", ".dlstrings"):
            clave = "strings/" + Path(nombre).stem.lower() + "_english" + ext
            if clave in requeridos:
                continue
            if clave in entradas:
                requeridos[clave] = {"source": "loose", "sha256": entradas[clave].sha256}
            elif clave in comprimidas:
                requeridos[clave] = comprimidas[clave]
            else:
                raise DiagnosticoIncompletoError("Tabla de idioma sin correspondencia independiente")
    return requeridos


@dataclass(frozen=True, slots=True)
class Lectura:
    diagnostico: Diagnostico
    rutas: tuple[str, ...]
    vista: str
    disco: str


@dataclass(frozen=True, slots=True)
class Coincidencia:
    """Evidencia puntual. No es una autorización ni un informe de LOOT."""

    diagnostico: Diagnostico
    vista: str
    disco: str

    @property
    def cotejos(self) -> Literal[2]:
        return 2

    @property
    def puede_construir(self) -> Literal[False]:
        return False


def inspeccionar(mo: Path, juego: Path, perfil: str) -> Diagnostico:
    """Comprobar una instalación portable y el subconjunto para listas. No abre MO2."""
    return _leer(mo, juego, perfil).diagnostico


@dataclass(frozen=True, slots=True)
class _Muestra:
    """Datos de la misma pasada. Sólo Lectura, inmutable, sale de la reserva."""

    lectura: Lectura
    lista: auto.ListaCalculada
    entradas: dict[str, vista.Entrada]
    respuesta: dict[str, Any]


def _leer(mo: Path, juego: Path, perfil: str) -> Lectura:
    return _capturar(mo, juego, perfil).lectura


@dataclass(frozen=True, slots=True)
class InventarioPerfil:
    """Datos compartidos con el ordenamiento. No requiere calcular aún las listas niveladas."""

    seleccion: primarios.SeleccionExterna
    orden: perfiles.Orden
    mods: tuple[str, ...]
    entradas: dict[str, vista.Entrada]
    respuesta: dict[str, Any]
    testigos: tuple[Path, ...]
    mods_dir: Path

    def comprobar_seleccion(self, juego: Path) -> None:
        if self.seleccion != primarios.capturar(self.testigos[0].parent, juego):
            raise DiagnosticoIncompletoError("El orden o la declaración de primarios cambió durante la lectura.")

    def huellas(self) -> dict[str, Any]:
        return {
            "perfil": {p.name.lower(): lab.digest(_path(p)) for p in self.testigos},
            "seleccion": self.seleccion.huellas(),
            "entradas": {k: e.sha256 for k, e in self.entradas.items()},
            "mods": self.mods,
        }


def validar_instancia(mo: Path, juego: Path, perfil: str) -> Path:
    mo, juego = _path(mo), _path(juego)
    if mo.is_relative_to(juego) or juego.is_relative_to(mo) or not _path(mo / "portable.txt").is_file():
        raise DiagnosticoIncompletoError("Se requieren una instancia portable y una carpeta de juego separada.")
    for archivo, esperado in puente.ORIGINALES.items():
        if lab.digest(_path(mo / archivo)) != esperado:
            raise DiagnosticoIncompletoError("Los componentes de MO2 no coinciden con la versión original admitida.")
    return lab.exigir_ini_instancia(mo, juego, perfil, desde_perfil=True)


def inventario_perfil(mo: Path, juego: Path, perfil: str) -> InventarioPerfil:
    mo, juego = _path(mo), _path(juego)
    mods_dir = validar_instancia(mo, juego, perfil)
    carpeta = perfiles.carpeta(mo, perfil)
    lista = _path(carpeta / "modlist.txt")
    if lista.stat().st_size > 1024**2:
        raise DiagnosticoIncompletoError("Lista de mods demasiado grande.")
    try:
        seleccion = primarios.capturar(carpeta, juego)
        orden = seleccion.orden()
    except (OSError, ValueError) as exc:
        raise DiagnosticoIncompletoError(
            "Revisá el orden y la activación en MO2. El perfil debe concordar con los primarios de Skyrim.ccc."
        ) from exc
    mods = vista.habilitados(mo, perfil)
    if not mods:
        raise DiagnosticoIncompletoError("El perfil no tiene mods habilitados.")
    entradas = vista.resolver(mo, juego / "Data", perfil=perfil, solo_wb315=True, inis_juego=_inis(carpeta))
    if set(orden.orden) != {e.ruta for n, e in entradas.items() if n.endswith(_EXT)}:
        raise DiagnosticoIncompletoError("Los plugins del perfil y los archivos disponibles difieren.")
    puente.paginas([e.ruta for _, e in sorted(entradas.items())])
    respuesta = {
        "perfil": perfil,
        "orden": {**{n.lower(): i for i, n in enumerate(orden.activos)}, **{n.lower(): -1 for n in orden.inactivos}},
        "archivos": {k: str(e.archivo) for k, e in entradas.items()},
    }
    testigos = (lista, mo / "ModOrganizer.ini", *_inis(carpeta))
    return InventarioPerfil(seleccion, orden, mods, entradas, respuesta, testigos, mods_dir)


def _capturar(mo: Path, juego: Path, perfil: str) -> _Muestra:
    from sky_claw.local.mo2 import wb315_prevision as modelo
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa

    mo, juego = _path(mo), _path(juego)
    datos = inventario_perfil(mo, juego, perfil)
    lista, orden, mods = datos.testigos[0], datos.orden, datos.mods
    entradas, respuesta = datos.entradas, datos.respuesta
    ini_del_perfil(mo, perfil, entradas)
    tablas_verificables(orden.orden, entradas)
    fuentes, prevista = auto.comprobar_entradas(orden, entradas, lista)
    resumen = Diagnostico(
        perfil,
        len(mods),
        len(orden.activos),
        len(orden.inactivos),
        len(entradas),
        len(fuentes),
        len(prevista.registros),
    )
    datos.comprobar_seleccion(juego)
    disco = lab._pin_canonico(datos.huellas())
    lectura = Lectura(
        resumen, tuple(e.ruta for _, e in sorted(entradas.items())), vista_activa.huella(mo, juego, respuesta), disco
    )
    calculada = auto.ListaCalculada(
        orden.orden, orden.inactivos, perfil, mods, fuentes, disco, modelo.huella(prevista), prevista
    )
    return _Muestra(lectura, calculada, entradas, respuesta)


def _seleccion(auxiliar: Path, mo: Path, juego: Path, perfil: str) -> _Muestra:
    comprobar_auxiliar(auxiliar)
    return _capturar(mo, juego, perfil)


@asynccontextmanager
async def _vista_bajo_prestamo(
    broker: VfsExecutionBroker, auxiliar: Path, mo: Path, juego: Path, perfil: str
) -> AsyncIterator[tuple[int, _Muestra]]:
    """El llamador ya tiene el préstamo. La segunda lectura abarca su trabajo de sólo lectura."""
    muestra = await tx.fenced_io(_seleccion, auxiliar, mo, juego, perfil)
    lectura = muestra.lectura
    turno, huella = await broker.consultar_vista_wb315(mo, perfil, list(lectura.rutas))
    if type(turno) is not int or turno <= 0 or huella != lectura.vista:
        raise DiagnosticoIncompletoError("La selección en MO2 y la del perfil en disco difieren.")
    yield turno, muestra
    segunda = await broker.consultar_vista_wb315(mo, perfil, list(lectura.rutas))
    if segunda != (turno, huella):
        raise DiagnosticoIncompletoError("MO2 cambió de sesión o de selección durante la consulta.")
    actual = await tx.fenced_io(_seleccion, auxiliar, mo, juego, perfil)
    if actual.lectura != lectura:
        raise DiagnosticoIncompletoError("Los archivos o la prioridad cambiaron durante la consulta.")
    broker.exigir_vista_vigente_wb315(turno)


async def contrastar_sesion(
    broker: VfsExecutionBroker, auxiliar: Path, mo: Path, juego: Path, perfil: str
) -> Coincidencia:
    """Consulta en una reserva del propio broker. Sólo lectura de datos y API de MO2."""
    async with (
        broker.prestamo_etapa6(construir=False),
        _vista_bajo_prestamo(broker, auxiliar, mo, juego, perfil) as (_, muestra),
    ):
        lectura = muestra.lectura
    return Coincidencia(lectura.diagnostico, lectura.vista, lectura.disco)


def _estado_puente(mo: Path) -> tuple[str, Path]:
    """El diagnóstico independiente y la revisión con el broker usan el mismo descriptor."""
    from sky_claw.config import Config
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id

    ident = vfs_instance_id(mo)
    return ident, _path(Config.DEFAULT_CONFIG_DIR / "vfs_bridge" / ident)


def _estado_independiente(auxiliar: Path, mo: Path, juego: Path, perfil: str) -> tuple[str, Path]:
    from sky_claw.local.mo2.bridge_bundle import digest_del_bundle_del_producto
    from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION

    # Verificar el origen antes de adquirir la instancia o escribir el descriptor.
    _seleccion(auxiliar, mo, juego, perfil)
    ident, estado = _estado_puente(mo)
    for raiz in (mo, juego, auxiliar):
        if estado.is_relative_to(raiz) or raiz.is_relative_to(estado):
            raise DiagnosticoIncompletoError("La carpeta de estado se superpone con los datos.")
    ubicacion = _path(mo / "plugins/skyclaw_bridge/bridge_config.json")
    motivo = "El puente de MO2 original debe corresponder a esta versión, instancia y cuenta de Windows."
    if not ubicacion.is_file() or ubicacion.stat().st_size > 65536:
        raise DiagnosticoIncompletoError(motivo)
    cfg = json.loads(ubicacion.read_bytes())
    if (
        not isinstance(cfg, dict)
        or set(cfg)
        != {"protocol_version", "instance_id", "descriptor_path", "worker_executable", "worker_prefix", "bundle_digest"}
        or type(cfg["protocol_version"]) is not int
        or cfg["protocol_version"] != VFS_PROTOCOL_VERSION
        or cfg["bundle_digest"] != digest_del_bundle_del_producto()
        or cfg["instance_id"] != ident
        or not isinstance(cfg["descriptor_path"], str)
        or Path(cfg["descriptor_path"]) != estado / (ident + ".json")
    ):
        raise DiagnosticoIncompletoError(motivo)
    return ident, estado


async def _consulta_independiente(auxiliar: Path, mo: Path, juego: Path, perfil: str) -> Coincidencia:
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker

    ident, estado = await tx.fenced_io(_estado_independiente, auxiliar, mo, juego, perfil)
    broker = VfsExecutionBroker(instance_id=ident, state_dir=estado, mo2_root=mo)
    await broker.start()
    try:
        return await contrastar_sesion(broker, auxiliar, mo, juego, perfil)
    finally:
        await broker.close()


def main(argv: list[str] | None = None) -> int:
    import asyncio

    from sky_claw.local.mo2.ganadores import GanadoresError
    from sky_claw.local.mo2.vfs_broker import VfsBrokerError

    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--auxiliar", type=Path, required=True, help="Carpeta completa de SkyClawWB315LL")
    cli.add_argument("--mo2", type=Path, help="Instancia portable de MO2 original 2.5.2")
    cli.add_argument("--juego", type=Path, help="Carpeta de Skyrim SE que contiene Data")
    cli.add_argument("--perfil", help="Nombre exacto del perfil seleccionado")
    cli.add_argument(
        "--sesion",
        action="store_true",
        help="Abrir el broker de diagnóstico para un MO2 ya abierto. Sky-Claw debe estar cerrado.",
    )
    args = cli.parse_args(argv)
    partes = (args.mo2, args.juego, args.perfil)
    if (args.sesion or any(v is not None for v in partes)) and not all(partes):
        cli.error("Indicá --mo2, --juego y --perfil juntos.")
    motivo = "Elegí la carpeta completa del auxiliar compilado localmente."
    try:
        comprobar_auxiliar(args.auxiliar)
        print(f"Auxiliar {VERSION} comprobado con sus {_CANTIDAD} archivos.")
        if args.mo2 is not None:
            motivo = "Revisá el perfil de MO2, los archivos ganadores y el orden de los plugins."
            if args.sesion:
                motivo = "No se pudo consultar el puente. Verificá la instancia, el perfil, los INI locales y que sólo MO2 esté abierto."
                r = asyncio.run(_consulta_independiente(args.auxiliar, args.mo2, args.juego, args.perfil)).diagnostico
            else:
                r = inspeccionar(args.mo2, args.juego, args.perfil)
            print(f"Lectura preliminar de {r.mods} mods, {r.activos} plugins activos y {r.inactivos} inactivos.")
            print(f"Se analizaron {r.archivos} archivos. Hay {r.fuentes} fuentes y {r.registros} registros previstos.")
    except (OSError, ValueError, configparser.Error, VfsAttestationError, GanadoresError, VfsBrokerError) as exc:
        if isinstance(exc, DiagnosticoIncompletoError):
            motivo = str(exc)
        elif str(exc) == "Overwrite ocupado":
            motivo = "Overwrite está ocupado. Elegí una instancia de prueba con Overwrite vacío."
        print(f"Diagnóstico incompleto. {motivo}", file=sys.stderr)
        return 1
    if args.sesion:
        print(
            "Vista contrastada dos veces con MO2. Faltan LOOT y la autorización de construcción. No se generó un parche."
        )
    else:
        print(
            "Sólo diagnóstico. Faltan la sesión del puente, la comprobación de LOOT y la autorización de construcción."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
