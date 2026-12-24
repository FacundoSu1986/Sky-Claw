from __future__ import annotations

import json
import shutil
import threading
from dataclasses import replace
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

from sky_claw.local.frozen_runtime import cofre_preparacion, provisioning
from sky_claw.local.frozen_runtime.cofre_preparacion import (
    CofrePreparacion,
    CopiaEnCursoError,
    CopiaInterrumpidaError,
    PreparacionCofreError,
    RegistroInterrumpidoError,
)
from sky_claw.local.frozen_runtime.errors import IdentidadPropietarioNoVerificadaError, RuntimeSetupError
from sky_claw.local.frozen_runtime.owner_consent import IdentidadPropietario, verificar_identidad_telegram
from sky_claw.local.frozen_runtime.root_lock import participant_lock
from tests._rig_p7_a5 import morir_con_el_lock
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


#: Los pasos que copian Skyrim: tardan minutos y se pueden cortar.
_PASOS_QUE_COPIAN = ("A4a", "A4b")


class _Corte(BaseException):
    """La copia se detiene como en un cierre: sin pasar por el manejo de errores del motor."""


def _llegar_a(preparacion: CofrePreparacion, propietario: IdentidadPropietario, paso: str) -> None:
    for previo in _PASOS[: _PASOS.index(paso)]:
        preparacion.ejecutar(preparacion.proponer(previo), propietario)


def _cortar_la_copia(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario, paso: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    propuesta = preparacion.proponer(paso)

    def copiar_un_archivo(origen: Path, destino: Path, archivos, *_args, **_kwargs) -> None:
        primero = destino / archivos[0].rel_path
        primero.parent.mkdir(parents=True)
        shutil.copy(origen / archivos[0].rel_path, primero)
        raise _Corte

    with monkeypatch.context() as parche:
        parche.setattr(provisioning, "copiar_arbol_independiente", copiar_un_archivo)
        with pytest.raises(_Corte):
            preparacion.ejecutar(propuesta, propietario)


@pytest.mark.parametrize("proceso_muerto", [False, True])
@pytest.mark.parametrize("paso", _PASOS_QUE_COPIAN)
def test_una_copia_cortada_dice_que_borrar_y_despues_se_puede_retomar(
    preparacion: CofrePreparacion,
    propietario: IdentidadPropietario,
    paso: str,
    proceso_muerto: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _llegar_a(preparacion, propietario, paso)
    _cortar_la_copia(preparacion, propietario, paso, monkeypatch)
    if proceso_muerto:
        morir_con_el_lock(preparacion.storage_root)
    antes = _archivos(preparacion.storage_root.parent)

    with pytest.raises(CopiaInterrumpidaError) as corte:
        preparacion.siguiente_paso()

    assert _archivos(preparacion.storage_root.parent) == antes
    carpeta = preparacion.clone_parent if paso == "A4b" else preparacion.storage_root / "versions"
    assert corte.value.restos == tuple(carpeta.iterdir())
    assert all(str(resto) in str(corte.value) for resto in corte.value.restos)

    for resto in corte.value.restos:
        shutil.rmtree(resto)
    for pendiente in _PASOS[_PASOS.index(paso) :]:
        assert preparacion.siguiente_paso() == pendiente
        preparacion.ejecutar(preparacion.proponer(pendiente), propietario)
    assert preparacion.siguiente_paso() is None


def test_un_corte_antes_de_publicar_la_version_tambien_nombra_su_procedencia(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario, monkeypatch: pytest.MonkeyPatch
) -> None:
    _llegar_a(preparacion, propietario, "A4a")
    propuesta = preparacion.proponer("A4a")

    def cortar(*_args, **_kwargs) -> None:
        raise _Corte

    with monkeypatch.context() as parche:
        parche.setattr(provisioning, "construir_generation_metadata_desde_identidad", cortar)
        with pytest.raises(_Corte):
            preparacion.ejecutar(propuesta, propietario)

    with pytest.raises(CopiaInterrumpidaError) as corte:
        preparacion.siguiente_paso()
    assert [resto.is_dir() for resto in corte.value.restos] == [True, False]
    for resto in corte.value.restos:
        shutil.rmtree(resto) if resto.is_dir() else resto.unlink()
    preparacion.ejecutar(preparacion.proponer("A4a"), propietario)
    assert preparacion.siguiente_paso() == "A4b"


def test_reservar_el_espacio_se_retoma_si_murio_el_proceso(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario
) -> None:
    _llegar_a(preparacion, propietario, "A2")
    morir_con_el_lock(preparacion.storage_root)

    preparacion.ejecutar(preparacion.proponer("A2"), propietario)

    assert preparacion.siguiente_paso() == "A4a"


@pytest.mark.parametrize("paso", _PASOS_QUE_COPIAN)
def test_mientras_copia_no_pide_borrar_nada(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario, paso: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _llegar_a(preparacion, propietario, paso)
    propuesta = preparacion.proponer(paso)
    copiar = provisioning.copiar_arbol_independiente
    consultas = []

    def copiar_y_consultar(*args, **kwargs):
        resultado = copiar(*args, **kwargs)
        with pytest.raises(CopiaEnCursoError):
            preparacion.siguiente_paso()
        consultas.append(paso)
        return resultado

    monkeypatch.setattr(provisioning, "copiar_arbol_independiente", copiar_y_consultar)
    preparacion.ejecutar(propuesta, propietario)

    assert consultas == [paso]


@pytest.mark.parametrize("paso", ("A2", *_PASOS_QUE_COPIAN))
def test_no_le_quita_el_lock_a_un_proceso_vivo(
    preparacion: CofrePreparacion, propietario: IdentidadPropietario, paso: str
) -> None:
    _llegar_a(preparacion, propietario, paso)
    propuesta = preparacion.proponer(paso)
    (preparacion.storage_root / "state").mkdir(parents=True, exist_ok=True)

    with participant_lock(preparacion.storage_root) as ajeno:
        with pytest.raises(PreparacionCofreError):
            preparacion.ejecutar(propuesta, propietario)
        ajeno.assert_owned()

    assert preparacion.siguiente_paso() == paso


@pytest.mark.parametrize("fraccion", [0, 0.5])
@pytest.mark.parametrize(("paso", "publicado"), [("A3", 0), ("A1", 1), ("A1", 2)])
def test_un_registro_cortado_se_nombra_y_despues_se_puede_retomar(
    preparacion: CofrePreparacion,
    propietario: IdentidadPropietario,
    paso: str,
    publicado: int,
    fraccion: float,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cubre los tres registros de nombre fijo: recibo de A3, referencia y huella aprobada de A1."""
    _llegar_a(preparacion, propietario, paso)
    propuesta = preparacion.proponer(paso)
    escribir = cofre_preparacion.escribir_evidencia_cofre
    escritos: list[Path] = []

    def cortar_en_el_registro(ruta: Path, contenido: str) -> None:
        escritos.append(ruta)
        if len(escritos) <= publicado:
            escribir(ruta, contenido)
            return
        ruta.write_text(contenido[: int(len(contenido) * fraccion)], encoding="utf-8")
        raise _Corte

    with monkeypatch.context() as parche:
        parche.setattr(cofre_preparacion, "escribir_evidencia_cofre", cortar_en_el_registro)
        with pytest.raises(_Corte):
            preparacion.ejecutar(propuesta, propietario)
    antes = _archivos(preparacion.stock_reference_file.parent)

    with pytest.raises(RegistroInterrumpidoError) as corte:
        preparacion.siguiente_paso()

    assert corte.value.ruta == escritos[-1]
    assert str(escritos[-1]) in str(corte.value)
    assert _archivos(preparacion.stock_reference_file.parent) == antes

    corte.value.ruta.rename(corte.value.ruta.with_suffix(".apartado"))
    for pendiente in _PASOS[_PASOS.index(paso) :]:
        assert preparacion.siguiente_paso() == pendiente
        preparacion.ejecutar(preparacion.proponer(pendiente), propietario)
    assert preparacion.siguiente_paso() is None
