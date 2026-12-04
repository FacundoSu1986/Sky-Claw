"""PR 2d-1: staging físico de BodySlide, nuevo por corrida y revalidado después (D2/D9).

Propiedad: *lo que se publica es exactamente lo que la corrida dejó en un staging propio*. El
staging nace vacío por construcción (``mkdir`` sin ``exist_ok``), vive en el volumen de
``mods_dir`` (P-2: el rename de publicación de 2d-2 tiene que ser O(1) y atómico) y, después
de la corrida, se recorre con ``lstat``: un enlace, un hardlink, una extensión ajena, un ADS o
una raíz reemplazada es ``STAGING_TAMPERED``.

Dormido: ningún módulo productivo lo importa hasta 2d-2, que es su único consumidor.
"""

from __future__ import annotations

import ast
import os
import pathlib
import shutil
import sys
from collections.abc import Callable
from typing import Any

import pytest

from sky_claw.local.tools import bodyslide_staging as bst
from sky_claw.local.tools.bodyslide_staging import (
    StagingAlteradoError,
    StagingNoAdmitidoError,
    crear_staging,
    raiz_de_staging,
    retener_staging,
    revalidar_staging,
)

RAIZ = pathlib.Path(__file__).resolve().parents[1]
RUN_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def mods_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    mods = tmp_path / "MO2" / "mods"
    mods.mkdir(parents=True)
    return mods


def _sin_endurecer(_ruta: pathlib.Path) -> None:
    return None


def _crear(mods_dir: pathlib.Path, run_id: str = RUN_ID) -> bst.StagingDeCorrida:
    return crear_staging(mods_dir, run_id, endurecer=_sin_endurecer)


# ---------------------------------------------------------------- creación (D2)


def test_el_staging_nace_vacio_junto_a_mods_y_endurecido(mods_dir: pathlib.Path) -> None:
    endurecidos: list[pathlib.Path] = []

    staging = crear_staging(mods_dir, RUN_ID, endurecer=endurecidos.append)

    assert raiz_de_staging(mods_dir) == mods_dir.parent / ".skyclaw" / "bodyslide"
    assert staging.corrida == raiz_de_staging(mods_dir) / RUN_ID
    assert staging.salida == staging.corrida / "out"
    assert staging.salida.is_dir() and list(staging.salida.iterdir()) == []
    assert endurecidos == [staging.corrida]
    # Hermano de mods/, nunca hijo: MO2 agregaría al modlist toda carpeta nueva de mods/.
    assert mods_dir not in staging.salida.parents


@pytest.mark.parametrize(
    "run_id",
    ["", "../" + RUN_ID[3:], RUN_ID.upper(), RUN_ID[:-1], RUN_ID + "0", "g" * 32, f"{RUN_ID[:16]}/{RUN_ID[17:]}"],
)
def test_un_run_id_que_no_es_hex32_se_rechaza(mods_dir: pathlib.Path, run_id: str) -> None:
    with pytest.raises(StagingNoAdmitidoError, match="run_id"):
        _crear(mods_dir, run_id)
    assert not raiz_de_staging(mods_dir).exists()


def test_un_staging_previo_de_la_misma_corrida_no_se_reutiliza(mods_dir: pathlib.Path) -> None:
    _crear(mods_dir)

    with pytest.raises(StagingNoAdmitidoError, match="ya existe"):
        _crear(mods_dir)


def test_sin_mods_dir_no_se_crea_nada(tmp_path: pathlib.Path) -> None:
    ausente = tmp_path / "MO2" / "mods"

    with pytest.raises(StagingNoAdmitidoError, match="mods_dir"):
        _crear(ausente)
    assert not (tmp_path / "MO2").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="crear symlinks en Windows exige privilegios")
def test_un_mods_dir_que_es_enlace_se_rechaza(tmp_path: pathlib.Path) -> None:
    real = tmp_path / "real_mods"
    real.mkdir()
    enlace = tmp_path / "mods"
    enlace.symlink_to(real, target_is_directory=True)

    with pytest.raises(StagingNoAdmitidoError, match="enlace"):
        _crear(enlace)


@pytest.mark.skipif(sys.platform == "win32", reason="crear symlinks en Windows exige privilegios")
@pytest.mark.parametrize("componente", [".skyclaw", ".skyclaw/bodyslide"])
def test_un_ancestro_del_staging_que_es_enlace_se_rechaza(
    mods_dir: pathlib.Path, tmp_path: pathlib.Path, componente: str
) -> None:
    ajeno = tmp_path / "ajeno"
    ajeno.mkdir()
    ruta = mods_dir.parent / componente
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.symlink_to(ajeno, target_is_directory=True)

    with pytest.raises(StagingNoAdmitidoError, match="enlace"):
        _crear(mods_dir)
    assert list(ajeno.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="crear symlinks en Windows exige privilegios")
def test_un_enlace_por_encima_de_mods_dir_se_rechaza(tmp_path: pathlib.Path) -> None:
    """Review Codex #1042: el ``lstat`` de un componente sigue los enlaces de sus padres."""
    real = tmp_path / "real"
    (real / "mods").mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)

    with pytest.raises(StagingNoAdmitidoError, match="enlace"):
        _crear(alias / "mods")
    assert not (real / ".skyclaw").exists()


@pytest.mark.parametrize("forma", ["{mods}/../mods", "{padre}/x/../mods"])
def test_un_mods_dir_con_dos_puntos_se_rechaza_antes_de_normalizar(mods_dir: pathlib.Path, forma: str) -> None:
    """Review CodeRabbit #1042: ``abspath`` colapsaría ``alias/..`` y ocultaría un ancestro enlazado."""
    ruta = pathlib.Path(forma.format(mods=mods_dir, padre=mods_dir.parent))

    with pytest.raises(StagingNoAdmitidoError, match=r"\.\."):
        _crear(ruta)
    assert not raiz_de_staging(mods_dir).exists()


def test_otro_volumen_falla_antes_de_crear_la_corrida(mods_dir: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = bst._dispositivo

    def _dispositivo(ruta: pathlib.Path) -> int:
        return real(ruta) + (1 if ruta.name == "bodyslide" else 0)

    monkeypatch.setattr(bst, "_dispositivo", _dispositivo)

    with pytest.raises(StagingNoAdmitidoError, match="volumen"):
        _crear(mods_dir)
    assert not (raiz_de_staging(mods_dir) / RUN_ID).exists()


# ------------------------------------------------------------ revalidación (D9)


def _poblar(salida: pathlib.Path) -> None:
    carpeta = salida / "meshes" / "actors" / "character" / "character assets"
    carpeta.mkdir(parents=True)
    (carpeta / "femalebody_0.nif").write_bytes(b"\x00nif")
    (carpeta / "femalebody.TRI").write_bytes(b"\x00tri")


def test_un_staging_limpio_devuelve_sus_artefactos(mods_dir: pathlib.Path) -> None:
    staging = _crear(mods_dir)
    _poblar(staging.salida)

    artefactos = revalidar_staging(staging)

    assert artefactos == (
        pathlib.PurePosixPath("meshes/actors/character/character assets/femalebody.TRI"),
        pathlib.PurePosixPath("meshes/actors/character/character assets/femalebody_0.nif"),
    )


def test_un_staging_vacio_es_valido_y_sin_artefactos(mods_dir: pathlib.Path) -> None:
    assert revalidar_staging(_crear(mods_dir)) == ()


def _extension_ajena(staging: bst.StagingDeCorrida, _tmp: pathlib.Path) -> None:
    (staging.salida / "textura.dds").write_bytes(b"dds")


def _sin_extension(staging: bst.StagingDeCorrida, _tmp: pathlib.Path) -> None:
    (staging.salida / "meshes").mkdir(exist_ok=True)
    (staging.salida / "meshes" / "nif").write_bytes(b"x")


def _hardlink(staging: bst.StagingDeCorrida, tmp: pathlib.Path) -> None:
    afuera = tmp / "afuera.nif"
    afuera.write_bytes(b"x")
    os.link(afuera, staging.salida / "cuerpo.nif")


def _symlink_a_archivo(staging: bst.StagingDeCorrida, tmp: pathlib.Path) -> None:
    afuera = tmp / "afuera.nif"
    afuera.write_bytes(b"x")
    (staging.salida / "cuerpo.nif").symlink_to(afuera)


def _symlink_a_carpeta(staging: bst.StagingDeCorrida, tmp: pathlib.Path) -> None:
    afuera = tmp / "afuera"
    afuera.mkdir()
    (staging.salida / "enlazada").symlink_to(afuera, target_is_directory=True)


def _salida_reemplazada(staging: bst.StagingDeCorrida, _tmp: pathlib.Path) -> None:
    staging.salida.rename(staging.corrida / "out.viejo")
    staging.salida.mkdir()


def _salida_borrada(staging: bst.StagingDeCorrida, _tmp: pathlib.Path) -> None:
    shutil.rmtree(staging.salida)


def _salida_es_archivo(staging: bst.StagingDeCorrida, _tmp: pathlib.Path) -> None:
    shutil.rmtree(staging.salida)
    staging.salida.write_bytes(b"x")


#: Alteración del staging → la revalidación la rechaza. Una alteración nueva entra a la tabla.
ALTERACIONES: dict[str, Callable[[bst.StagingDeCorrida, pathlib.Path], None]] = {
    "extension_ajena": _extension_ajena,
    "sin_extension": _sin_extension,
    "hardlink": _hardlink,
    "symlink_a_archivo": _symlink_a_archivo,
    "symlink_a_carpeta": _symlink_a_carpeta,
    "salida_reemplazada": _salida_reemplazada,
    "salida_borrada": _salida_borrada,
    "salida_es_archivo": _salida_es_archivo,
}
_SOLO_POSIX = {"symlink_a_archivo", "symlink_a_carpeta"}


@pytest.mark.parametrize("alteracion", sorted(ALTERACIONES))
def test_toda_alteracion_del_staging_es_tampered(
    mods_dir: pathlib.Path, tmp_path: pathlib.Path, alteracion: str
) -> None:
    if alteracion in _SOLO_POSIX and sys.platform == "win32":
        pytest.skip("crear symlinks en Windows exige privilegios; el junction lo cubre el test de Windows")
    staging = _crear(mods_dir)
    _poblar(staging.salida)
    ALTERACIONES[alteracion](staging, tmp_path)

    # El motivo también se fija: un symlink rechazado como "no regular" dejaría sin ancla el chequeo
    # de enlaces, que es el único que ataja un junction (Windows lo reporta como carpeta).
    with pytest.raises(StagingAlteradoError, match=MOTIVOS[alteracion]):
        revalidar_staging(staging)


#: Alteración → fragmento del motivo que la revalidación tiene que dar.
MOTIVOS: dict[str, str] = {
    "extension_ajena": "no produce",
    "sin_extension": "no produce",
    "hardlink": "enlaces duros",
    "symlink_a_archivo": "enlace o reparse point",
    "symlink_a_carpeta": "enlace o reparse point",
    "salida_reemplazada": "reemplazada",
    "salida_borrada": "desapareció",
    "salida_es_archivo": "ya no es una carpeta",
}


@pytest.mark.skipif(sys.platform == "win32", reason="crear symlinks en Windows exige privilegios")
def test_una_subcarpeta_reemplazada_durante_el_recorrido_es_tampered(
    mods_dir: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review PR-Agent #1042: entre el ``lstat`` de una subcarpeta y su ``scandir`` la cambian por un enlace."""
    staging = _crear(mods_dir)
    _poblar(staging.salida)
    afuera = tmp_path / "afuera"
    afuera.mkdir()
    (afuera / "ajeno.nif").write_bytes(b"x")
    victima = staging.salida / "meshes"
    real = os.scandir

    def _scandir(ruta: object) -> object:
        if pathlib.Path(str(ruta)) == victima and not victima.is_symlink():
            victima.rename(staging.corrida / "meshes.real")
            victima.symlink_to(afuera, target_is_directory=True)
        return real(ruta)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "scandir", _scandir)

    with pytest.raises(StagingAlteradoError, match="cambió durante el recorrido"):
        revalidar_staging(staging)


def test_la_tabla_de_alteraciones_esta_congelada() -> None:
    assert set(MOTIVOS) == set(ALTERACIONES)
    assert set(ALTERACIONES) == {
        "extension_ajena",
        "sin_extension",
        "hardlink",
        "symlink_a_archivo",
        "symlink_a_carpeta",
        "salida_reemplazada",
        "salida_borrada",
        "salida_es_archivo",
    }
    assert frozenset({".nif", ".tri"}) == bst.EXTENSIONES_PERMITIDAS


@pytest.mark.skipif(sys.platform != "win32", reason="ADS y junctions son de NTFS")
def test_windows_un_ads_o_un_junction_son_tampered(mods_dir: pathlib.Path, tmp_path: pathlib.Path) -> None:
    import subprocess

    staging = _crear(mods_dir)
    _poblar(staging.salida)
    cuerpo = next(staging.salida.rglob("*.nif"))
    with open(f"{cuerpo}:oculto", "wb") as flujo:
        flujo.write(b"x")
    with pytest.raises(StagingAlteradoError, match="flujo"):
        revalidar_staging(staging)

    otro = _crear(mods_dir, "f" * 32)
    afuera = tmp_path / "afuera"
    afuera.mkdir()
    subprocess.run(  # noqa: S603 - argv fijo
        ["cmd", "/c", "mklink", "/J", str(otro.salida / "meshes"), str(afuera)], check=True, capture_output=True
    )
    with pytest.raises(StagingAlteradoError, match="enlace"):
        revalidar_staging(otro)


@pytest.mark.skipif(sys.platform != "win32", reason="la enumeración de flujos es de NTFS")
def test_windows_una_enumeracion_de_flujos_incompleta_no_pasa_por_limpia(
    mods_dir: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Codex #1042: ``FindNextStreamW`` en 0 solo es fin normal con ``ERROR_HANDLE_EOF``."""
    import ctypes

    staging = _crear(mods_dir)
    _poblar(staging.salida)

    class _Kernel32:
        def __init__(self) -> None:
            self.FindFirstStreamW = self._primero
            self.FindNextStreamW = lambda _h, _d: 0
            self.FindClose = lambda _h: True

        @staticmethod
        def _primero(_ruta: str, _nivel: int, datos: Any, _flags: int) -> int:
            # ``byref`` envuelve la estructura en ``_obj``: el primer flujo es el principal.
            datos._obj.cStreamName = "::$DATA"
            return 1

        def __getattr__(self, _nombre: str) -> object:
            return lambda *_a: None

    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: _Kernel32())
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5)

    with pytest.raises(StagingAlteradoError, match="flujos"):
        revalidar_staging(staging)


# --------------------------------------------------------- retención (D9, Windows)


@pytest.mark.skipif(sys.platform != "win32", reason="la compartición obligatoria es de Windows")
def test_windows_mientras_se_retiene_nadie_renombra_la_salida_ni_sus_ancestros(mods_dir: pathlib.Path) -> None:
    staging = _crear(mods_dir)

    with retener_staging(staging):
        for ruta in (staging.salida, staging.corrida, raiz_de_staging(mods_dir)):
            with pytest.raises(PermissionError):
                ruta.rename(ruta.with_name(ruta.name + ".movido"))
        # La corrida sí puede escribir adentro.
        (staging.salida / "cuerpo.nif").write_bytes(b"x")

    staging.salida.rename(staging.corrida / "out.movido")


def test_retener_un_staging_alterado_antes_de_la_corrida_falla(mods_dir: pathlib.Path) -> None:
    staging = _crear(mods_dir)
    _salida_reemplazada(staging, mods_dir)

    with pytest.raises(StagingAlteradoError), retener_staging(staging):
        pass


def test_retener_y_revalidar_un_staging_intacto(mods_dir: pathlib.Path) -> None:
    staging = _crear(mods_dir)

    with retener_staging(staging):
        _poblar(staging.salida)
        artefactos = revalidar_staging(staging)

    assert len(artefactos) == 2


# ----------------------------------------------------------------------- anclas


def test_los_modulos_productivos_que_usan_el_staging_estan_censados() -> None:
    """La publicación (2d-2b1) toma la raíz para los backups; desde 2d-2c-2a el runner recibe el
    staging (solo el tipo) y el worker VFS deriva su salida; desde 2d-2c-2b el servicio lo crea,
    lo retiene y lo revalida (detrás de la barrera). Un usuario nuevo rompe el ancla."""
    usuarios: set[str] = set()
    for ruta in sorted((RAIZ / "sky_claw").rglob("*.py")):
        if ruta.name == "bodyslide_staging.py":
            continue
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8"))):
            if isinstance(nodo, ast.ImportFrom) and nodo.module and nodo.module.endswith("bodyslide_staging"):
                usuarios.add(ruta.relative_to(RAIZ).as_posix())
            if isinstance(nodo, ast.ImportFrom) and any(a.name == "bodyslide_staging" for a in nodo.names):
                usuarios.add(ruta.relative_to(RAIZ).as_posix())
            if isinstance(nodo, ast.Import) and any(a.name.endswith("bodyslide_staging") for a in nodo.names):
                usuarios.add(ruta.relative_to(RAIZ).as_posix())
    assert usuarios == {
        "sky_claw/local/tools/bodyslide_publicacion.py",
        "sky_claw/local/tools/bodyslide_runner.py",
        "sky_claw/local/mo2/vfs_worker.py",
        "sky_claw/local/tools/bodyslide_service.py",
    }
