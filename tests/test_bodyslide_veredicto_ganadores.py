"""4c-1c (2/2) — veredicto D-N6: la selección aplicada por BodySlide contra los ganadores del plan.

Upstream (BodySlideAppBuild.cpp:1477) loguea, SOLO cuando descartó elecciones en conflicto:
«Command-line build applied saved BuildSelection for output '%s': selected '%s', skipped %d
conflicting choice(s).» — la clave es la grafía retenida de ``OutputPath\\OutputFile``.

Tabla D-N6 (cada fila, un caso):
- cada clave declarada con exactamente una marca y selected == declarado ⇒ puede llegar a SUCCESS;
- marca para una clave NO declarada ⇒ EVIDENCE_INCOMPLETE;
- clave declarada sin marca, con dos marcas o con otro selected ⇒ FAILURE;
- «all write» (sin ganador) ⇒ FAILURE (ya cubierto: no cambia);
- marca presente pero imposible de parsear ⇒ EVIDENCE_INCOMPLETE.
"""

from __future__ import annotations

import pytest

from sky_claw.local.tools.bodyslide_headless import (
    EvidenciaDeBuild,
    HeadlessContractError,
    ManifiestoArtefactos,
    evaluar_veredicto,
    selecciones_aplicadas_de,
)

_A = "meshes/armor/cbbe/body_0.nif"
_CLAVE = "meshes/armor/cbbe\\body"


def _linea(clave: str, elegido: str, saltadas: int = 1) -> str:
    return (
        f"Command-line build applied saved BuildSelection for output '{clave}': "
        f"selected '{elegido}', skipped {saltadas} conflicting choice(s)."
    )


def _evidencia(*, marcas: tuple[tuple[str, str], ...] = (), verificable: bool | None = None) -> EvidenciaDeBuild:
    return EvidenciaDeBuild(
        return_code=0,
        log_atribuible=True,
        artefactos_nif=1,
        rutas_nif=frozenset({_A}),
        preset_efectivo_verificado=True,
        log_contiene_conflicto_verificable=bool(marcas) if verificable is None else verificable,
        selecciones_aplicadas=marcas,
    )


def _manifiesto(ganadores: tuple[tuple[str, str], ...] = ()) -> ManifiestoArtefactos:
    return ManifiestoArtefactos(
        nif_requeridos=1,
        nif_rutas=frozenset({_A}),
        verificado=True,
        procedencia="fixture:ganadores",
        ganadores=ganadores,
    )


# --------------------------------------------------------------------------- #
# Parser de la marca
# --------------------------------------------------------------------------- #


def test_el_parser_extrae_clave_y_outfit_de_cada_linea() -> None:
    texto = "\n".join(["otra cosa", _linea(_CLAVE, "CBBE Body"), _linea("x\\y", "Otro", 2)])
    assert selecciones_aplicadas_de(texto) == ((_CLAVE, "CBBE Body"), ("x\\y", "Otro"))


def test_el_parser_sin_marcas_devuelve_vacio() -> None:
    assert selecciones_aplicadas_de("Outfits 'a' all write 'b', building 'a'.") == ()


# --------------------------------------------------------------------------- #
# Tabla D-N6
# --------------------------------------------------------------------------- #


def test_marca_unica_igual_al_ganador_declarado_es_success() -> None:
    veredicto = evaluar_veredicto(
        _evidencia(marcas=((_CLAVE, "CBBE Body"),)), _manifiesto(((_CLAVE.lower(), "CBBE Body"),))
    )
    assert veredicto.estado == "SUCCESS", veredicto.razon


def test_la_clave_se_compara_sin_mayusculas() -> None:
    veredicto = evaluar_veredicto(
        _evidencia(marcas=(("MESHES/Armor/CBBE\\Body", "CBBE Body"),)), _manifiesto(((_CLAVE.lower(), "CBBE Body"),))
    )
    assert veredicto.estado == "SUCCESS", veredicto.razon


def test_marca_para_clave_no_declarada_es_evidence_incomplete() -> None:
    veredicto = evaluar_veredicto(_evidencia(marcas=((_CLAVE, "CBBE Body"),)), _manifiesto())
    assert veredicto.estado == "EVIDENCE_INCOMPLETE"


def test_marca_sin_manifiesto_es_evidence_incomplete() -> None:
    veredicto = evaluar_veredicto(_evidencia(marcas=((_CLAVE, "CBBE Body"),)), None)
    assert veredicto.estado == "EVIDENCE_INCOMPLETE"


def test_clave_declarada_sin_marca_es_failure() -> None:
    veredicto = evaluar_veredicto(_evidencia(), _manifiesto(((_CLAVE.lower(), "CBBE Body"),)))
    assert veredicto.estado == "FAILURE"


def test_otro_outfit_elegido_es_failure() -> None:
    veredicto = evaluar_veredicto(_evidencia(marcas=((_CLAVE, "Otro"),)), _manifiesto(((_CLAVE.lower(), "CBBE Body"),)))
    assert veredicto.estado == "FAILURE"


def test_dos_marcas_para_la_misma_clave_es_failure() -> None:
    veredicto = evaluar_veredicto(
        _evidencia(marcas=((_CLAVE, "CBBE Body"), (_CLAVE.upper(), "CBBE Body"))),
        _manifiesto(((_CLAVE.lower(), "CBBE Body"),)),
    )
    assert veredicto.estado == "FAILURE"


def test_failure_de_clave_declarada_domina_a_marca_no_declarada() -> None:
    veredicto = evaluar_veredicto(
        _evidencia(marcas=(("otra\\clave", "X"),)), _manifiesto(((_CLAVE.lower(), "CBBE Body"),))
    )
    assert veredicto.estado == "FAILURE"


def test_marca_detectada_pero_ilegible_es_evidence_incomplete() -> None:
    veredicto = evaluar_veredicto(_evidencia(verificable=True), _manifiesto())
    assert veredicto.estado == "EVIDENCE_INCOMPLETE"


def test_conflicto_sin_ganador_sigue_siendo_failure_aunque_haya_marca_correcta() -> None:
    evidencia = EvidenciaDeBuild(
        return_code=0,
        log_atribuible=True,
        artefactos_nif=1,
        rutas_nif=frozenset({_A}),
        preset_efectivo_verificado=True,
        log_contiene_conflicto_sin_ganador=True,
        log_contiene_conflicto_verificable=True,
        selecciones_aplicadas=((_CLAVE, "CBBE Body"),),
    )
    assert evaluar_veredicto(evidencia, _manifiesto(((_CLAVE.lower(), "CBBE Body"),))).estado == "FAILURE"


# --------------------------------------------------------------------------- #
# Validación del manifiesto
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "ganadores",
    [
        ((_CLAVE.upper(), "CBBE Body"),),  # clave no normalizada a minúsculas
        ((_CLAVE.lower(), ""),),  # outfit vacío
        (("", "X"),),  # clave vacía
        ((_CLAVE.lower(), "A"), (_CLAVE.lower(), "B")),  # clave repetida
        [(_CLAVE.lower(), "A")],  # no es tupla
    ],
)
def test_ganadores_invalidos_no_construyen_manifiesto(ganadores: object) -> None:
    with pytest.raises(HeadlessContractError, match="ganadores"):
        _manifiesto(ganadores)  # type: ignore[arg-type]


@pytest.mark.parametrize("huella", ["", "abc", "Z" * 64, "A" * 64])
def test_huella_de_build_selection_invalida_no_construye(huella: str) -> None:
    with pytest.raises(HeadlessContractError, match="build_selection_sha256"):
        ManifiestoArtefactos(nif_requeridos=1, nif_rutas=frozenset({_A}), build_selection_sha256=huella)


# --------------------------------------------------------------------------- #
# Runner: la cola atribuible lleva las marcas parseadas
# --------------------------------------------------------------------------- #


def test_el_log_atribuible_entrega_las_selecciones_aplicadas(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from sky_claw.local.tools import bodyslide_runner as mod

    exe = tmp_path / "BodySlide x64.exe"
    exe.write_bytes(b"")
    texto = "\n".join(
        ["corrida vieja", _linea("vieja\\clave", "Vieja"), mod._FIRMA_DE_CORRIDA, _linea(_CLAVE, "CBBE Body")]
    )
    (tmp_path / mod._NOMBRE_DEL_LOG).write_text(texto, encoding="utf-8")

    cola = mod._leer_log(exe)

    assert cola.atribuible
    assert cola.conflicto_verificable
    assert cola.selecciones_aplicadas == ((_CLAVE, "CBBE Body"),)


def test_una_marca_ilegible_junto_a_otra_legible_es_evidence_incomplete() -> None:
    # Review CodeRabbit #1161: la marca legible satisface la clave declarada, pero hay otra que no se
    # pudo interpretar; no se sabe qué eligió BodySlide ahí ⇒ nunca SUCCESS.
    evidencia = EvidenciaDeBuild(
        return_code=0,
        log_atribuible=True,
        artefactos_nif=1,
        rutas_nif=frozenset({_A}),
        preset_efectivo_verificado=True,
        log_contiene_conflicto_verificable=True,
        selecciones_aplicadas=((_CLAVE, "CBBE Body"),),
        marcas_de_seleccion_en_log=2,
    )
    veredicto = evaluar_veredicto(evidencia, _manifiesto(((_CLAVE.lower(), "CBBE Body"),)))
    assert veredicto.estado == "EVIDENCE_INCOMPLETE"


def test_la_cola_cuenta_las_marcas_aunque_no_se_puedan_parsear(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from sky_claw.local.tools import bodyslide_runner as mod

    exe = tmp_path / "BodySlide x64.exe"
    exe.write_bytes(b"")
    texto = "\n".join([mod._FIRMA_DE_CORRIDA, _linea(_CLAVE, "CBBE Body"), "applied saved BuildSelection ???"])
    (tmp_path / mod._NOMBRE_DEL_LOG).write_text(texto, encoding="utf-8")

    cola = mod._leer_log(exe)

    assert cola.selecciones_aplicadas == ((_CLAVE, "CBBE Body"),)
    assert cola.marcas_de_seleccion == 2


def test_clave_declarada_satisfecha_mas_marca_no_declarada_es_evidence_incomplete() -> None:
    veredicto = evaluar_veredicto(
        _evidencia(marcas=((_CLAVE, "CBBE Body"), ("otra\\clave", "X"))),
        _manifiesto(((_CLAVE.lower(), "CBBE Body"),)),
    )
    assert veredicto.estado == "EVIDENCE_INCOMPLETE", veredicto.razon
