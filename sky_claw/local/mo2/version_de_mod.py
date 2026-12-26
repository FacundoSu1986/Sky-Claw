"""Compara la versión de un mod que guarda MO2 con la que publica Nexus.

MO2 no guarda la versión como la escribió el autor: ``5.2`` queda ``5.2.0.0``, y puede llevar un prefijo que dice cómo
leerla: ``f`` (número decimal), ``n`` (letras que no son alfa ni beta) o ``d`` (fecha). El orden es el de MO2, para que
Sky-Claw no diga que hay una actualización donde MO2 dice que no.
"""

from __future__ import annotations

import re
from typing import NamedTuple

_VERSION = re.compile(r"([fnd]?)\s*(?:v(?:er(?:sion)?)?[\s.]*)?(\d+(?:\.\d+)*)(.*)", re.IGNORECASE | re.DOTALL)
_PREFIJO_DE_MO2 = re.compile(r"^[fnd](?=\d)")
_CEROS_DE_MO2 = re.compile(r"^(\d+\.\d+(?:\.\d+)*?)(?:\.0)+(?!\d|\.\d)")

#: Con un número más grande, MO2 guarda cero.
_MAX_ENTERO_DE_MO2 = 2**31 - 1
_PRIMER_ANIO_DE_UNA_FECHA = 1900

#: Por qué un mod no se compara, para decírselo al usuario.
MOTIVO_SIN_COMPARAR = "MO2 o Nexus no dicen qué versión es, o son archivos opcionales, que el autor numera aparte"

_ETAPAS = ("alpha", "beta", "rc")
_FINAL = len(_ETAPAS)


class _Version(NamedTuple):
    partes: list[str]
    decimal: bool
    etapa: int
    resto: str


def _leer(texto: str | None, prefijo: str = "") -> tuple[str, _Version] | None:
    """El prefijo y la versión; ``None`` si *texto* no dice qué versión es. *prefijo* rige si el texto no trae uno."""
    texto = (texto or "").strip()
    coincidencia = _VERSION.fullmatch("1" if texto.casefold() == "final" else texto)
    if coincidencia is None:
        return None
    propio, numeros, resto = coincidencia.groups()
    prefijo = propio.lower() or prefijo
    partes = numeros.split(".")
    if prefijo == "d":
        if _entero(partes[0]) >= _PRIMER_ANIO_DE_UNA_FECHA:
            # La pone MO2 cuando no sabe la versión, y es la del archivo que se instaló.
            return None
        prefijo = ""
    decimal = len(partes) == 2 and (prefijo == "f" or re.match(r"0\d", partes[1]) is not None)

    resto, etapa = resto.strip(), _FINAL
    if not decimal and prefijo != "n":
        etapa, resto = _separar_etapa(resto)
    return prefijo, _Version(partes, decimal, etapa, resto.casefold())


def _separar_etapa(resto: str) -> tuple[int, str]:
    for etapa, nombre in enumerate(_ETAPAS):
        antes, encontrado, despues = resto.casefold().partition(nombre)
        if encontrado:
            return etapa, (antes + despues).strip()
    # Solo en minúscula, como MO2: en ``1.2B`` la letra suele ser una revisión posterior a ``1.2``.
    if resto[:1] in ("a", "b"):
        return "ab".index(resto[0]), resto[1:].strip()
    return _FINAL, resto


def _entero(digitos: str) -> int:
    digitos = digitos.lstrip("0")
    if not digitos or len(digitos) > len(str(_MAX_ENTERO_DE_MO2)):
        return 0
    numero = int(digitos)
    return numero if numero <= _MAX_ENTERO_DE_MO2 else 0


def _numeros(version: _Version, *, decimal: bool) -> tuple[int | str, ...]:
    """Los números, comparables entre sí: ``1.05`` es menor que ``1.1`` si alguna de las dos versiones es decimal."""
    enteros = [_entero(parte) for parte in version.partes]
    while enteros and enteros[-1] == 0:
        enteros.pop()
    if not decimal:
        return tuple(enteros)
    fraccion = version.partes[1].rstrip("0") if len(version.partes) > 1 else ""
    return (_entero(version.partes[0]), fraccion, *enteros[2:])


def se_puede_comparar(instalada: str | None) -> bool:
    """¿MO2 sabe qué versión está instalada?"""
    return _leer(instalada) is not None


def hay_version_mas_nueva(instalada: str | None, en_nexus: str | None) -> bool | None:
    """¿Nexus publica una versión posterior a la instalada? ``None`` si alguna de las dos no se conoce."""
    leida = _leer(instalada)
    if leida is None:
        return None
    prefijo, local = leida
    publicada = _leer(en_nexus, prefijo)
    if publicada is None:
        return None
    remota = publicada[1]

    decimal = local.decimal or remota.decimal
    ancho = max(len(local.resto), len(remota.resto))
    numerico = local.resto.isdecimal() and remota.resto.isdecimal()
    claves = [
        (_numeros(version, decimal=decimal), version.etapa, version.resto.zfill(ancho) if numerico else version.resto)
        for version in (local, remota)
    ]
    return claves[1] > claves[0]


def para_mostrar(version: str) -> str:
    """La versión sin lo que le agregó MO2: ``f1.05`` es ``1.05`` y ``5.2.0.0`` es ``5.2``.

    Una fecha queda como está: sin la ``d`` parecería la versión instalada, también al volver a leerla de la base.
    """
    if not se_puede_comparar(version):
        return version
    return _CEROS_DE_MO2.sub(r"\1", _PREFIJO_DE_MO2.sub("", version))
