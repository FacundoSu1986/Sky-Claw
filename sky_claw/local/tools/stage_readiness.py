"""Primitivas de identidad para la evaluación de frescura del DAG.

La huella por sí sola no acredita que una etapa haya sido completada.
"""

from __future__ import annotations

import contextlib
import enum
import hashlib
import logging
import os
import pathlib
import stat
from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sky_claw.local.tools.etapa6_testigos import ReciboEtapa6

from sky_claw.app.security.links import link_kind_or_raise
from sky_claw.local.loot.outcome import parse_load_order_bytes
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME

logger = logging.getLogger(__name__)


class StageReadinessState(enum.StrEnum):
    """Estado tipado de la evidencia de una etapa."""

    COMMITTED_FRESH = "COMMITTED_FRESH"
    STALE = "STALE"
    MISSING = "MISSING"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    SKIPPED_EXPLICIT = "SKIPPED_EXPLICIT"


def _leer_archivo(ruta: pathlib.Path, *, obligatorio: bool) -> bytes | None:
    """Lee solo archivos regulares; una ausencia opcional es distinta de un fallo."""
    try:
        info = ruta.lstat()
    except FileNotFoundError:
        if obligatorio:
            raise
        return None
    if link_kind_or_raise(ruta) is not None or not stat.S_ISREG(info.st_mode):
        raise OSError(f"No es un archivo regular sin enlaces: {ruta}")
    fd = os.open(
        ruta, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        archivo = os.fdopen(fd, "rb")
    except BaseException:
        with contextlib.suppress(OSError):
            os.close(fd)
        raise
    with archivo:
        abierto = os.fstat(archivo.fileno())
        if not stat.S_ISREG(abierto.st_mode) or (abierto.st_dev, abierto.st_ino) != (info.st_dev, info.st_ino):
            raise OSError(f"El archivo cambió al abrirlo: {ruta}")
        return archivo.read()


def capturar_perfil(perfil: pathlib.Path) -> dict[str, bytes | None]:
    """Captura las entradas observadas para poder filtrar outputs nombrados después."""
    for componente in (perfil, *perfil.parents):
        if link_kind_or_raise(componente) is not None:
            raise OSError(f"La ruta del perfil contiene un enlace: {componente}")
    return {
        nombre: _leer_archivo(perfil / nombre, obligatorio=nombre == "plugins.txt")
        for nombre in ("plugins.txt", "loadorder.txt", "modlist.txt")
    }


def huella_de_captura(
    captura: dict[str, bytes | None], *, outputs_plugins: Iterable[str], outputs_mods: Iterable[str] = ()
) -> str:
    """Calcula la identidad de la captura con outputs explícitos, nunca inferidos."""
    nombres = ("plugins.txt", "loadorder.txt", "modlist.txt")
    if set(captura) != set(nombres) or not isinstance(captura["plugins.txt"], bytes):
        raise ValueError("captura de perfil incompleta")
    excluidos = {nombre.casefold() for nombre in outputs_plugins}
    excluidos.add(BASHED_PATCH_NAME.casefold())
    mods_excluidos = {nombre.casefold() for nombre in outputs_mods}
    digest = hashlib.sha256(b"skyclaw/dag/perfil/v1\n")
    for nombre in nombres:
        datos = captura[nombre]
        digest.update(nombre.encode("ascii") + b"\0")
        if datos is None:
            digest.update(b"ausente\0")
            continue
        if not isinstance(datos, bytes):
            raise ValueError("captura de perfil inválida")
        digest.update(b"presente\0")
        datos = datos.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n")
        if nombre != "modlist.txt":
            entradas = []
            for entrada, activo in parse_load_order_bytes(datos):
                if entrada.strip().decode("utf-8", errors="replace").casefold() not in excluidos:
                    entradas.append((b"+" if activo else b"-") + entrada.strip())
            datos = b"\n".join(entradas)
        elif mods_excluidos:
            lineas = []
            for linea in datos.splitlines():
                nombre_mod = linea.strip()
                if nombre_mod[:1] in (b"+", b"-", b"*"):
                    nombre_mod = nombre_mod[1:]
                if nombre_mod.decode("utf-8", errors="replace").strip().casefold() not in mods_excluidos:
                    lineas.append(linea)
            datos = b"\n".join(lineas)
        digest.update(len(datos).to_bytes(8, "big"))
        digest.update(datos)
    return digest.hexdigest()


def huella_perfil(perfil: pathlib.Path, *, outputs_plugins: Iterable[str], outputs_mods: Iterable[str] = ()) -> str:
    """Identifica entradas, excluyendo únicamente outputs nombrados explícitamente."""
    return huella_de_captura(capturar_perfil(perfil), outputs_plugins=outputs_plugins, outputs_mods=outputs_mods)


def evaluar_etapa6(
    *,
    perfil: pathlib.Path,
    game: pathlib.Path,
    mo2: pathlib.Path,
    mods_dir: pathlib.Path | None,
    outputs_plugins: Iterable[str],
    almacen: object,
    outputs_mods: Iterable[str] = (),
    recibo: ReciboEtapa6 | None = None,
) -> StageReadinessState:
    """Evalúa el recibo y el parche ganador; no convierte E/S incierta en éxito."""
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, parsear_modlist_bytes
    from sky_claw.local.tools.etapa6_testigos import AlmacenDeTestigos, clave_de_testigo
    from sky_claw.local.tools.output_targets import bashed_patch_en_overlay

    if not isinstance(almacen, AlmacenDeTestigos):
        return StageReadinessState.MISSING
    clave = clave_de_testigo(plugins_txt=perfil / "plugins.txt", destino_data=game / "Data" / BASHED_PATCH_NAME)
    if recibo is None:
        recibo = almacen.leer_recibo(clave)
    if recibo is None or recibo.captura is None:
        return StageReadinessState.MISSING
    try:
        if huella_de_captura(recibo.captura, outputs_plugins=()) != recibo.huella_contexto:
            return StageReadinessState.STALE
        actual = capturar_perfil(perfil)
        outputs = tuple(outputs_plugins)
        mods_salida = tuple(outputs_mods)
        if huella_de_captura(actual, outputs_plugins=outputs, outputs_mods=mods_salida) != huella_de_captura(
            recibo.captura, outputs_plugins=outputs, outputs_mods=mods_salida
        ):
            return StageReadinessState.STALE
        plugins = actual["plugins.txt"]
        if plugins is None:
            return StageReadinessState.STALE
        plugins.decode("utf-8-sig")
        if not any(
            activo and entrada.strip().decode("utf-8").casefold() == BASHED_PATCH_NAME.casefold()
            for entrada, activo in parse_load_order_bytes(plugins.removeprefix(b"\xef\xbb\xbf"))
        ):
            return StageReadinessState.STALE
        mods = () if actual["modlist.txt"] is None else parsear_modlist_bytes(actual["modlist.txt"])
        ganador = bashed_patch_en_overlay(game=game, mo2=mo2, mods_dir=mods_dir, mods_habilitados=mods)
        if ganador is None or not ganador.cobertura_completa:
            return StageReadinessState.STALE
        for componente in (ganador.ruta.parent, *ganador.ruta.parent.parents):
            if link_kind_or_raise(componente) is not None:
                logger.warning("Etapa 6 STALE: la ruta del parche ganador contiene un enlace: %s", componente)
                return StageReadinessState.STALE
        contenido = _leer_archivo(ganador.ruta, obligatorio=True)
        if contenido is None or not contenido or hashlib.sha256(contenido).hexdigest() != recibo.sha256_salida:
            return StageReadinessState.STALE
        if capturar_perfil(perfil) != actual:
            return StageReadinessState.STALE
        return StageReadinessState.COMMITTED_FRESH
    except OSError as exc:
        logger.warning("Etapa 6 STALE: no se pudo inspeccionar el perfil o el parche: %s", exc)
        return StageReadinessState.STALE
    except VfsAttestationError as exc:
        logger.warning("Etapa 6 STALE: modlist inválida: %s", exc)
        return StageReadinessState.STALE
    except (ValueError, TypeError, RuntimeError) as exc:
        logger.warning("Etapa 6 STALE: error interno al evaluar frescura: %s", exc)
        return StageReadinessState.STALE
