"""BodySlide PR 4c-1c (D-N4, D-N5) — plan de selección y composición de ``BuildSelection.xml``.

Brief: ``docs/design/specs/2026-12-09-bodyslide-pr4c-brief.md`` §3.

Propiedades del mecanismo:

- *Ningún choque llega a BodySlide sin un ganador que el operador eligió*: un choque sin clave común,
  sin ganador guardado o con un ganador obsoleto frena antes del spawn.
- *Las mallas esperadas son solo las de los ganadores*: el perdedor de un choque no se construye.
- *El archivo sembrado lleva una ``OutputChoice`` por grafía de la clave* y los ``ZapChoice`` del
  operador tal cual; nada más (ni ``Built`` ni elecciones fuera del plan).
"""

from __future__ import annotations

import defusedxml.ElementTree as DefusedElementTree
import pytest

from sky_claw.local.tools.bodyslide_catalogo import ConflictoDeClave, ConflictoInterno, SalidasDeGrupo
from sky_claw.local.tools.bodyslide_seleccion import (
    MOTIVO_CONFLICTO,
    MOTIVO_GANADOR_INVALIDO,
    BuildSelectionIlegibleError,
    PlanDeSeleccion,
    RechazoDeSeleccion,
    componer_build_selection,
    resolver_plan_de_seleccion,
)

_BASE = "meshes/actors/character/character assets"
_CLAVE = "meshes\\actors\\character\\character assets\\femalebody"


def _salidas(
    *,
    mallas_por_outfit: dict[str, tuple[str, ...]],
    conflictos_de_clave: tuple[ConflictoDeClave, ...] = (),
    choques_sin_clave_comun: tuple[ConflictoInterno, ...] = (),
) -> SalidasDeGrupo:
    por_malla: dict[str, tuple[str, list[str]]] = {}
    for outfit, mallas in mallas_por_outfit.items():
        for malla in mallas:
            por_malla.setdefault(malla.lower(), (malla, []))[1].append(outfit)
    conflictos = tuple(ConflictoInterno(m, tuple(o)) for m, o in por_malla.values() if len(o) > 1)
    return SalidasDeGrupo(
        grupo="CBBE",
        outfits=tuple(mallas_por_outfit),
        nif=tuple(m for m, _ in por_malla.values()),
        conflictos=conflictos,
        conflictos_de_clave=conflictos_de_clave,
        choques_sin_clave_comun=choques_sin_clave_comun,
        mallas_por_outfit=mallas_por_outfit,
    )


_CUERPO = (f"{_BASE}/femalebody_0.nif", f"{_BASE}/femalebody_1.nif")
_MANOS = (f"{_BASE}/femalehands_0.nif", f"{_BASE}/femalehands_1.nif")


def _choque_de_cuerpo(*grafias: str) -> SalidasDeGrupo:
    return _salidas(
        mallas_por_outfit={"CBBE Body": _CUERPO, "CBBE Body Physics": _CUERPO, "CBBE Hands": _MANOS},
        conflictos_de_clave=(
            ConflictoDeClave(grafias=grafias or (_CLAVE,), outfits=("CBBE Body", "CBBE Body Physics")),
        ),
    )


# ---------------------------------------------------------------------------
# Plan de selección (D-N4)
# ---------------------------------------------------------------------------


def test_sin_choques_el_plan_espera_todas_las_mallas_y_no_elige_nada() -> None:
    salidas = _salidas(mallas_por_outfit={"CBBE Body": _CUERPO, "CBBE Hands": _MANOS})
    plan = resolver_plan_de_seleccion(salidas, {})
    assert plan == PlanDeSeleccion(ganadores={}, output_choices=(), nif=_CUERPO + _MANOS)


def test_con_ganador_guardado_solo_se_esperan_las_mallas_de_los_ganadores() -> None:
    # Arrange: el perdedor con la misma clave pero distintos pesos no se construye.
    salidas = _salidas(
        mallas_por_outfit={
            "CBBE Body": _CUERPO,
            "CBBE Body SE": (f"{_BASE}/femalebody.nif",),
            "CBBE Hands": _MANOS,
        },
        conflictos_de_clave=(ConflictoDeClave(grafias=(_CLAVE,), outfits=("CBBE Body", "CBBE Body SE")),),
    )
    # Act
    plan = resolver_plan_de_seleccion(salidas, {_CLAVE: "CBBE Body SE"})
    # Assert
    assert isinstance(plan, PlanDeSeleccion)
    assert plan.ganadores == {_CLAVE: "CBBE Body SE"}
    assert plan.nif == (f"{_BASE}/femalebody.nif",) + _MANOS
    assert plan.output_choices == ((_CLAVE, "CBBE Body SE"),)


def test_una_output_choice_por_cada_grafia_de_la_clave() -> None:
    grafias = (_CLAVE, _CLAVE.replace("femalebody", "FemaleBody"))
    plan = resolver_plan_de_seleccion(_choque_de_cuerpo(*grafias), {_CLAVE: "CBBE Body"})
    assert isinstance(plan, PlanDeSeleccion)
    assert plan.output_choices == tuple((g, "CBBE Body") for g in grafias)


def test_la_clave_guardada_se_busca_sin_distinguir_mayusculas() -> None:
    plan = resolver_plan_de_seleccion(_choque_de_cuerpo(), {_CLAVE.upper(): "CBBE Body"})
    assert isinstance(plan, PlanDeSeleccion)
    assert plan.ganadores == {_CLAVE: "CBBE Body"}


def test_sin_ganador_guardado_es_conflicto_con_clave_y_candidatos() -> None:
    rechazo = resolver_plan_de_seleccion(_choque_de_cuerpo(), {})
    assert isinstance(rechazo, RechazoDeSeleccion)
    assert rechazo.motivo == MOTIVO_CONFLICTO
    assert rechazo.pendientes == ((_CLAVE, ("CBBE Body", "CBBE Body Physics")),)
    assert rechazo.seleccionable is True


def test_un_ganador_que_ya_no_escribe_la_salida_es_ganador_invalido() -> None:
    rechazo = resolver_plan_de_seleccion(_choque_de_cuerpo(), {_CLAVE: "Outfit Borrado"})
    assert isinstance(rechazo, RechazoDeSeleccion)
    assert rechazo.motivo == MOTIVO_GANADOR_INVALIDO
    assert rechazo.pendientes == ((_CLAVE, ("CBBE Body", "CBBE Body Physics")),)
    assert rechazo.seleccionable is True


def test_un_choque_sin_clave_comun_frena_sin_selector_aunque_haya_ganadores() -> None:
    # Arrange: tres outfits, dos con la misma clave y uno con otra, escriben la misma malla.
    salidas = _salidas(
        mallas_por_outfit={"A": _CUERPO, "B": _CUERPO, "C": (_CUERPO[0],)},
        conflictos_de_clave=(ConflictoDeClave(grafias=(_CLAVE,), outfits=("A", "B")),),
        choques_sin_clave_comun=(ConflictoInterno(_CUERPO[0], ("A", "B", "C")),),
    )
    # Act
    rechazo = resolver_plan_de_seleccion(salidas, {_CLAVE: "A"})
    # Assert
    assert isinstance(rechazo, RechazoDeSeleccion)
    assert rechazo.motivo == MOTIVO_CONFLICTO
    assert rechazo.seleccionable is False
    assert rechazo.sin_clave_comun == ((_CUERPO[0], ("A", "B", "C")),)


def test_las_entradas_de_claves_que_ya_no_chocan_se_ignoran() -> None:
    salidas = _salidas(mallas_por_outfit={"CBBE Body": _CUERPO})
    plan = resolver_plan_de_seleccion(salidas, {_CLAVE: "Viejo"})
    assert plan == PlanDeSeleccion(ganadores={}, output_choices=(), nif=_CUERPO)


# ---------------------------------------------------------------------------
# Composición de BuildSelection.xml (D-N5)
# ---------------------------------------------------------------------------


def _elementos(xml: bytes) -> list[tuple[str, dict[str, str]]]:
    raiz = DefusedElementTree.fromstring(xml)
    assert raiz.tag == "BuildSelection"
    return [(e.tag, dict(e.attrib)) for e in raiz]


def _plan() -> PlanDeSeleccion:
    plan = resolver_plan_de_seleccion(_choque_de_cuerpo(), {_CLAVE: "CBBE Body"})
    assert isinstance(plan, PlanDeSeleccion)
    return plan


def test_sin_archivo_del_operador_solo_van_las_elecciones_del_plan() -> None:
    assert _elementos(componer_build_selection(_plan(), None)) == [
        ("OutputChoice", {"path": _CLAVE, "choice": "CBBE Body"})
    ]


def test_se_copian_los_zap_del_operador_y_se_descartan_sus_otras_elecciones_y_records() -> None:
    # Arrange
    original = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<BuildSelection>'
        '<OutputChoice path="meshes\\otra\\cosa" choice="Otro"/>'
        '<ZapChoice project="CBBE Body" zap="Sin pezones" choice="true"/>'
        '<ZapChoice project="CBBE Hands" zap="Uñas" choice="0"/>'
        '<Built path="x" set="CBBE Body"><SetSlider name="a" size="big" value="10"/></Built>'
        "</BuildSelection>"
    ).encode()
    # Act
    elementos = _elementos(componer_build_selection(_plan(), original))
    # Assert
    assert elementos == [
        ("OutputChoice", {"path": _CLAVE, "choice": "CBBE Body"}),
        ("ZapChoice", {"project": "CBBE Body", "zap": "Sin pezones", "choice": "1"}),
        ("ZapChoice", {"project": "CBBE Hands", "zap": "Uñas", "choice": "0"}),
    ]


def test_la_composicion_es_determinista() -> None:
    original = b'<BuildSelection><ZapChoice project="B" zap="z" choice="1"/><ZapChoice project="A" zap="z" choice="0"/></BuildSelection>'
    assert componer_build_selection(_plan(), original) == componer_build_selection(_plan(), original)


@pytest.mark.parametrize(
    "original",
    [
        b"no es xml",
        b"<Otra/>",
        b"<BuildSelection><Desconocido/></BuildSelection>",
        b'<BuildSelection><ZapChoice project="A" choice="1"/></BuildSelection>',
        b'<BuildSelection><ZapChoice project="A" zap="z" choice="quizas"/></BuildSelection>',
        b'<!DOCTYPE x [<!ENTITY a "b">]><BuildSelection/>',
        # Review CodeRabbit #1161: un ZapChoice con hijos está fuera del schema conocido.
        b'<BuildSelection><ZapChoice project="A" zap="z" choice="1"><Desconocido/></ZapChoice></BuildSelection>',
    ],
)
def test_un_archivo_del_operador_fuera_del_schema_no_se_interpreta(original: bytes) -> None:
    with pytest.raises(BuildSelectionIlegibleError):
        componer_build_selection(_plan(), original)


# ---------------------------------------------------------------------------
# Censo: un solo lugar compone la selección que ve BodySlide
# ---------------------------------------------------------------------------


def _llamadores(funcion: str) -> set[str]:
    import ast
    import pathlib

    raiz = pathlib.Path(__file__).resolve().parents[1]
    encontrados: set[str] = set()
    for archivo in sorted((raiz / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Call):
                destino = nodo.func
                nombre = destino.id if isinstance(destino, ast.Name) else getattr(destino, "attr", None)
                if nombre == funcion:
                    encontrados.add(archivo.relative_to(raiz).as_posix())
    return encontrados


def test_solo_el_modulo_de_seleccion_serializa_build_selection() -> None:
    """Brief 4c §4: igualdad literal. Otro serializador podría sembrar elecciones fuera del plan."""
    assert _llamadores("serializar_build_selection") == {"sky_claw/local/tools/bodyslide_seleccion.py"}


def test_resolver_conflictos_no_tiene_llamadores_de_produccion() -> None:
    """El plan de 4c reemplaza a ``resolver_conflictos`` (PR 1): no hay dos resolvedores de ganadores."""
    assert _llamadores("resolver_conflictos") == set()


def test_el_rechazo_distingue_el_ganador_obsoleto_del_que_falta() -> None:
    # Arrange: dos choques; uno con ganador obsoleto y otro nunca elegido.
    otra = _CLAVE.replace("femalebody", "femalehands")
    salidas = _salidas(
        mallas_por_outfit={"A": _CUERPO, "B": _CUERPO, "C": _MANOS, "D": _MANOS},
        conflictos_de_clave=(
            ConflictoDeClave(grafias=(_CLAVE,), outfits=("A", "B")),
            ConflictoDeClave(grafias=(otra,), outfits=("C", "D")),
        ),
    )
    # Act
    rechazo = resolver_plan_de_seleccion(salidas, {_CLAVE: "Borrado"})
    # Assert
    assert isinstance(rechazo, RechazoDeSeleccion)
    assert rechazo.motivo == MOTIVO_GANADOR_INVALIDO
    assert rechazo.invalidos == (_CLAVE,)
    assert [clave for clave, _ in rechazo.pendientes] == [_CLAVE, otra]


@pytest.mark.parametrize("encoding", ["bogus", "shift_jis"])
def test_una_codificacion_que_el_parser_no_soporta_no_se_interpreta(encoding: str) -> None:
    # expat lanza LookupError / ValueError, no ParseError: tiene que fallar igual de controlado.
    original = f'<?xml version="1.0" encoding="{encoding}"?><BuildSelection/>'.encode("ascii")
    with pytest.raises(BuildSelectionIlegibleError):
        componer_build_selection(_plan(), original)


def test_solo_el_servicio_resuelve_y_solo_el_runner_compone_la_seleccion() -> None:
    """Brief 4c D-N4: la resolución vive solo en el servicio; la composición, solo en el runner."""
    assert _llamadores("resolver_plan_de_seleccion") == {"sky_claw/local/tools/bodyslide_service.py"}
    assert _llamadores("componer_build_selection") == {"sky_claw/local/tools/bodyslide_runner.py"}
