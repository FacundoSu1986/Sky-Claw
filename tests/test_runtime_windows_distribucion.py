"""Los binarios de Windows los proporciona el sistema o el canal oficial de Microsoft."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scripts import build_controlado
from scripts import inventario_ejecutable as inv
from scripts import reconciliar_sbom as rec
from tests.test_inventario_y_reconciliacion_sbom import _entorno_limpio, _exe_completo_limpio

RAIZ = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "dll",
    [
        "VCRUNTIME140.dll",
        "MFC140u.dll",
        "ucrtbase.dll",
        "api-ms-win-crt-heap-l1-1-0.dll",
        "ext-ms-win-ntuser-window-l1-1-0.dll",
        "subdir/msvcp140_1.DLL",
        "binarios/concrt140.dll",
        "vcomp140.dll",
        "sky_claw/assets/vcruntime140_1.dll",
    ],
)
def test_runtime_en_el_contenedor_bloquea_el_veredicto_aunque_la_ruta_parezca_propia(tmp_path: Path, dll: str) -> None:
    exe = _exe_completo_limpio(tmp_path, incluir_mo2_bridge=False, runtime=dll)
    inventario = inv.inventariar_ejecutable(exe)
    inventario["exe"]["python_version_binary"] = "3.11.9"
    sbom, informe, codigo = rec.reconciliar(inventario, _entorno_limpio(), build_python_version="3.11.9")

    assert codigo == rec.EXIT_FAIL_CLOSED
    assert informe["gate_passed"] is False
    assert informe["windows_system_dlls"] == [dll]
    assert "microsoft_runtime_embedded=1" in informe["blockers"]
    assert "microsoft-windows-runtime" in {p["name"] for p in sbom["packages"]}
    assert rec.validar_spdx_23(sbom) == []
    veredicto = build_controlado.evaluar_veredicto_tecnico(informe, {}, {}, smoke_passed=True, entorno_errores=[])
    assert "microsoft_runtime_embedded=1" in veredicto["legal_blockers"]
    assert not build_controlado.aprueba_gate_de_release(veredicto)


def test_parte_de_la_spec_que_filtra_ambas_tablas_antes_de_emitir_el_inventario() -> None:
    from types import SimpleNamespace

    spec = (RAIZ / "sky_claw.spec").read_text("utf-8")
    inicio = spec.index("# Runtime externo de Microsoft")
    fin = spec.index("# H-7:")
    assert (
        spec.index("a = Analysis(")
        < inicio
        < fin
        < spec.index("a.binaries = _sqlite_fijado.fijar_sqlite")
        < spec.index("# PR-LIC-03B (B04/B13)")
        < spec.index("exe = EXE(")
    )
    necesarias = [
        (n, os.path.join("lib", n), "BINARY")
        for n in (
            "sqlite3.dll",
            "python311.dll",
            "libssl-3.dll",
            "libcrypto-3.dll",
            "libffi-8.dll",
            "mymsvcp140.dll",
        )
    ]
    fuentes = [("fonts/font.ttf", "fonts/font.ttf", "DATA"), ("notice.txt", "x/notice.txt", "DATA")]
    analysis = SimpleNamespace(
        binaries=[
            *necesarias,
            ("sub\\VCRUNTIME140.DLL", "vcruntime140.dll", "BINARY"),
            ("renombrada.dll", "x\\MSVCP140_2.dll", "BINARY"),
        ],
        datas=[
            *fuentes,
            ("recursos/vcruntime140.dll", "a.dll", "DATA"),
            ("datos.dll", "lib/api-ms-win-core-timezone-l1-1-0.dll", "DATA"),
        ],
        pure=[],
    )
    exec(spec[inicio:fin], {"a": analysis, "os": os, "SPECPATH": str(RAIZ)})
    assert analysis.binaries == necesarias
    assert analysis.datas == fuentes
