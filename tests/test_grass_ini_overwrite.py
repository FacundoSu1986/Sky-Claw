"""El INI que la DLL crea en ``overwrite`` pasa a su mod sin cambiar lo que ve el juego (PR-M de Grass Cache).

La propiedad que se prueba en cada caso: el contenido EFECTIVO del INI es el mismo antes y después. La mide
``ganador_del_overlay``, la misma primitiva que usa el resto del pipeline, no una comparación hecha a mano.
"""

from __future__ import annotations

import pathlib

import pytest

from sky_claw.local.mo2.grass_overlay import ganador_del_overlay
from sky_claw.local.tools import grass_ini_overwrite as gio
from sky_claw.local.tools.grass_ini import GRASSCONTROL_REL, GrassIniError
from sky_claw.local.tools.seasons_ini import SEASONS_INI_REL
from tests._symlink_guard import crear_junction, junction_guard

NGIO = "No Grass In Objects"
SEASONS = "Seasons of Skyrim"
DEL_USUARIO = b"[GrassConfig]\r\nOverwrite-min-grass-size = 50\r\n"


class Instancia:
    def __init__(self, raiz: pathlib.Path) -> None:
        self.mods = raiz / "mods"
        self.overwrite = raiz / "overwrite"
        self.modlist = raiz / "profiles" / "P" / "modlist.txt"
        for carpeta in (self.mods, self.overwrite, self.modlist.parent):
            carpeta.mkdir(parents=True)
        self.archivo(self.mods / NGIO, "NGIO-NG.dll", b"MZ")
        self.archivo(self.mods / SEASONS, "po3_SeasonsOfSkyrim.dll", b"MZ")
        self.perfil(NGIO, SEASONS)

    @staticmethod
    def archivo(base: pathlib.Path, nombre: str, datos: bytes) -> pathlib.Path:
        ruta = base / "SKSE" / "Plugins" / nombre
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_bytes(datos)
        return ruta

    def perfil(self, *mods: str) -> None:
        """``mods`` de menor a mayor prioridad (el ``modlist.txt`` los lista al revés)."""
        self.modlist.write_text("".join(f"+{m}\n" for m in reversed(mods)), encoding="utf-8")

    def buscar(self, rel: pathlib.PurePosixPath = GRASSCONTROL_REL) -> gio.IniEnOverwrite | None:
        return gio.buscar_ini_en_overwrite(rel, modlist_txt=self.modlist, mods_dir=self.mods, overwrite=self.overwrite)

    def asentar(self, rel: pathlib.PurePosixPath = GRASSCONTROL_REL) -> str:
        ini = self.buscar(rel)
        assert ini is not None
        return gio.asentar_ini(ini, mods_dir=self.mods, overwrite=self.overwrite)

    def efectivo(self, rel: pathlib.PurePosixPath = GRASSCONTROL_REL) -> bytes | None:
        ruta = ganador_del_overlay(
            rel, modlist_txt=self.modlist, mods_dir=self.mods, overwrite_dir=self.overwrite, game_path=None
        )
        return None if ruta is None else ruta.read_bytes()


@pytest.fixture
def mo2(tmp_path: pathlib.Path) -> Instancia:
    return Instancia(tmp_path / "MO2")


def test_sin_ini_en_overwrite_no_hay_nada_que_hacer(mo2: Instancia) -> None:
    assert mo2.buscar() is None


@pytest.mark.parametrize(
    ("rel", "mod"), [(GRASSCONTROL_REL, NGIO), (SEASONS_INI_REL, SEASONS)], ids=["ngio", "seasons"]
)
def test_va_al_mod_que_trae_la_dll_y_el_juego_ve_lo_mismo(mo2: Instancia, rel: pathlib.PurePosixPath, mod: str) -> None:
    origen = mo2.archivo(mo2.overwrite, rel.name, DEL_USUARIO)
    antes = mo2.efectivo(rel)

    aviso = mo2.asentar(rel)

    assert not origen.exists()
    assert mo2.efectivo(rel) == antes == DEL_USUARIO
    assert (mo2.mods / mod / "SKSE" / "Plugins" / rel.name).read_bytes() == DEL_USUARIO
    assert mod in aviso and rel.name in aviso


@pytest.mark.parametrize("rel", list(gio.DLL_QUE_CREA), ids=lambda rel: rel.name)
def test_rechazo_del_gate_compartido_conserva_ambos_inis_sin_crear_respaldo(
    mo2: Instancia, rel: pathlib.PurePosixPath, monkeypatch: pytest.MonkeyPatch
) -> None:
    anterior = mo2.archivo(mo2.mods / "Ajustes", rel.name, b"anterior")
    mo2.perfil(NGIO, SEASONS, "Ajustes")
    origen = mo2.archivo(mo2.overwrite, rel.name, DEL_USUARIO)

    def rechazar(
        raiz: pathlib.Path,
        mod: pathlib.Path,
        rutas: tuple[pathlib.PurePosixPath, ...],
        *,
        esperados: dict[pathlib.PurePosixPath, bytes],
    ) -> None:
        assert (raiz, mod, rutas) == (mo2.overwrite.parent, mo2.mods / "Ajustes", (rel,))
        assert esperados == {rel: DEL_USUARIO}
        raise GrassIniError("sombra detectada")

    monkeypatch.setattr(gio, "verificar_sin_sombra_en_overwrite", rechazar)
    with pytest.raises(GrassIniError, match="sombra detectada"):
        mo2.asentar(rel)
    assert origen.read_bytes() == DEL_USUARIO
    assert anterior.read_bytes() == b"anterior"
    assert list(anterior.parent.iterdir()) == [anterior]


def test_todos_los_inis_que_crea_una_dll_tienen_su_receta() -> None:
    """Un INI nuevo sin su DLL no se sabría adónde mandarlo: se agrega acá y a los casos de arriba."""
    assert {rel.name: [d.name for d in dlls] for rel, dlls in gio.DLL_QUE_CREA.items()} == {
        "GrassControl.ini": ["NGIO-NG.dll", "GrassControl.dll"],
        "po3_SeasonsOfSkyrim.ini": ["po3_SeasonsOfSkyrim.dll"],
    }


def test_si_otro_mod_ya_provee_el_ini_va_a_ese_y_se_guarda_el_tapado(mo2: Instancia) -> None:
    ajustes = mo2.archivo(mo2.mods / "Mis ajustes", "GrassControl.ini", b"viejo")
    mo2.perfil(NGIO, SEASONS, "Mis ajustes")
    mo2.archivo(mo2.overwrite, "GrassControl.ini", DEL_USUARIO)

    aviso = mo2.asentar()

    assert mo2.efectivo() == ajustes.read_bytes() == DEL_USUARIO
    assert ajustes.with_name("GrassControl.ini.skyclaw-previo").read_bytes() == b"viejo"
    assert "GrassControl.ini.skyclaw-previo" in aviso


@pytest.mark.parametrize("cambio", ["destino", "origen", "aparece_destino"])
def test_no_pisa_un_ini_editado_despues_de_verificarlo(mo2: Instancia, cambio: str) -> None:
    origen = mo2.archivo(mo2.overwrite, "GrassControl.ini", DEL_USUARIO)
    if cambio != "aparece_destino":
        mo2.archivo(mo2.mods / NGIO, "GrassControl.ini", b"anterior")
    ini = mo2.buscar()
    assert ini is not None
    (origen if cambio == "origen" else ini.destino).write_bytes(b"edicion ajena")
    antes = (origen.read_bytes(), ini.destino.read_bytes())
    with pytest.raises(GrassIniError, match="cambió"):
        gio.asentar_ini(ini, mods_dir=mo2.mods, overwrite=mo2.overwrite)
    assert antes == (origen.read_bytes(), ini.destino.read_bytes())
    assert not list(ini.destino.parent.glob("*.skyclaw-previo*"))


def test_no_se_reutiliza_un_respaldo_compartido_por_enlace_duro(mo2: Instancia, tmp_path: pathlib.Path) -> None:
    ini = mo2.archivo(mo2.mods / NGIO, "GrassControl.ini", b"anterior")
    externo = tmp_path / "otro.ini"
    externo.write_bytes(b"anterior")
    ini.with_name("GrassControl.ini.skyclaw-previo").hardlink_to(externo)
    mo2.archivo(mo2.overwrite, "GrassControl.ini", DEL_USUARIO)
    mo2.asentar()
    assert ini.with_name("GrassControl.ini.skyclaw-previo-1").read_bytes() == b"anterior"
    assert externo.read_bytes() == b"anterior"


@junction_guard
def test_un_enlace_en_el_respaldo_no_es_una_copia(mo2: Instancia, tmp_path: pathlib.Path) -> None:
    ini = mo2.archivo(mo2.mods / NGIO, "GrassControl.ini", b"anterior")
    externo = tmp_path / "otra_carpeta"
    externo.mkdir()
    assert crear_junction(ini.with_name("GrassControl.ini.skyclaw-previo"), externo) is None
    origen = mo2.archivo(mo2.overwrite, "GrassControl.ini", DEL_USUARIO)
    with pytest.raises(GrassIniError):
        mo2.asentar()
    assert ini.read_bytes() == b"anterior" and origen.read_bytes() == DEL_USUARIO
    assert not list(externo.iterdir())


def test_un_previo_ya_guardado_no_se_pisa(mo2: Instancia) -> None:
    ini = mo2.archivo(mo2.mods / NGIO, "GrassControl.ini", b"segundo")
    ini.with_name("GrassControl.ini.skyclaw-previo").write_bytes(b"primero")
    mo2.archivo(mo2.overwrite, "GrassControl.ini", DEL_USUARIO)

    mo2.asentar()

    assert ini.with_name("GrassControl.ini.skyclaw-previo").read_bytes() == b"primero"
    assert ini.with_name("GrassControl.ini.skyclaw-previo-1").read_bytes() == b"segundo"
    assert mo2.efectivo() == DEL_USUARIO


@pytest.mark.parametrize("propio", ["SkyClaw - Grass Cache [P]", "SkyClaw - Grass Precache Config"])
@pytest.mark.parametrize("ini_en_ngio", [False, True], ids=["por_la_dll", "por_el_ini"])
@pytest.mark.parametrize(
    ("caso", "se_mueve"), [("debajo", True), ("encima_igual", True), ("encima", False)], ids=lambda v: str(v)
)
def test_nunca_va_a_un_mod_de_skyclaw_ni_destapa_el_suyo(
    mo2: Instancia, propio: str, caso: str, se_mueve: bool, ini_en_ngio: bool
) -> None:
    """Ese INI se regenera: mandarlo ahí perdía los ajustes del usuario en la próxima activación. Y si el mod propio
    gana sobre el destino, vaciar ``overwrite`` le cambiaba el INI al juego: entonces no se mueve nada."""
    suyo = DEL_USUARIO if caso == "encima_igual" else b"de sky-claw"
    en_propio = mo2.archivo(mo2.mods / propio, "GrassControl.ini", suyo)
    if ini_en_ngio:
        mo2.archivo(mo2.mods / NGIO, "GrassControl.ini", b"viejo")
    mo2.perfil(*((propio, NGIO, SEASONS) if caso == "debajo" else (NGIO, SEASONS, propio)))
    origen = mo2.archivo(mo2.overwrite, "GrassControl.ini", DEL_USUARIO)
    antes = {ruta: ruta.read_bytes() for ruta in mo2.mods.rglob("*") if ruta.is_file()}

    if se_mueve:
        mo2.asentar()
        assert (mo2.mods / NGIO / "SKSE" / "Plugins" / "GrassControl.ini").read_bytes() == DEL_USUARIO
        assert not origen.exists()
    else:
        with pytest.raises(GrassIniError, match="Desactivá") as rechazo:
            mo2.asentar()
        assert propio in str(rechazo.value)
        assert {ruta: ruta.read_bytes() for ruta in mo2.mods.rglob("*") if ruta.is_file()} == antes
    assert en_propio.read_bytes() == suyo
    assert mo2.efectivo() == DEL_USUARIO


def test_una_corrida_cortada_despues_de_copiar_se_termina_en_la_siguiente(
    mo2: Instancia, monkeypatch: pytest.MonkeyPatch
) -> None:
    origen = mo2.archivo(mo2.overwrite, "GrassControl.ini", DEL_USUARIO)
    with monkeypatch.context() as parche:
        parche.setattr(gio.os, "unlink", _falla)
        with pytest.raises(GrassIniError, match="No se pudo pasar"):
            mo2.asentar()
    assert origen.read_bytes() == mo2.efectivo() == DEL_USUARIO

    mo2.asentar()

    assert not origen.exists()
    assert mo2.efectivo() == DEL_USUARIO
    assert not list(mo2.mods.rglob("*.skyclaw-previo*"))


def _falla(*_args: object, **_kwargs: object) -> None:
    raise PermissionError("archivo en uso")


def test_si_cambia_en_el_medio_no_se_borra(mo2: Instancia, monkeypatch: pytest.MonkeyPatch) -> None:
    """Entre la lectura y el borrado alguien lo guardó de nuevo: lo suyo no se pierde."""
    origen = mo2.archivo(mo2.overwrite, "GrassControl.ini", DEL_USUARIO)
    real = gio.escribir_archivo_atomico

    def escribir_y_cambiar(ruta: pathlib.Path, datos: bytes) -> None:
        real(ruta, datos)
        origen.write_bytes(b"[GrassConfig]\r\nOverwrite-min-grass-size = 70\r\n")

    monkeypatch.setattr(gio, "escribir_archivo_atomico", escribir_y_cambiar)
    with pytest.raises(GrassIniError, match="cambió en overwrite"):
        mo2.asentar()
    assert b"= 70" in origen.read_bytes()


def test_sin_mod_adonde_pasarlo_dice_que_hacer(mo2: Instancia) -> None:
    mo2.perfil(SEASONS)
    origen = mo2.archivo(mo2.overwrite, "GrassControl.ini", DEL_USUARIO)
    with pytest.raises(GrassIniError, match="abrí «Overwrite»"):
        mo2.buscar()
    assert origen.read_bytes() == DEL_USUARIO


@junction_guard
def test_un_enlace_en_la_cadena_no_se_sigue(mo2: Instancia, tmp_path: pathlib.Path) -> None:
    afuera = tmp_path / "afuera"
    (afuera / "Plugins").mkdir(parents=True)
    (afuera / "Plugins" / "GrassControl.ini").write_bytes(DEL_USUARIO)
    motivo = crear_junction(mo2.overwrite / "SKSE", afuera)
    assert motivo is None, motivo
    with pytest.raises(GrassIniError, match="enlace"):
        mo2.buscar()
    assert (afuera / "Plugins" / "GrassControl.ini").read_bytes() == DEL_USUARIO
