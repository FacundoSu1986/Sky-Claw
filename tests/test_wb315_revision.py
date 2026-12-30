"""Lo que el asistente le pregunta a una copia antes de prepararla, al rehacerla y al volver a abrirla."""

from __future__ import annotations

import ast
import json
import os
import sys
from pathlib import Path

import pytest

from sky_claw.local.loot.binary_version import read_loot_binary_version as version_real_de_loot
from sky_claw.local.mo2 import wb315_copia as recursos
from sky_claw.local.mo2 import wb315_lista_ampliada as lista
from sky_claw.local.mo2.vfs_broker import vfs_instance_id
from tests.test_wb315_externo import _inventario
from tests.test_wb315_inicio import ingreso as ingreso


@pytest.fixture
def copia(ingreso):
    """La copia válida de las pruebas del lanzador: ``(raiz, carpeta del perfil, inicio, preparar)``."""
    invocar, _, raiz, carpeta, _, _, inicio = ingreso
    return raiz, carpeta, inicio, invocar


def _ini(raiz: Path, viejo: str, nuevo: str) -> None:
    ini = raiz / "MO2/ModOrganizer.ini"
    texto = ini.read_text(encoding="utf8")
    assert viejo in texto
    ini.write_text(texto.replace(viejo, nuevo), encoding="utf8")


# ── Antes de preparar ─────────────────────────────────────────────────────────


def test_una_copia_valida_informa_su_perfil_sin_pedir_programas_ni_escribir(copia, tmp_path):
    raiz, carpeta, inicio, _ = copia
    antes = _inventario(tmp_path)
    revision = inicio.revisar(str(raiz))
    assert revision == inicio.Revision(raiz, carpeta.name, "nueva", mods=2, activos=12)
    assert _inventario(tmp_path) == antes


@pytest.mark.parametrize("nombre", ["MO2", "Skyrim SE", "LOOT"])
def test_nombra_la_carpeta_que_falta(copia, nombre):
    raiz, _, inicio, _ = copia
    (raiz / nombre).rename(raiz / "otro nombre")
    with pytest.raises(ValueError, match=f"falta «{nombre}»"):
        inicio.revisar(str(raiz))


def test_una_ruta_muy_larga_se_avisa_antes_de_preparar_y_no_bloquea_una_copia_lista(copia, monkeypatch, capsys):
    """Cada construcción copia el auxiliar dentro de la copia y Windows corta las rutas en 260 caracteres."""
    raiz, _, inicio, invocar = copia
    antes = _inventario(raiz)
    monkeypatch.setattr(inicio, "_LARGO_MAXIMO", len(str(raiz)) - 1)
    with pytest.raises(ValueError, match="ruta de la copia es muy larga"):
        inicio.revisar(str(raiz))
    assert invocar() != 0 and "muy larga" in "".join(capsys.readouterr())
    assert _inventario(raiz) == antes
    monkeypatch.setattr(inicio, "_LARGO_MAXIMO", len(str(raiz)))
    assert invocar() == 0
    monkeypatch.setattr(inicio, "_LARGO_MAXIMO", 1)
    assert inicio.revisar(str(raiz)).situacion == "preparada" and invocar("panel") == 0


def test_nombra_lo_que_sobra(copia):
    raiz, _, inicio, _ = copia
    (raiz / "Capturas").mkdir()
    with pytest.raises(ValueError, match="Quitá «Capturas»"):
        inicio.revisar(str(raiz))


@pytest.mark.parametrize("archivo", ["MO2/ModOrganizer.exe", "Skyrim SE/SkyrimSE.exe", "LOOT/LOOT.exe"])
def test_nombra_el_programa_que_falta_en_cada_carpeta(copia, archivo):
    raiz, _, inicio, _ = copia
    (raiz / archivo).unlink()
    with pytest.raises(ValueError, match=f"falta «{archivo}»"):
        inicio.revisar(str(raiz))


def test_sin_portable_txt_explica_como_crearlo_antes_de_abrir_mo2(copia):
    """Sin ese archivo, el MO2 de la copia puede abrir la instancia de siempre."""
    raiz, _, inicio, _ = copia
    (raiz / "MO2/portable.txt").unlink()
    (raiz / "MO2/ModOrganizer.ini").unlink()
    with pytest.raises(ValueError, match=r"MO2/portable\.txt.*documento de texto"):
        inicio.revisar(str(raiz))
    (raiz / "MO2/portable.txt").write_bytes(b"")
    with pytest.raises(ValueError, match=r"MO2/ModOrganizer\.ini.*Abrí"):
        inicio.revisar(str(raiz))


def test_un_enlace_no_es_una_copia_independiente(copia, tmp_path):
    raiz, _, inicio, _ = copia
    (raiz / "LOOT").rename(tmp_path / "LOOT instalado")
    try:
        (raiz / "LOOT").symlink_to(tmp_path / "LOOT instalado", target_is_directory=True)
    except OSError:
        pytest.skip("El sistema no permite crear enlaces")
    with pytest.raises(ValueError, match="enlace"):
        inicio.revisar(str(raiz))


def test_un_archivo_compartido_por_enlace_duro_no_es_una_copia_independiente(copia, tmp_path):
    raiz, _, inicio, _ = copia
    os.link(raiz / "MO2/mods/Menor/Norte.esp", tmp_path / "original.esp")
    with pytest.raises(ValueError, match=r"Norte\.esp.*enlace duro"):
        inicio.revisar(str(raiz))


def test_otra_version_de_loot_dice_cual_hace_falta(copia, monkeypatch):
    raiz, _, inicio, _ = copia
    monkeypatch.setattr(inicio, "read_loot_binary_version", lambda _p: "0.28.0")
    with pytest.raises(ValueError, match=r"0\.28\.0.*0\.29\.2"):
        inicio.revisar(str(raiz))


def test_un_loot_que_no_se_puede_leer_pide_la_version_admitida(copia, monkeypatch):
    raiz, _, inicio, _ = copia
    monkeypatch.setattr(inicio, "read_loot_binary_version", version_real_de_loot)
    with pytest.raises(ValueError, match=r"LOOT/LOOT\.exe.*0\.29\.2"):
        inicio.revisar(str(raiz))


def test_un_mo2_que_todavia_apunta_al_juego_original_explica_como_corregirlo(copia):
    raiz, _, inicio, _ = copia
    _ini(raiz, (raiz / "Skyrim SE").as_posix(), "/otra/instalacion")
    with pytest.raises(ValueError, match="Managed Game"):
        inicio.revisar(str(raiz))


@pytest.mark.parametrize("clave", ["base_directory", "mod_directory", "download_directory"])
def test_un_mo2_con_carpetas_fuera_de_la_copia_explica_como_corregirlo(copia, tmp_path, clave):
    raiz, _, inicio, _ = copia
    _ini(raiz, "[Settings]\n", f"[Settings]\n{clave}={(tmp_path / 'otra').as_posix()}\n")
    with pytest.raises(ValueError, match="Paths"):
        inicio.revisar(str(raiz))


@pytest.mark.parametrize("valor", ["", "@Variant(x)", "Perfil que no existe"])
def test_sin_un_perfil_elegido_pide_elegirlo_en_mo2(copia, valor):
    raiz, carpeta, inicio, _ = copia
    _ini(raiz, f"selected_profile={carpeta.name}", f"selected_profile={valor}")
    with pytest.raises(ValueError, match="perfil"):
        inicio.revisar(str(raiz))


@pytest.mark.parametrize(
    ("destino", "contenido", "ayuda"),
    [
        ("perfil/Skyrim.ini", b"[General]\nsLanguage=ENGLISH\n", "Bloc de notas"),
        ("perfil/SkyrimPrefs.ini", b"[General]\nsLanguage=SPANISH\n", "otro idioma"),
        (f"MO2/mods/Mayor/{recursos.RECURSOS['archive']}", b"otra edicion", "archivos de idioma"),
        ("MO2/mods/Mayor/Otro.esp", b"TES4", "pulsá F5"),
        ("Skyrim SE/Skyrim.ccc", lista.lineas((*lista.CONTENIDO, "Testigo.esp")), "Creation Club"),
        ("MO2/mods/Mayor/BashTags/Mayor.txt", b"Delev", "BashTags"),
        ("perfil/settings.ini", b"[General]\nLocalSettings=false\n", "profile-specific Game INI Files"),
        ("MO2/overwrite/resto.txt", b"resto", "MO2/overwrite"),
        ("MO2/mods/Mayor/Bashed Patch, 0.esp", b"TES4", "ya tiene un Bashed Patch"),
        ("MO2/mods/Sky-Claw WB315/meta.ini", b"", "Sky-Claw WB315"),
        ("MO2/ModOrganizer.exe", b"otra version", "Mod Organizer 2.5.2 original"),
    ],
)
def test_la_revision_y_la_preparacion_explican_lo_mismo(copia, capsys, destino, contenido, ayuda):
    raiz, carpeta, inicio, preparar = copia
    archivo = carpeta / destino.removeprefix("perfil/") if destino.startswith("perfil/") else raiz / destino
    archivo.parent.mkdir(exist_ok=True)
    archivo.write_bytes(contenido)
    with pytest.raises(ValueError) as revision:
        inicio.revisar(str(raiz))
    assert preparar() != 0
    assert ayuda in str(revision.value) and str(revision.value) in capsys.readouterr().err


def test_cada_correccion_reemplaza_un_aviso_que_existe(copia):
    """Si cambia el comienzo del original, la persona volvería a leer el texto técnico sin que nada falle."""
    _, _, inicio, _ = copia
    avisos = {
        r.exc.args[0].value
        for modulo in Path(inicio.__file__).parent.glob("*.py")
        for r in ast.walk(ast.parse(modulo.read_text(encoding="utf8")))
        if isinstance(r, ast.Raise)
        and isinstance(r.exc, ast.Call)
        and r.exc.args
        and isinstance(r.exc.args[0], ast.Constant)
    }
    huerfanas = [c for c in inicio._CORRECCIONES if not any(a.startswith(c) for a in avisos)]
    assert not huerfanas


def test_una_correccion_no_oculta_que_el_aviso_se_puede_mostrar(copia, monkeypatch):
    """El control del Panel decide por el tipo. Un aviso también puede sumar una frase sin perder su corrección."""
    raiz, _, inicio, _ = copia

    class PropioError(inicio.externo.DiagnosticoIncompletoError):
        pass

    def con(mensaje):
        def perfil(*_args, **_kw):
            raise PropioError(mensaje)

        monkeypatch.setattr(inicio, "_perfil", perfil)
        with pytest.raises(inicio.externo.DiagnosticoIncompletoError) as rechazo:
            inicio.revisar(str(raiz))
        return rechazo.value

    entero = con("Un aviso que ya se entiende.")
    assert type(entero) is PropioError and str(entero) == "Un aviso que ya se entiende."
    ampliado = con("La copia de WB315 requiere Overwrite vacío. Con otra frase.")
    assert str(ampliado) == inicio._CORRECCIONES["La copia de WB315 requiere Overwrite vacío."]


# ── Puentes que ya estaban y preparaciones cortadas ───────────────────────────


def _puente(raiz: Path, instancia: str, descriptor: Path) -> Path:
    plugin = raiz / "MO2/plugins/skyclaw_bridge"
    plugin.mkdir()
    datos = {"instance_id": instancia, "descriptor_path": str(descriptor)}
    (plugin / "bridge_config.json").write_text(json.dumps(datos), encoding="utf8")
    return plugin


def test_el_puente_copiado_de_la_instalacion_habitual_se_aparta_y_se_puede_preparar(copia, tmp_path):
    """Quien ya usa Sky-Claw copia su MO2 con el puente puesto. Ahí no conecta con nada."""
    raiz, _, inicio, preparar = copia
    original = tmp_path / "MO2 de siempre"
    puente = _puente(raiz, vfs_instance_id(original), tmp_path / "hogar/descriptor.json")
    antes = _inventario(puente)
    assert inicio.revisar(str(raiz)).situacion == "nueva"
    assert preparar() != 0, "El lanzador por comandos sigue sin tocar un puente que no instaló"
    apartado = inicio.apartar(str(raiz))
    assert apartado.parent == raiz.parent and apartado.name.startswith(raiz.name + "-apartado-")
    assert not puente.exists() and _inventario(apartado / "skyclaw_bridge") == antes
    assert preparar() == 0


@pytest.mark.parametrize("caso", ["en_uso", "ilegible", "sin_datos", "archivo"])
def test_un_puente_en_uso_o_que_no_se_puede_identificar_no_se_toca(copia, tmp_path, caso):
    raiz, _, inicio, _ = copia
    if caso == "archivo":
        (raiz / "MO2/plugins/skyclaw_bridge").write_bytes(b"")
    else:
        # La misma instancia con el estado en otro lado: otro Sky-Claw administra este MO2.
        plugin = _puente(raiz, vfs_instance_id(raiz / "MO2"), tmp_path / "hogar/descriptor.json")
        if caso != "en_uso":
            (plugin / "bridge_config.json").write_bytes(b"{}" if caso == "sin_datos" else b"\xff")
    antes = _inventario(tmp_path)
    for accion in (inicio.revisar, inicio.apartar):
        with pytest.raises(ValueError, match="puente"):
            accion(str(raiz))
    assert _inventario(tmp_path) == antes


def test_no_hay_nada_que_apartar_de_una_copia_nueva(copia, tmp_path):
    raiz, _, inicio, _ = copia
    antes = _inventario(tmp_path)
    assert inicio.apartar(str(raiz)) is None
    assert _inventario(tmp_path) == antes


@pytest.fixture
def cortada(copia, monkeypatch):
    """Una preparación que instaló el puente, dejó el resto de otra copia del plugin y no llegó al comprobante."""
    raiz, carpeta, inicio, preparar = copia

    def se_corta(*_a, **_k):
        raise OSError("corte de luz")

    with monkeypatch.context() as m:
        m.setattr(inicio, "_puente", se_corta)
        assert preparar() != 0
    resto = raiz / f"MO2/plugins/.skyclaw_bridge.{'a' * 32}.tmp"
    resto.mkdir()
    (resto / "__init__.py").write_bytes(b"a medias")
    assert (raiz / "MO2/plugins/skyclaw_bridge").is_dir() and not (raiz / "WB315/sesion.json").exists()
    return raiz, carpeta, inicio, preparar


def test_una_preparacion_cortada_se_aparta_entera_y_se_repite(cortada):
    raiz, carpeta, inicio, preparar = cortada
    assert inicio.revisar(str(raiz)) == inicio.Revision(raiz, carpeta.name, "incompleta", mods=2, activos=12)
    assert preparar() != 0, "Sin apartarla no se puede volver a preparar"
    privados = _inventario(raiz / "WB315")
    apartado = inicio.apartar(str(raiz))
    assert {p.name for p in apartado.iterdir()} == {"WB315", "skyclaw_bridge", f".skyclaw_bridge.{'a' * 32}.tmp"}
    assert _inventario(apartado / "WB315") == privados
    assert inicio.revisar(str(raiz)).situacion == "nueva"
    assert preparar() == 0 and inicio.revisar(str(raiz)).situacion == "preparada"


@pytest.mark.parametrize("corte", [0, 1, 2])
def test_apartar_se_puede_retomar_si_se_corta_en_cualquier_paso(cortada, monkeypatch, corte):
    raiz, _, inicio, preparar = cortada
    reemplazar, movidos = os.replace, []

    def mover(origen, destino):
        if len(movidos) == corte:
            raise PermissionError(13, "lo está usando otro programa", str(origen))
        reemplazar(origen, destino)
        movidos.append(origen)

    with monkeypatch.context() as m:
        m.setattr(inicio.os, "replace", mover)
        m.setattr("sky_claw.local.tools._dir_rollback._FS_BACKOFF_SECONDS", 0)
        with pytest.raises(ValueError, match="Cerrá MO2"):
            inicio.apartar(str(raiz))
    # La carpeta privada va primero. Si hay un programa abierto adentro, no se movió nada.
    assert (raiz / "WB315").exists() is (corte == 0) and (raiz / "MO2/plugins/skyclaw_bridge").exists() is (corte < 2)
    assert len(list(raiz.parent.glob("*-apartado-*"))) == (corte > 0)
    assert inicio.revisar(str(raiz)).situacion == ("nueva" if corte else "incompleta")
    assert inicio.apartar(str(raiz)) is not None and inicio.apartar(str(raiz)) is None
    assert preparar() == 0


def test_una_copia_preparada_no_se_rehace(copia, tmp_path):
    """Puede guardar operaciones de LOOT, cálculos o una activación. Rehacerla la separaría de sus registros."""
    raiz, _, inicio, preparar = copia
    assert preparar() == 0
    antes = _inventario(tmp_path)
    with pytest.raises(ValueError, match="ya está preparada"):
        inicio.apartar(str(raiz))
    assert _inventario(tmp_path) == antes


@pytest.mark.parametrize("caso", ["mod", "reserva", "registro ilegible"])
def test_perder_el_comprobante_no_habilita_a_apartar_una_activacion(copia, tmp_path, caso):
    """La reserva se guarda antes de tocar MO2. Apartarla perdería con qué completarla o deshacerla."""
    from sky_claw.local.mo2 import wb315_salida as salida

    raiz, carpeta, inicio, preparar = copia
    assert preparar() == 0
    (raiz / "WB315/sesion.json").unlink()
    if caso == "mod":
        (raiz / "MO2/mods/Sky-Claw WB315").mkdir()
    else:
        almacen = salida.almacen_copia(raiz / "MO2")
        clave = salida.clave_de(carpeta, raiz / "Skyrim SE").como_texto()
        almacen.ruta.parent.mkdir(parents=True, exist_ok=True)
        almacen.ruta.write_text(json.dumps({clave: {"x": 1}}) if caso == "reserva" else "{", encoding="utf8")
    antes = _inventario(tmp_path)
    for accion in (inicio.revisar, inicio.apartar):
        with pytest.raises(ValueError, match="activación|Sky-Claw WB315"):
            accion(str(raiz))
    assert _inventario(tmp_path) == antes


# ── Volver a abrir ────────────────────────────────────────────────────────────


def test_el_comprobante_indica_con_que_se_preparo_la_copia(copia, tmp_path):
    raiz, carpeta, inicio, preparar = copia
    assert inicio.preparada(str(raiz)) is None
    assert preparar() == 0
    p = inicio.preparada(str(raiz))
    exe = tmp_path / "dist/SkyClawApp.exe"
    assert p == inicio.Preparada(raiz, carpeta.name, str(tmp_path / "auxiliar"), exe, inicio.digest(exe))
    revision = inicio.revisar(str(raiz))
    assert (revision.situacion, revision.perfil) == ("preparada", carpeta.name)


@pytest.mark.parametrize(
    "contenido",
    [b"", b"[]", b"{}", b"\xff", b"x" * 70000, b'{"perfil": 1, "archivos": {}}'],
    ids=["vacio", "lista", "sin_datos", "no_es_texto", "enorme", "otros_datos"],
)
def test_un_comprobante_danado_no_se_interpreta(copia, contenido):
    raiz, _, inicio, preparar = copia
    assert preparar() == 0
    (raiz / "WB315/sesion.json").write_bytes(contenido)
    with pytest.raises(ValueError, match="comprobante"):
        inicio.preparada(str(raiz))


def test_el_pedido_al_programa_de_la_copia_es_un_contrato_entre_versiones(copia, tmp_path, monkeypatch):
    """Lo arma la versión nueva de Sky-Claw y lo entiende la que preparó la copia.

    Si esta prueba cambia, las copias ya preparadas dejan de abrir desde el asistente.
    """
    raiz, carpeta, inicio, preparar = copia
    assert preparar() == 0
    monkeypatch.setenv("NEXUS_API_KEY", "no propagar")
    p = inicio.preparada(str(raiz))
    control = raiz / "WB315/control"
    resultado = control / "temp/asistente-1.json"
    pedido = inicio.delegar(p, "panel", resultado, wait_pid=77)
    assert pedido.comando == (
        str(p.programa),
        *("--mode", "wb315-copia", "panel"),
        *("--mo2-root", str(raiz / "MO2")),
        *("--profile", carpeta.name),
        *("--wb315-lectura", p.auxiliar, str(raiz / "WB315/salida")),
        *("--wb315-resultado", str(resultado)),
        *("--wait-pid", "77"),
    )
    assert inicio.delegar(p, "reconciliar", resultado).comando[3] == "reconciliar"
    assert "--wait-pid" not in inicio.delegar(p, "reconciliar", resultado).comando
    # El mismo entorno y la misma carpeta que usaría el Panel abierto por comandos.
    panel = inicio.abrir(inicio.Solicitud(str(raiz), p.perfil, str(p.programa), p.auxiliar), "panel")
    assert (pedido.entorno, pedido.directorio) == (panel.entorno, panel.directorio) == (panel.entorno, control)
    assert "NEXUS_API_KEY" not in pedido.entorno
    with pytest.raises(ValueError):
        inicio.delegar(p, "mo2", resultado)


def test_delegar_no_repite_la_comprobacion_que_hara_el_otro_programa(copia, tmp_path, monkeypatch):
    """Una versión posterior puede traer otro puente u otra configuración y la copia sigue siendo válida."""
    raiz, _, inicio, preparar = copia
    assert preparar() == 0
    p = inicio.preparada(str(raiz))
    monkeypatch.setattr(inicio, "digest_del_bundle_del_producto", lambda: "0" * 64)
    with pytest.raises(ValueError):
        inicio.abrir(inicio.Solicitud(str(raiz), p.perfil, str(p.programa), p.auxiliar), "panel")
    assert inicio.delegar(p, "panel", raiz / "WB315/control/temp/x.json").comando[0] == str(p.programa)


def test_la_revision_no_depende_del_programa_en_curso(copia, monkeypatch):
    raiz, _, inicio, _ = copia
    monkeypatch.setattr(sys, "executable", "")
    assert inicio.revisar(str(raiz)).situacion == "nueva"
