"""Un plugin con acento o eñe no frena las etapas: MO2 guarda ``plugins.txt`` con la codificación de Windows.

MO2 escribe el archivo con ``QStringConverter::Encoding::System`` (``CreationGamePlugins::writePluginList``) y LOOT
en Windows-1252. Con ``Espada Élfica.esp`` en la lista, el archivo NO es UTF-8 válido y está sano. Leerlo como UTF-8
estricto lo daba por roto: Synthesis, el informe de LOOT y la etapa 9 se frenaban.

La propiedad vale para TODO lector que necesite los nombres, así que la tabla ``LECTORES`` los recorre a todos y el
censo del final obliga a clasificar al próximo.
"""

from __future__ import annotations

import ast
import asyncio
import codecs
import pathlib
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from sky_claw.app.agent.tools.system_tools import plugins_activos_xedit
from sky_claw.app.orchestrator import plugin_limit_guard
from sky_claw.app.orchestrator.preview.chain_preview_service import ChainPreviewService
from sky_claw.local.loot.outcome import entradas_de_plugins
from sky_claw.local.mo2 import brokered_synthesis, plugin_sources, vfs_worker, wb315_posteriores
from sky_claw.local.mo2.plugins_txt import codificacion_de_plugins, texto_de_plugins, texto_de_plugins_tolerante
from sky_claw.local.tools import dyndolod_guia, loot_service, stage_readiness, synthesis_activacion, synthesis_runner
from sky_claw.local.tools.loot_perfil import PerfilLoot
from sky_claw.local.tools.wrye_bash_asistida import EstadoEnPlugins, estado_en_plugins_txt
from sky_claw.local.validators import etapas_previas_lods

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
PLUGINS = ("Espada Élfica.esp", "Muñeca.esp", "Synthesis.esp")
TEXTO = "# Archivo de MO2\r\n" + "".join(f"*{p}\r\n" for p in PLUGINS)
CODIFICACIONES = {
    "Windows (MO2 y LOOT)": TEXTO.encode("cp1252"),
    "UTF-8": TEXTO.encode("utf-8"),
    "UTF-8 con BOM": codecs.BOM_UTF8 + TEXTO.encode("utf-8"),
}
#: Ni UTF-8 ni cp1252: ``\x81`` no es ninguna letra en cp1252 y un NUL delata UTF-16 o un archivo roto.
ILEGIBLES = {
    "byte que no existe": b"*Roto\x81.esp\r\n*Synthesis.esp\r\n",
    "UTF-16": TEXTO.encode("utf-16"),
    "NUL": b"*Synthesis.esp\r\n\0\0\0\0",
}


def _captura(datos: bytes) -> dict[str, bytes | None]:
    return {"plugins.txt": datos, "loadorder.txt": None, "modlist.txt": b"+Sky-Claw Synthesis Output\r\n"}


def _activos_del_lote(ruta: pathlib.Path) -> set[str]:
    config = SimpleNamespace(load_order_file_path=ruta, data_folder_path=ruta.parent)
    return synthesis_runner._entradas_del_lote(config, ("Otro",), None, dentro_de_data=False)  # type: ignore[arg-type]


def _activos_xedit(ruta: pathlib.Path) -> list[str]:
    perfil = ruta.parent / "profiles" / "Elegido"
    perfil.mkdir(parents=True)
    (perfil / "plugins.txt").write_bytes(ruta.read_bytes())
    return plugins_activos_xedit(SimpleNamespace(data_root=ruta.parent), perfil.name)


def _diff(ruta: pathlib.Path) -> object:
    return synthesis_activacion.calcular_diff_de_captura(
        captura=_captura(ruta.read_bytes()), salidas=("Synthesis.esp",), administrada=False
    )


def _minusculas(nombres: Any) -> set[str]:
    return {n.lower() for n in nombres}


#: Lectores que devuelven los nombres: leen los tres o no sirven.
LECTORES: dict[str, Callable[[pathlib.Path], Any]] = {
    "entradas_de_plugins": lambda r: [n for n, activo in entradas_de_plugins(r.read_bytes()) if activo],
    "xEdit del chat": _activos_xedit,
    "etapa 9": etapas_previas_lods._plugins_habilitados_ordenados,
    "LOOT": loot_service._read_plugin_order,
    "fuentes de plugins": lambda r: [e.lstrip("*") for e in plugin_sources._read_entries(r) or ()],
    "Synthesis en MO2": brokered_synthesis._read_expected_plugins,
    "Synthesis dentro de MO2": lambda r: vfs_worker._active_input_plugins_from_load_order(r, excluded_groups=()),
    "límite de plugins": lambda r: plugin_limit_guard._read_active_plugins_blocking(r.parent / "modlist.txt"),
    "vista previa": lambda r: asyncio.run(ChainPreviewService._read_plugin_order(r))[1],
    "WB315": lambda r: [f.lstrip("*") for f in wb315_posteriores.filas(_captura(r.read_bytes()), "plugins.txt")],
}


@pytest.fixture(params=CODIFICACIONES)
def sano(request: pytest.FixtureRequest, tmp_path: pathlib.Path) -> pathlib.Path:
    return _escribir(tmp_path, CODIFICACIONES[request.param])


@pytest.fixture(params=ILEGIBLES)
def ilegible(request: pytest.FixtureRequest, tmp_path: pathlib.Path) -> pathlib.Path:
    return _escribir(tmp_path, ILEGIBLES[request.param])


def _escribir(tmp_path: pathlib.Path, datos: bytes) -> pathlib.Path:
    ruta = tmp_path / "plugins.txt"
    ruta.write_bytes(datos)
    (tmp_path / "modlist.txt").write_bytes(b"+Mod\r\n")
    return ruta


@pytest.mark.parametrize("lector", LECTORES)
def test_todo_lector_entiende_los_acentos(lector: str, sano: pathlib.Path) -> None:
    assert _minusculas(LECTORES[lector](sano)) == _minusculas(PLUGINS)


def test_el_lote_de_synthesis_no_rechaza_un_perfil_con_acentos(sano: pathlib.Path) -> None:
    """Llega a los masters con los nombres enteros, en vez de decir que no pudo leer ``plugins.txt``."""
    assert _minusculas(PLUGINS) <= _activos_del_lote(sano)


def test_la_activacion_de_synthesis_y_la_etapa_6_leen_los_acentos(sano: pathlib.Path) -> None:
    _diff(sano)
    assert estado_en_plugins_txt(sano, "Espada Élfica.esp") is EstadoEnPlugins.HABILITADO
    guia = dyndolod_guia.chequear_salida_vieja(plugins_txt=sano, brokered=False)
    assert guia.estado is not dyndolod_guia.Estado.NO_VERIFICABLE


def test_el_informe_de_loot_sigue_vigente_con_acentos(sano: pathlib.Path) -> None:
    """El caso que frenaba la cadena: nada cambió y el informe salía vencido."""
    evidencia = stage_readiness.construir_evidencia_frescura(stage_readiness.capturar_perfil(sano.parent))
    estado = stage_readiness.evaluar_frescura_de_informe(evidencia, perfil=sano.parent)
    assert estado is stage_readiness.StageReadinessState.COMMITTED_FRESH


def test_restar_salidas_de_wb315_no_toca_los_otros_bytes() -> None:
    """Se saca la fila propia; las demás quedan byte por byte, en la codificación que tenían."""
    for datos in CODIFICACIONES.values():
        resto = wb315_posteriores.restar({"plugins.txt": datos}, plugins=("Muñeca.esp",))["plugins.txt"]
        sin_bom = datos.removeprefix(codecs.BOM_UTF8)
        fila = f"*{PLUGINS[1]}\r\n".encode(codificacion_de_plugins(sin_bom))
        assert resto == sin_bom.replace(fila, b"")


def test_un_archivo_ilegible_se_sigue_rechazando(ilegible: pathlib.Path) -> None:
    """Aceptar la codificación de Windows no es aceptar cualquier cosa: lo ilegible frena, como antes."""
    with pytest.raises(UnicodeDecodeError):
        texto_de_plugins(ilegible.read_bytes())
    with pytest.raises(UnicodeDecodeError):
        entradas_de_plugins(ilegible.read_bytes())
    with pytest.raises(UnicodeDecodeError):
        _activos_xedit(ilegible)
    assert etapas_previas_lods._plugins_habilitados(ilegible) is None
    assert estado_en_plugins_txt(ilegible, "Synthesis.esp") is EstadoEnPlugins.ILEGIBLE
    with pytest.raises(synthesis_activacion.DiffDeActivacionError, match="no se pueden leer"):
        _diff(ilegible)
    with pytest.raises(synthesis_runner.SynthesisValidationError):
        _activos_del_lote(ilegible)


def test_el_lector_tolerante_no_pierde_la_lista_por_un_byte() -> None:
    assert "*Synthesis.esp" in texto_de_plugins_tolerante(ILEGIBLES["byte que no existe"]).splitlines()


@pytest.mark.parametrize("roto", [b"*Roto\x81.esp\r\n", b"\0"], ids=["byte que no existe", "NUL"])
def test_el_lector_tolerante_conserva_los_acentos_del_resto(roto: bytes) -> None:
    lineas = texto_de_plugins_tolerante(CODIFICACIONES["Windows (MO2 y LOOT)"] + roto).splitlines()
    assert [f"*{p}" for p in PLUGINS] == lineas[1:4]


@pytest.mark.parametrize("bom", [b"", codecs.BOM_UTF8], ids=["sin BOM", "con BOM"])
@pytest.mark.parametrize(
    "roto", [b"\x81", b"\xff", b"\xc3"], ids=["sin letra en cp1252", "con letra", "acento cortado"]
)
def test_una_lista_utf8_con_un_byte_roto_no_se_lee_como_cp1252(bom: bytes, roto: bytes) -> None:
    lineas = texto_de_plugins_tolerante(bom + b"# roto " + roto + b"\n" + TEXTO.encode("utf-8")).splitlines()
    assert [f"*{p}" for p in PLUGINS] == lineas[2:5]


@pytest.mark.parametrize("sano", ["*Niño.esp", "*Elf’s.esp"])
@pytest.mark.parametrize("roto", [b"# roto \xff\n", b"*Espa\xc3\n"], ids=["byte suelto", "acento cortado"])
def test_un_solo_signo_entero_alcanza_para_reconocer_la_lista_utf8_danada(roto: bytes, sano: str) -> None:
    assert texto_de_plugins_tolerante(roto + f"{sano}\n".encode()).splitlines()[1] == sano


def test_una_lista_utf8_danada_en_otro_alfabeto_conserva_sus_nombres() -> None:
    assert texto_de_plugins_tolerante(b"# \xff\n" + "*Мод.esp\n".encode()).splitlines()[1] == "*Мод.esp"


@pytest.mark.parametrize(
    "dudosos", ["*CAFÉ….esp\r\n", "*CAFÉ….esp\r\n*THÉ….esp\r\n*ÎLÉ™.esp\r\n"], ids=["uno", "varios"]
)
def test_una_lista_sana_de_windows_con_bytes_que_parecen_utf8_se_lee_igual_que_la_estricta(dudosos: str) -> None:
    """``É…`` en cp1252 es un par UTF-8 válido: el tolerante no puede romper por eso la ``ñ`` de al lado."""
    texto = f"{dudosos}*España.esp\r\n"
    datos = texto.encode("cp1252")
    assert texto_de_plugins_tolerante(datos) == texto_de_plugins(datos) == texto


@pytest.mark.parametrize("codificacion", ["utf-8", "cp1252"])
def test_el_perfil_vfs_de_loot_lee_los_signos_que_latin1_no_tiene(tmp_path: pathlib.Path, codificacion: str) -> None:
    """``’`` y ``…`` sólo existen en cp1252: con ``latin-1`` salían caracteres de control y el ``…`` cortaba la fila."""
    nombres = ["L’Épée.esp", "Fin….esp"]
    datos = "".join(f"*{n}\r\n" for n in nombres).encode(codificacion)
    assert PerfilLoot(tmp_path, tmp_path, _captura(datos)).nombres() == nombres


# ── Censo ────────────────────────────────────────────────────────────────────────
#: Quién interpreta una lista de plugins y cómo resuelve la codificación. Un módulo nuevo rompe el censo a propósito.
CENSO = {
    "sky_claw/app/agent/tools/system_tools.py": "plugins_txt",
    "sky_claw/app/orchestrator/active_plugins.py": "recibe texto: lo decodifica quien llama",
    "sky_claw/app/orchestrator/plugin_limit_guard.py": "plugins_txt",
    "sky_claw/app/orchestrator/record_conflict_scan.py": "plugins_txt",
    "sky_claw/local/loot/orden_perfil.py": "compara bytes",
    "sky_claw/local/loot/outcome.py": "plugins_txt",
    "sky_claw/local/mo2/wb315_candidate_lab.py": "lee las listas fijas que él mismo escribió",
    "sky_claw/local/mo2/wb315_primarios.py": "ya aceptaba cp1252",
    "sky_claw/local/tools/grass_publicacion.py": "latin-1: huella de bytes",
    "sky_claw/local/tools/loot_perfil.py": "plugins_txt",
    "sky_claw/local/tools/stage_readiness.py": "plugins_txt",
}


def test_todo_el_que_interpreta_una_lista_de_plugins_decidio_la_codificacion() -> None:
    parsers = {"parse_load_order_bytes", "parse_active_plugins"}
    encontrados: dict[str, set[str]] = {}
    for modulo in sorted((_RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(modulo.read_text(encoding="utf-8"))
        nombres = {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)}
        nombres |= {n.name for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef)}
        if nombres & parsers:
            encontrados[modulo.relative_to(_RAIZ).as_posix()] = nombres
    assert set(encontrados) == set(CENSO)
    propios = {"codificacion_de_plugins", "texto_de_plugins", "texto_de_plugins_tolerante"}
    assert {m for m, como in CENSO.items() if como == "plugins_txt" and not encontrados[m] & propios} == set()
