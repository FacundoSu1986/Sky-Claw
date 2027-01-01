"""Lo que se decide antes de preguntarle al operador si genera la caché de pasto (PR-M)."""

from __future__ import annotations

import os
import pathlib
from types import SimpleNamespace

import pytest

from sky_claw.local.mo2.vfs_broker import VfsBrokerError
from sky_claw.local.tools import grass_preparacion as prep
from sky_claw.local.tools.grass_activacion import EstadoGrass
from sky_claw.local.tools.grass_cache_safety import InventarioCache

PERFIL = "Default"


class Arbol:
    def __init__(self, raiz: pathlib.Path) -> None:
        self.data_root = raiz / "MO2"
        self.mods = self.data_root / "mods"
        self.juego = raiz / "Skyrim"
        self.perfil = self.data_root / "profiles" / PERFIL
        for carpeta in (self.mods / "Pasto", self.mods / "Apagado", self.data_root / "overwrite", self.juego / "Data"):
            carpeta.mkdir(parents=True)
        self.perfil.mkdir(parents=True)
        (self.perfil / "modlist.txt").write_text("+Pasto\n-Apagado\n", encoding="utf-8")
        (self.perfil / "plugins.txt").write_text("*Pasto.esp\n", encoding="utf-8")
        (self.perfil / "loadorder.txt").write_text("Skyrim.esm\nPasto.esp\n", encoding="utf-8")
        (self.mods / "Pasto" / "Pasto.esp").write_bytes(b"TES4")
        (self.mods / "Apagado" / "Apagado.esp").write_bytes(b"TES4")
        (self.juego / "Data" / "Skyrim.esm").write_bytes(b"TES4")

    def huella(self, conflicting_mods: tuple[str, ...] = ()) -> str:
        return prep.huella_del_perfil(
            data_root=self.data_root,
            mods_dir=self.mods,
            perfil=PERFIL,
            game_path=self.juego,
            conflicting_mods=conflicting_mods,
        )


@pytest.fixture
def arbol(tmp_path: pathlib.Path) -> Arbol:
    return Arbol(tmp_path)


def _tocar(ruta: pathlib.Path) -> None:
    info = ruta.stat()
    os.utime(ruta, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))


@pytest.mark.parametrize(
    "cambiar",
    [
        pytest.param(lambda a: (a.perfil / "modlist.txt").write_text("+Pasto\n+Apagado\n"), id="habilitar-un-mod"),
        pytest.param(lambda a: (a.perfil / "plugins.txt").write_text("Pasto.esp\n"), id="apagar-un-plugin"),
        pytest.param(lambda a: (a.perfil / "loadorder.txt").write_text("Pasto.esp\nSkyrim.esm\n"), id="reordenar"),
        pytest.param(lambda a: (a.mods / "Pasto" / "Pasto.esp").write_bytes(b"TES4 nuevo"), id="actualizar-un-plugin"),
        pytest.param(lambda a: _tocar(a.mods / "Pasto" / "Pasto.esp"), id="mismo-tamano-otra-fecha"),
        pytest.param(lambda a: (a.data_root / "overwrite" / "Parche.esp").write_bytes(b"TES4"), id="overwrite"),
        pytest.param(lambda a: _tocar(a.juego / "Data" / "Skyrim.esm"), id="data-del-juego"),
    ],
)
def test_la_huella_cambia_con_todo_lo_que_cambia_el_analisis(arbol: Arbol, cambiar: object) -> None:
    antes = arbol.huella()
    assert arbol.huella() == antes
    cambiar(arbol)  # type: ignore[operator]
    assert arbol.huella() != antes


@pytest.mark.parametrize("nombre", ["settings.ini", "Skyrim.ini", "SkyrimPrefs.ini", "SkyrimCustom.ini"])
def test_la_huella_de_cada_ini_del_perfil_cubre_presencia_y_contenido(arbol: Arbol, nombre: str) -> None:
    """xEdit puede tomar también el INI de ajustes personalizados desde la ruta -M: del clon."""
    ini = arbol.perfil / nombre
    ausente = arbol.huella()
    ini.write_bytes(b"[General]\nsLanguage=ENGLISH\n")
    antes = arbol.huella()
    assert antes != ausente
    info = ini.stat()
    ini.write_bytes(b"[General]\nsLanguage=SPANISH\n")
    os.utime(ini, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert arbol.huella() != antes


def test_la_huella_ignora_lo_que_no_participa(arbol: Arbol) -> None:
    antes = arbol.huella()
    (arbol.mods / "Apagado" / "Apagado.esp").write_bytes(b"otro")
    (arbol.mods / "Pasto" / "LEEME.txt").write_text("nada")
    assert arbol.huella() == antes
    assert arbol.huella(("Pasto",)) != antes


@pytest.mark.parametrize("base", ["Data", "Pasto", "overwrite"])
@pytest.mark.parametrize("nombre", ["GrassControl.ini", "GrassCacheHelperNG.ini", "po3_SeasonsOfSkyrim.ini"])
def test_la_huella_incluye_los_ajustes_que_deciden_que_se_va_a_generar(arbol: Arbol, base: str, nombre: str) -> None:
    carpeta = {"Data": arbol.juego / "Data", "Pasto": arbol.mods / "Pasto", "overwrite": arbol.data_root / "overwrite"}[
        base
    ]
    ini = carpeta / "skse" / "Plugins" / nombre
    ini.parent.mkdir(parents=True)
    ini.write_bytes(b"antes")
    antes = arbol.huella()
    info = ini.stat()
    ini.write_bytes(b"nuevo")
    os.utime(ini, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert arbol.huella() != antes


def test_la_huella_no_autoriza_un_perfil_distinto_aunque_tenga_las_mismas_listas(arbol: Arbol) -> None:
    perfil_b = arbol.perfil.with_name("Otro")
    perfil_b.mkdir()
    for lista in arbol.perfil.iterdir():
        (perfil_b / lista.name).write_bytes(lista.read_bytes())
    otra = prep.huella_del_perfil(
        data_root=arbol.data_root, mods_dir=arbol.mods, perfil=perfil_b.name, game_path=arbol.juego
    )
    assert arbol.huella() != otra


class _Broker:
    def __init__(self, *, cuarentena: str | None = None, error: str = "", entra: str | None = None) -> None:
        self.quarantine_reason = cuarentena
        self._error, self._entra, self.esperas = error, entra, 0

    async def wait_until_ready(self) -> None:
        self.esperas += 1
        self.quarantine_reason = self._entra or self.quarantine_reason
        if self._error:
            raise VfsBrokerError(self._error)


async def test_con_mo2_conectado_puede_servir(tmp_path: pathlib.Path) -> None:
    assert await prep.motivo_si_el_broker_no_puede_servir(_Broker(), tmp_path) is None


async def test_con_mo2_cerrado_se_dice_que_hacer(tmp_path: pathlib.Path) -> None:
    motivo = await prep.motivo_si_el_broker_no_puede_servir(_Broker(error="no se conectó: abrí MO2"), tmp_path)
    assert motivo is not None and "abrí MO2" in motivo


async def test_la_cuarentena_manda_y_trae_como_salir(tmp_path: pathlib.Path) -> None:
    ya_estaba = _Broker(cuarentena="un job quedó vivo")
    motivo = await prep.motivo_si_el_broker_no_puede_servir(ya_estaba, tmp_path)
    assert motivo is not None and "un job quedó vivo" in motivo and "vfs-quarantine" in motivo
    assert ya_estaba.esperas == 0
    durante = await prep.motivo_si_el_broker_no_puede_servir(_Broker(error="caído", entra="entró recién"), tmp_path)
    assert durante is not None and "entró recién" in durante


def _inventario(*, cgid: int = 0, progreso: bytes | None = None) -> InventarioCache:
    return InventarioCache(
        cgid_count=cgid,
        cgid_bytes=cgid,
        dgid_count=0,
        fail_count=0,
        bytes_total=cgid,
        flag_presente=progreso is not None,
        flag_progreso=progreso,
        huella="h",
    )


@pytest.mark.parametrize(
    ("inventario", "archivado", "modos"),
    [
        (_inventario(), False, ("new",)),
        (_inventario(cgid=3), False, ("rebuild",)),
        (_inventario(cgid=3), True, ("resume", "rebuild")),
        (_inventario(cgid=3, progreso=b"Tamriel;1;2"), False, ("resume", "rebuild")),
        (_inventario(progreso=b"Tamriel;1;2"), False, ("resume", "rebuild")),
    ],
)
def test_que_se_puede_hacer_con_lo_que_hay_en_el_disco(
    inventario: InventarioCache, archivado: bool, modos: tuple[str, ...]
) -> None:
    assert prep.modos_posibles(inventario, hay_progreso_archivado=archivado) == modos


def test_cada_estado_tiene_su_explicacion_en_criollo() -> None:
    """Un estado nuevo sin explicación rompe acá, no en la pantalla del usuario."""
    assert set(prep.EXPLICACION) == set(EstadoGrass)
    for estado, texto in prep.EXPLICACION.items():
        assert texto.endswith("."), estado
        assert not {"journal", "GCH", "stage", "payload"} & set(texto.replace(".", " ").replace(",", " ").split()), (
            estado
        )


def test_la_lista_de_mundos_no_desborda_el_pedido_de_aprobacion() -> None:
    mundos = [f"Mundo{i:02d}" for i in range(24)]
    assert prep.resumir_mundos(mundos[:2]) == "Mundo00, Mundo01"
    texto = prep.resumir_mundos(mundos)
    assert texto.startswith("Mundo00, ") and texto.endswith("y 18 más")
    assert len(texto) < 120


def test_los_avisos_del_analisis_explican_y_no_asustan() -> None:
    alcance = SimpleNamespace(
        sin_pasto_por_plugin=("Sovngarde",), sin_pasto_por_gch=(), salteados_por_ngio=("DLC01Boneyard",)
    )
    zero = SimpleNamespace(
        findings=[SimpleNamespace(editor_id=f"G{i}", winner_plugin="Update.esm") for i in range(8)], has_findings=True
    )
    avisos = prep.avisos_del_analisis(alcance, zero)
    assert any("Sovngarde" in a for a in avisos) and any("DLC01Boneyard" in a for a in avisos)
    assert any("8" in a and "Update.esm" in a for a in avisos)
