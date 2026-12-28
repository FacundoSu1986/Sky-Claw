# SPDX-License-Identifier: GPL-3.0-or-later
"""Contrato de sólo lectura para entradas vistas por MO2. Sin dependencias de Sky-Claw."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

PLUGIN = (".esp", ".esm", ".esl")
TABLA = (".strings", ".dlstrings", ".ilstrings")
LIMITE = 4 * 1024 * 1024


def _unico(pares: list[tuple[str, Any]]) -> dict[str, Any]:
    valor = dict(pares)
    if len(valor) != len(pares):
        raise ValueError("Clave repetida en la vista")
    return valor


def _nombre(nombre: object) -> bool:
    return (
        isinstance(nombre, str)
        and 0 < len(nombre) <= 240
        and nombre == nombre.strip()
        and not nombre.endswith(".")
        and not re.search(r'[<>:"/\\|?*\x00-\x1f]', nombre)
        and not re.fullmatch(
            r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])",
            nombre.split(".", 1)[0].rstrip().upper(),
        )
    )


def ruta_normal(ruta: Path, *, carpeta: bool = False) -> None:
    if not ruta.is_absolute() or ruta.drive.startswith("\\") or not all(_nombre(p) for p in ruta.parts[1:]):
        raise ValueError("Ruta local no canónica")
    for parte in (*reversed(ruta.parents), ruta):
        meta = parte.lstat()
        if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Redirección en una ruta de WB315")
    if carpeta:
        if not stat.S_ISDIR(meta.st_mode):
            raise ValueError("Se requiere directorio")
    elif not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
        raise ValueError("Se requiere archivo regular sin alias")


def _contenido(archivo: Path, huella: str) -> None:
    ruta_normal(archivo)
    previo = archivo.stat()
    with archivo.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
        al_cerrar = os.fstat(stream.fileno())
    final = archivo.stat()
    if (
        actual != huella
        or not os.path.samestat(previo, al_cerrar)
        or not os.path.samestat(al_cerrar, final)
        or previo.st_size != final.st_size
        or previo.st_mtime_ns != final.st_mtime_ns
    ):
        raise ValueError("Una entrada cambió desde la consulta de MO2")


def _entrada(raiz: Path, nombre: str, fila: Any) -> None:
    if not isinstance(fila, dict) or set(fila) != {"path", "sha256"}:
        raise ValueError("Entrada de MO2 incompleta")
    texto, huella = fila["path"], fila["sha256"]
    if not isinstance(texto, str) or not isinstance(huella, str) or not re.fullmatch(r"[0-9a-f]{64}", huella):
        raise ValueError("Ruta o huella inválida")
    archivo = Path(texto)
    partes = nombre.split("/")
    if (
        not all(_nombre(p) for p in partes)
        or archivo.name != partes[-1]
        or str(archivo) != texto
        or archivo.is_relative_to(raiz)
        or re.fullmatch(r"bashed patch(?:,.*)?\.(?:esp|esm|esl)", nombre.lower())
    ):
        raise ValueError("Entrada con nombre ajeno, parche previo o superposición")
    if len(partes) == 2:
        if (
            partes[0].lower() != "strings"
            or archivo.parent.name.lower() != "strings"
            or not nombre.lower().endswith(TABLA)
        ):
            raise ValueError("Recurso de idioma no reconocido")
    elif len(partes) != 1 or not nombre.lower().endswith((*PLUGIN, ".bsa", ".ini")):
        raise ValueError("Entrada fuera del alcance de listas niveladas")
    _contenido(archivo, huella)


def leer(raiz: Path, huella: str) -> dict[str, Any]:
    """Cotejar antes y después de ejecutar el motor, sin enumerar archivos ajenos."""
    ruta_normal(raiz, carpeta=True)
    archivo = raiz / "vista.json"
    ruta_normal(archivo)
    with archivo.open("rb") as stream:
        datos = stream.read(LIMITE + 1)
    if len(datos) > LIMITE or hashlib.sha256(datos).hexdigest() != huella:
        raise ValueError("La vista de MO2 cambió")
    doc = json.loads(datos.decode("utf8"), object_pairs_hook=_unico)
    if (
        not isinstance(doc, dict)
        or set(doc) != {"files", "active", "order", "inactive", "profile", "schema"}
        or type(doc["schema"]) is not int
        or doc["schema"] != 1
        or not _nombre(doc["profile"])
    ):
        raise ValueError("Contrato de la vista inválido")
    orden, filas = doc["order"], doc["files"]
    activos, inactivos = doc["active"], doc["inactive"]
    if (
        not isinstance(orden, list)
        or not orden
        or orden[0] != "Skyrim.esm"
        or not all(_nombre(n) and n.lower().endswith(PLUGIN) for n in orden)
        or len(set(orden)) != len(orden)
        or len(orden) > 4096
        or not isinstance(activos, list)
        or not isinstance(inactivos, list)
        or not activos
        or activos[0] != orden[0]
        or len(orden) != len(activos) + len(inactivos)
        or not all(isinstance(n, str) for n in inactivos)
        or [n for n in orden if n not in set(inactivos)] != activos
        or [n for n in orden if n in set(inactivos)] != inactivos
        or not isinstance(filas, dict)
        or len(filas) > 8192
        or len({n.lower() for n in filas}) != len(filas)
        or {n for n in filas if n.lower().endswith(PLUGIN)} != set(orden)
    ):
        raise ValueError("Inventario y orden activo distintos o ambiguos")
    for nombre, fila in filas.items():
        _entrada(raiz, nombre, fila)
    return doc


def exigir_primarios(raiz: Path, activos: list[str]) -> None:
    """La lista generada para WB corresponde al contrato de diez plugins fijos."""
    oficiales = [
        "Skyrim.esm",
        "Update.esm",
        "Dawnguard.esm",
        "HearthFires.esm",
        "Dragonborn.esm",
        "ccBGSSSE001-Fish.esm",
        "ccQDRSSE001-SurvivalMode.esl",
        "ccBGSSSE037-Curios.esl",
        "ccBGSSSE025-AdvDSGS.esm",
        "_ResourcePack.esl",
    ]
    archivo = raiz / "game/Skyrim.ccc"
    ruta_normal(archivo)
    previsto = "".join(n + "\r\n" for n in oficiales[5:]).encode("ascii")
    with archivo.open("rb") as stream:
        if activos[: len(oficiales)] != oficiales or stream.read(len(previsto) + 1) != previsto:
            raise ValueError("La lista de complementos base no coincide con la proyección")
