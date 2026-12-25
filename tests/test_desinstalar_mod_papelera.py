"""Desinstalar un mod no lo borra: lo mueve a la papelera de Sky-Claw y se puede deshacer.

**La propiedad del mecanismo:** *desinstalar un mod nunca lo borra; lo aparta con un rename
atómico, después de escribir lo que hace falta para devolverlo.* De ahí las
tres familias de este archivo:

- el ``MO2Controller`` sobre disco real: mover, quitar de TODOS los perfiles (``mods/`` es de la
  instancia, no del perfil) y restaurar con el mismo estado y la misma prioridad;
- las tools del agente (``uninstall_mod``/``restore_mod``) por el registry: candado de ``mods/``,
  texto del pedido y contrato ``success``/``message`` (la aprobación, por enumeración, vive en
  ``tests/test_aprobacion_corridas_agente.py``);
- las anclas: el borrado definitivo no existe y la papelera nunca borra un árbol.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import pathlib
import shutil
from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import MagicMock

import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.security.hitl import Decision, HITLGuard
from sky_claw.app.security.path_validator import PathValidator, PathViolationError
from sky_claw.local.mo2 import papelera
from sky_claw.local.mo2.candado_de_mods import MODS_OCUPADOS, SIN_CANDADO
from sky_claw.local.mo2.grass_consumo import GrassCacheHelperSinCacheError
from sky_claw.local.mo2.papelera import PapeleraError
from sky_claw.local.mo2.vfs import MO2Controller, ModDesinstalado
from sky_claw.local.tools import grass_publicacion
from tests._symlink_guard import crear_junction, junction_guard, symlink_guard

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_PAQUETE = _RAIZ / "sky_claw"

MODLIST_DEFAULT = "# Managed by Mod Organizer\n+Texturas\n+SkyUI\n-Viejo\n+USSEP\n*DLC: Dawnguard\n"
MODLIST_OTRO = "# Managed by Mod Organizer\n+USSEP\n-SkyUI\n+Texturas\n"
MODLIST_SIN_EL_MOD = "# Managed by Mod Organizer\n+USSEP\n"


@pytest.fixture(autouse=True)
def procesos(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """La lista de procesos que ve Sky-Claw: nunca la de la máquina que corre los tests."""
    abiertos: list[str] = ["explorer.exe"]
    monkeypatch.setattr(grass_publicacion, "listar_procesos", lambda: tuple(abiertos))
    return abiertos


@pytest.fixture()
def raiz(tmp_path: pathlib.Path) -> pathlib.Path:
    """Instancia portable con tres perfiles; ``SkyUI`` figura en dos, con distinto estado y prioridad."""
    mo2 = tmp_path / "MO2"
    for perfil, contenido in (
        ("Default", MODLIST_DEFAULT),
        ("Otro", MODLIST_OTRO),
        ("SinElMod", MODLIST_SIN_EL_MOD),
    ):
        carpeta = mo2 / "profiles" / perfil
        carpeta.mkdir(parents=True)
        (carpeta / "modlist.txt").write_bytes(contenido.encode("utf-8"))
    mod = mo2 / "mods" / "SkyUI"
    (mod / "interface").mkdir(parents=True)
    (mod / "SkyUI_SE.esp").write_bytes(b"TES4-editado-a-mano")
    (mod / "interface" / "menu.swf").write_bytes(b"\x00\x01")
    (mod / "meta.ini").write_text("[General]\nmodid=12604\n", encoding="utf-8")
    (mo2 / "mods" / "USSEP").mkdir()
    return mo2


@pytest.fixture()
def mo2(raiz: pathlib.Path) -> MO2Controller:
    return MO2Controller(raiz, path_validator=PathValidator(roots=[raiz]))


async def _desinstalar(mo2: MO2Controller, nombre: str) -> ModDesinstalado:
    return await mo2.desinstalar_mod(await mo2.inspeccionar_desinstalacion(nombre))


def _modlist(raiz: pathlib.Path, perfil: str) -> str:
    return (raiz / "profiles" / perfil / "modlist.txt").read_text(encoding="utf-8-sig")


def _foto(carpeta: pathlib.Path) -> dict[str, bytes]:
    return {p.relative_to(carpeta).as_posix(): p.read_bytes() for p in carpeta.rglob("*") if p.is_file()}


def _foto_de_perfiles(raiz: pathlib.Path) -> dict[str, bytes]:
    return _foto(raiz / "profiles")


def _foto_de_perfiles_reescritos(raiz: pathlib.Path) -> dict[str, bytes]:
    """La foto sin el fin de línea de la plataforma: el embudo escribe CRLF en Windows, igual que MO2, y el fixture LF.

    Solo para perfiles que se REESCRIBEN. Que uno no se tocó se prueba con ``_foto_de_perfiles``, byte a byte.
    """
    return {ruta: datos.replace(b"\r\n", b"\n") for ruta, datos in _foto_de_perfiles(raiz).items()}


def _entradas(raiz: pathlib.Path) -> list[pathlib.Path]:
    base = raiz / ".skyclaw" / "papelera" / "mods"
    return sorted(base.iterdir()) if base.is_dir() else []


# ---------------------------------------------------------------------------
# Desinstalar: apartar, no borrar
# ---------------------------------------------------------------------------


async def test_desinstalar_mueve_el_mod_entero_a_la_papelera(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    antes = _foto(raiz / "mods" / "SkyUI")

    resultado = await _desinstalar(mo2, "SkyUI")

    assert not (raiz / "mods" / "SkyUI").exists()
    [entrada] = _entradas(raiz)
    assert resultado.papelera == entrada
    assert _foto(entrada / papelera.NOMBRE_DEL_CONTENIDO) == antes
    assert (raiz / "mods" / "USSEP").is_dir(), "los demás mods no se tocan"


async def test_desinstalar_lo_quita_de_todos_los_perfiles(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    """``mods/`` es de la instancia: quitarlo de un solo perfil dejaba ``+SkyUI`` colgado en los otros."""
    resultado = await _desinstalar(mo2, "SkyUI")

    assert _modlist(raiz, "Default") == MODLIST_DEFAULT.replace("+SkyUI\n", "")
    assert _modlist(raiz, "Otro") == MODLIST_OTRO.replace("-SkyUI\n", "")
    assert sorted(resultado.perfiles) == ["Default", "Otro"]
    assert resultado.perfiles_sin_actualizar == ()


async def test_un_perfil_que_no_tenia_el_mod_queda_byte_identico(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    antes = (raiz / "profiles" / "SinElMod" / "modlist.txt").read_bytes()
    await _desinstalar(mo2, "SkyUI")
    assert (raiz / "profiles" / "SinElMod" / "modlist.txt").read_bytes() == antes


async def test_la_ficha_se_escribe_antes_de_mover_el_mod(
    mo2: MO2Controller, raiz: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un corte justo después del rename deja un mod recuperable: la ficha ya tiene estado y prioridad."""
    real = pathlib.Path.rename
    vistas: list[dict[str, Any]] = []

    def _rename(self: pathlib.Path, destino: pathlib.Path) -> pathlib.Path:
        if self.name == "SkyUI":
            ficha = pathlib.Path(destino).parent / papelera.NOMBRE_DE_LA_FICHA
            vistas.append(json.loads(ficha.read_text(encoding="utf-8")))
        return real(self, destino)

    monkeypatch.setattr(pathlib.Path, "rename", _rename)
    await _desinstalar(mo2, "SkyUI")

    [ficha] = vistas
    assert ficha["mod"] == "SkyUI"
    assert {p["perfil"]: p["linea"] for p in ficha["perfiles"]} == {"Default": "+SkyUI", "Otro": "-SkyUI"}


@pytest.mark.parametrize("pedido", ["skyui", "SKYUI", "SkyUI"])
async def test_el_nombre_no_distingue_mayusculas(mo2: MO2Controller, raiz: pathlib.Path, pedido: str) -> None:
    resultado = await _desinstalar(mo2, pedido)
    assert resultado.nombre == "SkyUI"
    assert not (raiz / "mods" / "SkyUI").exists()
    assert "SkyUI" not in _modlist(raiz, "Default")


async def test_un_mod_que_no_existe_no_toca_nada(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    antes = _foto_de_perfiles(raiz)
    with pytest.raises(PapeleraError, match="No encontré"):
        await _desinstalar(mo2, "Fantasma")
    assert _foto_de_perfiles(raiz) == antes
    assert _entradas(raiz) == []


async def test_si_el_mod_no_se_puede_mover_no_cambia_nada(
    mo2: MO2Controller, raiz: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """En Windows un archivo abierto traba el rename de la carpeta: ni perfiles ni papelera a medias."""
    perfiles, mod = _foto_de_perfiles(raiz), _foto(raiz / "mods" / "SkyUI")
    real = pathlib.Path.rename

    def _rename(self: pathlib.Path, destino: pathlib.Path) -> pathlib.Path:
        if self.name == "SkyUI":
            raise PermissionError(5, "Acceso denegado")
        return real(self, destino)

    monkeypatch.setattr(pathlib.Path, "rename", _rename)

    with pytest.raises(PapeleraError, match="abiertos"):
        await _desinstalar(mo2, "SkyUI")

    assert _foto_de_perfiles(raiz) == perfiles
    assert _foto(raiz / "mods" / "SkyUI") == mod
    assert _entradas(raiz) == []


async def test_un_perfil_que_no_se_pudo_escribir_se_informa(
    mo2: MO2Controller, raiz: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El mod ya está a salvo en la papelera: se dice qué perfil quedó sin actualizar, sin cantar éxito."""
    real = MO2Controller._escribir_modlist

    async def _falla_en_otro(self: MO2Controller, path: pathlib.Path, lines: list[str], **kwargs: Any) -> None:
        if kwargs["perfil"] == "Otro":
            raise PermissionError(13, "solo lectura")
        await real(self, path, lines, **kwargs)

    monkeypatch.setattr(MO2Controller, "_escribir_modlist", _falla_en_otro)

    resultado = await _desinstalar(mo2, "SkyUI")

    assert resultado.perfiles == ("Default",)
    assert resultado.perfiles_sin_actualizar == ("Otro",)
    assert len(_entradas(raiz)) == 1


async def test_un_perfil_ilegible_falla_antes_de_mover(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    (raiz / "profiles" / "Otro" / "modlist.txt").write_bytes(b"+Se\xf1or\n")  # cp1252, no UTF-8
    with pytest.raises(PapeleraError, match="Otro"):
        await _desinstalar(mo2, "SkyUI")
    assert (raiz / "mods" / "SkyUI").is_dir()
    assert _entradas(raiz) == []


async def test_cancelar_a_mitad_no_deja_la_desinstalacion_por_la_mitad(
    mo2: MO2Controller, raiz: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El router corta por tiempo CANCELANDO: lo que empezó a mutar termina antes de soltar el candado."""
    en_escritura, seguir = asyncio.Event(), asyncio.Event()
    real = MO2Controller._escribir_modlist

    async def _lento(self: MO2Controller, path: pathlib.Path, lines: list[str], **kwargs: Any) -> None:
        en_escritura.set()
        await seguir.wait()
        await real(self, path, lines, **kwargs)

    monkeypatch.setattr(MO2Controller, "_escribir_modlist", _lento)
    tarea = asyncio.create_task(_desinstalar(mo2, "SkyUI"))
    await asyncio.wait_for(en_escritura.wait(), timeout=5)
    tarea.cancel()
    await asyncio.sleep(0)
    assert not tarea.done(), "soltó al caller con la mutación en vuelo"
    seguir.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(tarea, timeout=5)

    assert "SkyUI" not in _modlist(raiz, "Default") + _modlist(raiz, "Otro")
    assert len(_entradas(raiz)) == 1


# ---------------------------------------------------------------------------
# Enlaces: nunca se toca un árbol ajeno
# ---------------------------------------------------------------------------


@symlink_guard
async def test_un_mod_que_es_un_enlace_se_rechaza(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    ajeno = raiz / "mods" / "USSEP"
    (ajeno / "importante.esp").write_bytes(b"no-tocar")
    enlace = raiz / "mods" / "ModEnlazado"
    enlace.symlink_to(ajeno, target_is_directory=True)

    with pytest.raises(PathViolationError, match="enlace"):
        await _desinstalar(mo2, "ModEnlazado")

    assert (ajeno / "importante.esp").read_bytes() == b"no-tocar"
    assert enlace.is_symlink()


@junction_guard
async def test_un_mod_que_es_un_junction_se_rechaza(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    ajeno = raiz / "mods" / "USSEP"
    (ajeno / "importante.esp").write_bytes(b"no-tocar")
    enlace = raiz / "mods" / "ModEnlazado"
    if (motivo := crear_junction(enlace, ajeno)) is not None:
        pytest.fail(f"no se pudo crear el junction que este test existe para ejercer: {motivo}")

    with pytest.raises(PathViolationError, match="enlace"):
        await _desinstalar(mo2, "ModEnlazado")

    assert (ajeno / "importante.esp").read_bytes() == b"no-tocar"


@symlink_guard
async def test_una_papelera_redirigida_por_un_enlace_se_rechaza(
    mo2: MO2Controller, raiz: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    afuera = tmp_path / "afuera"
    afuera.mkdir()
    (raiz / ".skyclaw").symlink_to(afuera, target_is_directory=True)

    with pytest.raises(PapeleraError):
        await _desinstalar(mo2, "SkyUI")

    assert (raiz / "mods" / "SkyUI").is_dir()
    assert list(afuera.iterdir()) == []


@pytest.mark.parametrize("nombre", ["../../secreto", "..", "a/b", "legit\nevil"])
async def test_un_nombre_inseguro_se_rechaza(mo2: MO2Controller, nombre: str) -> None:
    with pytest.raises(PathViolationError):
        await _desinstalar(mo2, nombre)
    with pytest.raises(PathViolationError):
        await mo2.restaurar_mod(nombre)


# ---------------------------------------------------------------------------
# Restaurar: el mismo mod, el mismo estado, la misma prioridad
# ---------------------------------------------------------------------------


async def test_deshacer_deja_todo_como_estaba(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    perfiles, mods = _foto_de_perfiles(raiz), _foto(raiz / "mods")

    await _desinstalar(mo2, "SkyUI")
    resultado = await mo2.restaurar_mod("skyui")

    assert _foto(raiz / "mods") == mods
    assert _foto_de_perfiles_reescritos(raiz) == perfiles
    assert resultado.nombre == "SkyUI"
    assert sorted(resultado.perfiles) == ["Default", "Otro"]
    assert _entradas(raiz) == [], "la entrada restaurada sale de la papelera"


async def test_restaurar_respeta_la_prioridad_aunque_falten_vecinos(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    """``SkyUI`` va debajo del vecino de arriba más cercano que siga en el perfil."""
    ruta = raiz / "profiles" / "Default" / "modlist.txt"
    ruta.write_text("# c\n+A\n+B\n+SkyUI\n+C\n", encoding="utf-8")
    await _desinstalar(mo2, "SkyUI")
    ruta.write_text("# c\n+Nuevo\n+A\n+C\n", encoding="utf-8")

    await mo2.restaurar_mod("SkyUI")

    assert _modlist(raiz, "Default") == "# c\n+Nuevo\n+A\n+SkyUI\n+C\n"


async def test_restaurar_el_de_maxima_prioridad_vuelve_arriba_de_todo(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    ruta = raiz / "profiles" / "Default" / "modlist.txt"
    ruta.write_text("# c\n+SkyUI\n+A\n", encoding="utf-8")
    await _desinstalar(mo2, "SkyUI")
    await mo2.restaurar_mod("SkyUI")
    assert _modlist(raiz, "Default") == "# c\n+SkyUI\n+A\n"


async def test_restaurar_no_pisa_un_mod_ya_instalado(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    await _desinstalar(mo2, "SkyUI")
    nuevo = raiz / "mods" / "SkyUI"
    nuevo.mkdir()
    (nuevo / "nuevo.esp").write_bytes(b"version-nueva")

    with pytest.raises(PapeleraError, match="Ya hay"):
        await mo2.restaurar_mod("SkyUI")

    assert _foto(nuevo) == {"nuevo.esp": b"version-nueva"}
    assert len(_entradas(raiz)) == 1


async def test_restaurar_trae_la_ultima_desinstalada(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    await _desinstalar(mo2, "SkyUI")
    segunda = raiz / "mods" / "SkyUI"
    segunda.mkdir()
    (segunda / "v2.esp").write_bytes(b"v2")
    await _desinstalar(mo2, "SkyUI")

    await mo2.restaurar_mod("SkyUI")

    assert _foto(raiz / "mods" / "SkyUI") == {"v2.esp": b"v2"}
    assert len(_entradas(raiz)) == 1, "la versión anterior sigue en la papelera"


async def test_dos_instancias_con_mods_hermanas_no_comparten_la_papelera(tmp_path: pathlib.Path) -> None:
    """``mod_directory`` puede dejar los mods de dos instancias uno al lado del otro: ``Mods/A`` y ``Mods/B``."""
    validador = PathValidator(roots=[tmp_path])
    instancias: dict[str, MO2Controller] = {}
    for nombre in ("A", "B"):
        datos, mod = tmp_path / f"instancia-{nombre}", tmp_path / "Mods" / nombre / "SkyUI"
        (datos / "profiles" / "Default").mkdir(parents=True)
        (datos / "profiles" / "Default" / "modlist.txt").write_text("+SkyUI\n", encoding="utf-8")
        mod.mkdir(parents=True)
        (mod / "de.txt").write_text(nombre, encoding="utf-8")
        instancias[nombre] = MO2Controller(
            install_root=datos, data_root=datos, mods_dir=mod.parent, path_validator=validador
        )
    await _desinstalar(instancias["A"], "SkyUI")
    await _desinstalar(instancias["B"], "SkyUI")

    await instancias["A"].restaurar_mod("SkyUI")

    assert _foto(tmp_path / "Mods" / "A") == {"SkyUI/de.txt": b"A"}
    assert _foto(tmp_path / "Mods" / "B") == {}
    await instancias["B"].restaurar_mod("SkyUI")
    assert _foto(tmp_path / "Mods" / "B") == {"SkyUI/de.txt": b"B"}


async def test_restaurar_algo_que_no_esta_dice_que_hay(mo2: MO2Controller) -> None:
    with pytest.raises(PapeleraError, match="vacía"):
        await mo2.restaurar_mod("SkyUI")
    await _desinstalar(mo2, "SkyUI")
    with pytest.raises(PapeleraError, match="SkyUI"):
        await mo2.restaurar_mod("Otro mod")


async def test_un_perfil_borrado_despues_no_frena_la_restauracion(mo2: MO2Controller, raiz: pathlib.Path) -> None:
    await _desinstalar(mo2, "SkyUI")
    (raiz / "profiles" / "Otro" / "modlist.txt").unlink()
    (raiz / "profiles" / "Otro").rmdir()

    resultado = await mo2.restaurar_mod("SkyUI")

    assert resultado.perfiles == ("Default",)
    assert resultado.perfiles_sin_actualizar == ("Otro",)
    assert not (raiz / "profiles" / "Otro").exists()
    assert (resultado.se_puede_completar, _entradas(raiz)) == (False, []), "sin el perfil no hay nada que completar"


@pytest.mark.parametrize("sin_zona", [False, True], ids=["no-es-json", "fecha-sin-zona"])
async def test_una_ficha_rota_no_tapa_a_las_demas_ni_se_borra(
    mo2: MO2Controller, raiz: pathlib.Path, sin_zona: bool
) -> None:
    """Una fecha sin zona no se puede ordenar contra las demás: rompía la lista entera."""
    await _desinstalar(mo2, "SkyUI")
    [sana] = _entradas(raiz)
    datos = json.loads((sana / papelera.NOMBRE_DE_LA_FICHA).read_text(encoding="utf-8"))
    rota = raiz / ".skyclaw" / "papelera" / "mods" / "99999999-rota"
    (rota / papelera.NOMBRE_DEL_CONTENIDO).mkdir(parents=True)
    texto = json.dumps({**datos, "desinstalado_en": "2026-12-24T12:00:00"}) if sin_zona else "{no es json"
    (rota / papelera.NOMBRE_DE_LA_FICHA).write_text(texto, encoding="utf-8")

    await mo2.restaurar_mod("SkyUI")

    assert (raiz / "mods" / "SkyUI" / "SkyUI_SE.esp").exists()
    assert rota.is_dir()


@pytest.mark.parametrize("nombre", ["../../fuera", "..", "a\\b"])
async def test_una_ficha_adulterada_no_escribe_fuera_de_mods(
    mo2: MO2Controller, raiz: pathlib.Path, nombre: str
) -> None:
    await _desinstalar(mo2, "SkyUI")
    [entrada] = _entradas(raiz)
    ruta = entrada / papelera.NOMBRE_DE_LA_FICHA
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    ruta.write_text(json.dumps({**datos, "mod": nombre}), encoding="utf-8")

    with pytest.raises(PapeleraError):
        await mo2.restaurar_mod("SkyUI")

    assert (entrada / papelera.NOMBRE_DEL_CONTENIDO).is_dir()


# ---------------------------------------------------------------------------
# MO2 y Skyrim abiertos
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("juego", ["SkyrimSE.exe", "skse64_loader.exe"])
async def test_con_el_juego_abierto_no_se_desinstala_ni_se_restaura(
    mo2: MO2Controller, raiz: pathlib.Path, procesos: list[str], juego: str
) -> None:
    procesos.append(juego)
    with pytest.raises(PapeleraError, match="Skyrim"):
        await _desinstalar(mo2, "SkyUI")
    assert (raiz / "mods" / "SkyUI").is_dir()

    procesos.remove(juego)
    await _desinstalar(mo2, "SkyUI")
    procesos.append(juego)
    with pytest.raises(PapeleraError, match="Skyrim"):
        await mo2.restaurar_mod("SkyUI")
    assert len(_entradas(raiz)) == 1


async def test_con_mo2_abierto_se_desinstala_pero_no_se_restaura(
    mo2: MO2Controller, raiz: pathlib.Path, procesos: list[str]
) -> None:
    """Asimetría a propósito: MO2 abierto reescribe ``modlist.txt`` con lo que tiene en memoria.

    Al desinstalar eso converge solo (MO2 suelta el mod que ya no está al actualizar); al restaurar
    pisaría la posición y el estado que se acaban de devolver.
    """
    procesos.append("ModOrganizer.exe")
    resultado = await _desinstalar(mo2, "SkyUI")
    assert resultado.mo2_abierto is True

    with pytest.raises(PapeleraError, match="Mod Organizer"):
        await mo2.restaurar_mod("SkyUI")
    assert len(_entradas(raiz)) == 1

    procesos.remove("ModOrganizer.exe")
    await mo2.restaurar_mod("SkyUI")


async def test_si_no_se_puede_saber_que_hay_abierto_no_se_toca_nada(
    mo2: MO2Controller, raiz: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _roto() -> tuple[str, ...]:
        raise OSError("sin acceso")

    monkeypatch.setattr(grass_publicacion, "listar_procesos", _roto)
    with pytest.raises(PapeleraError):
        await _desinstalar(mo2, "SkyUI")
    assert (raiz / "mods" / "SkyUI").is_dir()


# ---------------------------------------------------------------------------
# La política de pasto sigue mandando sobre el modlist
# ---------------------------------------------------------------------------


def _poner_gch(raiz: pathlib.Path) -> None:
    dll = raiz / "mods" / "SkyUI" / "SKSE" / "Plugins" / "GrassCacheHelperNG.dll"
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b"MZ")


async def test_restaurar_grass_cache_helper_sin_cache_vuelve_deshabilitado(
    mo2: MO2Controller, raiz: pathlib.Path
) -> None:
    """El embudo no deja habilitar GCH sin caché (Skyrim sin pasto): vuelve apagado y se avisa."""
    _poner_gch(raiz)
    await _desinstalar(mo2, "SkyUI")

    resultado = await mo2.restaurar_mod("SkyUI")

    assert _modlist(raiz, "Default") == MODLIST_DEFAULT.replace("+SkyUI", "-SkyUI")
    assert resultado.perfiles_deshabilitado == ("Default",)


@pytest.fixture()
def default_no_se_deja_escribir(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Los perfiles de la lista fallan al escribirse, como un ``modlist.txt`` de solo lectura."""
    real = MO2Controller._escribir_modlist
    trabados = ["Default"]

    async def _escribir(self: MO2Controller, path: pathlib.Path, lines: list[str], **kwargs: Any) -> None:
        if kwargs["perfil"] in trabados:
            raise PermissionError(13, "solo lectura")
        await real(self, path, lines, **kwargs)

    monkeypatch.setattr(MO2Controller, "_escribir_modlist", _escribir)
    return trabados


async def test_restaurar_apaga_grass_cache_helper_en_un_perfil_que_lo_seguia_nombrando(
    mo2: MO2Controller, raiz: pathlib.Path, default_no_se_deja_escribir: list[str]
) -> None:
    """Con la carpeta ausente, ``+SkyUI`` no hacía nada: devolverla lo enciende sin que nadie escriba el perfil.

    También en un perfil que la ficha no anotó: lo que lo enciende es la carpeta, no la ficha.
    """
    _poner_gch(raiz)
    default_no_se_deja_escribir.append("Otro")
    assert (await _desinstalar(mo2, "SkyUI")).perfiles_sin_actualizar == ("Default", "Otro")
    default_no_se_deja_escribir.clear()
    (raiz / "profiles" / "SinElMod" / "modlist.txt").write_text("+USSEP\n+skyui\n", encoding="utf-8")

    resultado = await mo2.restaurar_mod("SkyUI")

    assert _foto_de_perfiles_reescritos(raiz) == {
        "Default/modlist.txt": MODLIST_DEFAULT.replace("+SkyUI", "-SkyUI").encode(),
        "Otro/modlist.txt": MODLIST_OTRO.encode(),
        "SinElMod/modlist.txt": b"+USSEP\n-skyui\n",
    }
    assert resultado.perfiles_deshabilitado == ("Default", "SinElMod"), "en 'Otro' ya estaba apagado"
    assert resultado.perfiles_sin_actualizar == ()


async def test_si_no_puede_apagar_grass_cache_helper_no_devuelve_la_carpeta(
    mo2: MO2Controller, raiz: pathlib.Path, default_no_se_deja_escribir: list[str]
) -> None:
    _poner_gch(raiz)
    await _desinstalar(mo2, "SkyUI")

    with pytest.raises(PapeleraError, match="'Default'"):
        await mo2.restaurar_mod("SkyUI")

    assert not (raiz / "mods" / "SkyUI").exists()
    assert len(_entradas(raiz)) == 1, "el mod sigue en la papelera"


async def test_un_perfil_que_no_se_puede_inspeccionar_frena_la_restauracion(
    mo2: MO2Controller, raiz: pathlib.Path, default_no_se_deja_escribir: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Desde Python 3.14 ``is_file``/``is_dir`` dicen ``False`` ante cualquier error: «no pude mirar» no es «no está»."""
    _poner_gch(raiz)
    await _desinstalar(mo2, "SkyUI")
    default_no_se_deja_escribir.clear()
    sin_acceso, stat_real = raiz / "profiles" / "Default" / "modlist.txt", pathlib.Path.stat

    def _stat(self: pathlib.Path, **kwargs: Any) -> Any:
        if self == sin_acceso:
            raise PermissionError(13, "Acceso denegado")
        return stat_real(self, **kwargs)

    def _como_en_3_14(metodo: Callable[[pathlib.Path], bool]) -> Callable[[pathlib.Path], bool]:
        def _probar(self: pathlib.Path) -> bool:
            try:
                return metodo(self)
            except OSError:
                return False

        return _probar

    monkeypatch.setattr(pathlib.Path, "is_file", _como_en_3_14(pathlib.Path.is_file))
    monkeypatch.setattr(pathlib.Path, "is_dir", _como_en_3_14(pathlib.Path.is_dir))
    monkeypatch.setattr(pathlib.Path, "stat", _stat)

    with pytest.raises(PapeleraError, match="'Default'"):
        await mo2.restaurar_mod("SkyUI")

    assert not (raiz / "mods" / "SkyUI").exists(), "con la carpeta de vuelta, '+SkyUI' prende GCH sin caché"
    assert len(_entradas(raiz)) == 1


async def test_si_falla_devolver_la_carpeta_se_sigue_avisando_donde_quedo_apagado(
    mo2: MO2Controller, raiz: pathlib.Path, default_no_se_deja_escribir: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """El primer intento ya lo apagó: sin este aviso, el segundo decía que todo volvió como estaba."""
    _poner_gch(raiz)
    await _desinstalar(mo2, "SkyUI")
    default_no_se_deja_escribir.clear()
    (raiz / "profiles" / "SinElMod" / "modlist.txt").write_text("+SkyUI\n", encoding="utf-8")
    real, trabada = pathlib.Path.rename, [True]

    def _rename(self: pathlib.Path, destino: pathlib.Path) -> pathlib.Path:
        if trabada and self.name == papelera.NOMBRE_DEL_CONTENIDO:
            raise PermissionError(5, "Acceso denegado")
        return real(self, destino)

    monkeypatch.setattr(pathlib.Path, "rename", _rename)
    with pytest.raises(PapeleraError, match="deshabilitado en: Default, SinElMod"):
        await mo2.restaurar_mod("SkyUI")
    trabada.clear()

    resultado = await mo2.restaurar_mod("SkyUI")

    assert _modlist(raiz, "Default") == MODLIST_DEFAULT.replace("+SkyUI", "-SkyUI")
    assert resultado.perfiles_deshabilitado == ("Default",)


async def test_completar_una_restauracion_sigue_avisando_donde_quedo_apagado(
    mo2: MO2Controller, raiz: pathlib.Path, default_no_se_deja_escribir: list[str]
) -> None:
    _poner_gch(raiz)
    await _desinstalar(mo2, "SkyUI")
    default_no_se_deja_escribir[:] = ["Otro"]
    primera = await mo2.restaurar_mod("SkyUI")
    assert (primera.perfiles_deshabilitado, primera.perfiles_sin_actualizar) == (("Default",), ("Otro",))
    default_no_se_deja_escribir.clear()

    segunda = await mo2.restaurar_mod("SkyUI")

    assert (segunda.perfiles_deshabilitado, segunda.perfiles_sin_actualizar) == (("Default",), ())


async def test_un_mod_comun_que_el_operador_apago_a_mano_no_se_avisa(
    mo2: MO2Controller, raiz: pathlib.Path, default_no_se_deja_escribir: list[str]
) -> None:
    """El aviso habla de la caché de pasto: para un mod común sería falso."""
    await _desinstalar(mo2, "SkyUI")
    default_no_se_deja_escribir.clear()
    (raiz / "profiles" / "Default" / "modlist.txt").write_text("-SkyUI\n", encoding="utf-8")

    resultado = await mo2.restaurar_mod("SkyUI")

    assert _modlist(raiz, "Default") == "-SkyUI\n"
    assert resultado.perfiles_deshabilitado == ()


async def test_restaurar_respeta_un_mod_comun_que_el_perfil_seguia_nombrando(
    mo2: MO2Controller, raiz: pathlib.Path, default_no_se_deja_escribir: list[str]
) -> None:
    await _desinstalar(mo2, "SkyUI")

    resultado = await mo2.restaurar_mod("SkyUI")

    assert _modlist(raiz, "Default") == MODLIST_DEFAULT
    assert resultado.perfiles == ("Default", "Otro")
    assert resultado.perfiles_deshabilitado == ()


async def test_un_rechazo_de_la_politica_llega_antes_de_mover(
    mo2: MO2Controller, raiz: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si quitar el mod dejaría al juego sin pasto, se rechaza sin haber movido la carpeta."""
    from sky_claw.local.mo2 import vfs

    def _rechaza(**kwargs: Any) -> None:
        raise GrassCacheHelperSinCacheError("Deshabilitá Grass Cache Helper NG primero", nombre="GCH")

    monkeypatch.setattr(vfs, "exigir_transicion_permitida", _rechaza)
    antes = _foto_de_perfiles(raiz)

    with pytest.raises(GrassCacheHelperSinCacheError):
        await _desinstalar(mo2, "SkyUI")

    assert (raiz / "mods" / "SkyUI").is_dir()
    assert _foto_de_perfiles(raiz) == antes
    assert _entradas(raiz) == []


# ---------------------------------------------------------------------------
# Las tools del agente
# ---------------------------------------------------------------------------


class _Guard:
    def __init__(self, decision: Decision = Decision.APPROVED) -> None:
        self.decision = decision
        self.pedidos: list[dict[str, Any]] = []
        self.mientras_espera: Callable[[], object] = lambda: None

    async def request_approval(self, **kwargs: Any) -> Decision:
        self.pedidos.append(kwargs)
        self.mientras_espera()
        return self.decision


@pytest.fixture()
def candados(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Registra los recursos del candado de ``mods/`` que toma cada tool."""
    from sky_claw.local import tools_installer

    tomados: list[str] = []

    @contextlib.asynccontextmanager
    async def _falso(lock_manager: Any, resource_id: str, ttl: float = 0.0) -> AsyncIterator[None]:
        tomados.append(resource_id)
        yield

    monkeypatch.setattr(tools_installer, "bajo_lock_de_instalacion", _falso)
    return tomados


def _registry(mo2: MO2Controller, hitl: Any, **kwargs: Any) -> AsyncToolRegistry:
    kwargs.setdefault("lock_manager", MagicMock())
    return AsyncToolRegistry(registry=MagicMock(), mo2=mo2, sync_engine=MagicMock(), hitl=hitl, **kwargs)


async def test_la_tool_pide_permiso_diciendo_que_se_pierde_y_que_se_puede_deshacer(
    mo2: MO2Controller, raiz: pathlib.Path, candados: list[str]
) -> None:
    from sky_claw.local.tools_installer import install_lock_resource_id

    guard = _Guard()
    crudo = await _registry(mo2, guard).execute("uninstall_mod", {"mod_name": "skyui"})

    [pedido] = guard.pedidos
    assert "SkyUI" in pedido["reason"], "se nombra el mod real, no lo que escribió el modelo"
    for dato in ("Default", "SkyUI_SE.esp", "papelera", "partida"):
        assert dato in pedido["detail"]
    resultado = json.loads(crudo)
    assert resultado["success"] is True
    assert resultado["message"] == ""
    assert resultado["status"] == "uninstalled"
    assert sorted(resultado["perfiles"]) == ["Default", "Otro"]
    assert "restore_mod" in resultado["como_deshacer"]
    # El mismo recurso que las instalaciones sobre mods/: el candado solo protege si TODOS participan.
    assert candados == [install_lock_resource_id(raiz / "mods")]


@pytest.mark.parametrize("decision", [Decision.DENIED, Decision.TIMEOUT])
async def test_sin_aprobacion_el_mod_sigue_donde_estaba(
    mo2: MO2Controller, raiz: pathlib.Path, candados: list[str], decision: Decision
) -> None:
    perfiles, mods = _foto_de_perfiles(raiz), _foto(raiz / "mods")
    resultado = json.loads(await _registry(mo2, _Guard(decision)).execute("uninstall_mod", {"mod_name": "SkyUI"}))
    assert resultado["success"] is False
    assert resultado["status"] == "denied"
    assert (_foto_de_perfiles(raiz), _foto(raiz / "mods")) == (perfiles, mods)
    assert candados == []


def _reinstalar(raiz: pathlib.Path) -> None:
    """Los mismos archivos en otra carpeta: así publica una instalación (arma aparte y renombra)."""
    mod = raiz / "mods" / "SkyUI"
    shutil.copytree(mod, raiz / "nueva")
    mod.rename(raiz / "vieja")
    (raiz / "nueva").rename(mod)


@pytest.mark.parametrize(
    "cambio",
    [
        _reinstalar,
        lambda raiz: (raiz / "mods" / "SkyUI" / "Extra.esl").write_bytes(b"TES4"),
        lambda raiz: (raiz / "mods" / "SkyUI" / "SkyUI_SE.esp").write_bytes(b"TES4-otro-contenido-en-el-mismo-archivo"),
        lambda raiz: (raiz / "profiles" / "SinElMod" / "modlist.txt").write_text("+SkyUI\n", encoding="utf-8"),
        lambda raiz: (raiz / "profiles" / "Otro" / "modlist.txt").write_text("+SkyUI\n", encoding="utf-8"),
    ],
    ids=["reinstalado", "otro-plugin", "plugin-reescrito", "otro-perfil", "se-activo"],
)
async def test_solo_se_desinstala_lo_que_el_operador_aprobo(
    mo2: MO2Controller, raiz: pathlib.Path, candados: list[str], cambio: Callable[[pathlib.Path], object]
) -> None:
    """El candado se toma después de aprobar: en la espera el mod puede pasar a ser otro."""
    guard = _Guard()
    guard.mientras_espera = lambda: cambio(raiz)

    resultado = json.loads(await _registry(mo2, guard).execute("uninstall_mod", {"mod_name": "SkyUI"}))

    assert resultado["success"] is False
    assert "volvé a pedirlo" in resultado["message"]
    assert (raiz / "mods" / "SkyUI").is_dir()
    assert _entradas(raiz) == []


async def test_abrir_mo2_mientras_se_aprueba_no_frena_la_desinstalacion(
    mo2: MO2Controller, candados: list[str], procesos: list[str]
) -> None:
    guard = _Guard()
    guard.mientras_espera = lambda: procesos.append("ModOrganizer.exe")

    resultado = json.loads(await _registry(mo2, guard).execute("uninstall_mod", {"mod_name": "SkyUI"}))

    assert resultado["success"] is True
    assert any("F5" in aviso for aviso in resultado["avisos"])


async def test_una_restauracion_incompleta_se_termina_pidiendola_de_nuevo(
    mo2: MO2Controller, raiz: pathlib.Path, candados: list[str], default_no_se_deja_escribir: list[str]
) -> None:
    """La ficha es lo único que sabe el estado y la prioridad: no se tira hasta usarla en cada perfil."""
    default_no_se_deja_escribir.clear()
    registry, antes = _registry(mo2, _Guard()), _foto_de_perfiles(raiz)
    await registry.execute("uninstall_mod", {"mod_name": "SkyUI"})
    default_no_se_deja_escribir.append("Default")

    primera = json.loads(await registry.execute("restore_mod", {"mod_name": "SkyUI"}))
    assert (primera["success"], primera["status"]) == (False, "restored_partial")
    assert primera["perfiles_sin_actualizar"] == ["Default"]
    assert "volvé a pedir" in primera["message"]
    assert (raiz / "mods" / "SkyUI").is_dir()

    default_no_se_deja_escribir.clear()
    segunda = json.loads(await registry.execute("restore_mod", {"mod_name": "SkyUI"}))
    assert (segunda["success"], segunda["message"]) == (True, "")
    assert _foto_de_perfiles_reescritos(raiz) == antes
    assert _entradas(raiz) == []


async def test_una_ficha_pendiente_de_un_mod_que_ya_no_esta_no_se_ofrece(
    mo2: MO2Controller, raiz: pathlib.Path, default_no_se_deja_escribir: list[str]
) -> None:
    default_no_se_deja_escribir.clear()
    await _desinstalar(mo2, "SkyUI")
    default_no_se_deja_escribir.append("Default")
    (raiz / "profiles" / "Otro" / "modlist.txt").unlink()
    resultado = await mo2.restaurar_mod("SkyUI")
    assert resultado.perfiles_sin_actualizar == ("Default", "Otro")
    assert resultado.se_puede_completar, "alcanza con uno: que 'Otro' ya no exista no tira lo de 'Default'"
    (raiz / "mods" / "SkyUI").rename(raiz / "borrado-a-mano")

    with pytest.raises(PapeleraError, match="vacía"):
        await mo2.restaurar_mod("SkyUI")

    assert not (raiz / "mods" / "SkyUI").exists()


async def test_restaurar_por_la_tool_no_pide_permiso_y_toma_el_candado(
    mo2: MO2Controller, raiz: pathlib.Path, candados: list[str]
) -> None:
    """Restaurar no pisa ni borra nada: devuelve lo que el operador ya tenía."""
    guard = _Guard()
    registry = _registry(mo2, guard)
    await registry.execute("uninstall_mod", {"mod_name": "SkyUI"})
    guard.pedidos.clear()
    candados.clear()

    resultado = json.loads(await registry.execute("restore_mod", {"mod_name": "SkyUI"}))

    assert resultado["success"] is True
    assert resultado["message"] == ""
    assert resultado["status"] == "restored"
    assert guard.pedidos == []
    assert len(candados) == 1
    assert (raiz / "mods" / "SkyUI").is_dir()


@pytest.mark.parametrize("tool", ["uninstall_mod", "restore_mod"])
async def test_sin_candado_no_se_toca_nada(mo2: MO2Controller, raiz: pathlib.Path, tool: str) -> None:
    if tool == "restore_mod":
        await _desinstalar(mo2, "SkyUI")
    antes = _foto(raiz)
    guard = _Guard()

    resultado = json.loads(await _registry(mo2, guard, lock_manager=None).execute(tool, {"mod_name": "SkyUI"}))

    assert resultado == {"success": False, "message": f"No se cambió nada. {SIN_CANDADO}"}
    assert guard.pedidos == []
    assert _foto(raiz) == antes


async def test_con_el_candado_y_el_guard_reales(mo2: MO2Controller, raiz: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """Sin dobles del cableado: otra instalación en curso frena la desinstalación, y al terminar corre."""
    from sky_claw.local.tools_installer import install_lock_resource_id

    guard: HITLGuard

    async def _aprobar(req: Any) -> None:
        asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(guard.respond(req.request_id, True)))

    guard = HITLGuard(notify_fn=_aprobar, timeout=5)
    candado = DistributedLockManager(
        tmp_path / "locks.db", default_ttl=30.0, max_retries=1, backoff_base=0.01, backoff_max=0.02
    )
    await candado.initialize()
    try:
        registry = _registry(mo2, guard, lock_manager=candado)
        recurso = install_lock_resource_id(raiz / "mods")
        ajeno = await candado.acquire_lock(recurso, "otra-instalacion")
        ocupado = json.loads(await registry.execute("uninstall_mod", {"mod_name": "SkyUI"}))
        assert ocupado["success"] is False
        assert ocupado["message"] == f"No se cambió nada. {MODS_OCUPADOS}"
        assert (raiz / "mods" / "SkyUI").is_dir()
        assert _entradas(raiz) == []

        await candado.release_lock(recurso, "otra-instalacion", acquired_at=ajeno.acquired_at)
        libre = json.loads(await registry.execute("uninstall_mod", {"mod_name": "SkyUI"}))
        assert libre["success"] is True, libre
        assert not (raiz / "mods" / "SkyUI").exists()
        vuelta = json.loads(await registry.execute("restore_mod", {"mod_name": "SkyUI"}))
        assert vuelta["success"] is True, vuelta
        assert _modlist(raiz, "Default") == MODLIST_DEFAULT
    finally:
        await candado.close()


async def test_un_perfil_sin_actualizar_no_se_canta_como_exito(
    mo2: MO2Controller, candados: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _falla(self: MO2Controller, *args: Any, **kwargs: Any) -> None:
        raise PermissionError(13, "solo lectura")

    monkeypatch.setattr(MO2Controller, "_escribir_modlist", _falla)
    resultado = json.loads(await _registry(mo2, _Guard()).execute("uninstall_mod", {"mod_name": "SkyUI"}))

    assert resultado["success"] is False
    assert resultado["status"] == "uninstalled_partial"
    assert "papelera" in resultado["message"]
    assert sorted(resultado["perfiles_sin_actualizar"]) == ["Default", "Otro"]


async def test_con_mo2_abierto_la_tool_avisa_que_hay_que_actualizar(
    mo2: MO2Controller, candados: list[str], procesos: list[str]
) -> None:
    procesos.append("ModOrganizer.exe")
    resultado = json.loads(await _registry(mo2, _Guard()).execute("uninstall_mod", {"mod_name": "SkyUI"}))
    assert resultado["success"] is True
    assert any("F5" in aviso for aviso in resultado["avisos"])


# ---------------------------------------------------------------------------
# Anclas
# ---------------------------------------------------------------------------


def test_no_existe_un_borrado_definitivo_de_mods() -> None:
    """La primitiva que borraba ``mods/<X>`` no existe: nadie puede volver a cablearla sin reescribirla."""
    assert not hasattr(MO2Controller, "delete_mod_files")
    nombran = {
        ruta.relative_to(_RAIZ).as_posix()
        for ruta in _PAQUETE.rglob("*.py")
        if any(
            isinstance(nodo, ast.Attribute) and nodo.attr == "delete_mod_files"
            for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8")))
        )
    }
    assert nombran == set()


def test_quien_desinstala_esta_enumerado() -> None:
    """Igualdad literal: una superficie nueva que desinstale rompe el ancla hasta sumar su aprobación."""
    llamadores = {
        (ruta.relative_to(_RAIZ).as_posix(), funcion.name)
        for ruta in _PAQUETE.rglob("*.py")
        for funcion in ast.walk(ast.parse(ruta.read_text(encoding="utf-8")))
        if isinstance(funcion, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "desinstalar_mod"
            for n in ast.walk(funcion)
        )
    }
    assert llamadores == {("sky_claw/app/agent/tools/system_tools.py", "uninstall_mod")}


def test_la_papelera_no_borra_arboles() -> None:
    """``papelera.py`` solo quita su ficha y una carpeta VACÍA: ningún borrado recursivo ni ``replace``."""
    arbol = ast.parse((_PAQUETE / "local" / "mo2" / "papelera.py").read_text(encoding="utf-8"))
    usados = {n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)} | {
        n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)
    }
    assert usados & {"rmtree", "rmtree_link_aware", "_rmtree_force", "removedirs", "replace"} == set()
