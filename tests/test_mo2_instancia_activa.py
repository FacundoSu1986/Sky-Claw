"""Con varias instancias globales, Sky-Claw usa la que MO2 tiene activa y no adivina si no la puede saber.

Prueba real del 2026-12-24: con dos instancias globales Sky-Claw no abría aunque MO2 ya declara cuál usa.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from sky_claw.aislamiento import ENV_PERFIL_AISLADO
from sky_claw.app.core import path_resolver
from sky_claw.app.core.path_resolver import (
    VariasInstanciasMo2Error,
    descubrir_metadata_instancia_mo2,
    ini_de_la_instancia_mo2,
)
from sky_claw.local.auto_detect import juego_declarado_por_la_instancia_mo2
from sky_claw.local.frozen_runtime.effective_runtime import mo2_instance
from sky_claw.local.frozen_runtime.effective_runtime.models import Mo2RegistryObservation, Mo2RegistryState

RAIZ = pathlib.Path(__file__).resolve().parents[1]


def _declara(monkeypatch: pytest.MonkeyPatch, nombre: str | None, estado: Mo2RegistryState) -> list[None]:
    lecturas: list[None] = []

    def leer() -> Mo2RegistryObservation:
        lecturas.append(None)
        return Mo2RegistryObservation(state=estado, current_instance=nombre)

    monkeypatch.setattr(mo2_instance, "leer_instancia_seleccionada", leer)
    return lecturas


@pytest.fixture
def mo2(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """Instalación de MO2 con dos instancias globales, cada una con su Skyrim."""
    monkeypatch.delenv(ENV_PERFIL_AISLADO, raising=False)
    monkeypatch.delenv("MO2_PATH", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    for nombre in ("Principal", "Prueba"):
        datos, juego = tmp_path / "datos" / nombre, tmp_path / "juegos" / nombre
        (datos / "mods").mkdir(parents=True)
        juego.mkdir(parents=True)
        (juego / "SkyrimSE.exe").write_bytes(b"exe")
        carpeta = tmp_path / "local" / "ModOrganizer" / nombre
        carpeta.mkdir(parents=True)
        (carpeta / "ModOrganizer.ini").write_text(
            f"[General]\ngamePath={juego.as_posix()}\n[Settings]\nbase_directory={datos.as_posix()}\n",
            encoding="utf-8",
        )
    instalacion = tmp_path / "MO2"
    instalacion.mkdir()
    (instalacion / "ModOrganizer.exe").write_bytes(b"exe")
    return instalacion


@pytest.mark.parametrize(("declarada", "elegida"), [("Prueba", "Prueba"), ("PRINCIPAL", "Principal")])
def test_usa_la_instancia_que_mo2_tiene_activa(
    mo2: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, declarada: str, elegida: str
) -> None:
    _declara(monkeypatch, declarada, Mo2RegistryState.OBSERVED)

    metadata = descubrir_metadata_instancia_mo2(mo2)
    assert metadata is not None
    assert metadata.raiz_datos == (tmp_path / "datos" / elegida).resolve()
    assert ini_de_la_instancia_mo2(mo2) == metadata.ini
    assert juego_declarado_por_la_instancia_mo2(mo2, storage_root=tmp_path / "cofre") == (tmp_path / "juegos" / elegida)


@pytest.mark.parametrize(
    ("declarada", "estado"),
    [
        ("Borrada", Mo2RegistryState.OBSERVED),
        ("", Mo2RegistryState.OBSERVED),
        (None, Mo2RegistryState.ABSENT),
        (None, Mo2RegistryState.UNREADABLE),
    ],
)
def test_sin_una_declaracion_que_coincida_no_adivina(
    mo2: pathlib.Path, monkeypatch: pytest.MonkeyPatch, declarada: str | None, estado: Mo2RegistryState
) -> None:
    _declara(monkeypatch, declarada, estado)

    with pytest.raises(VariasInstanciasMo2Error) as error:
        descubrir_metadata_instancia_mo2(mo2)
    assert error.value.nombres == ("Principal", "Prueba")
    assert ini_de_la_instancia_mo2(mo2) is None


def test_con_el_perfil_aislado_no_lee_el_registro(mo2: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lecturas = _declara(monkeypatch, "Prueba", Mo2RegistryState.OBSERVED)
    monkeypatch.setenv(ENV_PERFIL_AISLADO, "1")

    with pytest.raises(VariasInstanciasMo2Error):
        descubrir_metadata_instancia_mo2(mo2)
    assert lecturas == []


def test_solo_un_lugar_elige_entre_varias_instancias() -> None:
    """Quien eligiera por su cuenta podría trabajar sobre otra instancia que el resto de la app."""
    lectores: set[tuple[str, str]] = set()
    for archivo in (RAIZ / "sky_claw").rglob("*.py"):
        codigo = archivo.read_text(encoding="utf-8-sig")
        if "leer_instancia_seleccionada" not in codigo:
            continue
        for funcion in ast.walk(ast.parse(codigo)):
            if isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                isinstance(n, ast.Call)
                and getattr(n.func, "id", getattr(n.func, "attr", None)) == "leer_instancia_seleccionada"
                for n in ast.walk(funcion)
            ):
                lectores.add((archivo.name, funcion.name))
    assert lectores == {("path_resolver.py", "_instancia_activa_de_mo2")}
    assert path_resolver._instancia_activa_de_mo2([]) is None
