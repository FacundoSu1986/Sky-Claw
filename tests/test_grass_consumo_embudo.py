"""Grass Cache Helper NG no se habilita sin caché: el embudo del modlist lo rechaza en TODAS las superficies.

GCH-NG con ``SetGrassLoadCreate=1`` (el valor de su INI de fábrica) fuerza
``bAllowCreateGrass=false`` y redirige la carga del pasto a ``.cgid``: sin una caché generada,
Skyrim queda **sin pasto y sin ningún error** (verificado en su C++ 1.0.3). Hasta que exista una
caché certificada (PR-L), ningún camino de Sky-Claw puede pasar GCH de «no habilitado» a
«habilitado» en un ``modlist.txt``.

Propiedad del mecanismo: *la política solo protege si TODA escritura de ``modlist.txt`` cruza el
embudo*. Por eso el guard vive en ``MO2Controller._escribir_modlist`` —la única salida a disco
del archivo— y no en cada superficie (``setup_tools``, ``toggle_mod``,
``install_mod_from_archive``, el ritual de la GUI, el clon de grass). Las anclas del final
enumeran la única salida a disco y los métodos que escriben; quién llama a los mutadores y quién
nombra el archivo lo congela ``KNOWN_MODLIST_CENSUS`` (``tests/test_mo2_modlist_priority.py``).

Deshabilitar, quitar o reescribir un perfil que YA tenía GCH habilitado siempre se permite: el
guard no apaga nada por su cuenta (eso es decisión del operador; ``setup_tools`` solo advierte).
Registrar un mod (``add``/``toggle`` con ``enable=True``) se inspecciona aunque su entrada ya
estuviera habilitada (review #1109): por eso un ``add`` con ``highest_priority`` sobre un GCH
ya habilitado se rechaza sin tocar el archivo.
"""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import pathlib
import tomllib
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from sky_claw.app.agent.tools import system_tools
from sky_claw.app.agent.tools.external_tools import setup_tools
from sky_claw.app.security.hitl import Decision
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.fomod.installer import InstallResult
from sky_claw.local.local_config import LocalConfig
from sky_claw.local.mo2 import grass_consumo
from sky_claw.local.mo2.grass_consumo import GrassCacheHelperSinCacheError, contiene_grass_cache_helper
from sky_claw.local.mo2.grass_overlay import capas_gch_fisicas
from sky_claw.local.mo2.vfs import MO2Controller
from sky_claw.local.tools_installer import ModInstallResult
from tests._candado_libre import GestorQueConcede

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
PERFIL = "Sesion"
NOMBRE_GCH = "Grass Cache Helper NG"
NOMBRE_NGIO = "No Grass In Objects NG"
NOMBRE_ADDRESS = "Address Library for SKSE Plugins"
REL_DLL = ("SKSE", "Plugins", "GrassCacheHelperNG.dll")


# ── Infraestructura ──────────────────────────────────────────────────────────────
def _mo2(tmp_path: pathlib.Path, modlist_inicial: str) -> tuple[MO2Controller, pathlib.Path]:
    raiz = tmp_path / "MO2"
    perfil = raiz / "profiles" / PERFIL
    perfil.mkdir(parents=True)
    (raiz / "mods").mkdir()
    modlist = perfil / "modlist.txt"
    modlist.write_text(modlist_inicial, encoding="utf-8-sig")
    return MO2Controller(raiz, path_validator=PathValidator(roots=[tmp_path])), modlist


def _mod_con_gch(mo2: MO2Controller, carpeta: str = NOMBRE_GCH, rel: tuple[str, ...] = REL_DLL) -> pathlib.Path:
    destino = mo2.mods_dir / carpeta
    dll = destino.joinpath(*rel)
    dll.parent.mkdir(parents=True, exist_ok=True)
    dll.write_bytes(b"MZ")
    return destino


def _mod_comun(mo2: MO2Controller, carpeta: str) -> pathlib.Path:
    destino = mo2.mods_dir / carpeta
    (destino / "SKSE" / "Plugins").mkdir(parents=True)
    (destino / "SKSE" / "Plugins" / "OtroPlugin.dll").write_bytes(b"MZ")
    return destino


def _lineas(modlist: pathlib.Path) -> list[str]:
    return [ln.strip() for ln in modlist.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]


def _sin_temporales(modlist: pathlib.Path) -> bool:
    return not [p for p in modlist.parent.iterdir() if p.name.endswith(".tmp")]


_Habilitar = Callable[[MO2Controller, str], Awaitable[None]]

# Cada forma de REGISTRAR un mod como habilitado por la API de MO2Controller. ``inicial`` es el
# estado de la ENTRADA del mod en el perfil antes de la llamada: ausente, deshabilitada o ya
# habilitada. Que la entrada ya estuviera habilitada no prueba nada sobre su contenido: el nombre
# pudo habilitarse cuando no tenía carpeta (o tenía otro contenido) y un instalador lo llenó con
# GCH después (review #1109). Por eso registrar se inspecciona siempre, no solo la transición
# (``toggle`` sobre un mod ausente es un no-op sin entrada que registrar).
HABILITACIONES: dict[str, tuple[_Habilitar, tuple[str, ...]]] = {
    "add": (lambda m, n: m.add_mod_to_modlist(n, profile=PERFIL), ("ausente", "deshabilitado", "habilitado")),
    "add_maxima_prioridad": (
        lambda m, n: m.add_mod_to_modlist(n, profile=PERFIL, highest_priority=True),
        ("ausente", "deshabilitado", "habilitado"),
    ),
    "add_alias_maxima_prioridad": (
        lambda m, n: m.add_mod_to_modlist_highest_priority(n, profile=PERFIL),
        ("ausente", "deshabilitado", "habilitado"),
    ),
    "toggle": (lambda m, n: m.toggle_mod_in_modlist(n, PERFIL, True), ("deshabilitado", "habilitado")),
}
CASOS_HABILITACION = [(via, inicial) for via, (_, iniciales) in HABILITACIONES.items() for inicial in iniciales]


def _modlist_inicial(inicial: str, nombre: str = NOMBRE_GCH) -> str:
    entrada = {"ausente": "", "deshabilitado": f"-{nombre}\n", "habilitado": f"+{nombre}\n"}[inicial]
    return "# Managed by Mod Organizer\n+Otro Mod\n" + entrada


# ── El embudo rechaza toda habilitación de GCH ───────────────────────────────────
@pytest.mark.parametrize(("via", "inicial"), CASOS_HABILITACION, ids=[f"{v}-{i}" for v, i in CASOS_HABILITACION])
async def test_ninguna_via_habilita_gch_y_el_modlist_queda_byte_identico(
    tmp_path: pathlib.Path, via: str, inicial: str
) -> None:
    mo2, modlist = _mo2(tmp_path, _modlist_inicial(inicial))
    _mod_con_gch(mo2)
    antes = modlist.read_bytes()

    with pytest.raises(GrassCacheHelperSinCacheError) as exc:
        await HABILITACIONES[via][0](mo2, NOMBRE_GCH)

    assert modlist.read_bytes() == antes
    assert _sin_temporales(modlist)
    # El mensaje le dice al operador POR QUÉ, en criollo: sin caché no hay pasto.
    assert "pasto" in str(exc.value)
    assert NOMBRE_GCH in str(exc.value)


@pytest.mark.parametrize(
    ("carpeta", "rel"),
    [
        (NOMBRE_GCH, REL_DLL),
        ("GCH instalado a mano 1.0.3", REL_DLL),
        ("gch", ("skse", "plugins", "grasscachehelperng.dll")),
        ("Otro Nombre", ("Skse", "PLUGINS", "GRASSCACHEHELPERNG.DLL")),
    ],
    ids=["nombre-del-instalador", "nombre-manual", "todo-minusculas", "mayusculas-mezcladas"],
)
async def test_gch_se_detecta_por_contenido_con_cualquier_nombre(
    tmp_path: pathlib.Path, carpeta: str, rel: tuple[str, ...]
) -> None:
    """La identidad de GCH es su DLL, no el nombre de la carpeta del mod (instalación manual)."""
    mo2, modlist = _mo2(tmp_path, _modlist_inicial("ausente"))
    _mod_con_gch(mo2, carpeta, rel)
    assert contiene_grass_cache_helper(mo2.mods_dir / carpeta)
    antes = modlist.read_bytes()

    with pytest.raises(GrassCacheHelperSinCacheError):
        await mo2.add_mod_to_modlist(carpeta, profile=PERFIL)

    assert modlist.read_bytes() == antes


async def test_la_carpeta_del_mod_se_resuelve_sin_distinguir_mayusculas(tmp_path: pathlib.Path) -> None:
    """MO2 resuelve ``mods/<Nombre>`` sobre NTFS: ``+grass cache helper ng`` monta ``Grass Cache Helper NG``."""
    mo2, modlist = _mo2(tmp_path, _modlist_inicial("ausente"))
    _mod_con_gch(mo2)
    antes = modlist.read_bytes()

    with pytest.raises(GrassCacheHelperSinCacheError):
        await mo2.add_mod_to_modlist(NOMBRE_GCH.lower(), profile=PERFIL)

    assert modlist.read_bytes() == antes


async def test_carpeta_que_no_se_puede_inspeccionar_falla_cerrado(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """«No lo pude mirar» nunca es «no es GCH»: el embudo rechaza y no escribe."""
    mo2, modlist = _mo2(tmp_path, _modlist_inicial("ausente"))
    carpeta = _mod_comun(mo2, "Mod Ilegible")
    antes = modlist.read_bytes()
    scandir_real = os.scandir

    def _scandir(ruta: Any) -> Any:
        if pathlib.Path(ruta) == carpeta:
            raise PermissionError(13, "acceso denegado", str(ruta))
        return scandir_real(ruta)

    monkeypatch.setattr(grass_consumo.os, "scandir", _scandir)

    with pytest.raises(GrassCacheHelperSinCacheError) as exc:
        await mo2.add_mod_to_modlist("Mod Ilegible", profile=PERFIL)

    assert modlist.read_bytes() == antes
    assert "Mod Ilegible" in str(exc.value)


# ── Lo que el embudo SÍ permite ──────────────────────────────────────────────────
async def test_un_mod_sin_gch_se_habilita_normal(tmp_path: pathlib.Path) -> None:
    """Control: el guard no es un bloqueo general de habilitaciones."""
    mo2, modlist = _mo2(tmp_path, _modlist_inicial("ausente"))
    _mod_comun(mo2, "Mod Comun")

    await mo2.add_mod_to_modlist("Mod Comun", profile=PERFIL)

    assert "+Mod Comun" in _lineas(modlist)


async def test_un_mod_sin_carpeta_en_disco_se_habilita(tmp_path: pathlib.Path) -> None:
    """Sin carpeta no hay nada que USVFS monte: no puede ser GCH (y no es «ilegible»)."""
    mo2, modlist = _mo2(tmp_path, _modlist_inicial("ausente"))

    await mo2.add_mod_to_modlist("Mod Fantasma", profile=PERFIL)

    assert "+Mod Fantasma" in _lineas(modlist)


async def test_deshabilitar_gch_habilitado_siempre_se_permite(tmp_path: pathlib.Path) -> None:
    mo2, modlist = _mo2(tmp_path, f"+{NOMBRE_GCH}\n+Otro Mod\n")
    _mod_con_gch(mo2)

    await mo2.toggle_mod_in_modlist(NOMBRE_GCH, PERFIL, False)

    assert _lineas(modlist) == [f"-{NOMBRE_GCH}", "+Otro Mod"]


async def test_quitar_gch_del_perfil_se_permite(tmp_path: pathlib.Path) -> None:
    mo2, modlist = _mo2(tmp_path, f"+{NOMBRE_GCH}\n+Otro Mod\n")
    _mod_con_gch(mo2)

    await mo2.remove_mod_from_modlist(NOMBRE_GCH, PERFIL)

    assert _lineas(modlist) == ["+Otro Mod"]


async def test_un_nombre_habilitado_sin_carpeta_que_despues_recibe_gch_no_queda_registrado(
    tmp_path: pathlib.Path,
) -> None:
    """Review #1109: habilitar un nombre sin carpeta se permite, pero no deja una puerta abierta.

    Si después un instalador llena esa carpeta con GCH y vuelve a registrarla, el registro se
    inspecciona aunque la entrada ya estuviera habilitada, y se rechaza.
    """
    mo2, modlist = _mo2(tmp_path, _modlist_inicial("ausente"))
    await mo2.add_mod_to_modlist("Mod Reciclado", profile=PERFIL)
    assert "+Mod Reciclado" in _lineas(modlist)
    _mod_con_gch(mo2, "Mod Reciclado")
    antes = modlist.read_bytes()

    with pytest.raises(GrassCacheHelperSinCacheError):
        await mo2.add_mod_to_modlist("Mod Reciclado", profile=PERFIL)

    assert modlist.read_bytes() == antes


async def test_habilitar_otro_mod_con_gch_ya_habilitado_se_permite(tmp_path: pathlib.Path) -> None:
    """La política mira la TRANSICIÓN, no el estado: un perfil que ya tenía GCH no queda trabado."""
    mo2, modlist = _mo2(tmp_path, f"+{NOMBRE_GCH}\n")
    _mod_con_gch(mo2)
    _mod_comun(mo2, "Mod Comun")

    await mo2.add_mod_to_modlist("Mod Comun", profile=PERFIL)

    assert _lineas(modlist) == [f"+{NOMBRE_GCH}", "+Mod Comun"]


async def test_reescritura_brokered_del_clon_que_conserva_gch_no_es_habilitacion(tmp_path: pathlib.Path) -> None:
    """El clon de grass hereda el estado de GCH del perfil real y lo conserva: no es una transición."""
    mo2, modlist = _mo2(tmp_path, f"+{NOMBRE_GCH}\n-Otro Mod\n")
    _mod_con_gch(mo2)

    await mo2.preparar_modlist_brokered(PERFIL)

    # Se reescribió (formato nativo de MO2, sin BOM) y el estado de cada mod es el mismo.
    assert not modlist.read_bytes().startswith(b"\xef\xbb\xbf")
    assert _lineas(modlist) == [f"+{NOMBRE_GCH}", "-Otro Mod"]


# ── Superficies del agente LLM ───────────────────────────────────────────────────
async def test_toggle_mod_del_agente_no_habilita_gch(tmp_path: pathlib.Path) -> None:
    mo2, modlist = _mo2(tmp_path, _modlist_inicial("deshabilitado"))
    _mod_con_gch(mo2)
    antes = modlist.read_bytes()

    def _nadie_pregunta(_motivo: str, _detalle: str) -> Any:
        raise AssertionError("no se le pide al operador aprobar algo que se va a rechazar igual")

    crudo = await system_tools.toggle_mod(
        mo2,
        NOMBRE_GCH,
        True,
        profile=PERFIL,
        lock_manager=GestorQueConcede(),
        crear_aprobador_de=_nadie_pregunta,
    )

    salida = json.loads(crudo)
    assert salida["success"] is False
    assert "pasto" in salida["message"]
    assert "status" not in salida
    assert modlist.read_bytes() == antes


class _FomodQueInstalaGch:
    def __init__(self, mo2: MO2Controller) -> None:
        self._mo2 = mo2

    async def install(self, *, archive_path: Any, mo2_mods_dir: pathlib.Path, selections: Any) -> InstallResult:
        _mod_con_gch(self._mo2, "GCH desde archivo")
        return InstallResult(
            mod_name="GCH desde archivo", files_copied=["SKSE/Plugins/GrassCacheHelperNG.dll"], installed=True
        )


async def test_install_mod_from_archive_de_gch_queda_instalado_e_inactivo(tmp_path: pathlib.Path) -> None:
    mo2, modlist = _mo2(tmp_path, _modlist_inicial("ausente"))
    antes = modlist.read_bytes()
    hitl = MagicMock()
    hitl.request_approval = AsyncMock(return_value=Decision.APPROVED)

    crudo = await system_tools.install_mod_from_archive(
        mo2, _FomodQueInstalaGch(mo2), hitl, str(tmp_path / "gch.7z"), profile=PERFIL, lock_manager=GestorQueConcede()
    )

    salida = json.loads(crudo)
    assert salida["success"] is False
    assert "no se registró en modlist.txt" in salida["message"]
    assert "pasto" in salida["message"]
    assert salida["mod_name"] == "GCH desde archivo"
    assert modlist.read_bytes() == antes
    # Los archivos quedan en mods/: instalado e inactivo, que es exactamente lo pedido.
    assert contiene_grass_cache_helper(mo2.mods_dir / "GCH desde archivo")


def _dll_fisica(mo2: MO2Controller, tmp_path: pathlib.Path, capa: str) -> MO2Controller:
    juego = tmp_path / "Skyrim"
    base = juego if capa == "Data" else mo2.data_root
    dll = (base / capa).joinpath(*REL_DLL)
    dll.parent.mkdir(parents=True, exist_ok=True)
    dll.write_bytes(b"MZ")
    return MO2Controller(mo2.data_root, path_validator=PathValidator(roots=[tmp_path]), game_path=juego)


@pytest.mark.parametrize("capa", ["Data", "overwrite"])
async def test_escape_gch_solo_retira_el_mod_administrable(tmp_path: pathlib.Path, capa: str) -> None:
    mo2, modlist = _mo2(tmp_path, f"+{NOMBRE_GCH}\n+Otro\n")
    _mod_con_gch(mo2)
    mo2 = _dll_fisica(mo2, tmp_path, capa)
    await mo2.remove_mod_from_modlist(NOMBRE_GCH, PERFIL)
    assert _lineas(modlist) == ["+Otro"]


@pytest.mark.parametrize("capa", [None, "Data", "overwrite"])
async def test_install_de_gch_sobre_un_nombre_ya_habilitado_no_reporta_exito(
    tmp_path: pathlib.Path, capa: str | None
) -> None:
    """Review #1109: la entrada ``+GCH desde archivo`` ya estaba (habilitada sin carpeta).

    Esta instalación es la que puso GCH en una carpeta que MO2 monta: el rechazo del registro
    no alcanza, porque GCH quedaría activo sin caché. La entrada se deshabilita (deshabilitar
    siempre se permite), los archivos quedan en ``mods/`` y el reporte lo dice tal cual.
    """
    mo2, modlist = _mo2(tmp_path, "# Managed by Mod Organizer\n+GCH desde archivo\n")
    if capa:
        mo2 = _dll_fisica(mo2, tmp_path, capa)
    hitl = MagicMock()
    hitl.request_approval = AsyncMock(return_value=Decision.APPROVED)

    crudo = await system_tools.install_mod_from_archive(
        mo2, _FomodQueInstalaGch(mo2), hitl, str(tmp_path / "gch.7z"), profile=PERFIL, lock_manager=GestorQueConcede()
    )

    salida = json.loads(crudo)
    assert salida["success"] is False
    assert "pasto" in salida["message"]
    assert "deshabilité" in salida["message"]
    # El mensaje y ``errors`` describen el estado FINAL: no pueden decir «sigue habilitado».
    assert "sigue habilitado" not in salida["message"]
    assert not any("sigue habilitado" in e for e in salida["errors"])
    assert "-GCH desde archivo" in _lineas(modlist)
    assert "+GCH desde archivo" not in _lineas(modlist)
    assert contiene_grass_cache_helper(mo2.mods_dir / "GCH desde archivo")


async def test_una_carpeta_ajena_ilegible_no_impide_deshabilitar_el_gch_que_puso_la_instalacion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #1109: la foto previa es por carpeta; otro mod ilegible no anula la corrección."""
    mo2, modlist = _mo2(tmp_path, "# Managed by Mod Organizer\n+GCH desde archivo\n")
    ajena = mo2.mods_dir / "Otro Mod"
    ajena.mkdir(parents=True)
    hitl = MagicMock()
    hitl.request_approval = AsyncMock(return_value=Decision.APPROVED)
    scandir_real = os.scandir

    def _scandir(ruta: Any) -> Any:
        if pathlib.Path(ruta) == ajena:
            raise PermissionError(13, "acceso denegado", str(ruta))
        return scandir_real(ruta)

    monkeypatch.setattr(os, "scandir", _scandir)

    crudo = await system_tools.install_mod_from_archive(
        mo2, _FomodQueInstalaGch(mo2), hitl, str(tmp_path / "gch.7z"), profile=PERFIL, lock_manager=GestorQueConcede()
    )

    salida = json.loads(crudo)
    assert salida["success"] is False
    assert "deshabilité" in salida["message"]
    assert "-GCH desde archivo" in _lineas(modlist)


async def test_si_no_puede_deshabilitar_el_aviso_de_gch_activo_sobrevive_a_un_error_largo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #1109: el aviso va antes del texto variable; un error enorme no lo corta."""
    mo2, modlist = _mo2(tmp_path, "# Managed by Mod Organizer\n+GCH desde archivo\n")
    hitl = MagicMock()
    hitl.request_approval = AsyncMock(return_value=Decision.APPROVED)
    monkeypatch.setattr(mo2, "toggle_mod_in_modlist", AsyncMock(side_effect=OSError("x" * 2000)))

    crudo = await system_tools.install_mod_from_archive(
        mo2, _FomodQueInstalaGch(mo2), hitl, str(tmp_path / "gch.7z"), profile=PERFIL, lock_manager=GestorQueConcede()
    )

    salida = json.loads(crudo)
    assert salida["success"] is False
    assert "sigue ACTIVO" in salida["message"]
    assert all("sigue ACTIVO" in e for e in salida["errors"])


class _FomodQueNoTocaLaDll:
    """Instala un archivo cualquiera en una carpeta que YA traía GCH (no copia la DLL)."""

    async def install(self, *, archive_path: Any, mo2_mods_dir: pathlib.Path, selections: Any) -> InstallResult:
        (mo2_mods_dir / NOMBRE_GCH / "leeme.txt").write_text("x", encoding="utf-8")
        return InstallResult(mod_name=NOMBRE_GCH, files_copied=["leeme.txt"], installed=True)


async def test_install_que_no_copio_la_dll_no_apaga_un_gch_que_ya_estaba_activo(tmp_path: pathlib.Path) -> None:
    """Review #1109: GCH ya estaba habilitado ANTES; esta instalación no lo activó, así que no lo apaga."""
    mo2, modlist = _mo2(tmp_path, _modlist_inicial("habilitado"))
    _mod_con_gch(mo2)
    antes = modlist.read_bytes()
    hitl = MagicMock()
    hitl.request_approval = AsyncMock(return_value=Decision.APPROVED)

    crudo = await system_tools.install_mod_from_archive(
        mo2, _FomodQueNoTocaLaDll(), hitl, str(tmp_path / "x.7z"), profile=PERFIL, lock_manager=GestorQueConcede()
    )

    salida = json.loads(crudo)
    assert salida["success"] is False
    assert "sigue habilitado" in salida["message"]
    assert modlist.read_bytes() == antes


class _FomodQueSobrescribeLaDll:
    """Reinstala/actualiza GCH sobre una carpeta que YA lo traía: sobrescribe la DLL y la lista copiada."""

    async def install(self, *, archive_path: Any, mo2_mods_dir: pathlib.Path, selections: Any) -> InstallResult:
        dll = mo2_mods_dir / NOMBRE_GCH / "SKSE" / "Plugins" / "GrassCacheHelperNG.dll"
        dll.write_bytes(b"MZ-nueva-version")
        return InstallResult(mod_name=NOMBRE_GCH, files_copied=["SKSE/Plugins/GrassCacheHelperNG.dll"], installed=True)


async def test_actualizar_un_gch_que_ya_estaba_activo_no_lo_apaga_solo_avisa(tmp_path: pathlib.Path) -> None:
    """Decisión del propietario (06/12): un GCH habilitado ANTES de instalar se conserva y se avisa.

    Solo se deshace lo que esta instalación causó: si la carpeta ya traía GCH antes, la
    instalación no lo activó, aunque haya sobrescrito la DLL.
    """
    mo2, modlist = _mo2(tmp_path, _modlist_inicial("habilitado"))
    _mod_con_gch(mo2)
    antes = modlist.read_bytes()
    hitl = MagicMock()
    hitl.request_approval = AsyncMock(return_value=Decision.APPROVED)

    crudo = await system_tools.install_mod_from_archive(
        mo2, _FomodQueSobrescribeLaDll(), hitl, str(tmp_path / "x.7z"), profile=PERFIL, lock_manager=GestorQueConcede()
    )

    salida = json.loads(crudo)
    assert salida["success"] is False
    assert "sigue habilitado" in salida["message"]
    assert "deshabilité" not in salida["message"]
    assert modlist.read_bytes() == antes


class _FomodQueInstalaIlegible:
    def __init__(self, mo2: MO2Controller) -> None:
        self._mo2 = mo2

    async def install(self, *, archive_path: Any, mo2_mods_dir: pathlib.Path, selections: Any) -> InstallResult:
        _mod_comun(self._mo2, "Mod Ilegible")
        return InstallResult(mod_name="Mod Ilegible", files_copied=["SKSE/Plugins/OtroPlugin.dll"], installed=True)


async def test_install_sobre_entrada_habilitada_con_carpeta_ilegible_no_la_deshabilita(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #1109: sin confirmar que es GCH no se desactiva nada a ciegas; se reporta el rechazo."""
    mo2, modlist = _mo2(tmp_path, "# Managed by Mod Organizer\n+Mod Ilegible\n")
    antes = modlist.read_bytes()
    hitl = MagicMock()
    hitl.request_approval = AsyncMock(return_value=Decision.APPROVED)
    scandir_real = os.scandir

    def _scandir(ruta: Any) -> Any:
        if pathlib.Path(ruta) == mo2.mods_dir / "Mod Ilegible":
            raise PermissionError(13, "acceso denegado", str(ruta))
        return scandir_real(ruta)

    monkeypatch.setattr(grass_consumo.os, "scandir", _scandir)

    crudo = await system_tools.install_mod_from_archive(
        mo2,
        _FomodQueInstalaIlegible(mo2),
        hitl,
        str(tmp_path / "x.7z"),
        profile=PERFIL,
        lock_manager=GestorQueConcede(),
    )

    salida = json.loads(crudo)
    assert salida["success"] is False
    assert "inspeccionar" in salida["message"]
    assert modlist.read_bytes() == antes


async def test_registrar_gch_ya_habilitado_no_dice_que_queda_inactivo(tmp_path: pathlib.Path) -> None:
    """Review #1109: el rechazo no cambia el perfil; si GCH ya estaba en ``+``, sigue activo y se dice."""
    mo2, modlist = _mo2(tmp_path, _modlist_inicial("habilitado"))
    _mod_con_gch(mo2)
    antes = modlist.read_bytes()

    with pytest.raises(GrassCacheHelperSinCacheError) as exc:
        await mo2.toggle_mod_in_modlist(NOMBRE_GCH, PERFIL, True)

    assert exc.value.ya_habilitado is True
    assert "sigue habilitado" in str(exc.value)
    assert "inactivo" not in str(exc.value)
    assert modlist.read_bytes() == antes


async def _setup_tools_ngio(
    mo2: MO2Controller, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, resultados: list[ModInstallResult]
) -> dict[str, Any]:
    async def _no_guarda(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr("sky_claw.local.local_config.guardar_config_bloqueante", _no_guarda)
    juego = tmp_path / "Skyrim"
    juego.mkdir(exist_ok=True)
    (juego / "SkyrimSE.exe").write_bytes(b"exe")
    instalador = MagicMock()
    instalador.ensure_ngio = AsyncMock(return_value=resultados)
    local_cfg = LocalConfig(mo2_root=str(mo2.data_root), skyrim_path=str(juego))
    with patch("sky_claw.local.discovery.scanner.detect_skyrim_edition", return_value=MagicMock(value="AE")):
        crudo = await setup_tools(
            tools_installer=instalador,
            install_dir=mo2.data_root,
            local_cfg=local_cfg,
            config_path=mo2.data_root / "cfg.toml",
            downloader=MagicMock(),
            tools=["ngio"],
            gateway=MagicMock(),
            session=MagicMock(spec=aiohttp.ClientSession),
            mods_dir=mo2.mods_dir,
            mo2=mo2,
            profile=PERFIL,
            lock_manager=GestorQueConcede(),
            hitl=MagicMock(request_approval=AsyncMock(return_value=Decision.APPROVED)),
        )
    entrada: dict[str, Any] = json.loads(crudo)["ngio"]
    return entrada


def _resultados_ae(mo2: MO2Controller, *, carpeta_gch: str = NOMBRE_GCH) -> list[ModInstallResult]:
    _mod_comun(mo2, NOMBRE_NGIO)
    (mo2.mods_dir / NOMBRE_ADDRESS).mkdir()
    _mod_con_gch(mo2, carpeta_gch)
    return [
        ModInstallResult(mod_name=n, mod_dir=mo2.mods_dir / n, version="v1", already_existed=False)
        for n in (NOMBRE_NGIO, NOMBRE_ADDRESS, carpeta_gch)
    ]


async def test_setup_tools_ngio_ae_instala_gch_pero_no_lo_activa(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mo2, modlist = _mo2(tmp_path, "+Otro Mod\n")

    entrada = await _setup_tools_ngio(mo2, tmp_path, monkeypatch, _resultados_ae(mo2))

    # NGIO y Address Library quedan activos: el trabajo pedido salió bien.
    assert entrada["success"] is True, entrada
    assert entrada["message"] == ""
    assert entrada["activados"] == [NOMBRE_NGIO, NOMBRE_ADDRESS]
    # GCH quedó en disco e inactivo, y el resultado lo dice con su propio campo.
    assert entrada["gch"] == "instalado_inactivo"
    assert NOMBRE_GCH in entrada["mods"]
    lineas = _lineas(modlist)
    assert f"+{NOMBRE_NGIO}" in lineas
    assert f"+{NOMBRE_ADDRESS}" in lineas
    assert not any(ln[1:].lower() == NOMBRE_GCH.lower() for ln in lineas)


async def test_setup_tools_filtra_gch_por_contenido_no_por_nombre(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si el instalador lo devuelve con otro nombre de carpeta, igual se reconoce por su DLL."""
    mo2, modlist = _mo2(tmp_path, "+Otro Mod\n")

    entrada = await _setup_tools_ngio(mo2, tmp_path, monkeypatch, _resultados_ae(mo2, carpeta_gch="GCH Renombrado"))

    assert entrada["success"] is True, entrada
    assert entrada["gch"] == "instalado_inactivo"
    assert "+GCH Renombrado" not in _lineas(modlist)


async def test_setup_tools_con_un_componente_ilegible_no_reporta_exito(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Una carpeta que no se pudo inspeccionar no se descarta en silencio: el embudo la rechaza
    y el resultado deja de ser éxito (si se la filtrara como GCH, saldría ``success: true``
    con NGIO sin activar)."""
    mo2, modlist = _mo2(tmp_path, "+Otro Mod\n")
    resultados = _resultados_ae(mo2)
    carpeta_ngio = mo2.mods_dir / NOMBRE_NGIO
    scandir_real = os.scandir

    def _scandir(ruta: Any) -> Any:
        if pathlib.Path(ruta) == carpeta_ngio:
            raise PermissionError(13, "acceso denegado", str(ruta))
        return scandir_real(ruta)

    monkeypatch.setattr(grass_consumo.os, "scandir", _scandir)

    entrada = await _setup_tools_ngio(mo2, tmp_path, monkeypatch, resultados)

    assert entrada["success"] is False
    assert entrada["activacion"] == "fallo"
    assert NOMBRE_NGIO in entrada["message"]
    assert f"+{NOMBRE_NGIO}" not in _lineas(modlist)


async def test_setup_tools_advierte_gch_activo_sin_cache_visible(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El defecto que corrige este PR ya pudo dejar GCH activo: se avisa, pero NO se apaga solo."""
    mo2, modlist = _mo2(tmp_path, f"+{NOMBRE_GCH}\n")

    entrada = await _setup_tools_ngio(mo2, tmp_path, monkeypatch, _resultados_ae(mo2))

    advertencias = entrada["advertencias"]
    assert len(advertencias) == 1
    assert NOMBRE_GCH in advertencias[0]
    assert "pasto" in advertencias[0]
    assert f"+{NOMBRE_GCH}" in _lineas(modlist)
    # El estado informado es el REAL del perfil: ya estaba habilitado, no «inactivo».
    assert entrada["gch"] == "habilitado_previamente"


async def test_setup_tools_advierte_si_solo_hay_cache_estacional(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #1125 (hallazgo #14): una caché solo estacional no es caché de pasto visible, así
    que el consumidor sigue avisando que GCH está activo sin caché."""
    mo2, modlist = _mo2(tmp_path, f"+{NOMBRE_GCH}\n")
    cache = mo2.data_root / "overwrite" / "Grass"
    cache.mkdir(parents=True)
    for estacion in ("WIN", "SPR", "SUM", "AUT"):
        (cache / f"Tamrielx0001y0002.{estacion}.cgid").write_bytes(b"cache")

    entrada = await _setup_tools_ngio(mo2, tmp_path, monkeypatch, _resultados_ae(mo2))

    advertencias = entrada["advertencias"]
    assert len(advertencias) == 1
    assert NOMBRE_GCH in advertencias[0]
    assert f"+{NOMBRE_GCH}" in _lineas(modlist)


async def test_setup_tools_no_advierte_si_hay_cache_visible(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Con caché visible no hay advertencia, y el resultado igual dice que GCH sigue habilitado
    (sin advertencia, un «instalado_inactivo» acá sería una contradicción invisible)."""
    # Otra grafía en el modlist: MO2 monta la misma carpeta (identidad sin mayúsculas).
    mo2, _ = _mo2(tmp_path, f"+{NOMBRE_GCH.lower()}\n")
    cache = mo2.data_root / "overwrite" / "Grass"
    cache.mkdir(parents=True)
    (cache / "Tamrielx0001y0002.cgid").write_bytes(b"cache")

    entrada = await _setup_tools_ngio(mo2, tmp_path, monkeypatch, _resultados_ae(mo2))

    assert entrada.get("advertencias", []) == []
    assert entrada["gch"] == "habilitado_previamente"


# ── Anclas por enumeración ───────────────────────────────────────────────────────
_VFS = "sky_claw/local/mo2/vfs.py"
_EMBUDO = "_escribir_modlist"
_POLITICA = "exigir_transicion_permitida"


def _modulos_de_sky_claw() -> list[pathlib.Path]:
    return sorted((_RAIZ / "sky_claw").rglob("*.py"))


def _nombre_llamado(nodo: ast.Call) -> str | None:
    if isinstance(nodo.func, ast.Attribute):
        return nodo.func.attr
    if isinstance(nodo.func, ast.Name):
        return nodo.func.id
    return None


def _funciones_con_nombre_calificado(arbol: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    resultado: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []

    def _visitar(nodo: ast.AST, prefijo: str) -> None:
        for hijo in ast.iter_child_nodes(nodo):
            if isinstance(hijo, ast.ClassDef):
                _visitar(hijo, f"{prefijo}{hijo.name}.")
            elif isinstance(hijo, ast.FunctionDef | ast.AsyncFunctionDef):
                resultado.append((f"{prefijo}{hijo.name}", hijo))
                _visitar(hijo, f"{prefijo}{hijo.name}.")

    _visitar(arbol, "")
    return resultado


def _llama(funcion: ast.AST, nombre: str) -> bool:
    return any(isinstance(n, ast.Call) and _nombre_llamado(n) == nombre for n in ast.walk(funcion))


def test_la_unica_salida_a_disco_del_modlist_es_el_embudo() -> None:
    """``_write_modlist_atomic`` se llama SOLO desde ``MO2Controller._escribir_modlist``.

    Un mutador nuevo que escriba directo se saltea la política sin que ningún test de
    comportamiento lo note: este ancla rompe hasta que pase por el embudo.
    """
    llamadores: set[tuple[str, str]] = set()
    for py in _modulos_de_sky_claw():
        rel = py.relative_to(_RAIZ).as_posix()
        arbol = ast.parse(py.read_text(encoding="utf-8"))
        for calificado, funcion in _funciones_con_nombre_calificado(arbol):
            if _llama(funcion, "_write_modlist_atomic"):
                llamadores.add((rel, calificado))
    assert llamadores == {(_VFS, f"MO2Controller.{_EMBUDO}")}


def _metodos_de_mo2controller() -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    arbol = ast.parse((_RAIZ / _VFS).read_text(encoding="utf-8"))
    clase = next(n for n in arbol.body if isinstance(n, ast.ClassDef) and n.name == "MO2Controller")
    return {n.name: n for n in clase.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}


def test_los_metodos_que_escriben_el_modlist_estan_congelados() -> None:
    """Igualdad literal: un método nuevo que escriba el modlist se clasifica aquí, a propósito."""
    metodos = _metodos_de_mo2controller()
    escriben = {nombre for nombre, f in metodos.items() if nombre != _EMBUDO and _llama(f, _EMBUDO)}
    assert escriben == {
        # Papelera: quitar la entrada de cada perfil y reponerla (deshabilitada si la política rechaza GCH).
        "_desinstalar",
        "_reponer_en_perfil",
        # Papelera: apaga GCH donde sigue nombrado con `+`, antes de devolver su carpeta. Solo deshabilita.
        "_apagar_antes_de_devolver",
        "add_mod_to_modlist",
        # PR-L: la activación de Grass Cache; la única que pasa un `PermisoDeActivacionGrass` al embudo.
        "aplicar_transicion_grass",
        "preparar_modlist_brokered",
        "remove_mod_from_modlist",
        "toggle_mod_in_modlist",
    }


def test_el_embudo_evalua_la_politica_antes_de_escribir() -> None:
    embudo = _metodos_de_mo2controller()[_EMBUDO]
    lineas_politica = [n.lineno for n in ast.walk(embudo) if isinstance(n, ast.Name) and n.id == _POLITICA]
    lineas_escritura = [
        n.lineno for n in ast.walk(embudo) if isinstance(n, ast.Call) and _nombre_llamado(n) == "_write_modlist_atomic"
    ]
    assert lineas_politica, "el embudo no consulta la política de consumo de grass"
    assert len(lineas_escritura) == 1
    assert max(lineas_politica) < lineas_escritura[0]


_REGISTRO = "exigir_registro_permitido"


def test_los_metodos_que_registran_un_mod_inspeccionan_el_registro_antes_de_decidir() -> None:
    """Igualdad literal de quién registra un mod como habilitado (review #1109).

    El embudo solo ve TRANSICIONES de la entrada; registrar un nombre ya habilitado no es
    transición (y ``add``/``toggle`` ni siquiera escriben en ese caso). Los registradores
    consultan ``exigir_registro_permitido`` antes de cualquier ``return`` o escritura: un
    registrador nuevo que no lo haga rompe este ancla.
    """
    metodos = _metodos_de_mo2controller()
    # Se busca la REFERENCIA (``asyncio.to_thread(exigir_registro_permitido, ...)`` la pasa como
    # argumento, no la llama directamente).
    consultan = {
        nombre
        for nombre, f in metodos.items()
        if any(isinstance(n, ast.Name | ast.Attribute) and _ident(n) == _REGISTRO for n in ast.walk(f))
    }
    registran = {"add_mod_to_modlist", "toggle_mod_in_modlist"}
    # El que pregunta antes de activar consulta lo mismo, pero no registra nada: no puede escribir.
    solo_consulta = "inspeccionar_cambio_de_estado"
    assert consultan == registran | {solo_consulta}
    assert not any(isinstance(n, ast.Call) and _nombre_llamado(n) == _EMBUDO for n in ast.walk(metodos[solo_consulta]))
    for nombre in registran:
        funcion = metodos[nombre]
        linea_registro = min(
            n.lineno for n in ast.walk(funcion) if isinstance(n, ast.Name | ast.Attribute) and _ident(n) == _REGISTRO
        )
        posteriores = [
            n.lineno
            for n in ast.walk(funcion)
            if isinstance(n, ast.Return) or (isinstance(n, ast.Call) and _nombre_llamado(n) == _EMBUDO)
        ]
        assert posteriores and linea_registro < min(posteriores), nombre


def _ident(nodo: ast.Name | ast.Attribute) -> str:
    return nodo.id if isinstance(nodo, ast.Name) else nodo.attr


# Quién llama a los mutadores y quién nombra ``modlist.txt`` ya lo congela, por familias, el ancla
# ``KNOWN_MODLIST_CENSUS`` de ``tests/test_mo2_modlist_priority.py`` (``grass_consumo`` figura ahí como
# Family A desde PR-L). Todos esos llamadores cruzan este embudo porque los mutadores son métodos de
# ``MO2Controller``; las tres anclas de arriba garantizan que no haya otra salida a disco.


def test_todo_modulo_de_grass_nace_estricto_en_mypy() -> None:
    """I-6: ``sky_claw/**/*grass*.py`` entero bajo un override ``strict``/``ignore_errors = false``.

    Varias raíces de grass (``local.tools.*``, ``app.orchestrator.*``) están en ``ignore_errors``:
    un módulo nuevo que no se agregue a la lista estricta saldría a producción sin type-check.
    """
    with (_RAIZ / "pyproject.toml").open("rb") as fh:
        pyproject = tomllib.load(fh)
    estrictos: set[str] = set()
    for override in pyproject["tool"]["mypy"]["overrides"]:
        if override.get("strict") is True and override.get("ignore_errors") is False:
            estrictos.update(override["module"])
    modulos = {".".join(py.relative_to(_RAIZ).with_suffix("").parts) for py in (_RAIZ / "sky_claw").rglob("*grass*.py")}
    assert "sky_claw.local.mo2.grass_consumo" in modulos
    fuera = {m for m in modulos if not any(fnmatch.fnmatchcase(m, patron) for patron in estrictos)}
    assert fuera == set()


@pytest.mark.parametrize(
    "destino",
    [
        "SKSE/Plugins/GrassCacheHelperNG.dll",
        "./SKSE/Plugins/GrassCacheHelperNG.dll",
        "SKSE\\Plugins\\grasscachehelperng.DLL",
        "SKSE/Otra/../Plugins/GrassCacheHelperNG.dll",
        "/SKSE/Plugins/GrassCacheHelperNG.dll",
    ],
)
def test_la_dll_copiada_se_reconoce_con_la_semantica_de_rutas_del_instalador(destino: str) -> None:
    """Un destino FOMOD válido con ``./``, ``..`` contenido o ``\\`` es la misma DLL (review #1109)."""
    from sky_claw.app.agent.tools.system_tools import _copio_la_dll_de_gch

    assert _copio_la_dll_de_gch([destino])


@pytest.mark.parametrize(
    "destino", ["SKSE/Plugins/Otro.dll", "Plugins/GrassCacheHelperNG.dll", "../SKSE/Plugins/GrassCacheHelperNG.dll"]
)
def test_otros_destinos_no_son_la_dll_de_gch(destino: str) -> None:
    from sky_claw.app.agent.tools.system_tools import _copio_la_dll_de_gch

    assert not _copio_la_dll_de_gch([destino])


@pytest.mark.parametrize("capa", ["Data", "overwrite"])
async def test_setup_tools_advierte_gch_fisico_sin_inventar_un_mod(
    capa: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mo2, _ = _mo2(tmp_path, "+Otro Mod\n")
    mo2 = _dll_fisica(mo2, tmp_path, capa)
    entrada = await _setup_tools_ngio(mo2, tmp_path, monkeypatch, _resultados_ae(mo2))
    assert entrada["gch"] == "habilitado_previamente"
    assert entrada["gch_mods"] == [NOMBRE_GCH]
    assert any(capa in aviso for aviso in entrada["advertencias"])


async def test_una_ruta_de_skyrim_relativa_no_traba_el_modlist(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La configuración admite ``skyrim_path = "Skyrim"`` y el sandbox la acepta: no puede trabar cada cambio de mods.

    Se fija al construir, así que cambiar de carpeta después no deja de ver la DLL.
    """
    mo2, modlist = _mo2(tmp_path, "-Otro Mod\n")
    data = tmp_path / "Skyrim" / "Data"
    data.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    mo2 = MO2Controller(mo2.data_root, path_validator=PathValidator(roots=[tmp_path]), game_path=pathlib.Path("Skyrim"))
    monkeypatch.chdir(data)
    await mo2.toggle_mod_in_modlist("Otro Mod", PERFIL, enable=True)
    assert "+Otro Mod" in modlist.read_text(encoding="utf-8-sig").splitlines()
    dll = data.joinpath(*REL_DLL)
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b"MZ")
    assert capas_gch_fisicas(mo2.data_root, mo2.game_path) == ("Data",)


def _enlazar(enlace: pathlib.Path, destino: pathlib.Path) -> None:
    """Un *junction* en Windows (no pide permisos de administrador) y un symlink en el resto."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(destino), str(enlace))
    else:
        enlace.symlink_to(destino, target_is_directory=True)


@pytest.mark.parametrize("enlazado", ["el juego", "una carpeta de arriba"])
async def test_skyrim_en_una_carpeta_enlazada_no_traba_el_modlist(enlazado: str, tmp_path: pathlib.Path) -> None:
    """Skyrim enlazado a otro disco es normal: se activan mods igual y la DLL puesta a mano se sigue viendo."""
    mo2, modlist = _mo2(tmp_path, "-Otro Mod\n")
    real = tmp_path / "OtroDisco" / "Skyrim"
    data = real / "Data"
    data.mkdir(parents=True)
    enlace = tmp_path / "Juegos"
    _enlazar(enlace, real if enlazado == "el juego" else real.parent)
    juego = enlace if enlazado == "el juego" else enlace / "Skyrim"
    mo2 = MO2Controller(mo2.data_root, path_validator=PathValidator(roots=[tmp_path]), game_path=juego)

    await mo2.toggle_mod_in_modlist("Otro Mod", PERFIL, enable=True)

    assert _lineas(modlist) == ["+Otro Mod"]
    dll = data.joinpath(*REL_DLL)
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b"MZ")
    assert capas_gch_fisicas(mo2.data_root, mo2.game_path) == ("Data",)


async def test_un_enlace_dentro_de_data_se_sigue_rechazando(tmp_path: pathlib.Path) -> None:
    """Admitir la raíz enlazada no afloja lo de adentro: un ``SKSE`` enlazado puede esconder la DLL."""
    mo2, modlist = _mo2(tmp_path, "-Otro Mod\n")
    (tmp_path / "Skyrim" / "Data").mkdir(parents=True)
    (tmp_path / "afuera").mkdir()
    _enlazar(tmp_path / "Skyrim" / "Data" / "SKSE", tmp_path / "afuera")
    _enlazar(tmp_path / "Juego", tmp_path / "Skyrim")
    mo2 = MO2Controller(mo2.data_root, path_validator=PathValidator(roots=[tmp_path]), game_path=tmp_path / "Juego")
    with pytest.raises(GrassCacheHelperSinCacheError):
        await mo2.toggle_mod_in_modlist("Otro Mod", PERFIL, enable=True)
    assert _lineas(modlist) == ["-Otro Mod"]


def test_todos_los_consumidores_de_gch_fisico_estan_cubiertos() -> None:
    """Un nuevo lector de la DLL o guard del modlist exige revisar su fuente de raíces."""
    consumidores = set()
    for py in _modulos_de_sky_claw():
        fuente = py.read_text(encoding="utf-8")
        if "capas_gch_fisicas" not in fuente:
            continue
        for nombre, funcion in _funciones_con_nombre_calificado(ast.parse(fuente)):
            if any(
                isinstance(n, ast.Name | ast.Attribute) and _ident(n) == "capas_gch_fisicas" for n in ast.walk(funcion)
            ):
                consumidores.add((py.stem, nombre))
    assert consumidores == {
        ("external_tools", "_estado_de_consumo_de_pasto"),
        ("grass_activacion", "_diagnosticar"),
        ("grass_activacion", "_exigir_sin_gch_fisico"),
        ("grass_consumo", "exigir_transicion_permitida"),
        ("grass_profile", "GrassProfileManager._gch_del_clon"),
    }
    guardas = {
        nombre
        for nombre, metodo in _metodos_de_mo2controller().items()
        if any(isinstance(n, ast.Name) and n.id == _POLITICA for n in ast.walk(metodo))
    }
    assert guardas == {_EMBUDO, "_perfiles_con_el_mod"}


def test_el_juego_de_gch_tambien_respeta_el_sandbox(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.security.path_validator import PathViolationError

    mo2 = tmp_path / "MO2"
    mo2.mkdir()
    with pytest.raises(PathViolationError):
        MO2Controller(mo2, path_validator=PathValidator(roots=[mo2]), game_path=tmp_path / "afuera")


def test_lector_indirecto_de_gch_rompe_el_censo(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nuevo = tmp_path / "lector.py"
    nuevo.write_text(
        "async def leer():\n    await asyncio.to_thread(capas_gch_fisicas, raiz, juego)\n", encoding="utf-8"
    )
    originales = _modulos_de_sky_claw()
    monkeypatch.setitem(globals(), "_modulos_de_sky_claw", lambda: [*originales, nuevo])
    with pytest.raises(AssertionError, match="lector"):
        test_todos_los_consumidores_de_gch_fisico_estan_cubiertos()


async def test_escape_gch_no_retirar_el_proveedor_de_grass(tmp_path: pathlib.Path) -> None:
    mo2, modlist = _mo2(tmp_path, f"+{NOMBRE_GCH}\n")
    carpeta = _mod_con_gch(mo2) / "grass"
    carpeta.mkdir()
    (carpeta / "Tamrielx0001y0002.cgid").write_bytes(b"cache")
    mo2 = _dll_fisica(mo2, tmp_path, "Data")
    antes = modlist.read_bytes()
    with pytest.raises(GrassCacheHelperSinCacheError):
        await mo2.toggle_mod_in_modlist(NOMBRE_GCH, PERFIL, enable=False)
    assert modlist.read_bytes() == antes
