"""Identidad del perfil seleccionado para una copia de WB315 con MO2 original."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sky_claw.local.mo2 import wb315_lista_ampliada as base
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.portable import exigir_uuid
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.vista_stock import validar_nombre
from sky_claw.local.mo2.wrye_bash_contract import _path, same_json
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as PARCHE


def carpeta(mo: Path, perfil: str) -> Path:
    """La entrada debe existir con su grafía exacta, sin alias de NTFS ni homónimos Unicode."""
    validar_nombre(perfil)
    padre = _path(mo / "profiles")
    clave = unicodedata.normalize("NFC", perfil).lower()
    opciones = [p.name for p in padre.iterdir() if unicodedata.normalize("NFC", p.name).lower() == clave]
    if opciones != [perfil]:
        raise ValueError("perfil de MO2 ausente o ambiguo")
    candidato = _path(padre / perfil)
    if candidato.parent != padre or not candidato.is_dir() or candidato.name != perfil:
        raise ValueError("el perfil no es una carpeta de esta copia")
    return candidato


def nombre_en_ini(valor: str) -> str:
    """Qt serializa el perfil de MO2 como QByteArray de UTF-8. No adivinar otra codificación."""
    if len(valor) >= 2 and valor[0] == valor[-1] == '"':
        valor = valor[1:-1]
    if valor.startswith("@@"):
        return validar_nombre(valor[1:])
    if not valor.startswith("@"):
        return validar_nombre(valor)
    if not valor.startswith("@ByteArray(") or not valor.endswith(")"):
        raise ValueError("serialización de perfil no admitida")
    interior = valor[len("@ByteArray(") : -1]
    datos = bytearray()
    pos = 0
    while pos < len(interior):
        if interior[pos] != "\\":
            datos.extend(interior[pos].encode("utf-8"))
            pos += 1
            continue
        escape = re.match(r"\\x([a-fA-F0-9]{2})(?![a-fA-F0-9])", interior[pos:])
        if escape is None:
            raise ValueError("escape no canónico en el perfil de MO2")
        datos.append(int(escape[1], 16))
        pos += len(escape[0])
    return validar_nombre(datos.decode("utf-8"))


@dataclass(frozen=True)
class Orden:
    """Orden completo de LOOT con los plugins que MO2 mantiene sin activar."""

    orden: tuple[str, ...]
    inactivos: tuple[str, ...]

    @property
    def activos(self) -> tuple[str, ...]:
        apagados = set(self.inactivos)
        return tuple(n for n in self.orden if n not in apagados)

    def plugins(self, incluir_primarios: bool) -> tuple[str, ...]:
        presentes = self.orden if incluir_primarios else self.orden[len(base.PRIMARIOS) :]
        apagados = set(self.inactivos)
        return tuple(n if n in apagados else "*" + n for n in presentes)

    def __post_init__(self) -> None:
        if (
            self.orden[: len(base.PRIMARIOS)] != base.PRIMARIOS
            or len(set(x.lower() for x in self.orden)) != len(self.orden)
            or any(
                not validar_nombre(n).lower().endswith((".esm", ".esp", ".esl"))
                or n.lower() == PARCHE.lower()
                or n.startswith("#")
                for n in self.orden
            )
        ):
            raise ValueError("orden incompleto, ambiguo o con un parche anterior")
        try:
            for nombre in self.orden:
                nombre.encode("cp1252")
        except UnicodeEncodeError as exc:
            raise ValueError("la codificación de plugins de WB315 no admite ese nombre") from exc
        inactivos = set(self.inactivos)
        if tuple(n for n in self.orden[len(base.PRIMARIOS) :] if n in inactivos) != self.inactivos:
            raise ValueError("plugins inactivos ajenos al orden del perfil")


@dataclass(frozen=True)
class ListaPerfil(Orden):
    perfil: str
    mods: tuple[str, ...]
    fuentes: list[dict[str, object]]
    inventario: str
    referencia: str


def _lineas(p: Path) -> tuple[str, ...]:
    path = _path(p)
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("lista de perfil demasiado grande")
    datos = path.read_bytes()
    try:
        texto = datos.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = datos.decode("cp1252")
    return tuple(f for f in texto.splitlines() if f and not f.startswith("#"))


def leer_orden(directorio: Path) -> Orden:
    """El perfil puede omitir los primarios en plugins.txt. Verificar las dos proyecciones completas."""
    orden = _lineas(directorio / "loadorder.txt")
    filas = _lineas(directorio / "plugins.txt")
    lista = Orden(orden, tuple(n for n in filas if not n.startswith("*")))
    if filas not in (lista.plugins(False), lista.plugins(True)):
        raise ValueError("plugins.txt y loadorder.txt no describen la misma selección")
    return lista


def _fuentes(datos: object, activos: tuple[str, ...]) -> list[dict[str, object]]:
    """Sólo instrucciones de listas niveladas de la referencia. Nunca inventar tags."""
    if not isinstance(datos, list) or not datos:
        raise ValueError("faltan fuentes de listas niveladas")
    vistas: set[str] = set()
    salida: list[dict[str, object]] = []
    for fila in datos:
        if not isinstance(fila, dict) or set(fila) != {"plugin", "tags"}:
            raise ValueError("fuente inválida")
        nombre, tags = fila["plugin"], fila["tags"]
        if (
            not isinstance(nombre, str)
            or nombre not in activos
            or nombre.casefold() in vistas
            or not isinstance(tags, list)
            or any(t not in ("Delev", "Relev") for t in tags)
            or len(tags) != len(set(tags))
        ):
            raise ValueError("fuente inactiva, ambigua o con tags inválidos")
        vistas.add(nombre.casefold())
        salida.append({"plugin": nombre, "tags": list(tags)})
    return salida


def contrato(
    ident: str, perfil: str, lista: Orden, mods: tuple[str, ...], fuentes: object, inventario: str, referencia: str
) -> dict[str, object]:
    """Construye la declaración de admisión con la referencia externa previa al arranque."""
    exigir_uuid(ident)
    validar_nombre(perfil)
    if not mods or len({validar_nombre(m).lower() for m in mods}) != len(mods):
        raise ValueError("lista de mods ambigua o vacía")
    if not all(isinstance(d, str) and re.fullmatch("[a-f0-9]{64}", d) for d in (inventario, referencia)):
        raise ValueError("huella inválida de mods o referencia")
    return {
        "schema": 1,
        "variant": "perfil-ll-v1",
        "profile": perfil,
        "run_id": ident,
        "mods": list(mods),
        "order": list(lista.orden),
        "inactive": list(lista.inactivos),
        "sources": _fuentes(fuentes, lista.activos),
        "inventory_sha256": inventario,
        "reference_sha256": referencia,
    }


def admitir_lista(
    datos: dict[str, Any], ident: str, perfil: str, orden: Orden, mods: tuple[str, ...], inventario: str
) -> ListaPerfil:
    referencia = datos.get("reference_sha256")
    if not isinstance(referencia, str):
        raise ValueError("falta la referencia de la selección")
    fuentes = _fuentes(datos.get("sources"), orden.activos)
    esperado = contrato(ident, perfil, orden, mods, fuentes, inventario, referencia)
    if not same_json(datos, esperado):
        raise ValueError("cambió la lista, la prioridad, el perfil o el contenido admitido")
    return ListaPerfil(orden.orden, orden.inactivos, perfil, mods, fuentes, inventario, referencia)
