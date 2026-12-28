"""El ``.exe`` lleva un SQLite sin la falla «WAL-reset», sin importar qué Python lo construya (H-7).

La falla (SQLite 3.7.0 a 3.51.2, https://sqlite.org/wal.html) puede corromper una base en modo WAL cuando dos
conexiones escriben o hacen checkpoint en el mismo instante. El Python 3.11.9 con el que se congela trae SQLite 3.45.1.

La propiedad tiene dos mitades y cada una está anclada acá:

- *todo camino que congela la app cambia la DLL*: el cambio vive en ``sky_claw.spec``, por donde pasan todos;
- *ningún gate aprueba un ``.exe`` con otra*: ``reconciliar_sbom`` compara la huella de la DLL que quedó adentro.
"""

from __future__ import annotations

import hashlib
import io
import re
import subprocess
import sys
import urllib.error
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import build_controlado as bc
from scripts import inventario_ejecutable as inv
from scripts import reconciliar_sbom as rec
from scripts import sqlite_fijado as sf
from tests.test_inventario_y_reconciliacion_sbom import _construir_carchive_exe, _construir_pyz_bytes, _entorno_limpio

_RAIZ = Path(__file__).resolve().parents[1]
_SPEC = _RAIZ / "sky_claw.spec"
_DLL_BUENA = b"MZ sqlite arreglado"


def _paquete(dll: bytes = _DLL_BUENA) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(sf.MIEMBRO, dll)
    return buf.getvalue()


@pytest.fixture
def paquete_fijado(monkeypatch: pytest.MonkeyPatch) -> bytes:
    """Fija las huellas a un paquete sintético: la DLL real no está en el repo (no versiona ejecutables)."""
    datos = _paquete()
    monkeypatch.setattr(sf, "SHA256_PAQUETE", hashlib.sha256(datos).hexdigest())
    monkeypatch.setattr(sf, "SHA256_DLL", hashlib.sha256(_DLL_BUENA).hexdigest())
    monkeypatch.setattr(sf, "_ESPERA_ENTRE_INTENTOS_S", 0)
    return datos


# ---------------------------------------------------------------------------
# 1. Qué se fija
# ---------------------------------------------------------------------------


def test_la_version_fijada_no_tiene_la_falla() -> None:
    assert tuple(int(parte) for parte in sf.VERSION.split(".")) >= (3, 51, 3)


def test_la_descarga_es_por_https_y_las_dos_huellas_son_sha256_reales() -> None:
    assert sf.URL_PAQUETE.startswith("https://api.nuget.org/v3-flatcontainer/python/")
    for huella in (sf.SHA256_PAQUETE, sf.SHA256_DLL):
        assert re.fullmatch(r"[0-9a-f]{64}", huella)
    assert sf.SHA256_PAQUETE != sf.SHA256_DLL


# ---------------------------------------------------------------------------
# 2. Descarga: solo sale una DLL con la huella fijada
# ---------------------------------------------------------------------------


def test_descarga_la_dll_y_la_deja_verificada(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paquete_fijado: bytes
) -> None:
    pedidos: list[str] = []
    monkeypatch.setattr(sf, "_descargar", lambda url: pedidos.append(url) or paquete_fijado)

    dll = sf.obtener_dll(tmp_path / "work" / "sqlite")

    assert dll == tmp_path / "work" / "sqlite" / "sqlite3.dll"
    assert dll.read_bytes() == _DLL_BUENA
    assert pedidos == [sf.URL_PAQUETE]


def test_no_vuelve_a_descargar_una_dll_que_ya_es_la_fijada(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paquete_fijado: bytes
) -> None:
    (tmp_path / "sqlite3.dll").write_bytes(_DLL_BUENA)
    monkeypatch.setattr(sf, "_descargar", lambda _url: pytest.fail("no hacía falta descargar"))

    assert sf.obtener_dll(tmp_path).read_bytes() == _DLL_BUENA


def test_una_dll_previa_con_otra_huella_se_reemplaza(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paquete_fijado: bytes
) -> None:
    (tmp_path / "sqlite3.dll").write_bytes(b"una vieja o a medio escribir")
    monkeypatch.setattr(sf, "_descargar", lambda _url: paquete_fijado)

    assert sf.obtener_dll(tmp_path).read_bytes() == _DLL_BUENA


def test_un_paquete_alterado_no_deja_nada_en_disco(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paquete_fijado: bytes
) -> None:
    # Trae la DLL buena: lo que no coincide es el paquete, y un zip que no es el fijado ni se abre.
    monkeypatch.setattr(sf, "_descargar", lambda _url: paquete_fijado + b"\0")

    with pytest.raises(sf.SqliteFijadoError, match="huella del paquete"):
        sf.obtener_dll(tmp_path / "sqlite")

    assert list(tmp_path.rglob("*.dll")) == []


def test_una_dll_distinta_dentro_del_paquete_correcto_no_pasa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Quien suba la versión y actualice una sola de las dos huellas se entera acá, no en el usuario."""
    datos = _paquete(b"otra dll")
    monkeypatch.setattr(sf, "SHA256_PAQUETE", hashlib.sha256(datos).hexdigest())
    monkeypatch.setattr(sf, "_descargar", lambda _url: datos)

    with pytest.raises(sf.SqliteFijadoError, match=r"huella de sqlite3\.dll"):
        sf.obtener_dll(tmp_path / "sqlite")

    assert list(tmp_path.rglob("*.dll")) == []


def test_un_corte_de_red_pasajero_se_reintenta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paquete_fijado: bytes
) -> None:
    intentos: list[int] = []

    def _falla_una_vez(_url: str) -> bytes:
        intentos.append(1)
        if len(intentos) == 1:
            raise urllib.error.URLError("corte")
        return paquete_fijado

    monkeypatch.setattr(sf, "_descargar", _falla_una_vez)

    assert sf.obtener_dll(tmp_path).read_bytes() == _DLL_BUENA
    assert len(intentos) == 2


def test_sin_red_corta_el_build_y_dice_que_hacer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paquete_fijado: bytes
) -> None:
    def _sin_red(_url: str) -> bytes:
        raise urllib.error.URLError("sin red")

    monkeypatch.setattr(sf, "_descargar", _sin_red)

    with pytest.raises(sf.SqliteFijadoError, match=r"api\.nuget\.org") as capturado:
        sf.obtener_dll(tmp_path)

    assert "sin red" in str(capturado.value)


# ---------------------------------------------------------------------------
# 3. El cambio dentro del bundle
# ---------------------------------------------------------------------------


def test_cambia_solo_la_entrada_de_sqlite_y_respeta_el_orden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paquete_fijado: bytes
) -> None:
    monkeypatch.setattr(sf, "_descargar", lambda _url: paquete_fijado)
    binarios = [
        ("python311.dll", "C:/py/python311.dll", "BINARY"),
        ("SQLite3.dll", "C:/py/DLLs/sqlite3.dll", "BINARY"),
        ("_sqlite3.pyd", "C:/py/DLLs/_sqlite3.pyd", "EXTENSION"),
    ]

    nuevos = sf.fijar_sqlite(binarios, tmp_path)

    assert [n[0] for n in nuevos] == ["python311.dll", "SQLite3.dll", "_sqlite3.pyd"]
    assert [n[2] for n in nuevos] == ["BINARY", "BINARY", "EXTENSION"]
    assert (nuevos[0], nuevos[2]) == (binarios[0], binarios[2])
    assert Path(nuevos[1][1]).read_bytes() == _DLL_BUENA


@pytest.mark.parametrize(
    "binarios",
    [
        pytest.param([("python311.dll", "x", "BINARY")], id="ninguna"),
        pytest.param([("sqlite3.dll", "a", "BINARY"), ("otra/sqlite3.dll", "b", "BINARY")], id="dos"),
    ],
)
def test_corta_si_no_hay_exactamente_una_dll_que_cambiar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, binarios: list[tuple[str, str, str]]
) -> None:
    """Con otra forma de bundle el cambio no protegería nada: mejor un build cortado que uno que parece arreglado."""
    monkeypatch.setattr(sf, "_descargar", lambda _url: pytest.fail("no debe descargar"))

    with pytest.raises(sf.SqliteFijadoError, match=r"sqlite3\.dll"):
        sf.fijar_sqlite(binarios, tmp_path)


# ---------------------------------------------------------------------------
# 4. La spec: por ahí pasan todos los builds
# ---------------------------------------------------------------------------


def _bloque_de_la_spec() -> str:
    fuente = _SPEC.read_text(encoding="utf-8")
    assert fuente.count("# H-7:") == 1, "la spec perdió (o duplicó) el bloque que fija SQLite"
    return fuente[fuente.index("# H-7:") : fuente.index("def _es_recurso_plotly_excluido(")]


def _ejecutar_bloque(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plataforma: str) -> list[Any]:
    # Un módulo de mentira en el lugar del real: el test mira el cableado, sin red.
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "sqlite_fijado.py").write_text(
        "def fijar_sqlite(binarios, trabajo):\n    return ['fijado', binarios, trabajo]\n", encoding="utf-8"
    )
    monkeypatch.setattr(sys, "platform", plataforma)
    analisis = SimpleNamespace(binaries=["original"])
    entorno: dict[str, object] = {
        "a": analisis,
        "os": __import__("os"),
        "sys": sys,
        "SPECPATH": str(tmp_path),
        "workpath": "la-carpeta-de-trabajo",
    }
    exec(compile(_bloque_de_la_spec(), str(_SPEC), "exec"), entorno)  # noqa: S102
    return analisis.binaries


def test_la_spec_cambia_la_dll_en_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _ejecutar_bloque(tmp_path, monkeypatch, "win32") == ["fijado", ["original"], "la-carpeta-de-trabajo"]


def test_la_spec_no_toca_nada_fuera_de_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _ejecutar_bloque(tmp_path, monkeypatch, "linux") == ["original"]


def test_la_spec_la_cambia_antes_de_exportar_el_toc_y_de_empaquetar() -> None:
    fuente = _SPEC.read_text(encoding="utf-8")
    assert (
        fuente.index("a = Analysis(")
        < fuente.index("a.binaries = ")
        < fuente.index('"binaries": [[str(d), str(s), str(t)] for d, s, t in a.binaries]')
        < fuente.index("exe = EXE(")
    )


def test_upx_no_comprime_la_dll() -> None:
    """Comprimida cambia de huella y el gate rechazaría un build bueno en una PC que tenga UPX."""
    assert 'upx_exclude=["sqlite3.dll"]' in _SPEC.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 5. El gate: mira la DLL que quedó dentro del .exe
# ---------------------------------------------------------------------------


def _reconciliar(tmp_path: Path, nativos: list[tuple[str, bytes]]) -> tuple[dict[str, Any], dict[str, Any]]:
    exe = _construir_carchive_exe(
        tmp_path / "SkyClawApp.exe",
        [
            ("struct", b"boot-s", "m", True),
            ("PYZ-00.pyz", _construir_pyz_bytes({"sky_claw": (1, b"pyc")}), "z", False),
            *((nombre, datos, "b", True) for nombre, datos in nativos),
        ],
    )
    sbom, reporte, _ = rec.reconciliar(
        inv.inventariar_ejecutable(exe), _entorno_limpio(), creado_en="2026-12-25T18:00:00Z"
    )
    return sbom, reporte


def _bloqueo_de_sqlite(reporte: dict[str, Any]) -> list[str]:
    return [b for b in reporte["blockers"] if b.startswith("sqlite_sin_fijar=")]


def _version_en_el_sbom(sbom: dict[str, Any]) -> str:
    return str(next(p for p in sbom["packages"] if p["name"] == "sqlite-embedded")["versionInfo"])


def test_el_gate_acepta_la_dll_fijada_y_el_sbom_dice_su_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sf, "SHA256_DLL", hashlib.sha256(_DLL_BUENA).hexdigest())

    sbom, reporte = _reconciliar(tmp_path, [("_sqlite3.pyd", b"ext"), ("sqlite3.dll", _DLL_BUENA)])

    assert _bloqueo_de_sqlite(reporte) == []
    assert _version_en_el_sbom(sbom) == sf.VERSION
    assert rec.validar_spdx_23(sbom) == []


@pytest.mark.parametrize(
    "nativos",
    [
        pytest.param([("_sqlite3.pyd", b"ext"), ("sqlite3.dll", b"la que trae Python")], id="otra-dll"),
        pytest.param([("_sqlite3.pyd", b"ext")], id="sin-dll"),
        pytest.param([("sqlite3.dll", _DLL_BUENA), ("otra/sqlite3.dll", b"vieja")], id="una-buena-y-una-vieja"),
    ],
)
def test_el_gate_rechaza_un_exe_con_otro_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nativos: list[tuple[str, bytes]]
) -> None:
    monkeypatch.setattr(sf, "SHA256_DLL", hashlib.sha256(_DLL_BUENA).hexdigest())

    sbom, reporte = _reconciliar(tmp_path, nativos)

    assert _bloqueo_de_sqlite(reporte) == ["sqlite_sin_fijar=1"]
    assert reporte["gate_passed"] is False
    versiones = [p["versionInfo"] for p in sbom["packages"] if p["name"] == "sqlite-embedded"]
    assert versiones in ([], ["NOASSERTION"]), "el SBOM no puede afirmar una versión que no verificó"


def test_el_bloqueo_es_tecnico_y_por_eso_frena_ci_release_y_build_bat() -> None:
    """Si contara como jurídico, ``build.bat`` entregaría el ``.exe`` igual: solo mira los bloqueos técnicos."""
    reporte = {
        "blockers": ["sqlite_sin_fijar=1"],
        "structural_inventory_complete": True,
        "provenance_reconciliation_verified": True,
        "cpython_version_uncertainty": False,
    }

    veredicto = bc.evaluar_veredicto_tecnico(reporte, {}, {}, smoke_passed=True, entorno_errores=[], allow_dirty=True)

    assert veredicto["technical_blockers"] == ["sqlite_sin_fijar=1"]
    assert veredicto["legal_blockers"] == []
    assert veredicto["technical_build_valid"] is False
    assert veredicto["local_dev_build_passed"] is False


def test_el_smoke_del_exe_carga_sqlite() -> None:
    """El smoke corre ``--help``: si el arranque dejara de importar SQLite, una DLL incompatible pasaría en verde."""
    codigo = (
        "import sys\n"
        "sys.argv = ['sky_claw', '--help']\n"
        "import runpy\n"
        "try:\n"
        "    runpy.run_module('sky_claw', run_name='__main__')\n"
        "except SystemExit as fin:\n"
        "    assert not fin.code, fin.code\n"
        "assert '_sqlite3' in sys.modules\n"
    )
    proc = subprocess.run([sys.executable, "-c", codigo], cwd=_RAIZ, capture_output=True, text=True, timeout=120)

    assert proc.returncode == 0, proc.stderr[-2000:]
