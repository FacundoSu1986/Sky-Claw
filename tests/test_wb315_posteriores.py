"""Las salidas de las etapas 7 a 9 conviven con WB315 sólo si el perfil las puede acreditar."""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path

import pytest

from sky_claw.local.mo2 import wb315_salida as salida
from sky_claw.local.mo2.wb315_externo import DiagnosticoIncompletoError
from sky_claw.local.mo2.wb315_posteriores import PLUGINS_POR_SALIDA, SalidaPosteriorError
from sky_claw.local.tools import stage_readiness as dag
from sky_claw.local.tools.dyndolod_guia import PLUGINS_DE_SALIDA_DE_DYNDOLOD
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as BP
from tests.test_wb315_activacion_perfil import FRESCO, _caso, _cinco, _seis
from tests.test_wb315_activacion_synthesis import _grupo
from tests.test_wb315_activacion_synthesis import entrada as entrada
from tests.test_wb315_activacion_transaccion import _prever
from tests.test_wb315_activacion_transaccion import calculada as calculada
from tests.test_wb315_activacion_transaccion import ingreso as ingreso
from tests.test_wb315_externo import _perfil
from tests.test_wb315_lectura import plugin
from tests.test_wb315_prevision import BASE, NOR, SUR, A, D, bloque

pytestmark = pytest.mark.usefixtures("estado_durable_real")

STALE = dag.StageReadinessState.STALE
MAESTRO, LIGERO = 1, 0x200
ADMINISTRADA, LODS = "Sky-Claw Synthesis Output", "DynDOLOD Output"
SYNTHESIS = {"Synthesis.esp": plugin(padres=(BASE, NOR, BP))}
DYNDOLOD = {
    "DynDOLOD.esm": plugin(padres=(BASE,), flags=MAESTRO),
    "DynDOLOD.esp": plugin(padres=(BASE, NOR, "DynDOLOD.esm")),
    "Occlusion.esp": plugin(padres=(BASE, "DynDOLOD.esm", "DynDOLOD.esp")),
}
ETAPAS = {
    "synthesis": {ADMINISTRADA: SYNTHESIS},
    "synthesis partido": {"Synthesis Output": SYNTHESIS | {"Synthesis_2.esp": plugin(padres=(BASE, "Synthesis.esp"))}},
    "grass": {"SkyClaw - Grass Precache Config": {}, "Grass Cache Helper NG": {}},
    "texgen": {"TexGen Output": {}},
    "dyndolod": {"TexGen_Output": {}, "DynDOLOD_Output": DYNDOLOD},
    "todas": {ADMINISTRADA: SYNTHESIS, "Grass Cache Helper NG": {}, "TexGen Output": {}, LODS: DYNDOLOD},
}


def _listar(d, nombre, *, activo=True, antes_de=None, archivos=("plugins.txt", "loadorder.txt")):
    for archivo in archivos:
        ruta = d.carpeta / archivo
        filas = ruta.read_bytes().splitlines(keepends=True)
        nombres = [f.strip().lstrip(b"*").decode() for f in filas]
        prefijo = "*" if activo and archivo == "plugins.txt" else ""
        filas.insert(nombres.index(antes_de) if antes_de else len(filas), f"{prefijo}{nombre}\r\n".encode())
        ruta.write_bytes(b"".join(filas))


def _mover(d, nombre, *, antes_de):
    """Arrastrar un plugin en MO2. La fila conserva su activación."""
    for archivo in ("plugins.txt", "loadorder.txt"):
        ruta = d.carpeta / archivo
        filas = {f.strip().lstrip(b"*").decode(): f for f in ruta.read_bytes().splitlines(keepends=True)}
        fila = filas.pop(nombre)
        ruta.write_bytes(b"".join(fila + f if n == antes_de else f for n, f in filas.items()))


def _instalar(d, mod, plugins=(), *, signo="+", primer_comun=NOR):
    """Como MO2 al releer. El mod queda arriba, los maestros juntos y el resto al final del orden."""
    carpeta = d.mo / "mods" / mod
    carpeta.mkdir(parents=True)
    (carpeta / "meta.ini").write_bytes(b"[General]\r\n")
    (carpeta / "textures").mkdir()
    (carpeta / "textures/lod.dds").write_bytes(b"textura")
    for nombre, datos in dict(plugins).items():
        (carpeta / nombre).write_bytes(datos)
        if signo == "+":
            _listar(d, nombre, antes_de=primer_comun if nombre.endswith(".esm") else None)
    _editar(d, "modlist.txt", lambda b: f"{signo}{mod}\r\n".encode() + b)
    return carpeta


def _editar(d, archivo, cambio):
    ruta = d.carpeta / archivo
    antes = ruta.read_bytes()
    ruta.write_bytes(cambio(antes))
    assert ruta.read_bytes() != antes


def _en_disco(d):
    """LOOT, la entrada de Synthesis y la etapa 9. Cada uno declara lo que hoy conoce."""
    todas = {"outputs_plugins": dag.OUTPUTS_PLUGINS_POSTERIORES, "outputs_mods": dag.OUTPUTS_MODS_POSTERIORES}
    return {_cinco(d), _seis(d), _seis(d, **todas)}


def _vista(d):
    return salida.inspeccionar(d.mo, d.juego, d.carpeta, d.r, d.despues, actual=dag.capturar_perfil(d.carpeta))


@pytest.fixture
def d(tmp_path, monkeypatch):
    caso = _caso(tmp_path, monkeypatch)
    assert caso.a.confirmar_wb315(caso.clave, caso.r, caso.despues)
    assert _en_disco(caso) == {FRESCO}
    return caso


def test_los_casos_recorren_todo_el_contrato_de_salidas_posteriores():
    assert {mod for etapa in ETAPAS.values() for mod in etapa} == set(dag.OUTPUTS_MODS_POSTERIORES)
    assert set(PLUGINS_POR_SALIDA) == set(dag.OUTPUTS_MODS_POSTERIORES)
    assert tuple(DYNDOLOD) == PLUGINS_DE_SALIDA_DE_DYNDOLOD


@pytest.mark.parametrize("etapa", ETAPAS.values(), ids=ETAPAS)
def test_la_salida_de_una_etapa_posterior_no_invalida_el_parche(d, etapa):
    recibo = d.a.ruta.read_bytes()
    for mod, plugins in etapa.items():
        _instalar(d, mod, plugins)

    assert _en_disco(d) == {FRESCO}

    vista = _vista(d).respuesta
    orden = [n.lower() for n in (d.carpeta / "loadorder.txt").read_text("utf8").splitlines()]
    assert vista["orden"] == {n: i for i, n in enumerate(n for n in orden if n != "testigo.esp")} | {"testigo.esp": -1}
    for mod, plugins in etapa.items():
        assert {n: vista["archivos"][n.lower()] for n in plugins} == {n: str(d.mo / "mods" / mod / n) for n in plugins}
    assert vista["archivos"][BP.lower()] == str(d.destino)
    assert d.a.ruta.read_bytes() == recibo


def _configurar_grupos(d, *grupos):
    ruta = d.wb / "control/PipelineSettings.json"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    perfil = {"Nickname": d.nombre, "ID": "pruebas", "TargetRelease": "SkyrimSE", "Groups": [*map(_grupo, grupos)]}
    ruta.write_text(json.dumps({"Version": 2, "Profiles": [perfil]}), encoding="utf8")


def test_los_grupos_de_la_copia_amplian_synthesis_y_ningun_otro(d):
    propio = {"Otro grupo.esp": plugin(padres=(BASE,)), "Otro grupo_12.esp": plugin(padres=(BASE,))}
    _instalar(d, ADMINISTRADA, SYNTHESIS | propio)
    assert _en_disco(d) == {STALE}

    _configurar_grupos(d, "Synthesis", "Otro grupo")
    assert _en_disco(d) == {FRESCO}

    _configurar_grupos(d, "Synthesis", "Otro")
    assert _en_disco(d) == {STALE}


@pytest.mark.parametrize("signo", ["+", "-"])
def test_una_carpeta_ya_listada_y_apagada_puede_recibir_la_salida(tmp_path, monkeypatch, signo):
    """Es frecuente que la copia traiga una salida vieja apagada. Encenderla no la vuelve una fuente."""
    mo, _, nombre = _perfil(tmp_path, monkeypatch)
    lista = mo / "profiles" / nombre / "modlist.txt"
    lista.write_bytes(b"-" + LODS.encode() + b"\r\n" + lista.read_bytes())
    (mo / "mods" / LODS).mkdir()
    d = _caso(tmp_path, monkeypatch, preparada=nombre)
    assert d.a.confirmar_wb315(d.clave, d.r, d.despues) and _en_disco(d) == {FRESCO}

    _editar(d, "modlist.txt", lambda b: b.replace(b"-" + LODS.encode() + b"\r\n", b""))
    assert _en_disco(d) == {FRESCO}
    (d.mo / "mods" / LODS).rmdir()
    _instalar(d, LODS, DYNDOLOD, signo=signo)
    assert _en_disco(d) == {FRESCO}


def test_dos_mods_que_windows_distingue_no_se_confunden(tmp_path, monkeypatch):
    """La identidad de un mod es la de NTFS. ``casefold`` uniría «ß» con «ss» y son carpetas distintas."""
    mo, _, nombre = _perfil(tmp_path, monkeypatch)
    lista = mo / "profiles" / nombre / "modlist.txt"
    for mod in ("Straße", "Strasse"):
        (mo / "mods" / mod).mkdir()
        lista.write_bytes(f"+{mod}\r\n".encode() + lista.read_bytes())
    d = _caso(tmp_path, monkeypatch, preparada=nombre)
    assert d.a.confirmar_wb315(d.clave, d.r, d.despues) and _en_disco(d) == {FRESCO}

    _instalar(d, "Grass Cache Helper NG")
    assert _en_disco(d) == {FRESCO}
    _instalar(d, "Graß Cache Helper NG")
    assert _en_disco(d) == {STALE}


@pytest.mark.parametrize("cambio", ["apagar", "mover", "quitar"])
def test_una_salida_encendida_al_activar_sigue_siendo_parte_de_la_construccion(tmp_path, monkeypatch, cambio):
    mo, _, nombre = _perfil(tmp_path, monkeypatch)
    lista = mo / "profiles" / nombre / "modlist.txt"
    fila = b"+TexGen Output\r\n"
    lista.write_bytes(fila + lista.read_bytes())
    (mo / "mods/TexGen Output").mkdir()
    d = _caso(tmp_path, monkeypatch, preparada=nombre)
    assert d.a.confirmar_wb315(d.clave, d.r, d.despues) and _en_disco(d) == {FRESCO}

    nueva = {"apagar": lambda b: b.replace(fila, b"-" + fila[1:]), "quitar": lambda b: b.replace(fila, b"")}
    _editar(d, "modlist.txt", nueva.get(cambio, lambda b: b.replace(fila, b"") + fila))
    assert _en_disco(d) == {STALE}


@pytest.mark.parametrize(
    "caso",
    [
        "mod ajeno",
        "nombre parecido",
        "signo en el nombre",
        "plugin de otra etapa",
        "plugin ajeno",
        "tapa una fuente",
        "ini de una fuente",
        "tablas de una fuente",
        "bsa de una fuente",
        "otro parche",
        "datos de Bash",
        "enlace duro",
        "sin carpeta",
        "maestro ausente",
        "maestro apagado",
        "maestro posterior",
        "listas niveladas antes del parche",
        "maestro despues del parche",
        "maestro entre fuentes",
        "comun antes del parche",
        "fila en un solo archivo",
        "fila desconocida sin archivo",
        "fila repetida",
        "mod repetido",
        "otro activado",
        "otro orden de fuentes",
        "otra prioridad de fuentes",
        "salida sin proveedor conocido",
    ],
)
def test_una_salida_que_no_se_puede_acreditar_mantiene_el_rechazo(d, tmp_path, caso):
    recibo = d.a.ruta.read_bytes()
    _instalar(d, ADMINISTRADA, SYNTHESIS)
    lods = _instalar(d, LODS, DYNDOLOD)
    assert _en_disco(d) == {FRESCO}

    if caso == "mod ajeno":
        _instalar(d, "Mod tercero")
    elif caso == "nombre parecido":
        _instalar(d, LODS + " 2")
    elif caso == "signo en el nombre":
        _instalar(d, "+" + "TexGen Output")
    elif caso == "plugin de otra etapa":
        _instalar(d, "TexGen Output", {"Synthesis_2.esp": plugin(padres=(BASE,))})
    elif caso == "plugin ajeno":
        (lods / "Extra.esp").write_bytes(plugin(padres=(BASE,)))
        _listar(d, "Extra.esp")
    elif caso == "tapa una fuente":
        (lods / NOR).write_bytes((d.mo / "mods/Mayor" / NOR).read_bytes())
    elif caso == "ini de una fuente":
        (lods / "Norte.ini").write_bytes(b"[General]\r\n")
    elif caso == "tablas de una fuente":
        (lods / "Strings").mkdir()
        (lods / "Strings/Norte_english.strings").write_bytes(bytes(8))
    elif caso == "bsa de una fuente":
        (lods / "ccQDRSSE001-SurvivalMode.bsa").write_bytes(b"BSA")
    elif caso == "otro parche":
        (lods / "Bashed Patch, 1.esp").write_bytes(plugin())
    elif caso == "datos de Bash":
        (lods / "BashTags").mkdir()
        (lods / "BashTags/Norte.txt").write_bytes(b"Delev")
    elif caso == "enlace duro":
        (tmp_path / "otro.esp").hardlink_to(lods / "DynDOLOD.esp")
    elif caso == "sin carpeta":
        _editar(d, "modlist.txt", lambda b: b"+TexGen Output\r\n" + b)
    elif caso in ("maestro ausente", "maestro apagado", "maestro posterior"):
        padre = {"ausente": "Ausente.esm", "apagado": "Testigo.esp", "posterior": NOR}[caso.split()[1]]
        (lods / "DynDOLOD.esm").write_bytes(plugin(padres=(BASE, padre), flags=MAESTRO))
    elif caso == "listas niveladas antes del parche":
        (lods / "DynDOLOD.esm").write_bytes(plugin(bloque((A, D)), (BASE,), flags=MAESTRO))
    elif caso in ("maestro despues del parche", "maestro entre fuentes", "comun antes del parche"):
        nombre = "Synthesis.esp" if caso.startswith("comun") else "DynDOLOD.esm"
        destino = {"despues": "Synthesis.esp", "entre": SUR, "antes": BP}[caso.split()[1]]
        if nombre == "Synthesis.esp":
            (d.mo / "mods" / ADMINISTRADA / nombre).write_bytes(plugin(padres=(BASE,)))
        for archivo in ("plugins.txt", "loadorder.txt"):
            _editar(
                d,
                archivo,
                lambda b, n=nombre: b.replace(b"*" + n.encode() + b"\r\n", b"").replace(n.encode() + b"\r\n", b""),
            )
        _listar(d, nombre, antes_de=destino)
    elif caso == "fila en un solo archivo":
        _editar(d, "plugins.txt", lambda b: b.replace(b"*Occlusion.esp\r\n", b""))
    elif caso == "fila desconocida sin archivo":
        _listar(d, "Fantasma.esp")
    elif caso == "fila repetida":
        _listar(d, "Occlusion.esp")
    elif caso == "mod repetido":
        _editar(d, "modlist.txt", lambda b: b"-dyndolod output\r\n" + b)
    elif caso == "otro activado":
        _editar(d, "plugins.txt", lambda b: b.replace(b"Testigo.esp", b"*Testigo.esp"))
    elif caso == "otro orden de fuentes":
        for archivo in ("plugins.txt", "loadorder.txt"):
            _editar(d, archivo, lambda b: b.replace(b"Norte", b"x").replace(b"Sur", b"Norte").replace(b"x", b"Sur"))
    elif caso == "otra prioridad de fuentes":
        _editar(
            d,
            "modlist.txt",
            lambda b: b.replace(b"+Mayor", b"+x").replace(b"+Menor", b"+Mayor").replace(b"+x", b"+Menor"),
        )
    else:
        _instalar(d, "Grass Cache Helper NG", {"NoGrassIAS.esp": plugin(padres=(BASE,))})

    assert _en_disco(d) == {STALE}
    with pytest.raises((ValueError, OSError, RuntimeError)):
        _vista(d)
    assert d.a.ruta.read_bytes() == recibo


def _acomodar(d, *orden):
    for nombre in orden:
        _mover(d, nombre, antes_de="DynDOLOD.esp")


@pytest.mark.parametrize(
    ("orden", "movido", "lugar", "antes_de"),
    [
        ((SUR, "Testigo.esp", NOR, BP), NOR, f"arriba de «{SUR}»", SUR),
        (("Testigo.esp", NOR, SUR, BP), "Testigo.esp", f"arriba de «{BP}»", BP),
        ((SUR, NOR, "Testigo.esp", BP), NOR, f"arriba de «{SUR}»", SUR),
        ((NOR, BP, SUR, "Testigo.esp"), BP, "debajo de «Testigo.esp»", "DynDOLOD.esp"),
    ],
)
def test_si_un_solo_plugin_cambio_de_lugar_el_aviso_dice_cual_y_adonde_va(d, orden, movido, lugar, antes_de):
    """MO2 2.5.2 dejó la primera de estas filas al sumar ``DynDOLOD.esm``, sin que nadie moviera nada."""
    _instalar(d, LODS, DYNDOLOD)
    _acomodar(d, *orden)
    assert _en_disco(d) == {STALE}
    with pytest.raises(SalidaPosteriorError) as aviso:
        _vista(d)
    assert str(aviso.value) == (
        f"«{movido}» cambió de lugar y el parche depende de ese orden. En el MO2 de la copia, arrastralo {lugar}, "
        "pulsá F5 y probá de nuevo."
    )

    _mover(d, movido, antes_de=antes_de)
    assert _en_disco(d) == {FRESCO}


@pytest.mark.parametrize("caso", ["varios movidos", "movido y apagado", "sólo apagado"])
def test_el_aviso_no_promete_un_arreglo_que_no_alcanza(d, caso):
    _instalar(d, LODS, DYNDOLOD)
    if caso != "sólo apagado":
        _acomodar(d, *(("Testigo.esp", SUR, NOR, BP) if caso == "varios movidos" else (SUR, "Testigo.esp", NOR, BP)))
    if caso != "varios movidos":
        _editar(d, "plugins.txt", lambda b: b.replace(b"*Norte.esp", b"Norte.esp"))
    with pytest.raises(SalidaPosteriorError) as aviso:
        _vista(d)
    assert str(aviso.value) == "Cambió el orden o la activación de los plugins usados por el parche."


def test_mo2_agrupa_los_maestros_por_su_marca_y_no_por_la_extension(tmp_path, monkeypatch):
    mo, _, nombre = _perfil(tmp_path, monkeypatch)
    (mo / "mods/Mayor" / NOR).write_bytes(plugin(bloque((A, D)), (BASE,), flags=MAESTRO))
    d = _caso(tmp_path, monkeypatch, preparada=nombre)
    assert d.a.confirmar_wb315(d.clave, d.r, d.despues) and _en_disco(d) == {FRESCO}

    _instalar(d, LODS, DYNDOLOD, primer_comun=SUR)
    assert _en_disco(d) == {FRESCO}
    _instalar(d, ADMINISTRADA, {"Synthesis.esp": plugin(padres=(BASE,), flags=MAESTRO)})
    assert _en_disco(d) == {STALE}


def test_un_cambio_del_perfil_durante_la_lectura_no_se_acredita(d, monkeypatch):
    _instalar(d, LODS, DYNDOLOD)
    ordenar = salida.posteriores.ordenar

    def y_cambia(*args):
        vigente = ordenar(*args)
        _editar(d, "modlist.txt", lambda b: b"-Otro_separator\r\n" + b)
        return vigente

    monkeypatch.setattr(salida.posteriores, "ordenar", y_cambia)
    with pytest.raises(ValueError, match="cambió"):
        _vista(d)


@pytest.mark.parametrize(
    "caso", ["parche", "privado", "informe", "fuente", "overwrite", "ccc", "reserva", "parche apagado", "sort"]
)
def test_las_salidas_reconocidas_no_ocultan_un_cambio_en_la_construccion(d, caso):
    _instalar(d, LODS, DYNDOLOD)
    recibo = d.a.leer_recibo(d.clave)
    assert _en_disco(d) == {FRESCO}
    if caso == "parche":
        d.destino.write_bytes(d.destino.read_bytes() + b"\0")
    elif caso == "privado":
        d.privado.write_bytes(b"cambio")
    elif caso == "informe":
        (d.pruebas / "report.json").write_bytes(b"{}")
    elif caso == "fuente":
        (d.mo / "mods/Mayor" / SUR).write_bytes(plugin(bloque((A, D)), (BASE,)))
    elif caso == "overwrite":
        (d.mo / "overwrite/DynDOLOD.esp").write_bytes(DYNDOLOD["DynDOLOD.esp"])
    elif caso == "ccc":
        (d.juego / "Skyrim.ccc").write_bytes((d.juego / "Skyrim.ccc").read_bytes() + b"\r\n")
    elif caso == "reserva":
        d.a.ruta.write_bytes(b"{}")
    elif caso == "parche apagado":
        _editar(d, "plugins.txt", lambda b: b.replace(b"*Bashed", b"Bashed"))
    else:
        assert _cinco(d, tx=6) == STALE
        return
    assert _en_disco(d) <= {STALE, dag.StageReadinessState.MISSING}
    assert _seis(d, recibo=recibo) == STALE


@pytest.mark.parametrize("desfase", ["archivo sin fila", "fila sin archivo"])
def test_mo2_puede_no_haber_releido_la_ultima_corrida_de_synthesis(d, desfase):
    """Sin esta tolerancia no se podría reabrir MO2 desde la copia, que es lo que actualiza las listas."""
    carpeta = _instalar(d, ADMINISTRADA, SYNTHESIS)
    if desfase == "archivo sin fila":
        (carpeta / "Synthesis_2.esp").write_bytes(plugin(padres=(BASE,)))
    else:
        _listar(d, "Synthesis_2.esp")

    assert _en_disco(d) == {FRESCO}
    vista = _vista(d)
    assert vista.salidas.pendientes == ("Synthesis_2.esp",)
    assert "synthesis_2.esp" not in vista.respuesta["orden"] | vista.respuesta["archivos"]


@pytest.mark.parametrize(("nuevos", "estado"), [(1, FRESCO), (2, STALE)], ids=["completo", "excedido"])
def test_la_capacidad_incluye_las_salidas_con_un_perfil_real(tmp_path, monkeypatch, nuevos, estado):
    """El perfil llega de verdad a 254 plugins completos. No se sustituye el tope."""
    from sky_claw.local.mo2.wb315_primarios import PRIMARIOS
    from sky_claw.local.validators.plugin_limits import FULL_PLUGIN_LIMIT

    mo, _, nombre = _perfil(tmp_path, monkeypatch)
    carpeta = mo / "profiles" / nombre
    # Norte y Sur ya ocupan dos lugares. El parche de las pruebas es ligero.
    previos = sum(not n.endswith(".esl") for n in PRIMARIOS) + 2
    relleno = [f"Relleno {i}.esp" for i in range(FULL_PLUGIN_LIMIT - previos - 1)]
    for n in relleno:
        (mo / "mods/Menor" / n).write_bytes(plugin())
    for archivo, prefijo in (("plugins.txt", "*"), ("loadorder.txt", "")):
        p = carpeta / archivo
        p.write_bytes(p.read_bytes() + "".join(f"{prefijo}{n}\r\n" for n in relleno).encode())
    d = _caso(tmp_path, monkeypatch, preparada=nombre)
    assert d.a.confirmar_wb315(d.clave, d.r, d.despues) and _en_disco(d) == {FRESCO}

    partes = ["Synthesis.esp", "Synthesis_2.esp"][:nuevos]
    _instalar(d, ADMINISTRADA, {n: plugin(padres=(BASE,)) for n in partes} | {"Synthesis_3.esp": plugin(flags=LIGERO)})

    assert _en_disco(d) == {estado}
    if estado is STALE:
        with pytest.raises(DiagnosticoIncompletoError, match="capacidad"):
            _vista(d)


def _releer_en_mo2(d):
    """F5 en MO2. El doble de Qt toma de disco el orden, la activación y los ganadores."""
    activos = {
        f[1:].strip().decode().lower() for f in (d.carpeta / "plugins.txt").read_bytes().splitlines() if f[:1] == b"*"
    }
    primarios = [n for n in d.orden if (d.juego / "Data" / Path(d.archivos[n]).name).is_file()]
    for ruta in (p for p in (d.mo / "mods").glob("* Output/*.es?")):
        d.archivos[ruta.name.lower()] = str(ruta)
    posicion = 0
    d.orden.clear()
    for nombre in (d.carpeta / "loadorder.txt").read_text("utf8").lower().splitlines():
        vive = nombre in activos or nombre in primarios
        d.orden[nombre] = posicion if vive else -1
        posicion += vive


async def _activada(d):
    r = await d.activacion.responder(await _prever(d), d.persona, True)
    assert r["success"], r
    return r


async def test_todos_los_consumidores_coinciden_y_mo2_confirma_el_orden_real(entrada):
    from tests.test_wb315_activacion_transaccion import _cinco as cinco_del_journal

    d = entrada
    activada = await _activada(d)
    recibo = d.a.ruta.read_bytes()
    _instalar(d, ADMINISTRADA, SYNTHESIS | {"Otro grupo_2.esp": plugin(padres=(BASE,))})
    _instalar(d, "TexGen Output")
    _instalar(d, LODS, DYNDOLOD)

    sin_releer = await d.activacion.consultar()
    _releer_en_mo2(d)
    panel = await d.activacion.consultar()
    en_mo2 = dict(d.orden)
    d.orden.update({"synthesis.esp": en_mo2["occlusion.esp"], "occlusion.esp": en_mo2["synthesis.esp"]})
    otro_orden = await d.activacion.consultar()
    d.orden.update(en_mo2)

    for r in (sin_releer, otro_orden):
        assert not r["success"] and "F5" in r["message"], r
    assert panel["success"] and panel["tx_activacion"] == activada["tx_id"], panel
    assert set(panel["salidas"]) == {ADMINISTRADA, "TexGen Output", LODS}
    for s in (d.septima, d.abrir()):
        lectura = await s.consultar_entrada_etapa6()
        assert lectura["success"] and lectura["etapa6"] == "COMMITTED_FRESH", lectura
    # Los guards 5→6 y 5→8 no conocen los grupos configurados en la copia.
    assert (await cinco_del_journal(d)).estado == FRESCO
    for accion in ("panel", "mo2", "reconciliar"):
        assert await asyncio.to_thread(d.invocar, accion) == 0
    assert d.a.ruta.read_bytes() == recibo and d.trabajos == [d.id]


async def test_un_plugin_nuevo_en_una_salida_activa_necesita_que_lo_marquen(entrada):
    """MO2 2.5.2 lo muestra sin marcar al actualizar y no toca las listas. Con F5 solo no se sale de ahí."""
    d = entrada
    await _activada(d)
    carpeta = _instalar(d, ADMINISTRADA, SYNTHESIS)
    _releer_en_mo2(d)
    nuevo = carpeta / "Synthesis_2.esp"
    nuevo.write_bytes(plugin(padres=(BASE,)))
    sin_releer = await d.activacion.consultar()
    d.orden["synthesis_2.esp"], d.archivos["synthesis_2.esp"] = -1, str(nuevo)
    sin_marcar = [await d.activacion.consultar() for _ in range(2)]
    _listar(d, nuevo.name)
    _releer_en_mo2(d)
    marcado = await d.activacion.consultar()

    assert sin_releer["success"] and sin_releer["pendientes"] == ["Synthesis_2.esp"], sin_releer
    for r in sin_marcar:
        assert not r["success"] and "F5" in r["message"] and "sin marcar, marcalo" in r["message"], r
    assert marcado["success"] and not marcado["pendientes"], marcado


async def test_el_panel_dice_que_corregir_sin_mostrar_rutas(entrada):
    d = entrada
    await _activada(d)
    lods = _instalar(d, LODS, DYNDOLOD)
    _releer_en_mo2(d)
    assert (await d.activacion.consultar())["success"]
    ajeno = (d.carpeta / "modlist.txt").read_bytes()
    situaciones = {
        d.mo / "overwrite/Synthesis.esp": (SYNTHESIS["Synthesis.esp"], "Overwrite"),
        d.carpeta / "modlist.txt": (b"+Otro mod\r\n" + ajeno, "lista de mods"),
        lods / "Norte.ini": (b"[General]\r\n", "Norte.ini"),
        lods / "DynDOLOD.esp": (plugin(padres=(BASE, "Ausente.esm")), "maestro"),
        d.mo / "mods/Mayor" / SUR: (plugin(padres=(BASE,)), "mods que usó el parche"),
        # Un fallo sin explicación propia conserva el aviso general.
        d.carpeta / "loadorder.txt": (b"\xff", "Revisá la sesión"),
    }
    for ruta, (datos, motivo) in situaciones.items():
        previo = ruta.read_bytes() if ruta.exists() else None
        ruta.write_bytes(datos)
        r = await d.activacion.consultar()
        assert not r["success"] and motivo in r["message"] and str(d.mo.parent) not in r["message"], r
        if previo is None:
            ruta.unlink()
        else:
            ruta.write_bytes(previo)
    assert (await d.activacion.consultar())["success"]


def test_el_panel_nombra_las_salidas_y_avisa_si_mo2_quedo_desactualizado(monkeypatch):
    from unittest.mock import MagicMock

    from sky_claw.app.gui.views import activacion_wb315_dialogos as vista

    monkeypatch.setattr(vista, "_dialogo_fuera_de_paneles", MagicMock())
    claves = ("message", "perfil", "run_id", "ganador", "sha256", "generacion", "etapa5")
    activa = dict.fromkeys((*claves, "tx_loot", "tx_calculo", "tx_activacion"), "dato") | {"success": True}

    def textos(**cambios):
        monkeypatch.setattr(vista, "ui", MagicMock())
        vista.mostrar_control(MagicMock(), activa | {"salidas": [], "pendientes": []} | cambios, {})
        return " ".join(str(c.args[0]) for c in vista.ui.label.call_args_list)

    assert "siguientes" not in textos() and "F5" not in textos()
    assert f"{ADMINISTRADA}, {LODS}" in textos(salidas=[ADMINISTRADA, LODS])
    aviso = textos(salidas=[ADMINISTRADA], pendientes=["Synthesis_2.esp"])
    assert "Synthesis_2.esp" in aviso and "F5" in aviso and "sin marcar, marcalo" in aviso


async def test_un_recibo_pendiente_no_se_reconcilia_sobre_un_perfil_que_siguio_cambiando(entrada, monkeypatch):
    from sky_claw.local.tools import etapa6_testigos as store

    d = entrada
    ficha = await _prever(d)
    with monkeypatch.context() as m:
        m.setattr(store.AlmacenJSON, "confirmar_wb315", lambda *a: False)
        assert not (await d.activacion.responder(ficha, d.persona, True))["success"]
    pendiente = d.a.pendiente_wb315(d.clave)
    previas = {n: (d.carpeta / n).read_bytes() for n in ("modlist.txt", "plugins.txt", "loadorder.txt")}
    _instalar(d, LODS, DYNDOLOD)

    assert await asyncio.to_thread(d.invocar, "reconciliar") == 2
    assert d.a.pendiente_wb315(d.clave) == pendiente and d.a.leer_recibo(d.clave) is None
    for n, datos in previas.items():
        (d.carpeta / n).write_bytes(datos)
    assert await asyncio.to_thread(d.invocar, "reconciliar") == 0


def test_cada_consumidor_declara_si_acredita_el_perfil_actual():
    """Uno nuevo que olvide el perfil actual volvería a rechazar las salidas legítimas."""
    vistos = {}
    for ruta in Path(salida.__file__).parents[2].rglob("*.py"):
        nombres = {"salida.inspeccionar"} | ({"inspeccionar"} if ruta.samefile(salida.__file__) else set())
        for f in ast.walk(ast.parse(ruta.read_text("utf8"))):
            if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            llamadas = [
                n
                for n in ast.walk(f)
                if isinstance(n, ast.Call) and nombres & {ast.unparse(x) for x in (n.func, *n.args)}
            ]
            for n in sorted(llamadas, key=lambda n: n.lineno):
                vistos.setdefault(f"{ruta.stem}.{f.name}", []).append(any(k.arg == "actual" for k in n.keywords))
    assert vistos == {
        "stage_readiness.evaluar_etapa6": [True],
        "wb315_salida.comprobar_salida_de_loot": [True],
        "wb315_activacion.consultar": [True],
        "wb315_recuperacion.reconciliar": [True],
        # Una activación sin recibo sólo admite la foto exacta de su commit.
        "wb315_inicio._perfil": [False, True],
        "wb315_activacion._comprobar_posterior": [False],
    }
