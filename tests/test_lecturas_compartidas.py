"""Sellar el cofre no relee Skyrim entero en cada comprobación, y ninguna lectura vieja autoriza el cambio.

Prueba real del 2026-12-24: el sellado leía el juego unas 31 veces y no terminó en más de tres horas y media.
"""

from __future__ import annotations

import ast
import os
import pathlib
from collections import Counter

import pytest

from sky_claw.app.cofre import _comprobar_sellado
from sky_claw.app.comms import golden_master_hitl as gm
from sky_claw.local.frozen_runtime.autorizacion_hitl_transicion import (
    EvidenciaTransicionError,
    SesionTransicionGoldenMaster,
)
from sky_claw.local.frozen_runtime.binder_preflight import BinderTransitionPolicy
from sky_claw.local.frozen_runtime.owner_consent import DecisionConsentimiento
from sky_claw.local.runtime_vault import inventory
from sky_claw.local.runtime_vault.inventory import MemoriaDeLecturas, inventory_tree, lecturas_compartidas
from tests._rig_p7_a5 import RigStockManual
from tests.test_frozen_runtime_p7_a5_pr3_hitl_wiring import (
    SOLO_WINDOWS,
    _habilitar_emision,
    _identidad_pe,  # noqa: F401
    _identidad_telegram,
    _recolector,
    exclusion_de_test,  # noqa: F401
)

_JUEGO = "Skyrim.esm"


@pytest.fixture
def lecturas(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """Archivos que el inventario leyó de verdad."""
    leidas: Counter[str] = Counter()
    digest = inventory._digest_estable

    def espiar(ruta: pathlib.Path, identidad: os.stat_result) -> tuple[int, str, int]:
        leidas[str(ruta)] += 1
        return digest(ruta, identidad)

    monkeypatch.setattr(inventory, "_digest_estable", espiar)
    monkeypatch.setattr(inventory, "_MARGEN_MTIME_NS", 0)
    return leidas


@pytest.fixture
def arbol(tmp_path: pathlib.Path) -> pathlib.Path:
    raiz = tmp_path / "juego"
    raiz.mkdir()
    (raiz / "a.bin").write_bytes(b"uno")
    (raiz / "b.bin").write_bytes(b"dos")
    return raiz


def test_sin_bloque_cada_inventario_lee_todo(arbol: pathlib.Path, lecturas: Counter[str]) -> None:
    inventory_tree(arbol)
    with lecturas_compartidas():
        inventory_tree(arbol)
    inventory_tree(arbol)
    assert set(lecturas.values()) == {3}


def test_dentro_del_bloque_no_relee_y_devuelve_lo_mismo(arbol: pathlib.Path, lecturas: Counter[str]) -> None:
    esperado = inventory_tree(arbol)
    lecturas.clear()
    with lecturas_compartidas():
        assert inventory_tree(arbol) == esperado
        with lecturas_compartidas():
            assert inventory_tree(arbol) == esperado
    assert set(lecturas.values()) == {1}


def test_un_archivo_que_cambio_se_relee_y_el_resto_no(arbol: pathlib.Path, lecturas: Counter[str]) -> None:
    with lecturas_compartidas():
        antes = inventory_tree(arbol)
        (arbol / "a.bin").write_bytes(b"UNO")
        os.utime(arbol / "a.bin", ns=(1, 1))
        (arbol / "c.bin").write_bytes(b"tres")
        despues = inventory_tree(arbol)
    assert antes[0] != despues[0]
    assert [archivo.rel_path for archivo in despues] == ["a.bin", "b.bin", "c.bin"]
    assert lecturas == {str(arbol / "a.bin"): 2, str(arbol / "b.bin"): 1, str(arbol / "c.bin"): 1}


def test_un_archivo_recien_tocado_no_se_recuerda(
    arbol: pathlib.Path, lecturas: Counter[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inventory, "_MARGEN_MTIME_NS", 3_600_000_000_000)
    with lecturas_compartidas():
        inventory_tree(arbol)
        inventory_tree(arbol)
    assert set(lecturas.values()) == {2}


def test_un_error_no_deja_la_memoria_abierta(arbol: pathlib.Path, lecturas: Counter[str]) -> None:
    with pytest.raises(ValueError, match="corte"), lecturas_compartidas():
        inventory_tree(arbol)
        raise ValueError("corte")
    inventory_tree(arbol)
    assert set(lecturas.values()) == {2}


def _objetivo(rig: RigStockManual) -> gm.ObjetivoTransicionGoldenMaster:
    return gm.ObjetivoTransicionGoldenMaster(
        storage_root=rig.storage,
        mo2_instance_dir=rig.mo2_active_global,
        clone_id=rig.clone_id,
        transition_policy=BinderTransitionPolicy.STOCK_INDEPENDENT_TRANSITION,
        managed_source_root=rig.managed_source,
        outgoing_manual_runtime_root=rig.manual_runtime,
        stock_source_root=rig.stock_source,
        approved_stock_reference_digest_file=rig.approved_digest_file,
        config_path=rig.config_path,
        environ=rig.environ,
        probes=rig.probes_globales_activos(),
    )


def _juego(lecturas: Counter[str], rig: RigStockManual) -> dict[str, int]:
    raices = {"cofre": rig.storage, "copia": rig.clone_root, "origen": rig.stock_source}
    return {
        nombre: sum(
            veces
            for ruta, veces in lecturas.items()
            if ruta.endswith(_JUEGO) and pathlib.Path(ruta).is_relative_to(raiz)
        )
        for nombre, raiz in raices.items()
    }


def _pedir(rig: RigStockManual) -> tuple[SesionTransicionGoldenMaster, object]:
    """Lo que hacen la tarjeta y «Ver solicitud» antes de que el dueño decida."""
    objetivo = _objetivo(rig)
    memoria = MemoriaDeLecturas()
    _comprobar_sellado(objetivo, memoria)
    sesion = SesionTransicionGoldenMaster(**objetivo.to_sesion_kwargs(), lecturas=memoria)
    _, entregar = _recolector()
    return sesion, sesion.preparar(identidad=_identidad_telegram(), entregar=entregar)


@SOLO_WINDOWS
def test_sellar_lee_cada_carpeta_dos_veces(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    lecturas: Counter[str],
    exclusion_de_test: str,  # noqa: F811
) -> None:
    """Una lectura para proponer y otra, completa, después de la aprobación. Ni una más, ni una menos."""
    rig = RigStockManual(tmp_path, steam_activo=True)
    _habilitar_emision(monkeypatch)
    lecturas.clear()
    sesion, solicitud = _pedir(rig)
    assert _juego(lecturas, rig) == {"cofre": 1, "copia": 1, "origen": 1}

    lecturas.clear()
    consentimiento = sesion.decidir_y_emitir(
        solicitud=solicitud, decision=DecisionConsentimiento.APROBAR, identidad=_identidad_telegram()
    )
    assert _juego(lecturas, rig) == {"cofre": 1, "copia": 1, "origen": 1}
    resultado = sesion.ejecutar(solicitud=solicitud, consentimiento=consentimiento)
    assert resultado.binder is not None
    assert resultado.binder.success
    assert _juego(lecturas, rig) == {"cofre": 1, "copia": 1, "origen": 1}


@pytest.mark.parametrize("carpeta", ["cofre", "copia", "origen"])
def test_despues_del_si_no_vale_ninguna_lectura_anterior(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, lecturas: Counter[str], carpeta: str
) -> None:
    """Aunque el cambio no deje rastro en el ``lstat``, la relectura de la aprobación lo encuentra."""
    rig = RigStockManual(tmp_path, steam_activo=True)
    _habilitar_emision(monkeypatch)
    monkeypatch.setattr(MemoriaDeLecturas, "_sello", staticmethod(lambda identidad: (0, 0, identidad.st_size, 0, 0)))
    sesion, solicitud = _pedir(rig)
    raiz = {"cofre": rig.storage / "versions", "copia": rig.clone_root, "origen": rig.stock_source}[carpeta]
    (juego,) = raiz.rglob(_JUEGO)
    juego.chmod(0o644)
    juego.write_bytes(bytes(byte ^ 1 for byte in juego.read_bytes()))

    with pytest.raises(EvidenciaTransicionError):
        sesion.decidir_y_emitir(
            solicitud=solicitud, decision=DecisionConsentimiento.APROBAR, identidad=_identidad_telegram()
        )


def test_quien_puede_reusar_lecturas_esta_enumerado() -> None:
    """«Verificar» queda afuera a propósito: el usuario la pide para releer todo."""
    raiz = pathlib.Path(__file__).resolve().parents[1]
    usos: set[tuple[str, str]] = set()
    for carpeta in ("sky_claw", "scripts"):
        for archivo in (raiz / carpeta).rglob("*.py"):
            codigo = archivo.read_text(encoding="utf-8-sig")
            if "lecturas_compartidas" not in codigo:
                continue
            for funcion in ast.walk(ast.parse(codigo)):
                if isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                    isinstance(nodo, ast.Call)
                    and isinstance(nodo.func, ast.Name)
                    and nodo.func.id == "lecturas_compartidas"
                    for nodo in ast.walk(funcion)
                ):
                    usos.add((archivo.name, funcion.name))
    assert usos == {
        ("cofre.py", "_comprobar_sellado"),
        ("autorizacion_hitl_transicion.py", "derivar_evidencia_transicion"),
        ("autorizacion_hitl_transicion.py", "derivar_evidencia"),
        ("autorizacion_hitl_transicion.py", "ejecutar"),
        ("autorizacion_hitl_transicion.py", "reanudar"),
        ("runtime_clone_binder.py", "ejecutar_transicion_binder"),
        ("cofre_preparacion.py", "proponer"),
        ("cofre_preparacion.py", "ejecutar"),
        ("pending_reconciliation.py", "completar_transicion_pendiente"),
        ("pending_reconciliation.py", "abortar_transicion_pendiente"),
    }
