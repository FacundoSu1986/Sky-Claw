"""BodySlide PR 4c-1c — plan de selección y composición de ``BuildSelection.xml`` (D-N4, D-N5).

Brief: ``docs/design/specs/2026-12-09-bodyslide-pr4c-brief.md`` §3.

Puro, sin I/O: recibe las salidas del grupo (catálogo de la copia fija) y los ganadores que el operador
guardó, y devuelve qué mallas se esperan y qué ``OutputChoice`` siembra. La propiedad: *ningún choque
llega a BodySlide sin un ganador que el operador eligió*. Un choque sin clave común no tiene elección
posible; uno sin ganador o con un ganador obsoleto frena antes del spawn.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

import defusedxml.ElementTree as DefusedElementTree

from sky_claw.local.tools.bodyslide_catalogo import ConflictoDeClave, SalidasDeGrupo
from sky_claw.local.tools.bodyslide_headless import HeadlessContractError, serializar_build_selection

#: Algún choque no tiene ganador guardado, o no tiene clave común: ``CONFLICT_IN_GROUP``.
MOTIVO_CONFLICTO: Final = "CONFLICT_IN_GROUP"
#: Un ganador guardado ya no escribe esa salida en la copia: ``PRECONDITION_FAILED`` (D-N4).
MOTIVO_GANADOR_INVALIDO: Final = "GANADOR_INVALIDO"

# Upstream @ 99103c3b, ``BuildSelection.cpp``: los únicos hijos que lee de ``<BuildSelection>``.
_HIJOS_CONOCIDOS: Final = frozenset({"OutputChoice", "ZapChoice", "Built"})
# ``BoolAttribute`` de tinyxml2: se aceptan solo las grafías inequívocas.
_BOOLEANOS: Final = {"1": True, "0": False, "true": True, "false": False}


class BuildSelectionIlegibleError(ValueError):
    """El ``BuildSelection.xml`` del operador no respeta el schema conocido: no se interpreta."""


@dataclass(frozen=True, slots=True)
class PlanDeSeleccion:
    """Lo que la corrida declara: ganador por clave, ``OutputChoice`` a sembrar y mallas esperadas."""

    #: Clave de upstream en minúsculas → outfit ganador.
    ganadores: Mapping[str, str]
    #: ``(grafía de la clave, outfit)``: una por cada grafía distinta (D-N2).
    output_choices: tuple[tuple[str, str], ...]
    #: Mallas que el build tiene que escribir: solo las de outfits que no perdieron un choque.
    nif: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RechazoDeSeleccion:
    """El plan no se puede armar: BodySlide no se lanza."""

    motivo: str
    #: ``(clave, candidatos)`` de cada choque sin ganador válido; el operador puede elegir.
    pendientes: tuple[tuple[str, tuple[str, ...]], ...] = ()
    #: ``(malla, outfits)`` de cada choque sin clave común; ninguna elección lo resuelve.
    sin_clave_comun: tuple[tuple[str, tuple[str, ...]], ...] = field(default=())
    #: Claves de ``pendientes`` cuyo ganador guardado ya no escribe la salida (el resto no tiene ninguno).
    invalidos: tuple[str, ...] = ()

    @property
    def seleccionable(self) -> bool:
        """Las superficies ofrecen el selector solo si guardar ganadores puede destrabar la corrida."""
        return not self.sin_clave_comun


def resolver_plan_de_seleccion(
    salidas: SalidasDeGrupo, ganadores_del_grupo: Mapping[str, str]
) -> PlanDeSeleccion | RechazoDeSeleccion:
    """D-N4: el ganador de cada choque sale de lo que el operador guardó para el grupo.

    Las entradas guardadas para claves que ya no chocan se ignoran (no se siembran).
    """
    if salidas.choques_sin_clave_comun:
        return RechazoDeSeleccion(
            motivo=MOTIVO_CONFLICTO,
            sin_clave_comun=tuple((c.salida, c.outfits) for c in salidas.choques_sin_clave_comun),
        )
    guardados = {clave.lower(): outfit for clave, outfit in ganadores_del_grupo.items()}
    ganadores: dict[str, str] = {}
    choices: list[tuple[str, str]] = []
    perdedores: set[str] = set()
    pendientes: list[tuple[str, tuple[str, ...]]] = []
    invalidos: list[str] = []
    for conflicto in salidas.conflictos_de_clave:
        clave = conflicto.grafias[0].lower()
        ganador = guardados.get(clave)
        if ganador is None or ganador not in conflicto.outfits:
            if ganador is not None:
                invalidos.append(clave)
            pendientes.append((clave, conflicto.outfits))
            continue
        ganadores[clave] = ganador
        choices.extend((grafia, ganador) for grafia in conflicto.grafias)
        perdedores.update(o for o in conflicto.outfits if o != ganador)
    if pendientes:
        motivo = MOTIVO_GANADOR_INVALIDO if invalidos else MOTIVO_CONFLICTO
        return RechazoDeSeleccion(motivo=motivo, pendientes=tuple(pendientes), invalidos=tuple(invalidos))
    construidas = {
        malla.lower()
        for outfit, mallas in salidas.mallas_por_outfit.items()
        if outfit not in perdedores
        for malla in mallas
    }
    return PlanDeSeleccion(
        ganadores=ganadores,
        output_choices=tuple(choices),
        nif=tuple(malla for malla in salidas.nif if malla.lower() in construidas),
    )


def choques_para_elegir(
    salidas: SalidasDeGrupo,
    ganadores_del_grupo: Mapping[str, str],
    plan: PlanDeSeleccion | RechazoDeSeleccion,
) -> dict[str, list[dict[str, object]]]:
    """D-N7: cada choque del grupo, con lo guardado y su estado, para que el operador elija.

    El estado sale de ``plan``, lo que :func:`resolver_plan_de_seleccion` decide para la corrida con las
    mismas salidas y ganadores (lo calcula el servicio, el único que resuelve, D-N4): ``elegido``,
    ``pendiente`` (nada guardado) o ``invalido`` (lo guardado ya no escribe la salida).
    Con algún choque sin clave común no se ofrece ninguna elección: no destrabaría la corrida (D-N2).
    """
    rechazo = plan if isinstance(plan, RechazoDeSeleccion) else None
    if rechazo is not None and not rechazo.seleccionable:
        return {
            "choques": [],
            "sin_clave_comun": [
                {"salida": salida, "outfits": list(outfits)} for salida, outfits in rechazo.sin_clave_comun
            ],
        }
    guardados = {clave.lower(): outfit for clave, outfit in ganadores_del_grupo.items()}
    choques: list[dict[str, object]] = []
    for conflicto in salidas.conflictos_de_clave:
        clave = conflicto.grafias[0].lower()
        guardado = guardados.get(clave)
        if guardado is None:
            estado = "pendiente"
        elif rechazo is not None and clave in rechazo.invalidos:
            estado = "invalido"
        else:
            estado = "elegido"
        choques.append({"clave": clave, "candidatos": list(conflicto.outfits), "guardado": guardado, "estado": estado})
    return {"choques": choques, "sin_clave_comun": []}


def validar_candidato_de_choque(conflictos: tuple[ConflictoDeClave, ...], clave: str, outfit: str) -> None:
    """D-N7: la clave tiene que chocar en el grupo y el outfit ser candidato de ese choque.

    Es la misma comparación que hace :func:`resolver_plan_de_seleccion` (clave canónica =
    primera grafía en minúsculas): un ganador que el resolver ignoraría o marcaría inválido
    se rechaza acá, antes de pedir aprobación o escribir.

    Raises:
        HeadlessContractError: la clave no está en conflicto o el outfit no es candidato.
    """
    for conflicto in conflictos:
        if not isinstance(conflicto, ConflictoDeClave) or not conflicto.grafias:
            continue
        if clave.lower() != conflicto.grafias[0].lower():
            continue
        if outfit in conflicto.outfits:
            return
        raise HeadlessContractError(
            f"el outfit {outfit!r} no escribe la salida en conflicto {clave!r}: candidatos {list(conflicto.outfits)!r}"
        )
    raise HeadlessContractError(f"la clave {clave!r} no está en conflicto en este grupo")


def _zaps_del_operador(original: bytes) -> dict[tuple[str, str], bool]:
    try:
        raiz = DefusedElementTree.fromstring(original)
    # expat no envuelve una codificación que no soporta: sale como LookupError o ValueError
    # (``DefusedXmlException`` también es un ValueError).
    except (DefusedElementTree.ParseError, LookupError, ValueError) as exc:
        raise BuildSelectionIlegibleError(f"BuildSelection.xml del operador no es XML válido: {exc}") from exc
    if raiz.tag != "BuildSelection":
        raise BuildSelectionIlegibleError(f"raíz inesperada en BuildSelection.xml: {raiz.tag!r}")
    zaps: dict[tuple[str, str], bool] = {}
    for hijo in raiz:
        if hijo.tag not in _HIJOS_CONOCIDOS:
            raise BuildSelectionIlegibleError(f"elemento desconocido en BuildSelection.xml: {hijo.tag!r}")
        if hijo.tag != "ZapChoice":
            continue
        if len(hijo):
            raise BuildSelectionIlegibleError("ZapChoice con elementos hijos en BuildSelection.xml")
        project, zap, choice = hijo.get("project"), hijo.get("zap"), hijo.get("choice")
        if not project or not zap or choice is None or choice.strip().lower() not in _BOOLEANOS:
            raise BuildSelectionIlegibleError(f"ZapChoice incompleta o ambigua en BuildSelection.xml: {hijo.attrib!r}")
        zaps[(project, zap)] = _BOOLEANOS[choice.strip().lower()]
    return zaps


def componer_build_selection(plan: PlanDeSeleccion, original: bytes | None) -> bytes:
    """D-N5: el archivo sembrado lleva las ``OutputChoice`` del plan y los ``ZapChoice`` del operador.

    Sin ``Built`` ni otras ``OutputChoice``: el fallback a records solo aplica cuando la elección no es
    válida, y una salida sin elección del plan ya frenó en D-N4.

    Raises:
        BuildSelectionIlegibleError: el archivo del operador no respeta el schema conocido.
    """
    zaps = _zaps_del_operador(original) if original is not None else {}
    try:
        texto = serializar_build_selection(dict(plan.output_choices), zap_selecciones=zaps)
    except HeadlessContractError as exc:
        raise BuildSelectionIlegibleError(str(exc)) from exc
    return texto.encode("utf-8")


__all__ = [
    "MOTIVO_CONFLICTO",
    "MOTIVO_GANADOR_INVALIDO",
    "BuildSelectionIlegibleError",
    "PlanDeSeleccion",
    "RechazoDeSeleccion",
    "componer_build_selection",
    "resolver_plan_de_seleccion",
]
