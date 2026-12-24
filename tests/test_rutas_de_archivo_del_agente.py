"""P19 del rig MVP (10/12/2026): las herramientas del agente que reciben un archivo de mod
no pueden tener una lista de carpetas permitidas distinta de la del instalador.

Antes, el schema de la herramienta aceptaba solo ``<unidad>\\Modding`` y ``~\\Modding`` y el
instalador (``PathValidator`` de ``AppContext``) aceptaba solo las raíces de la instancia MO2,
el juego y el estado de Sky-Claw. Las dos listas no se tocaban: ningún archivo pasaba las dos y
no se podía instalar nada desde Sky-Claw.

La propiedad: *la única frontera de rutas de archivo es el ``PathValidator`` del instalador*.
El schema solo valida la forma (ruta absoluta, sin caracteres de control); la pertenencia al
sandbox la decide el instalador, con las raíces reales de la sesión.
"""

from __future__ import annotations

import inspect
import json
import pathlib
from types import SimpleNamespace

import pydantic
import pytest

from sky_claw.app.agent.tools import schemas
from sky_claw.app.agent.tools.system_tools import (
    install_mod_from_archive,
    preview_mod_installer,
    resolve_fomod,
)
from sky_claw.app.security.hitl import Decision
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.fomod.installer import FomodInstaller
from tests._candado_libre import GestorQueConcede


def _modelos_con_archive_path() -> dict[str, type[pydantic.BaseModel]]:
    return {
        nombre: obj
        for nombre, obj in vars(schemas).items()
        if inspect.isclass(obj)
        and issubclass(obj, pydantic.BaseModel)
        and obj is not pydantic.BaseModel
        and "archive_path" in obj.model_fields
    }


#: Herramientas cuyo ``archive_path`` llega al instalador. Agregar otra rompe este ancla hasta
#: que se verifica que también pasa por el ``PathValidator`` del instalador (test de abajo).
MODELOS_ESPERADOS = {"PreviewInstallerParams", "InstallFromArchiveParams", "ResolveFomodParams"}


def test_la_familia_de_modelos_con_archive_path_esta_congelada() -> None:
    assert set(_modelos_con_archive_path()) == MODELOS_ESPERADOS


def test_no_queda_una_lista_fija_de_carpetas_en_el_schema() -> None:
    assert not hasattr(schemas, "ALLOWED_SANDBOX_DIRS")


@pytest.mark.parametrize("nombre", sorted(MODELOS_ESPERADOS))
def test_el_schema_acepta_un_archivo_dentro_de_la_instancia_mo2(nombre: str, tmp_path: pathlib.Path) -> None:
    # La carpeta de descargas del MO2 de la sesión: fuera de `<unidad>\Modding` y de `~\Modding`.
    archivo = tmp_path / "mo2-portable" / "downloads" / "Star Tower Shield 202000 1.3.7z"
    modelo = _modelos_con_archive_path()[nombre]
    assert modelo(archive_path=str(archivo)).archive_path == str(archivo)


@pytest.mark.parametrize("nombre", sorted(MODELOS_ESPERADOS))
@pytest.mark.parametrize("ruta", ["mod.7z", "..\\..\\mod.7z", "C:\\mods\\a\x00b.7z", "C:\\mods\\a\nb.7z"])
def test_el_schema_rechaza_rutas_relativas_o_con_control(nombre: str, ruta: str) -> None:
    with pytest.raises(pydantic.ValidationError):
        _modelos_con_archive_path()[nombre](archive_path=ruta)


class _HitlQueAnota:
    def __init__(self) -> None:
        self.pedidos = 0

    async def request_approval(self, **_kwargs: object) -> Decision:
        self.pedidos += 1
        return Decision.APPROVED


async def test_no_se_pide_aprobar_una_instalacion_que_el_instalador_rechaza(tmp_path: pathlib.Path) -> None:
    # Review Codex #1150: sin la lista fija, la frontera tiene que correr ANTES del HITL.
    raiz = tmp_path / "mo2"
    (raiz / "mods").mkdir(parents=True)
    hitl = _HitlQueAnota()
    salida = json.loads(
        await install_mod_from_archive(
            SimpleNamespace(mods_dir=raiz / "mods"),
            _instalador(raiz),
            hitl,
            str(tmp_path / "otra" / "mod.zip"),
            profile="Default",
            lock_manager=GestorQueConcede(),
        )
    )
    assert salida["success"] is False
    assert "outside all sandbox roots" in salida["message"]
    assert hitl.pedidos == 0


async def test_se_aprueba_e_instala_la_ruta_canonica(tmp_path: pathlib.Path) -> None:
    # Review CodeRabbit #1150: la ruta validada (resuelta) es la que llega al HITL y al instalador.
    raiz = tmp_path / "mo2"
    (raiz / "mods").mkdir(parents=True)
    vistos: dict[str, object] = {}

    class _Hitl:
        async def request_approval(self, **kwargs: object) -> Decision:
            vistos["reason"] = kwargs["reason"]
            return Decision.APPROVED

    class _Instalador(FomodInstaller):
        async def install(self, *, archive_path: pathlib.Path, **_kw: object):  # type: ignore[override]
            vistos["install"] = archive_path
            raise RuntimeError("corte del test")

    alias = raiz / "downloads" / "alias.zip"
    canonica = raiz / "downloads" / "real.zip"

    class _ResuelveAlias(PathValidator):
        # Como un enlace simbólico: validar devuelve el destino real (sin privilegio de symlink en el test).
        def validate(self, path: object) -> pathlib.Path:  # type: ignore[override]
            p = pathlib.Path(str(path))
            return super().validate(canonica if p == alias else p)

    await install_mod_from_archive(
        SimpleNamespace(mods_dir=raiz / "mods"),
        _Instalador(_ResuelveAlias(roots=[raiz])),
        _Hitl(),
        str(alias),
        profile="Default",
        lock_manager=GestorQueConcede(),
    )
    assert "real.zip" in str(vistos["reason"])
    assert pathlib.Path(str(vistos["install"])).name == "real.zip"


class _HitlAprueba:
    async def request_approval(self, **_kwargs: object) -> Decision:
        return Decision.APPROVED


def _instalador(raiz: pathlib.Path) -> FomodInstaller:
    return FomodInstaller(PathValidator(roots=[raiz]))


async def _llamar(herramienta: str, instalador: FomodInstaller, archivo: pathlib.Path, mods: pathlib.Path) -> dict:
    if herramienta == "preview_mod_installer":
        salida = await preview_mod_installer(instalador, str(archivo))
    elif herramienta == "install_mod_from_archive":
        salida = await install_mod_from_archive(
            SimpleNamespace(mods_dir=mods),
            instalador,
            _HitlAprueba(),
            str(archivo),
            profile="Default",
            lock_manager=GestorQueConcede(),
        )
    else:
        salida = await resolve_fomod(instalador, str(archivo))
    return json.loads(salida)


@pytest.mark.parametrize("herramienta", ["preview_mod_installer", "install_mod_from_archive", "resolve_fomod"])
async def test_cada_herramienta_rechaza_un_archivo_fuera_del_sandbox_del_instalador(
    herramienta: str, tmp_path: pathlib.Path
) -> None:
    # Sin la lista fija, la frontera tiene que seguir existiendo: la pone el instalador.
    raiz = tmp_path / "mo2"
    (raiz / "mods").mkdir(parents=True)
    afuera = tmp_path / "otra" / "mod.zip"
    afuera.parent.mkdir()
    afuera.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

    resultado = await _llamar(herramienta, _instalador(raiz), afuera, raiz / "mods")

    assert resultado["success"] is False
    assert "outside all sandbox roots" in resultado["message"]
