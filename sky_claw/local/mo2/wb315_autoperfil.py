"""Selección para WB315 previo a la aprobación de una copia sin parche de referencia.

La declaración fija la pertenencia y prioridad antes de ordenar con LOOT. El orden
efectivo, el conjunto de fuentes y la predicción quedan vinculados al pedir aprobación.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_lectura as lector
from sky_claw.local.mo2 import wb315_perfil as perfiles
from sky_claw.local.mo2 import wb315_prevision as modelo
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2 import wb315_vista as vista
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente
from sky_claw.local.mo2.wrye_bash_contract import _path, same_json, wrye_mutation_targets
from sky_claw.local.tools.plugin_semantic_compare import EstructuraPlugin

EDICION = "wb315-perfiles-v2"
VARIANTE = "perfil-ll-auto-v1"


@dataclass(frozen=True)
class ListaCalculada(perfiles.ListaPerfil):
    esperada: EstructuraPlugin


def _declarar(
    raiz: Path, ident: str, perfil: str, orden: perfiles.Orden, mods: tuple[str, ...], inventario: str
) -> dict[str, object]:
    puente.exigir_instancia(raiz, ident)
    puente.validar_nombre(perfil)
    if not puente.es_de_calculo(raiz):
        raise ValueError("la edición exige una referencia externa")
    if not mods or len({puente.validar_nombre(m).lower() for m in mods}) != len(mods):
        raise ValueError("lista de mods vacía o ambigua")
    if not re.fullmatch(r"[0-9a-f]{64}", inventario):
        raise ValueError("inventario de mods inválido")
    return {
        "schema": 2,
        "variant": VARIANTE,
        "run_id": ident,
        "profile": perfil,
        "mods": list(mods),
        "inventory_sha256": inventario,
        "active": sorted(orden.activos),
        "inactive": sorted(orden.inactivos),
    }


def preparar(raiz: Path, ident: str, perfil: str) -> dict[str, object]:
    """Lee la copia sin escribirla. El empaquetador sella esta declaración junto con el auxiliar."""
    puente.exigir_instancia(raiz, ident)
    if not puente.es_de_calculo(raiz):
        raise ValueError("edición ajena al cálculo previo")
    mo = raiz / "instances" / ident / "mo2"
    directorio = perfiles.carpeta(mo, perfil)
    orden = perfiles.leer_orden(directorio)
    mods = vista.habilitados(mo, perfil)
    # Vincular la declaración a las mismas entradas que se reservarán y respaldarán.
    _, _, proveedores, seleccionado, _ = wrye_mutation_targets(raiz / "runs" / ident, mo, perfil)
    if seleccionado != directorio:
        raise ValueError("el perfil no pertenece a la reserva de WB315")
    return _declarar(raiz, ident, perfil, orden, mods, lab._pin_canonico(tx.inventory(proveedores)))


def comprobar_entradas(
    orden: perfiles.Orden, entradas: dict[str, vista.Entrada], ficha: Path
) -> tuple[list[dict[str, object]], EstructuraPlugin]:
    """Compartir entre la vista previa y la admisión el mismo lector de ganadores."""
    for ruta in entradas:
        if (
            ruta.partition("/")[0] in {"bashtags", "bash patches"}
            or ruta.endswith(".ghost")
            or re.fullmatch(r"bashed patch(?:,.*)?\.(esp|esm|esl)", ruta)
        ):
            raise ValueError("datos de Bash externos, parche u ocultación sin correspondencia demostrada")
    lectura = lector.leer(orden.activos, entradas)
    prevista = modelo.prevision(lectura, orden.activos, ficha)
    return lectura.fuentes, prevista


def admitir(
    raiz: Path,
    ident: str,
    perfil: str,
    orden: perfiles.Orden,
    mods: tuple[str, ...],
    inventario: str,
    entradas: dict[str, vista.Entrada],
) -> ListaCalculada:
    declarado = _declarar(raiz, ident, perfil, orden, mods, inventario)
    ficha = _path(raiz / "candidate/fixtures/wb315-primary.json")
    if not same_json(lab.read(ficha), declarado) or os.path.lexists(ficha.parent / "wb315_ll"):
        raise ValueError("selección modificada o referencia externa en la edición calculada")
    fuentes, prevista = comprobar_entradas(orden, entradas, ficha)
    return ListaCalculada(
        orden.orden, orden.inactivos, perfil, mods, fuentes, inventario, modelo.huella(prevista), prevista
    )


admitir_autoperfil = admitir


def referencia(raiz: Path, lista: ListaCalculada) -> EstructuraPlugin:
    if (
        not puente.es_de_calculo(raiz)
        or lista.esperada.path != raiz / "candidate/fixtures/wb315-primary.json"
        or modelo.huella(lista.esperada) != lista.referencia
    ):
        raise ValueError("predicción alterada o ajena a esta copia")
    return lista.esperada
