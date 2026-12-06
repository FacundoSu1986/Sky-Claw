"""PR 3b-1 — el manifiesto certifica rutas EXACTAS, no solo conteos (D-B del brief de PR 3).

Brief ``docs/design/specs/2026-12-04-bodyslide-pr3-brief.md`` §4 D-B:

- ``ManifiestoArtefactos`` gana las rutas ``.nif`` esperadas (relativas a ``-t``) y
  ``evaluar_veredicto`` exige que estén TODAS en el staging; los conteos siguen como piso.
- Las rutas se comparan con el disco por la clave ``lower()`` (la de ``ganadores.py``), nunca
  ``casefold()`` ni igualdad exacta: en Windows dos outfits que escriben en la misma carpeta con
  distinta capitalización dejan la grafía del primero.
- Un manifiesto verificado sin rutas no certifica: un conteo mata falso verde, no certifica mallas.
- El ``.tri`` no es requisito mientras ninguna pieza prediga morfos: un ``.tri`` de más o de menos
  no cambia el veredicto.
"""

from __future__ import annotations

import pytest

from sky_claw.local.tools.bodyslide_headless import (
    EvidenciaDeBuild,
    HeadlessContractError,
    ManifiestoArtefactos,
    emparejar_rutas,
    evaluar_veredicto,
)

_A = "meshes/armor/cbbe/body_0.nif"
_B = "meshes/armor/cbbe/body_1.nif"


def _evidencia(rutas: frozenset[str], *, tri: int = 0) -> EvidenciaDeBuild:
    return EvidenciaDeBuild(
        return_code=0,
        log_atribuible=True,
        artefactos_nif=len(rutas),
        artefactos_tri=tri,
        rutas_nif=rutas,
        preset_efectivo_verificado=True,
    )


def _verificado(*rutas: str) -> ManifiestoArtefactos:
    return ManifiestoArtefactos(
        nif_requeridos=len(rutas), nif_rutas=frozenset(rutas), verificado=True, procedencia="fixture:rutas"
    )


# --------------------------------------------------------------------------- #
# Validación del manifiesto
# --------------------------------------------------------------------------- #


def test_un_manifiesto_verificado_sin_rutas_no_se_puede_construir() -> None:
    with pytest.raises(HeadlessContractError, match="rutas"):
        ManifiestoArtefactos(nif_requeridos=1, verificado=True, procedencia="fixture:rutas")


def test_el_conteo_de_nif_coincide_con_las_rutas_declaradas() -> None:
    with pytest.raises(HeadlessContractError, match="nif_requeridos"):
        ManifiestoArtefactos(nif_requeridos=1, nif_rutas=frozenset({_A, _B}))


@pytest.mark.parametrize(
    "ruta",
    [
        "",
        "/meshes/a.nif",
        "C:/meshes/a.nif",
        "meshes\\a.nif",
        "meshes/../a.nif",
        "meshes/./a.nif",
        "meshes//a.nif",
        "meshes/a.tri",
        "meshes/a\x00.nif",
    ],
)
def test_una_ruta_del_manifiesto_invalida_falla_cerrado(ruta: str) -> None:
    with pytest.raises(HeadlessContractError):
        ManifiestoArtefactos(nif_requeridos=1, nif_rutas=frozenset({ruta}))


def test_dos_rutas_que_solo_difieren_en_mayusculas_son_la_misma_malla() -> None:
    with pytest.raises(HeadlessContractError, match="mayúsculas"):
        ManifiestoArtefactos(nif_requeridos=2, nif_rutas=frozenset({_A, _A.upper()}))


def test_las_rutas_del_manifiesto_tienen_que_ser_un_frozenset_de_str() -> None:
    with pytest.raises(HeadlessContractError):
        ManifiestoArtefactos(nif_requeridos=1, nif_rutas=[_A])  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Emparejamiento con el disco (clave lower())
# --------------------------------------------------------------------------- #


def test_el_emparejamiento_devuelve_la_grafia_de_disco() -> None:
    resultado = emparejar_rutas(frozenset({_A}), frozenset({"Meshes/Armor/CBBE/Body_0.nif"}))
    assert resultado.en_disco == frozenset({"Meshes/Armor/CBBE/Body_0.nif"})
    assert resultado.faltantes == ()
    assert resultado.ambiguas == ()


def test_el_emparejamiento_informa_las_faltantes_ordenadas() -> None:
    resultado = emparejar_rutas(frozenset({_B, _A}), frozenset())
    assert resultado.faltantes == (_A, _B)
    assert resultado.en_disco == frozenset()


def test_dos_archivos_en_disco_con_la_misma_clave_son_ambiguos() -> None:
    resultado = emparejar_rutas(frozenset({_A}), frozenset({_A, _A.upper()}))
    assert resultado.ambiguas == (_A,)
    assert resultado.en_disco == frozenset()


def test_la_clave_es_lower_y_no_casefold() -> None:
    """``ß`` y ``ss`` son la misma clave con ``casefold()`` y distintas con ``lower()`` (#838/#852)."""
    resultado = emparejar_rutas(frozenset({"meshes/strasse.nif"}), frozenset({"meshes/straße.nif"}))
    assert resultado.faltantes == ("meshes/strasse.nif",)


# --------------------------------------------------------------------------- #
# Veredicto
# --------------------------------------------------------------------------- #


def test_todas_las_rutas_presentes_con_otra_capitalizacion_es_success() -> None:
    veredicto = evaluar_veredicto(_evidencia(frozenset({_A.upper(), _B})), _verificado(_A, _B))
    assert veredicto.estado == "SUCCESS"


def test_el_conteo_alcanza_pero_falta_una_ruta_es_failure() -> None:
    """Dos mallas escritas, pero no las dos que el manifiesto exige: el conteo ya no alcanza."""
    veredicto = evaluar_veredicto(_evidencia(frozenset({_A, "meshes/armor/otra/body_0.nif"})), _verificado(_A, _B))
    assert veredicto.estado == "FAILURE"
    assert _B in veredicto.razon


def test_una_ruta_ambigua_en_disco_es_failure() -> None:
    veredicto = evaluar_veredicto(_evidencia(frozenset({_A, _A.upper(), _B})), _verificado(_A, _B))
    assert veredicto.estado == "FAILURE"
    assert "ambigu" in veredicto.razon


def test_faltan_rutas_en_un_manifiesto_no_verificado_tambien_es_failure() -> None:
    """La ausencia de una malla exigida es un FAILURE aunque el manifiesto no certifique."""
    manifiesto = ManifiestoArtefactos(nif_requeridos=2, nif_rutas=frozenset({_A, _B}))
    veredicto = evaluar_veredicto(_evidencia(frozenset({_A, "meshes/x.nif"})), manifiesto)
    assert veredicto.estado == "FAILURE"


def test_rutas_presentes_en_un_manifiesto_no_verificado_es_evidence_incomplete() -> None:
    manifiesto = ManifiestoArtefactos(nif_requeridos=2, nif_rutas=frozenset({_A, _B}))
    veredicto = evaluar_veredicto(_evidencia(frozenset({_A, _B})), manifiesto)
    assert veredicto.estado == "EVIDENCE_INCOMPLETE"


@pytest.mark.parametrize("tri", [0, 1, 3])
def test_un_tri_no_exigido_no_cambia_el_veredicto(tri: int) -> None:
    veredicto = evaluar_veredicto(_evidencia(frozenset({_A, _B}), tri=tri), _verificado(_A, _B))
    assert veredicto.estado == "SUCCESS"
