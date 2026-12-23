"""Contrato cerrado de la lista ampliada de laboratorio para WB315.

La lista ordenada incluye un testigo inactivo. Sólo la proyección activa se
envía al motor. Las 42 fuentes del merger son los dos overrides de cada trío.
Los pines de los datos privados se comprueban al admitir y al releer el recibo.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

VARIANTE = "merge-g36-v2"
CONTROL = "G36TestigoInactivo.esp"
CONTENIDO = (
    "ccBGSSSE001-Fish.esm",
    "ccQDRSSE001-SurvivalMode.esl",
    "ccBGSSSE037-Curios.esl",
    "ccBGSSSE025-AdvDSGS.esm",
    "_ResourcePack.esl",
)
PRIMARIOS = ("Skyrim.esm", "Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm", *CONTENIDO)
_TRIOS = (
    ("SkyClawListBase.esp", "SkyClawFixtureA.esp", "SkyClawFixtureB.esp"),
    *((f"RC6Batch{i:02d}_Base.esp", f"RC6Batch{i:02d}_A.esp", f"RC6Batch{i:02d}_B.esp") for i in range(1, 21)),
)
_ESP = ("SnowOverSkyrim.esp", *(plugin for trio in _TRIOS for plugin in trio))
ACTIVOS = (*PRIMARIOS, *_ESP)
ORDEN = (*ACTIVOS, CONTROL)
# Misma prioridad interna creciente que en el perfil físico de referencia.
MODS = (
    "Seasons - solo ESP",
    *(plugin.removesuffix(".esp") for trio in _TRIOS for plugin in trio),
    "Testigo de orden inactivo",
)

# MO2 2.5.2 anota al final de modlist.txt el contenido oficial instalado en Data.
# Se exige el bloque íntegro y en orden. Ninguna de estas filas aporta un mod virtual.
_INTEGRADOS_MO2 = (
    "*Creation Club: _ResourcePack",
    "*Creation Club: ccBGSSSE001-Fish",
    "*Creation Club: ccBGSSSE025-AdvDSGS",
    "*Creation Club: ccBGSSSE037-Curios",
    "*Creation Club: ccQDRSSE001-SurvivalMode",
    "*DLC: Dawnguard",
    "*DLC: Dragonborn",
    "*DLC: HearthFires",
)


def filas_de_mods_validas(filas: tuple[str, ...], *, mods: tuple[str, ...] = MODS) -> bool:
    """Admite la lista de alta y el resultado observado al reabrir el mismo perfil."""
    proveedores = tuple("+" + mod for mod in reversed(mods))
    return filas in (proveedores, proveedores + _INTEGRADOS_MO2)


def fuentes() -> list[dict[str, object]]:
    return [{"plugin": p, "tags": []} for _, a, b in _TRIOS for p in (a, b)]


def lineas(nombres: Iterable[str]) -> bytes:
    return "".join(n + "\r\n" for n in nombres).encode("ascii")


def plugins(incluir_primarios: bool) -> tuple[str, ...]:
    return (*(f"*{n}" for n in (ACTIVOS if incluir_primarios else _ESP)), CONTROL)


def reescritura_local_valida(orden: bytes, cc: str | None, previo: str, actual: str | None, parche: str) -> bool:
    """El archivo local del motor omite los primarios y agrega el parche sin activar."""
    return (
        orden == lineas(ORDEN)
        and cc == hashlib.sha256(lineas(CONTENIDO)).hexdigest()
        and previo == hashlib.sha256(lineas(plugins(True))).hexdigest()
        and actual == hashlib.sha256(lineas((*plugins(False), parche))).hexdigest()
    )
