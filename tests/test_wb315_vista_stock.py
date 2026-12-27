"""G54. Lo que ganó en la vista de MO2 debe llegar con los mismos bytes al motor."""

from __future__ import annotations

import hashlib
import importlib
from pathlib import Path

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import portable

RUN = "f14a4805-3759-4d5a-b407-c4e686ab9844"
START = "2306f39d-8698-4df6-8802-496ce5d0088b"


def _modulo(nombre: str):
    modulo = "sky_claw.local.mo2." + nombre
    assert importlib.util.find_spec(modulo), "falta la captura de la vista de MO2 original"
    return importlib.import_module(modulo)


@pytest.fixture
def copia(tmp_path: Path) -> tuple[Path, Path]:
    mo = tmp_path / "mo2"
    data = tmp_path / "game/Data"
    for d in ("profiles/WB315RC", "mods/A", "mods/B", "mods/C", "overwrite"):
        (mo / d).mkdir(parents=True)
    data.mkdir(parents=True)
    (mo / "profiles/WB315RC/modlist.txt").write_text("+B\n-C\n+A\n")
    (data / "maestro.esm").write_bytes(b"maestro")
    (mo / "mods/A/Lista.esp").write_bytes(b"primero")
    (mo / "mods/B/LISTA.esp").write_bytes(b"segundo")
    (mo / "mods/C/lista.esp").write_bytes(b"inactivo")
    (mo / "mods/A/Texto.bsa").write_bytes(b"archivo")
    (mo / "mods/B/Texto.bsa.mohidden").write_bytes(b"oculto")
    return mo, data


@pytest.mark.parametrize(
    "prioridad,ganador", [("+B\n-C\n+A\n", "mods/B/LISTA.esp"), ("+A\n-C\n+B\n", "mods/A/Lista.esp")]
)
def test_el_orden_cambia_el_ganador_y_la_copia(copia, prioridad, ganador):
    vista = _modulo("wb315_vista")
    mo, data = copia
    (mo / "profiles/WB315RC/modlist.txt").write_text(prioridad)
    fuentes = vista.resolver(mo, data)
    assert set(fuentes) == {"lista.esp", "maestro.esm", "texto.bsa"}
    assert fuentes["lista.esp"].archivo == mo / ganador
    assert fuentes["texto.bsa"].archivo == mo / "mods/A/Texto.bsa"
    assert fuentes["maestro.esm"].archivo == data / "maestro.esm"
    destino = data.parent.parent / "copia"
    vista.materializar(fuentes, destino)
    target = destino / Path(ganador).name
    assert target.read_bytes() == (mo / ganador).read_bytes()
    assert not target.samefile(mo / ganador)
    with pytest.raises(FileExistsError):
        vista.materializar(fuentes, destino)


@pytest.mark.parametrize("ubicacion", ["mods/A", "overwrite", "mods/B", "game"])
def test_no_se_construye_sobre_un_parche_anterior(copia, ubicacion):
    vista = _modulo("wb315_vista")
    mo, data = copia
    anterior = (data if ubicacion == "game" else mo / ubicacion) / "BASHED PATCH, 0.esp"
    anterior.write_bytes(b"reservado")
    with pytest.raises(ValueError):
        vista.resolver(mo, data)
    assert anterior.read_bytes() == b"reservado"


@pytest.mark.parametrize("repetido", ["A", "a"])
def test_la_copia_rechaza_un_mod_repetido_aunque_cambie_la_grafia(copia, repetido):
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError

    mo, data = copia
    (mo / "profiles/WB315RC/modlist.txt").write_text(f"+B\n+{repetido}\n+A\n")
    with pytest.raises(VfsAttestationError, match="repite el mod"):
        _modulo("wb315_vista").resolver(mo, data)


def test_el_cambio_entre_lectura_y_copia_bloquea(copia):
    vista = _modulo("wb315_vista")
    mo, data = copia
    fuentes = vista.resolver(mo, data)
    (mo / "mods/B/LISTA.esp").write_bytes(b"otro")
    with pytest.raises(ValueError, match="cambi"):
        vista.materializar(fuentes, mo.parent / "copia")


def organizador(nombres):
    from types import SimpleNamespace

    orden = {"maestro.esm": 0, "lista.esp": 1, "testigo.esp": -1}
    lista = SimpleNamespace(pluginNames=lambda: list(orden), loadOrder=orden.__getitem__)
    return SimpleNamespace(
        profileName=lambda: "WB315RC",
        resolvePath=lambda ruta: nombres[ruta.lower()],
        pluginList=lambda: lista,
    )


@pytest.mark.parametrize("cambio", ["sin-cambios", "proveedor", "falta", "orden", "perfil", "extra"])
def test_la_api_y_la_resolucion_fisica_se_exigen_juntas(copia, cambio):
    vista = _modulo("wb315_vista")
    stock = _modulo("plugin_bundle.skyclaw_bridge.vista_stock")
    mo, data = copia
    (mo / "mods/A/testigo.esp").write_bytes(b"apagado")
    fuentes = vista.resolver(mo, data)
    rutas = {k: str(x.archivo) for k, x in fuentes.items()}
    actual = stock.capturar(organizador(rutas), list(rutas))
    activos = ["maestro.esm", "lista.esp"]
    if cambio == "sin-cambios":
        vista.contrastar(fuentes, actual, activos, "testigo.esp")
        assert fuentes["lista.esp"].sha256 == hashlib.sha256(b"segundo").hexdigest()
        return
    if cambio == "proveedor":
        actual["archivos"]["lista.esp"] = str(mo / "mods/A/Lista.esp")
    if cambio == "falta":
        del actual["archivos"]["texto.bsa"]
    if cambio == "orden":
        activos.reverse()
    if cambio == "perfil":
        actual["perfil"] = "Otro"
    if cambio == "extra":
        actual["orden"]["activado.esp"] = 2
    with pytest.raises(ValueError):
        vista.contrastar(fuentes, actual, activos, "testigo.esp")


@pytest.mark.parametrize("alias", ["../game", "E:/real.esp", "a:b", "Data\\..\\mod", "x.", "X/./list", "//externo"])
def test_el_plugin_no_resuelve_rutas_ajenas(alias):
    stock = _modulo("plugin_bundle.skyclaw_bridge.vista_stock")
    with pytest.raises(ValueError):
        stock.capturar(organizador({}), [alias])


def test_los_pines_stock_y_joblist_son_disjuntos():
    stock = _modulo("plugin_bundle.skyclaw_bridge.vista_stock")
    anterior = {"ModOrganizer.exe": portable.MO2_AUDIT_SHA256, **portable.USVFS_AUDIT_SHA256}
    assert set(stock.ORIGINALES) == set(anterior)
    assert all(stock.ORIGINALES[k] != v for k, v in anterior.items())
    assert stock.PADRE != portable.PADRE


def test_salida_del_laboratorio_rechaza_perfiles_ajenos(tmp_path, monkeypatch):
    stock = _modulo("plugin_bundle.skyclaw_bridge.vista_stock")
    monkeypatch.setattr(stock, "PADRE", tmp_path)
    raiz = tmp_path / "wb315-g54-01"
    (raiz / "controller").mkdir(parents=True)
    real = tmp_path / "real"
    real.mkdir()
    with pytest.raises(ValueError):
        stock.SalidaStock(real, RUN, START)
    with pytest.raises(ValueError):
        portable.Salida(raiz, RUN, START)
    orden = stock.SalidaStock(raiz, RUN, START)
    orden.solicitar()
    assert orden.solicitada()
    assert not stock.SalidaStock(raiz, START, RUN).solicitada()


@pytest.mark.parametrize("estado", ["listo", "ausente", "otra-copia", "otro-perfil"])
def test_juego_solo_se_consulta_al_iniciar_la_ui(tmp_path, monkeypatch, estado):
    """En MO2 2.5.2 managedGame() es nulo en init y se informa al iniciar la interfaz."""
    import ast
    import pathlib
    from types import SimpleNamespace
    from unittest.mock import Mock

    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import runtime, vista_stock
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import HandleAssignLauncher

    monkeypatch.setattr(vista_stock, "PADRE", tmp_path)
    raiz = tmp_path / "wb315-g54-03"
    mo = raiz / "instances" / RUN / "mo2"
    juego = raiz / "runs" / RUN / "game"
    mo.mkdir(parents=True)
    juego.mkdir(parents=True)

    def validar(r, m, j):
        if (r, m, j) != (raiz, mo, juego):
            raise ValueError("instancia errónea")
        return RUN

    monkeypatch.setattr(vista_stock, "validar", validar)
    plugin = Path(runtime.__file__).with_name("plugin.py")
    cls = next(
        n
        for n in ast.parse(plugin.read_text("utf8")).body
        if isinstance(n, ast.ClassDef) and n.name == "SkyClawBridgePlugin"
    )
    metodos = [
        n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in {"_configurar_proveedor", "_start_client"}
    ]
    contexto = {
        "__file__": str(mo / "plugins/skyclaw_bridge/plugin.py"),
        "pathlib": pathlib,
        "mobase": SimpleNamespace(IOrganizer=object),
        "vista_stock": vista_stock,
        "HandleAssignLauncher": HandleAssignLauncher,
        "LATE_ASSIGN_V1": "late_assign_v1",
        "_qt_warning": Mock(),
        "_qt_info": Mock(),
    }
    exec(compile(ast.Module(body=metodos, type_ignores=[]), str(plugin), "exec"), contexto)
    org = Mock()
    org.managedGame.return_value = None
    instancia = SimpleNamespace(_client=Mock(), _organizer=org)
    assert contexto["_configurar_proveedor"](instancia, {"stock_launch": START}, org) == "late_assign_v1"
    org.managedGame.assert_not_called()
    instancia._client.start.assert_not_called()
    if estado != "ausente":
        game = Mock()
        game.gameDirectory.return_value.absolutePath.return_value = str(juego if estado != "otra-copia" else tmp_path)
        org.managedGame.return_value = game
    org.profileName.return_value = "Otro" if estado == "otro-perfil" else "WB315RC"
    contexto["_start_client"](instancia)
    if estado == "listo":
        instancia._client.start.assert_called_once_with()
        contexto["_qt_warning"].assert_not_called()
    else:
        instancia._client.start.assert_not_called()
        contexto["_qt_warning"].assert_called_once()
