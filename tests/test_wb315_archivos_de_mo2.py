"""La lista de BSA que MO2 rehace al releer no es un cambio ajeno. Con otro contenido, sí."""

from __future__ import annotations

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_respaldo as copias
from sky_claw.local.mo2 import wb315_salida as salida
from tests.test_wb315_activacion_perfil import _caso
from tests.test_wb315_externo import _perfil
from tests.test_wb315_listas_grandes import construir_bsa

pytestmark = pytest.mark.usefixtures("estado_durable_real")

#: ``archives.txt`` que escribió el ModOrganizer.exe 2.5.2 oficial con estos mismos archivos y plugins.
DE_MO2 = (
    "Skyrim - Textures0.bsa",
    "Skyrim - Misc.bsa",
    "Skyrimatico.bsa",
    "Dawnguard.bsa",
    "ccQDRSSE001-SurvivalMode.bsa",
    "Norte - Textures.bsa",
    "Norte.bsa",
    "Norteño.bsa",
    "SUR - VOCES.BSA",
    "Sur.ba2",
)
#: Los que sumó al declararlos en ``sResourceArchiveList`` y ``sResourceArchiveList2`` del perfil.
DEL_INI = ("Declarado.bsa", "Suelto.bsa")
CARPETAS = {
    "Skyrim SE/Data": ("Skyrim - Misc.bsa", "Skyrim - Textures0.bsa", "Extra.bsa", "Dawnguard.bsa", "Skyrimatico.bsa"),
    "MO2/mods/Mayor": (
        "Norte.bsa",
        "Norte - Textures.bsa",
        "Norteño.bsa",
        "SUR - VOCES.BSA",
        "Testigo.bsa",
        "Suelto.bsa",
        "sub/Sur.bsa",
        "Sur - Textures.bsa.mohidden",
        "Declarado.bsa",
        "Sur.ba2",
        "Otro Norte.bsa",
    ),
    "MO2/mods/Menor": ("Norte.bsa", "Suelto.bsa"),
    "MO2/mods/Apagado": ("Sur - Menu.bsa",),
}
INI = (
    b"[General]\r\nsLanguage=ENGLISH\r\n[Archive]\r\nsResourceArchiveList=Skyrim - Misc.bsa, Declarado.bsa\r\n"
    b"sResourceArchiveList2=Skyrim - Textures0.bsa, Suelto.bsa, NoExiste.bsa\r\n"
)


def _lineas(nombres):
    return "".join(n + "\r\n" for n in nombres).encode()


@pytest.fixture
def copia(tmp_path, monkeypatch, request):
    _, _, nombre = _perfil(tmp_path, monkeypatch)
    for carpeta, archivos in CARPETAS.items():
        for archivo in archivos:
            ruta = tmp_path / carpeta / archivo
            ruta.parent.mkdir(parents=True, exist_ok=True)
            ruta.write_bytes(construir_bsa(["textures"]))
    perfil = tmp_path / "MO2/profiles" / nombre
    (perfil / "Skyrim.ini").write_bytes(INI if getattr(request, "param", False) else b"[General]\r\n")
    # MO2 sólo mira Skyrim.ini.
    (perfil / "SkyrimCustom.ini").write_bytes(b"[Archive]\r\nsResourceArchiveList=Extra.bsa\r\n")
    (perfil / "archives.txt").write_bytes(b"")
    d = _caso(tmp_path, monkeypatch, preparada=nombre)
    d.archivos = perfil / "archives.txt"
    registro = d.wb / "antes.json"
    registro.write_bytes(b"{}")
    d.respaldo = copias.Respaldo(perfil, copias._originales(perfil), (), registro, lab.digest(registro), ())
    d.publicada = salida.inspeccionar(d.mo, d.juego, perfil, d.r, d.despues)
    return d


def test_solo_estan_a_la_vista_los_bsa_que_mo2_muestra(copia):
    """La pestaña Archives del MO2 oficial nombró estos mismos archivos, marcados o no."""
    sin_marcar = {"Extra.bsa", "Declarado.bsa", "Otro Norte.bsa", "Suelto.bsa", "Testigo.bsa"}
    assert copia.publicada.bsa == {n.lower() for n in {*DE_MO2, *sin_marcar}}


@pytest.mark.parametrize("copia", [False, True], indirect=True, ids=["sin declarar", "declarados"])
@pytest.mark.parametrize("orden", [1, -1])
def test_la_lista_que_escribio_el_mo2_oficial_no_es_un_cambio_ajeno(copia, orden, request):
    declarados = "declarados" in request.node.name.split("[")[1]
    copia.archivos.write_bytes(_lineas((*DE_MO2, *(DEL_INI if declarados else ()))[::orden]))

    copia.respaldo.comprobar(publicada=copia.publicada)

    # Antes de despachar a MO2 nada pudo cambiar, ni siquiera por él.
    with pytest.raises(ValueError, match="ajenos"):
        copia.respaldo.comprobar()


@pytest.mark.parametrize("copia", [True], indirect=True)
def test_mo2_puede_no_forzar_los_archivos_que_declara_el_ini(copia):
    """Es una opción de MO2. Los de un plugin activo los anota siempre."""
    for declarados in ((), DEL_INI[:1], DEL_INI):
        copia.archivos.write_bytes(_lineas((*DE_MO2, *declarados)))
        copia.respaldo.comprobar(publicada=copia.publicada)
    copia.archivos.write_bytes(_lineas((*DE_MO2, "NoExiste.bsa")))
    with pytest.raises(ValueError, match="ajenos"):
        copia.respaldo.comprobar(publicada=copia.publicada)


@pytest.mark.parametrize(
    "contenido",
    {
        "otro texto": b"cambio externo",
        "falta uno": _lineas(DE_MO2[:-1]),
        "sin plugin": _lineas((*DE_MO2, "Suelto.bsa")),
        "declarado en otro INI": _lineas((*DE_MO2, "Extra.bsa")),
        "el nombre no empieza igual": _lineas((*DE_MO2, "Otro Norte.bsa")),
        "plugin apagado": _lineas((*DE_MO2, "Testigo.bsa")),
        "mod apagado": _lineas((*DE_MO2, "Sur - Menu.bsa")),
        "oculto": _lineas((*DE_MO2, "Sur - Textures.bsa")),
        "subcarpeta": _lineas((*DE_MO2, "Sur.bsa")),
        "repetido": _lineas((*DE_MO2, "NORTE.bsa")),
        "línea vacía": _lineas((*DE_MO2, "")),
        "otro fin de línea": _lineas(DE_MO2).replace(b"\r\n", b"\n"),
        "cortada": _lineas(DE_MO2)[:-2],
        "texto al final": _lineas(DE_MO2) + b"ajeno",
        "otra codificación": _lineas(DE_MO2).decode().encode("cp1252"),
        "demasiado larga": _lineas((*DE_MO2, *(f"Norte {i:07}.bsa" for i in range(60_000)))),
        "borrada": None,
    }.items(),
    ids=lambda caso: caso[0],
)
def test_una_lista_que_mo2_no_escribiria_se_rechaza(copia, contenido):
    if contenido[1] is None:
        copia.archivos.unlink()
    else:
        copia.archivos.write_bytes(contenido[1])

    with pytest.raises(ValueError, match="ajenos"):
        copia.respaldo.comprobar(publicada=copia.publicada)


def test_se_juzga_el_mismo_contenido_que_se_comparo(copia):
    copia.archivos.write_bytes(_lineas(DE_MO2))
    assert copias._es_la_lista_de_mo2(copia.archivos, copias._digest(copia.archivos), copia.publicada)
    assert not copias._es_la_lista_de_mo2(copia.archivos, copia.respaldo.huella, copia.publicada)


def test_la_lista_puede_seguir_como_estaba_y_los_demas_archivos_no_cambian_de_regla(copia):
    copia.respaldo.comprobar(publicada=copia.publicada)
    copia.archivos.write_bytes(_lineas(DE_MO2))
    (copia.carpeta / "lockedorder.txt").write_bytes(b"Norte.esp|3\r\n")
    with pytest.raises(ValueError, match="ajenos"):
        copia.respaldo.comprobar(publicada=copia.publicada)
