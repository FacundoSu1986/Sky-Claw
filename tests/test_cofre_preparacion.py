from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from sky_claw.local.frozen_runtime.cofre_preparacion import CofrePreparacion, PreparacionCofreError
from sky_claw.local.frozen_runtime.errors import IdentidadPropietarioNoVerificadaError
from sky_claw.local.frozen_runtime.owner_consent import IdentidadPropietario, verificar_identidad_telegram
from tests.test_frozen_runtime_p7_provisioning import _escribir_arbol, parche_identidad  # noqa: F401

_PASOS = ("A1", "A2", "A3", "A4a", "A4b")


@pytest.fixture
def preparacion(tmp_path: Path, parche_identidad: None) -> CofrePreparacion:  # noqa: F811
    steam = tmp_path / "Steam" / "steamapps" / "common" / "Skyrim Special Edition"
    stock = _escribir_arbol(tmp_path / "Copia preparada")
    evidencia = tmp_path / "Evidencia"
    evidencia.mkdir()
    steam.mkdir(parents=True)
    clones = tmp_path / "Copias para jugar"
    clones.mkdir()
    return CofrePreparacion(
        storage_root=tmp_path / "Cofre",
        managed_source_root=steam,
        stock_source_root=stock,
        clone_parent=clones,
        clone_id="skyrim-protegido",
        stock_reference_file=evidencia / "referencia.json",
        approved_stock_reference_digest_file=evidencia / "huella.txt",
    )


@pytest.fixture
def propietario() -> IdentidadPropietario:
    return verificar_identidad_telegram(
        {"message": {"from": {"id": 42}, "chat": {"id": 42, "type": "private"}}},
        operador_configurado=42,
    )


def _archivos(raiz: Path) -> dict[Path, bytes]:
    return {p.relative_to(raiz): p.read_bytes() for p in raiz.rglob("*") if p.is_file()}


@pytest.mark.parametrize("paso", _PASOS)
def test_cada_paso_pide_su_propia_aprobacion(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario, paso: str
) -> None:
    anterior = None
    for previo in _PASOS[: _PASOS.index(paso)]:
        anterior = preparacion.proponer(previo)
        preparacion.ejecutar(anterior, propietario)

    raiz = preparacion.storage_root.parent
    antes = _archivos(raiz)
    assert preparacion.siguiente_paso() == paso
    propuesta = preparacion.proponer(paso)
    assert _archivos(raiz) == antes

    with pytest.raises(IdentidadPropietarioNoVerificadaError):
        preparacion.ejecutar(propuesta, cast(IdentidadPropietario, None))
    if anterior is not None:
        with pytest.raises(PreparacionCofreError):
            preparacion.ejecutar(anterior, propietario)
    with pytest.raises(PreparacionCofreError):
        preparacion.ejecutar(replace(propuesta, huella="0" * 64), propietario)

    assert _archivos(raiz) == antes
    assert preparacion.siguiente_paso() == paso


def test_prepara_en_orden_sin_escribir_en_steam_o_en_la_copia_fuente(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario
) -> None:
    stock_antes = _archivos(preparacion.stock_source_root)
    steam_antes = _archivos(preparacion.managed_source_root)
    for paso in _PASOS:
        assert preparacion.siguiente_paso() == paso
        preparacion.ejecutar(preparacion.proponer(paso), propietario)
        preparacion = replace(preparacion)  # el siguiente paso también se conserva tras reabrir
    assert preparacion.siguiente_paso() is None
    assert _archivos(preparacion.stock_source_root) == stock_antes
    assert _archivos(preparacion.managed_source_root) == steam_antes
    assert _archivos(preparacion.clone_parent / preparacion.clone_id) == stock_antes
    evidencias = preparacion.approved_stock_reference_digest_file.parent
    recibos = [json.loads(ruta.read_bytes()) for ruta in evidencias.glob("cofre-aprobacion-*.json")]
    assert sorted(recibo["paso"] for recibo in recibos) == sorted(_PASOS)
    assert all(recibo["propietario"] == "42" and recibo["superficie"] == "telegram" for recibo in recibos)
    assert len({recibo["huella"] for recibo in recibos}) == len(_PASOS)
    assert set(evidencias.iterdir()) == {
        preparacion.stock_reference_file,
        preparacion.approved_stock_reference_digest_file,
        *evidencias.glob("cofre-aprobacion-*.json"),
    }


def test_una_aprobacion_no_permite_cambiar_el_arbol(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario
) -> None:
    propuesta = preparacion.proponer("A1")
    (preparacion.stock_source_root / "Data" / "Directorio nuevo").mkdir()
    with pytest.raises(PreparacionCofreError):
        preparacion.ejecutar(propuesta, propietario)
    assert not preparacion.stock_reference_file.exists()
    assert not preparacion.approved_stock_reference_digest_file.exists()
    assert not preparacion.storage_root.exists()


def test_rechaza_destino_en_steam_antes_de_escribir(preparacion: CofrePreparacion) -> None:
    preparacion = replace(
        preparacion,
        stock_reference_file=preparacion.managed_source_root.parent.parent / "referencia.json",
    )
    with pytest.raises(PreparacionCofreError):
        preparacion.proponer("A1")


def test_una_copia_con_setup_alterado_no_habilita_sellado(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario
) -> None:
    for paso in _PASOS:
        preparacion.ejecutar(preparacion.proponer(paso), propietario)
    (preparacion.clone_parent / preparacion.clone_id / "skse64_loader.exe").write_bytes(b"loader-cambiado")
    with pytest.raises(PreparacionCofreError, match="cambi"):
        preparacion.siguiente_paso()
