"""Recetas de laboratorio cerradas para ordenar y comparar listas con primarios físicos.

El catálogo representativo y el ESP de referencia son privados. El ejecutable
sólo admite su huella prefijada. No se infieren proveedores de la salida de WB.
"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass
from typing import Any, Literal

from sky_claw.local.mo2 import wb315_lista_ampliada as ampliada

VARIANTE = "merge-representativa-v1"


@dataclass(frozen=True)
class ListaSellada:
    recurso: Literal["g36", "representativa"]
    orden: tuple[str, ...]
    testigo: str
    mods: tuple[str, ...]
    fuentes: list[dict[str, object]]
    referencia: str
    inventario: str

    @property
    def activos(self) -> tuple[str, ...]:
        return tuple(n for n in self.orden if n != self.testigo)

    def plugins(self, incluir_primarios: bool) -> tuple[str, ...]:
        nombres = self.orden if incluir_primarios else self.orden[len(ampliada.PRIMARIOS) :]
        return tuple(n if n == self.testigo else "*" + n for n in nombres)

    def entradas_virtuales(self, arbol: dict[str, str]) -> dict[str, str]:
        """El árbol sellado incluye mallas, subdirectorios y el plugin inactivo."""
        raices = {n[:-1] for n in arbol if n.endswith("/") and n.count("/") == 1}
        if raices != set(self.mods):
            raise ValueError("proveedores ajenos al catálogo de la lista")
        plugins: dict[str, str] = {}
        for ruta, huella in arbol.items():
            archivo = pathlib.PurePosixPath(ruta)
            if archivo.suffix.lower() not in {".esm", ".esp", ".esl"}:
                continue
            if len(archivo.parts) != 2 or archivo.name in plugins or ruta.endswith("/"):
                raise ValueError("proveedor ambiguo en la lista representativa")
            plugins[archivo.name] = huella
        if set(plugins) != set(self.orden) - set(ampliada.PRIMARIOS):
            raise ValueError("conjunto de plugins distinto del catálogo de la lista")
        del plugins[self.testigo]
        return plugins


def desde_catalogo(datos: dict[str, Any]) -> ListaSellada:
    """Sólo se llama con el catálogo que ya superó el cotejo del pin de la compilación."""
    lista = ListaSellada(
        "representativa",
        tuple(datos["order"]),
        datos["inactive"],
        tuple(datos["mods"]),
        datos["sources"],
        datos["reference_sha256"],
        datos["inventory_sha256"],
    )
    if (
        datos["schema"] != 1
        or lista.orden[: len(ampliada.PRIMARIOS)] != ampliada.PRIMARIOS
        or lista.testigo not in lista.orden[len(ampliada.PRIMARIOS) :]
        or len(set(n.casefold() for n in lista.orden)) != len(lista.orden)
        or len(set(m.casefold() for m in lista.mods)) != len(lista.mods)
        or not lista.fuentes
        or any(f["plugin"] not in lista.activos for f in lista.fuentes)
    ):
        raise ValueError("catálogo representativo inconsistente")
    return lista
