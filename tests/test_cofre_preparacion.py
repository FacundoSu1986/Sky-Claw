from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

from sky_claw.local.frozen_runtime import cofre_preparacion
from sky_claw.local.frozen_runtime.cofre_preparacion import CofrePreparacion, PreparacionCofreError
from sky_claw.local.frozen_runtime.errors import IdentidadPropietarioNoVerificadaError, RuntimeSetupError
from sky_claw.local.frozen_runtime.owner_consent import IdentidadPropietario, verificar_identidad_telegram
from tests.test_frozen_runtime_p7_provisioning import _escribir_arbol, parche_identidad  # noqa: F401

_PASOS = ("A3", "A1", "A2", "A4a", "A4b")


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


@pytest.mark.parametrize("paso", _PASOS)
def test_cancelar_durante_la_revalidacion_no_publica_el_recibo_ni_muta(
    preparacion: CofrePreparacion,
    propietario: IdentidadPropietario,
    paso: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for previo in _PASOS[: _PASOS.index(paso)]:
        preparacion.ejecutar(preparacion.proponer(previo), propietario)
    propuesta = preparacion.proponer(paso)
    raiz = preparacion.storage_root.parent
    antes = _archivos(raiz)
    cancelacion = threading.Event()
    revalidar = CofrePreparacion._proponer

    def revalidar_con_cancelacion(
        self: CofrePreparacion, codigo: str, rutas: tuple[Path, ...]
    ) -> cofre_preparacion.PropuestaPreparacion:
        actual = revalidar(self, codigo, rutas)
        cancelacion.set()
        return actual

    monkeypatch.setattr(CofrePreparacion, "_proponer", revalidar_con_cancelacion)
    mutaciones = {
        nombre: Mock(wraps=getattr(cofre_preparacion, nombre))
        for nombre in (
            "escribir_evidencia_cofre",
            "initialize_frozen_runtime_storage",
            "publicar_generation_desde_stock",
            "crear_runtime_clone_desde_generation",
        )
    }
    for nombre, operacion in mutaciones.items():
        monkeypatch.setattr(cofre_preparacion, nombre, operacion)
    with pytest.raises(PreparacionCofreError, match="canceló"):
        preparacion.ejecutar(propuesta, propietario, cancelacion)

    for operacion in mutaciones.values():
        operacion.assert_not_called()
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
    propuesta = preparacion.proponer("A3")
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
        preparacion.proponer("A3")


def test_una_copia_con_setup_alterado_no_habilita_sellado(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario
) -> None:
    for paso in _PASOS:
        preparacion.ejecutar(preparacion.proponer(paso), propietario)
    (preparacion.clone_parent / preparacion.clone_id / "skse64_loader.exe").write_bytes(b"loader-cambiado")
    with pytest.raises(PreparacionCofreError, match="cambi"):
        preparacion.siguiente_paso()


def test_la_referencia_espera_la_aprobacion_de_la_fuente(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario, monkeypatch: pytest.MonkeyPatch
) -> None:
    construir = cofre_preparacion.construir_referencia_stock

    def construir_despues_de_a3(raiz: Path):
        assert aprobada
        return construir(raiz)

    aprobada = False
    monkeypatch.setattr(cofre_preparacion, "construir_referencia_stock", construir_despues_de_a3)
    with pytest.raises(PreparacionCofreError, match="paso actual"):
        preparacion.proponer("A1")
    preparacion.ejecutar(preparacion.proponer("A3"), propietario)

    assert preparacion.siguiente_paso() == "A1"
    assert not preparacion.stock_reference_file.exists()
    assert not preparacion.approved_stock_reference_digest_file.exists()
    assert not preparacion.storage_root.exists()
    aprobada = True
    preparacion.ejecutar(preparacion.proponer("A1"), propietario)
    assert preparacion.stock_reference_file.is_file()


@pytest.mark.parametrize("cambio", ["directorio", "skse"])
def test_a1_rechaza_cambios_en_la_fuente_aceptada(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario, cambio: str
) -> None:
    preparacion.ejecutar(preparacion.proponer("A3"), propietario)
    if cambio == "directorio":
        (preparacion.stock_source_root / "Data" / "Directorio nuevo").mkdir()
    else:
        (preparacion.stock_source_root / "skse64_loader.exe").write_bytes(b"loader-cambiado")

    with pytest.raises(PreparacionCofreError, match="fuente"):
        preparacion.proponer("A1")
    assert not preparacion.stock_reference_file.exists()
    assert not preparacion.storage_root.exists()


def test_a3_rechaza_la_fuente_sin_lanzador(preparacion: CofrePreparacion, tmp_path: Path) -> None:
    stock_sin_skse = _escribir_arbol(tmp_path / "Copia sin SKSE", con_skse=False)
    preparacion = replace(preparacion, stock_source_root=stock_sin_skse)
    with pytest.raises(RuntimeSetupError, match="SKSE"):
        preparacion.proponer("A3")
    assert not preparacion.stock_reference_file.exists()
    assert not preparacion.storage_root.exists()
