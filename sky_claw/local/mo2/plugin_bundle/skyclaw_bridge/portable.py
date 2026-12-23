"""Contrato de instalación de la edición física privada G43. No descubre instalaciones."""

from __future__ import annotations

import hashlib
import os
import pathlib
import re
import stat
import uuid
from dataclasses import dataclass

# Esta edición sólo se monta en copias numeradas del laboratorio. El entorno,
# la configuración de MO2 y los argumentos del usuario no eligen la raíz.
PADRE = pathlib.Path("G:/Tests_Agentes/Codex/rc6/g43/runs")
MO2_AUDIT_SHA256 = "2338a2ac324975017cc852461bb61506a0d4d694d35a27525d95feda4d1e5d36"
USVFS_AUDIT_SHA256 = {
    "usvfs_x64.dll": "140acbabcd13bc7234cb03138ab987c7f468d3b0915301608ba70c6625c31132",
    "usvfs_x86.dll": "6d353baeb32b7056d7aaab7bab4822ab013db38eb617ab3e763b02639db4523e",
    "usvfs_proxy_x64.exe": "9ae95a81ef3d0b7a3cb6284695a220a4d319d7e8118c4ca2fa73b53e0715827d",
    "usvfs_proxy_x86.exe": "b8f99df60626083c602a0d78b895739a1b361aa45befc320e2febeecdce2012f",
}

JUEGO = {
    "SkyrimSE.exe": "c434208894f07f604b852f29b8edc3a58c4de63de783373733e72b2b73f33be9",
    "SkyrimSELauncher.exe": "ce2a1b3f9727c8b53ffb8e0bccd2bbed2bd8bec47b0ab8552c2850caa05e68b1",
}


def exigir_uuid(valor: str) -> None:
    if str(uuid.UUID(valor)) != valor or uuid.UUID(valor).version != 4:
        raise ValueError("UUID de copia inválido")


def regular(ruta: pathlib.Path) -> pathlib.Path:
    if not ruta.is_absolute() or ".." in ruta.parts or ":" in str(ruta)[2:]:
        raise ValueError("ruta no canónica")
    for parte in (ruta, *ruta.parents):
        try:
            info = parte.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("enlace en la copia")
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise ValueError("archivo compartido con otra copia")
    return ruta


def exigir_raiz(raiz: pathlib.Path) -> None:
    if raiz.parent != PADRE or not re.fullmatch(r"wb315-g43-[0-9]{2}", raiz.name):
        raise ValueError("raíz física no admitida")
    if not regular(raiz).is_dir() or raiz.resolve() != raiz:
        raise ValueError("la copia no es un directorio físico")


def verificar_instancia(raiz: pathlib.Path, mo2: pathlib.Path, juego: pathlib.Path) -> str:
    exigir_raiz(raiz)
    ident = mo2.parent.name
    exigir_uuid(ident)
    if mo2 != raiz / "instances" / ident / "mo2" or juego != raiz / "runs" / ident / "game":
        raise ValueError("el juego y MO2 no pertenecen a la misma copia")
    if any(os.path.lexists(juego / nombre) for nombre in ("steam_api.dll", "steam_api64.dll")):
        raise ValueError("se exige una copia de laboratorio sin Steam")
    if not regular(mo2 / "portable.txt").is_file():
        raise ValueError("falta la marca de MO2 portable")
    for carpeta, pines in (
        (mo2, {"ModOrganizer.exe": MO2_AUDIT_SHA256, **USVFS_AUDIT_SHA256}),
        (juego, JUEGO),
    ):
        for nombre, esperado in pines.items():
            archivo = regular(carpeta / nombre)
            if not archivo.is_file() or hashlib.sha256(archivo.read_bytes()).hexdigest() != esperado:
                raise ValueError(f"archivo distinto del catálogo de la copia física: {nombre}")
    return ident


@dataclass(frozen=True)
class Salida:
    """Una única solicitud de salida normal, exclusiva del lanzamiento de esta copia."""

    raiz: pathlib.Path
    instancia: str
    lanzamiento: str

    def __post_init__(self) -> None:
        exigir_raiz(self.raiz)
        exigir_uuid(self.instancia)
        exigir_uuid(self.lanzamiento)

    @property
    def ruta(self) -> pathlib.Path:
        return regular(self.raiz / "controller" / f"cerrar-{self.instancia}-{self.lanzamiento}.txt")

    @property
    def acuse(self) -> pathlib.Path:
        return regular(self.ruta.with_suffix(".ok"))

    def confirmar(self) -> None:
        if not self.solicitada():
            raise OSError("salida de Qt sin solicitud de esta sesión")
        with self.acuse.open("xb") as archivo:
            archivo.write(b"qt-inactivo\n")

    def confirmada(self) -> bool:
        try:
            acuse = self.acuse
            esperado = b"qt-inactivo\n"
            return self.solicitada() and acuse.stat().st_size == len(esperado) and acuse.read_bytes() == esperado
        except (OSError, ValueError):
            return False

    def solicitar(self) -> None:
        if os.path.lexists(self.acuse):
            raise OSError("acuse de salida anterior a la solicitud")
        with self.ruta.open("xb") as solicitud:
            solicitud.write(b"salir-si-inactivo\n")

    def solicitada(self) -> bool:
        try:
            ruta = self.ruta
            return ruta.stat().st_size == 18 and ruta.read_bytes() == b"salir-si-inactivo\n"
        except (OSError, ValueError):
            return False
