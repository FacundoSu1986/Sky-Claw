"""El mod de caché del propio perfil es una salida de la etapa 8, nunca una excepción por prefijo."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from sky_claw.local.tools import grass_publicacion as gp
from sky_claw.local.tools import stage_readiness as dag
from sky_claw.local.tools import synthesis_recibo as syn
from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto
from sky_claw.local.tools.grass_manifiesto import NOMBRE_MANIFIESTO_GRASS, serializar_manifiesto_grass
from tests._recibo_etapa6 import sembrar_recibo
from tests.test_grass_publicacion import ARTEFACTOS, PERFIL, RUN_ID, Instalacion
from tests.test_wb315_activacion_perfil import FRESCO, _caso, _cinco, _seis

pytestmark = pytest.mark.usefixtures("estado_durable_real")


def _cache(raiz: Path, mods: Path, perfil: Path) -> Path:
    """Publicación mínima con certificado real y los dos archivos inventariados."""
    origen = Instalacion(raiz / "fuente")
    (origen.perfiles / PERFIL / "plugins.txt").write_bytes((perfil / "plugins.txt").read_bytes())
    manifiesto = origen.manifiesto()
    gp.escribir_certificado(
        mods_dir=mods, perfil=perfil.name, run_id=RUN_ID, manifiesto=manifiesto, endurecer=lambda _p: None
    )
    mod = mods / gp.nombre_del_mod(perfil.name)
    (mod / "grass").mkdir(parents=True)
    for nombre, datos in ARTEFACTOS.items():
        (mod / "grass" / nombre).write_bytes(datos)
    (mod / NOMBRE_MANIFIESTO_GRASS).write_text(serializar_manifiesto_grass(manifiesto), encoding="utf-8")
    (mod / "meta.ini").write_bytes(b"[General]\n")
    ini = mod / "SKSE/Plugins/GrassControl.ini"
    ini.parent.mkdir(parents=True)
    ini.write_bytes((origen.mods / "SkyClaw-GrassCache-Config/SKSE/Plugins/GrassControl.ini").read_bytes())
    return mod


def _instalar(perfil: Path, nombre: str, signo: str = "+") -> None:
    ruta = perfil / "modlist.txt"
    ruta.write_bytes(f"{signo}{nombre}\r\n".encode() + ruta.read_bytes())


@pytest.fixture
def escenario(tmp_path, request):
    mo = tmp_path / "Instancia"
    mods = mo / "mods"
    perfil = mo / "profiles/Val3012"
    juego = tmp_path / "Skyrim SE"
    (mods / "Base").mkdir(parents=True)
    (mo / "overwrite").mkdir()
    perfil.mkdir(parents=True)
    (perfil / "modlist.txt").write_bytes(b"+Base\r\n")
    if getattr(request, "param", None) == "con_helper":
        _instalar(perfil, "Grass Cache Helper NG", "-")
    (perfil / "plugins.txt").write_bytes(b"*Base.esp\r\n")
    (perfil / "loadorder.txt").write_bytes(b"Base.esp\r\n")
    sembrar_recibo(perfil=perfil, game=juego, parche=juego / "Data/Bashed Patch, 0.esp")
    esp = tmp_path / "Synthesis.esp"
    esp.write_bytes(b"salida")
    archivo = tmp_path / "PipelineSettings.json"
    archivo.write_bytes(b"{}")
    foto = dag.capturar_perfil(perfil)
    evidencia = dag.construir_evidencia_frescura(foto)
    syn.guardar_recibos_synthesis((esp,), perfil, foto, "grupo", hashlib.sha256(b"{}").hexdigest(), ("Synthesis",))

    def comprobar():
        actual = dag.capturar_perfil(perfil)
        cinco = dag.evaluar_frescura_de_informe(evidencia, perfil=perfil)
        seis = {
            dag.evaluar_etapa6(
                perfil=perfil,
                game=juego,
                mo2=mo,
                mods_dir=mods,
                outputs_plugins=dag.OUTPUTS_PLUGINS_POSTERIORES,
                outputs_mods=salidas,
                almacen=almacen_por_defecto(),
                captura=actual,
            )
            for salidas in ((), dag.OUTPUTS_MODS_POSTERIORES)
        }
        try:
            syn.verificar_recibos_synthesis(
                ganadores={"synthesis.esp": esp},
                salidas=(esp.name,),
                perfil=perfil,
                captura=actual,
                perfil_synthesis="grupo",
                settings=archivo,
                raiz_administrada=None,
                obligatorio=True,
            )
        except ValueError as exc:
            assert "Cambiaron las entradas" in str(exc)
            siete = dag.StageReadinessState.STALE
        else:
            siete = FRESCO
        return {"LOOT": {cinco}, "Wrye": seis, "Synthesis": {siete}}

    assert comprobar() == {k: {FRESCO} for k in ("LOOT", "Wrye", "Synthesis")}
    return perfil, _cache(tmp_path, mods, perfil), comprobar


@pytest.mark.parametrize("signo", ["+", "-"])
def test_registrar_o_activar_solo_la_cache_certificada_conserva_las_tres_etapas(escenario, signo):
    perfil, mod, comprobar = escenario
    _instalar(perfil, mod.name, signo)
    assert comprobar() == {k: {FRESCO} for k in ("LOOT", "Wrye", "Synthesis")}


@pytest.mark.parametrize(
    "cambio",
    ["otro", "homografo", "duplicado", "esp", "extra", "datos", "certificado", "manifiesto", "entrada", "plugin"],
)
def test_ninguna_otra_diferencia_puede_ocultarse_en_la_cache(escenario, cambio):
    perfil, mod, comprobar = escenario
    nombre = mod.name
    if cambio == "otro":
        nombre = gp.nombre_del_mod("Otro")
    elif cambio == "homografo":
        nombre = nombre.replace("Grass", "Graß")
    elif cambio == "duplicado":
        _instalar(perfil, nombre, "-")
    elif cambio == "esp":
        (mod / "Otro.esp").write_bytes(b"TES4")
    elif cambio == "extra":
        (mod / "grass/Otro.txt").write_bytes(b"extra")
    elif cambio == "datos":
        (mod / "grass/Tamrielx000y001.cgid").write_bytes(b"pasto-x")
    elif cambio == "certificado":
        gp.ruta_del_certificado(mod.parent, perfil.name).write_bytes(b"{}")
    elif cambio == "manifiesto":
        (mod / NOMBRE_MANIFIESTO_GRASS).write_bytes(b"{}")
    elif cambio == "entrada":
        (perfil / "modlist.txt").write_bytes(b"-Base\r\n")
    elif cambio == "plugin":
        (perfil / "plugins.txt").write_bytes(b"*Otro.esp\r\n*Bashed Patch, 0.esp\r\n")
    _instalar(perfil, nombre)
    assert comprobar() == {k: {dag.StageReadinessState.STALE} for k in ("LOOT", "Wrye", "Synthesis")}


def test_wb315_exige_la_misma_prueba_y_conserva_el_recibo(tmp_path, monkeypatch):
    d = _caso(tmp_path, monkeypatch)
    assert d.a.confirmar_wb315(d.clave, d.r, d.despues)
    recibo = d.a.ruta.read_bytes()
    mod = _cache(tmp_path, d.mo / "mods", d.carpeta)
    _instalar(d.carpeta, mod.name)
    assert {_cinco(d), _seis(d)} == {FRESCO}
    (mod / "Otro.esp").write_bytes(b"TES4")
    assert {_cinco(d), _seis(d)} == {dag.StageReadinessState.STALE}
    assert d.a.ruta.read_bytes() == recibo


@pytest.mark.parametrize("con_ini", [False, True])
def test_el_perfil_portable_respeta_el_rechazo_del_resolver_incluso_sin_ini(escenario, monkeypatch, con_ini):
    from sky_claw.app.core import path_resolver

    perfil, mod, _ = escenario
    raiz = perfil.parent.parent
    if con_ini:
        (raiz / "ModOrganizer.ini").write_text("[Settings]\n", encoding="utf-8")
    informe = dag.construir_evidencia_frescura(dag.capturar_perfil(perfil))
    _instalar(perfil, mod.name)
    assert dag.evaluar_frescura_de_informe(informe, perfil=perfil) == FRESCO
    monkeypatch.setattr(path_resolver, "parsear_metadata_instancia_mo2", lambda contenido, directorio: None)
    assert dag.evaluar_frescura_de_informe(informe, perfil=perfil) == dag.StageReadinessState.STALE
    assert dag.evaluar_frescura_de_informe(informe, perfil=perfil, mods_dir=mod.parent) == FRESCO


def test_un_directorio_declarado_pero_inaccesible_no_hereda_la_cache_portable(escenario):
    from sky_claw.app.core.path_resolver import MODS_DIR_UNAVAILABLE

    perfil, mod, _ = escenario
    informe = dag.construir_evidencia_frescura(dag.capturar_perfil(perfil))
    _instalar(perfil, mod.name)
    assert dag.evaluar_frescura_de_informe(informe, perfil=perfil) == FRESCO
    assert (
        dag.evaluar_frescura_de_informe(informe, perfil=perfil, mods_dir=MODS_DIR_UNAVAILABLE)
        == dag.StageReadinessState.STALE
    )


def test_carpeta_personalizada_y_certificado_del_perfil_correcto(tmp_path, escenario):
    perfil, mod, _ = escenario
    informe = dag.construir_evidencia_frescura(dag.capturar_perfil(perfil))
    otra = tmp_path / "Otra instancia" / "Biblioteca"
    otra.mkdir(parents=True)
    (perfil.parent.parent / "ModOrganizer.ini").write_text(
        f"[Settings]\nmod_directory={otra.as_posix()}\n", encoding="utf-8"
    )
    _instalar(perfil, mod.name)
    assert dag.evaluar_frescura_de_informe(informe, perfil=perfil) == dag.StageReadinessState.STALE
    _cache(tmp_path / "externa", otra, perfil)
    assert dag.evaluar_frescura_de_informe(informe, perfil=perfil) == FRESCO
    assert dag.evaluar_frescura_de_informe(informe, perfil=perfil, mods_dir=otra) == FRESCO


def test_synthesis_al_publicar_con_cache_conserva_la_identidad_al_desactivarla(tmp_path, escenario):
    perfil, mod, _ = escenario
    _instalar(perfil, mod.name)
    esp = tmp_path / "Synthesis.esp"
    archivo = tmp_path / "PipelineSettings.json"
    foto = dag.capturar_perfil(perfil)
    huella = dag.huella_de_captura(foto, outputs_plugins=())
    syn.guardar_recibos_synthesis((esp,), perfil, foto, "grupo", hashlib.sha256(b"{}").hexdigest(), ("Synthesis",))
    assert foto == dag.capturar_perfil(perfil)
    (perfil / "modlist.txt").write_bytes(f"-{mod.name}\r\n+Base\r\n".encode())
    actual = dag.capturar_perfil(perfil)
    assert dag.huella_de_captura(actual, outputs_plugins=()) != huella
    syn.verificar_recibos_synthesis(
        ganadores={"synthesis.esp": esp},
        salidas=(esp.name,),
        perfil=perfil,
        captura=actual,
        perfil_synthesis="grupo",
        settings=archivo,
        raiz_administrada=None,
        obligatorio=True,
    )


def test_todos_los_comparadores_del_dag_apartan_la_cache_con_la_misma_prueba():
    import inspect

    from sky_claw.local.mo2 import wb315_salida

    # Detectar también un nuevo comparador que olvide la proyección. Las cuatro funciones
    # de identidad sin filtrar autentican las fotos o producen la huella base de un recibo.
    llamadas = {
        (modulo.__name__.split(".")[-1], nombre): set(funcion.__code__.co_names)
        for modulo in (dag, syn, wb315_salida)
        for nombre, funcion in inspect.getmembers(modulo, inspect.isfunction)
        if funcion.__module__ == modulo.__name__
    }
    primitivas = {"huella_de_captura", "huella_perfil", "_entradas", "comparar_mods"}
    directas = {nombre for nombre, usos in llamadas.items() if usos & primitivas}
    sin_filtrar = {
        ("stage_readiness", "huella_perfil"),
        ("stage_readiness", "construir_evidencia_frescura"),
        ("stage_readiness", "exigir_mismo_sort_wb315"),
        ("synthesis_recibo", "_entradas"),
    }
    consumidores = {
        ("stage_readiness", "evaluar_frescura_de_informe"),
        ("stage_readiness", "evaluar_etapa6"),
        ("synthesis_recibo", "guardar_recibos_synthesis"),
        ("synthesis_recibo", "verificar_recibos_synthesis"),
        ("wb315_salida", "inspeccionar"),
    }
    assert directas == sin_filtrar | consumidores
    assert {nombre for nombre, usos in llamadas.items() if "capturas_sin_cache_propia" in usos} == consumidores


@pytest.mark.parametrize("escenario", ["con_helper"], indirect=True)
@pytest.mark.parametrize("variante", ["propio", "hibrido", "sin_dll", "duplicado"])
def test_activar_helper_con_cache_en_los_dos_consumidores_de_la_etapa_6(escenario, variante):
    perfil, mod, comprobar = escenario
    helper = mod.parent / "Grass Cache Helper NG"
    plugins = helper / "SKSE/Plugins"
    plugins.mkdir(parents=True)
    (plugins / "GrassCacheHelperNG.ini").write_bytes(b"[General]\n")
    if variante != "sin_dll":
        (plugins / "GrassCacheHelperNG.dll").write_bytes(b"motor")
    if variante == "hibrido":
        (helper / "Otro.esp").write_bytes(b"TES4")
    lista = perfil / "modlist.txt"
    lista.write_bytes(lista.read_bytes().replace(b"-Grass Cache Helper NG", b"+Grass Cache Helper NG"))
    if variante == "duplicado":
        _instalar(perfil, helper.name, "-")
    _instalar(perfil, mod.name)
    esperado = FRESCO if variante == "propio" else dag.StageReadinessState.STALE
    assert comprobar() == {k: {esperado} for k in ("LOOT", "Wrye", "Synthesis")}


@pytest.mark.parametrize("disponible", [True, False])
def test_synthesis_conserva_la_raiz_de_lectura_bajo_el_lock_incluso_con_overwrite(tmp_path, escenario, disponible):
    from unittest.mock import Mock

    from sky_claw.app.core.path_resolver import MODS_DIR_UNAVAILABLE
    from sky_claw.local.tools.synthesis_service import SynthesisPipelineService, _ConsultaEtapa6

    perfil, mod, _ = escenario
    _instalar(perfil, mod.name)
    raiz = mod.parent if disponible else MODS_DIR_UNAVAILABLE
    mo = perfil.parent.parent
    juego = tmp_path / "Skyrim SE"
    servicio = Mock(_output_path=mo / "overwrite", _salida_administrada=False)
    resolver = servicio._path_resolver
    resolver.get_active_profile.return_value = perfil.name
    resolver.get_mo2_instance_data_root.return_value = mo
    resolver.get_skyrim_path.return_value = juego
    resolver.get_mo2_mods_path_best_effort.return_value = raiz
    consulta = _ConsultaEtapa6(None)
    estado = SynthesisPipelineService._readiness_etapa6(
        servicio, ("Synthesis.esp",), ("Synthesis",), perfil.name, mo, juego, consulta=consulta
    )
    esperado = FRESCO if disponible else dag.StageReadinessState.STALE
    assert estado == esperado.value
    assert consulta.mods_dir is raiz
    assert consulta.captura == dag.capturar_perfil(perfil)
    resolver.get_mo2_mods_path_best_effort.assert_called_once_with()
    resolver.get_mo2_mods_path_para_destino.assert_not_called()


@pytest.mark.parametrize("fuente", ["solo_instancia", "directorio", "inaccesible"])
async def test_el_panel_de_wrye_consulta_el_informe_con_la_raiz_disponible(tmp_path, fuente):
    from types import SimpleNamespace

    from sky_claw.app.core.path_resolver import MODS_DIR_UNAVAILABLE
    from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService
    from tests.test_stage_readiness_etapa5 import _evidencia, _journal_vigente, _perfil

    mo = tmp_path / "Instancia"
    perfil = mo / "profiles/Val3012"
    _perfil(perfil)
    mods = mo / "mods"
    mods.mkdir()
    resolver = SimpleNamespace(get_mo2_instance_data_root=lambda: mo)
    if fuente != "solo_instancia":
        resolver.get_mo2_mods_path_best_effort = lambda: mods if fuente == "directorio" else MODS_DIR_UNAVAILABLE
    servicio = WryeBashPipelineService(path_resolver=resolver, journal=_journal_vigente(_evidencia(perfil)))
    assert await servicio._stage_guard(profile=perfil.name) is None
    mod = _cache(tmp_path, mods, perfil)
    _instalar(perfil, mod.name)
    rechazo = await servicio._stage_guard(profile=perfil.name)
    if fuente == "inaccesible":
        assert rechazo and "STALE" in rechazo
    else:
        assert rechazo is None
