"""Superficie mutante del driver desatendido (#661 P3): aislamiento y proceso descartable.

Tres familias de anclas:

* **Dónde pueden aparecer las primitivas.** ``SetValue``/``Invoke`` sólo en
  ``dyndolod_uia_driver_windows.py`` — se recorre TODO ``sky_claw/`` por AST, no
  una lista de archivos — y las primitivas de inyección Win32 en ningún lado.
* **El worker es un proceso, no un hilo.** Se corre el helper REAL en Linux
  (responde ``UIA_NO_DISPONIBLE`` sin actuar) y un helper colgado para probar el
  deadline duro.
* **Wiring del binario congelado.** ``__main__`` despacha el flag antes de
  importar la app y el spec declara los módulos.
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import sys
import textwrap

import pytest

from sky_claw.local.tools.dyndolod_uia_driver import (
    EstadoDePaso,
    FaseDeObservacion,
    PedidoDePaso,
    ResultadoDePaso,
    TipoDePaso,
    resultado_de_paso_a_json,
)
from sky_claw.local.tools.dyndolod_uia_driver_ejecutor import (
    FLAG_HELPER_DRIVER_UIA,
    EjecutorDePasoPorHelper,
    comando_del_helper_driver,
)
from sky_claw.local.tools.dyndolod_uia_driver_windows import BackendUIAWindows, hresult_de
from sky_claw.local.tools.dyndolod_uia_preflight import UIANoDisponibleError
from tests.test_dyndolod_uia_preflight import PRIMITIVAS_MUTANTES

RAIZ = pathlib.Path(__file__).resolve().parents[1]
PAQUETE = RAIZ / "sky_claw"
BACKEND_MUTANTE = PAQUETE / "local" / "tools" / "dyndolod_uia_driver_windows.py"
HELPER = PAQUETE / "local" / "tools" / "dyndolod_uia_driver_helper.py"
MAIN = PAQUETE / "__main__.py"
SPEC = RAIZ / "sky_claw.spec"

#: Las ÚNICAS primitivas mutantes autorizadas, y el único archivo que puede
#: nombrarlas. Congelado por igualdad literal.
PRIMITIVAS_AUTORIZADAS: frozenset[str] = frozenset({"SetValue", "Invoke"})

#: Inyección de input / mensajes Win32: el rig PR-580 automatizó con
#: ``WM_SETTEXT``/``BM_CLICK`` y #661 lo dejó explícitamente FUERA del runtime.
PRIMITIVAS_WIN32_PROHIBIDAS: frozenset[str] = frozenset(
    {
        "SendInput",
        "keybd_event",
        "mouse_event",
        "PostMessage",
        "PostMessageW",
        "SendMessage",
        "SendMessageW",
        "SetWindowText",
        "SetWindowTextW",
        "SetForegroundWindow",
        "WM_SETTEXT",
        "BM_CLICK",
        # Teclado sintético de alto nivel (WScript/pywinauto): prohibido en TODO el paquete, no solo en la
        # superficie UIA (condición del propietario al aceptar la excepción de abajo, #1198).
        "SendKeys",
        "send_keys",
    }
)

#: Excepción ACOTADA, por archivo y por primitiva, congelada por igualdad literal (decisión del propietario, PR-I
#: PR 2, #1198). Motivo único: SSEEdit 4.1.5f lanzado headless con ``-script:`` (solo LECTURA) entra en el modo
#: ``SSEScript 4.1.5f`` y no termina solo: abre el modal ``TfrmModuleSelect`` y ``-autoexit`` no lo cierra al
#: terminar el script. El monitor postea ``BM_CLICK`` al ``OK`` de ese modal y ``WM_CLOSE`` al ``TfrmMain``, y SOLO a
#: ventanas con ``pid == target_pid`` (en el código, ``self._pid``: el PID del hijo que entrega ``run_capture``),
#: re-validado con ``GetWindowThreadProcessId`` antes de cada post. No usa UI Automation, ni ``SendKeys``,
#: ``SendInput``, ``keybd_event``, ``mouse_event`` o ``SetForegroundWindow``, ni escribe texto (lo fija
#: ``test_el_modulo_autorizado_no_usa_ui_automation_ni_input_sintetico``), y no toca DynDOLOD: lo que #661 dejó
#: fuera sigue fuera. Agregar un archivo o una primitiva a esta tabla es otra decisión del propietario, no un fix.
PRIMITIVAS_WIN32_AUTORIZADAS_POR_ARCHIVO: dict[str, frozenset[str]] = {
    "sky_claw/local/xedit/_script_lifecycle.py": frozenset({"PostMessageW", "BM_CLICK"}),
}

#: Paquetes de UI Automation / automatización de GUI. Un módulo de la excepción Win32 no importa ninguno.
PAQUETES_DE_AUTOMATIZACION_DE_GUI: frozenset[str] = frozenset(
    {
        "comtypes",
        "pywinauto",
        "uiautomation",
        "win32api",
        "win32gui",
        "win32con",
        "win32process",
        "win32com",
        "pythoncom",
        "pywintypes",
    }
)

#: Cargadores de DLL por nombre: cualquiera de estos en un módulo de la excepción escaparía del censo de abajo.
_CARGADORES_IMPLICITOS: frozenset[str] = frozenset(
    {
        "windll",
        "oledll",
        "cdll",
        "pydll",
        "LoadLibrary",
        "LoadLibraryA",
        "LoadLibraryW",
        "LoadLibraryExA",
        "LoadLibraryExW",
    }
)
_CONSTRUCTORES_DE_DLL: frozenset[str] = frozenset({"WinDLL", "CDLL", "OleDLL", "PyDLL"})

SHA_TEXGEN = "0939bc8f8cbae2e1b38f17d56fecd1b7a941dade0554e944886bd7f5c4807a62"


def _nombres_de_codigo(archivo: pathlib.Path) -> set[str]:
    """Identificadores, atributos, defs y literales NO-docstring del archivo."""
    arbol = ast.parse(archivo.read_text(encoding="utf-8"))
    docstrings: set[int] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            cuerpo = nodo.body
            if cuerpo and isinstance(cuerpo[0], ast.Expr) and isinstance(cuerpo[0].value, ast.Constant):
                docstrings.add(id(cuerpo[0].value))
    encontrados: set[str] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Attribute):
            encontrados.add(nodo.attr)
        elif isinstance(nodo, ast.Name):
            encontrados.add(nodo.id)
        elif isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            encontrados.add(nodo.name)
        elif isinstance(nodo, ast.Constant) and isinstance(nodo.value, str) and id(nodo) not in docstrings:
            encontrados.add(nodo.value)
    return encontrados


def test_el_detector_ve_las_primitivas_en_el_backend_mutante():
    # Sin esto el ancla de abajo podría pasar por no ver nada.
    assert PRIMITIVAS_AUTORIZADAS.issubset(_nombres_de_codigo(BACKEND_MUTANTE))


def test_setvalue_e_invoke_solo_viven_en_el_backend_mutante():
    culpables = {}
    for archivo in sorted(PAQUETE.rglob("*.py")):
        if archivo == BACKEND_MUTANTE:
            continue
        nombrados = _nombres_de_codigo(archivo) & PRIMITIVAS_AUTORIZADAS
        if nombrados:
            culpables[str(archivo.relative_to(RAIZ))] = sorted(nombrados)
    assert culpables == {}


def test_el_backend_mutante_no_nombra_ninguna_otra_primitiva():
    otras = (PRIMITIVAS_MUTANTES | PRIMITIVAS_WIN32_PROHIBIDAS) - PRIMITIVAS_AUTORIZADAS
    assert _nombres_de_codigo(BACKEND_MUTANTE) & otras == set()


def test_ninguna_primitiva_de_inyeccion_win32_vive_en_el_paquete():
    culpables = {}
    for archivo in sorted(PAQUETE.rglob("*.py")):
        nombrados = _nombres_de_codigo(archivo) & PRIMITIVAS_WIN32_PROHIBIDAS
        if nombrados:
            culpables[archivo.relative_to(RAIZ).as_posix()] = sorted(nombrados)
    # Igualdad literal: la excepción no puede crecer en silencio (otra primitiva u otro archivo rompe el ancla) ni
    # quedar huérfana (si el monitor deja de nombrarlas, la tabla se achica a mano).
    assert culpables == {ruta: sorted(prims) for ruta, prims in PRIMITIVAS_WIN32_AUTORIZADAS_POR_ARCHIVO.items()}


def test_la_excepcion_win32_no_autoriza_inyeccion_de_input_ni_texto():
    # Lo que #661 sacó del runtime (UIA, input sintético, foco, escribir texto) no se puede autorizar por esta tabla.
    nunca = PRIMITIVAS_MUTANTES | {
        "SendKeys",
        "send_keys",
        "SendInput",
        "keybd_event",
        "mouse_event",
        "SetForegroundWindow",
        "WM_SETTEXT",
        "SetWindowText",
        "SetWindowTextW",
    }
    for ruta, prims in PRIMITIVAS_WIN32_AUTORIZADAS_POR_ARCHIVO.items():
        assert prims <= PRIMITIVAS_WIN32_PROHIBIDAS, ruta
        assert not (prims & nunca), (ruta, sorted(prims & nunca))


def _bibliotecas_nativas_cargadas(arbol: ast.AST) -> set[str]:
    """Nombre (casefold, sin ``.dll``) de cada DLL que el árbol carga con ``WinDLL``/``CDLL``/``OleDLL``/``PyDLL``.

    Un argumento que no es un literal se reporta como ``<dinámica>``: una DLL elegida en runtime no se audita.
    """
    cargadas: set[str] = set()
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.Call):
            continue
        func = nodo.func
        nombre = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
        if nombre not in _CONSTRUCTORES_DE_DLL:
            continue
        primero = nodo.args[0] if nodo.args else None
        if isinstance(primero, ast.Constant) and isinstance(primero.value, str):
            cargadas.add(primero.value.casefold().removesuffix(".dll"))
        else:
            cargadas.add("<dinámica>")
    return cargadas


@pytest.mark.parametrize(
    ("fuente", "esperado"),
    [
        ('import ctypes\nctypes.WinDLL("user32", use_last_error=True)\n', {"user32"}),
        ('from ctypes import WinDLL\nWinDLL("UIAutomationCore.dll")\n', {"uiautomationcore"}),
        ("import ctypes\nctypes.OleDLL(nombre)\n", {"<dinámica>"}),
        ('import ctypes\nctypes.CDLL("kernel32")\n', {"kernel32"}),
        ("import ctypes\nx = 1\n", set()),
    ],
)
def test_el_detector_de_dlls_cargadas(fuente, esperado):
    # El ancla de abajo no puede pasar por no ver nada.
    assert _bibliotecas_nativas_cargadas(ast.parse(fuente)) == esperado


@pytest.mark.parametrize("ruta", sorted(PRIMITIVAS_WIN32_AUTORIZADAS_POR_ARCHIVO))
def test_el_modulo_autorizado_no_usa_ui_automation_ni_input_sintetico(ruta):
    """Condición del propietario para la excepción (#1198): el módulo autorizado no usa UI Automation, ni
    ``SendKeys``/``SendInput``/``keybd_event``/``mouse_event``/``SetForegroundWindow``, y solo carga ``user32``."""
    archivo = RAIZ / ruta
    nombres = _nombres_de_codigo(archivo)
    assert PRIMITIVAS_WIN32_AUTORIZADAS_POR_ARCHIVO[ruta] <= nombres, "el detector no ve nada: el ancla pasaría vacía"
    # Patrones UIA (COM y envoltorios), teclado/mouse sintético, foco y despacho dinámico que los evadiría.
    assert nombres & PRIMITIVAS_MUTANTES == set(), sorted(nombres & PRIMITIVAS_MUTANTES)
    assert not [n for n in nombres if "uiautomation" in n.casefold()], "el módulo nombra UI Automation"
    assert nombres & _CARGADORES_IMPLICITOS == set(), sorted(nombres & _CARGADORES_IMPLICITOS)
    arbol = ast.parse(archivo.read_text(encoding="utf-8"))
    raices = {modulo.split(".")[0] for modulo in _modulos_importados(arbol)}
    assert raices & PAQUETES_DE_AUTOMATIZACION_DE_GUI == set(), sorted(raices & PAQUETES_DE_AUTOMATIZACION_DE_GUI)
    assert _bibliotecas_nativas_cargadas(arbol) == {"user32"}


def _modulos_importados(arbol: ast.AST) -> set[str]:
    """Todo módulo que el árbol importa, con su nombre COMPLETO, por cualquiera de las formas de importar.

    Mirar solo ``ImportFrom.module`` deja pasar dos: ``import a.b.c`` (``ast.Import``) y ``from a.b import c``, que
    importa ``a.b.c`` pero cuyo ``module`` es ``a.b`` y el módulo real está en los ``names`` (review CodeRabbit #907).
    """
    modulos: set[str] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            modulos.update(alias.name for alias in nodo.names)
        elif isinstance(nodo, ast.ImportFrom) and nodo.module:
            modulos.add(nodo.module)
            modulos.update(f"{nodo.module}.{alias.name}" for alias in nodo.names if alias.name != "*")
    return modulos


def _importa_al_driver(arbol: ast.AST) -> bool:
    return any("dyndolod_uia_driver" in modulo for modulo in _modulos_importados(arbol))


@pytest.mark.parametrize(
    "modulo",
    ["dyndolod_uia_preflight.py", "dyndolod_uia_windows.py", "dyndolod_uia_gate.py", "dyndolod_uia_helper.py"],
)
def test_la_superficie_read_only_no_importa_al_driver(modulo):
    # El hermano del chequeo de los scripts: los módulos de solo lectura del paquete, con el MISMO detector de formas.
    importados = _modulos_importados(ast.parse((PAQUETE / "local" / "tools" / modulo).read_text(encoding="utf-8")))
    assert not any("dyndolod_uia_driver" in m for m in importados), sorted(importados)
    assert not any("dyndolod_uia_contrato" in m for m in importados), sorted(importados)


def test_el_backend_no_importa_comtypes_en_tope_de_modulo():
    arbol = ast.parse(BACKEND_MUTANTE.read_text(encoding="utf-8"))
    for nodo in arbol.body:
        if isinstance(nodo, ast.Import):
            assert all(not alias.name.startswith("comtypes") for alias in nodo.names)
        if isinstance(nodo, ast.ImportFrom):
            assert not (nodo.module or "").startswith("comtypes")


@pytest.mark.skipif(sys.platform == "win32", reason="en Windows el backend se construye de verdad")
def test_fuera_de_windows_el_backend_no_se_construye():
    with pytest.raises(UIANoDisponibleError):
        BackendUIAWindows()


def test_hresult_de_conserva_el_codigo_exacto():
    class COMError(Exception):
        pass

    assert hresult_de(COMError(-2146233079, "texto", None)) == f"COMError {hex(-2146233079)}"
    assert hresult_de(OSError(5, "acceso")) == "OSError 5"
    assert hresult_de(COMError("sin codigo")) == "COMError COMError"


def test_el_helper_productivo_usa_el_backend_real():
    nombres = _nombres_de_codigo(HELPER)
    assert "construir_backend_windows" in nombres
    assert "ejecutar_paso_sincrono" in nombres
    assert "LocalizadorPsutil" in nombres


def test_el_comando_del_helper_cubre_el_modo_congelado(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert comando_del_helper_driver() == (sys.executable, "-m", "sky_claw.local.tools.dyndolod_uia_driver_helper")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert comando_del_helper_driver() == (sys.executable, FLAG_HELPER_DRIVER_UIA)


def test_el_flag_del_driver_es_distinto_del_gate_read_only():
    from sky_claw.local.tools.dyndolod_uia_ejecutor import FLAG_HELPER_UIA

    assert FLAG_HELPER_DRIVER_UIA != FLAG_HELPER_UIA


def test_el_main_despacha_el_driver_antes_de_importar_la_app():
    arbol = ast.parse(MAIN.read_text(encoding="utf-8"))

    def _menciona(nodo: ast.AST, nombre: str) -> bool:
        return any(isinstance(hijo, ast.Name) and hijo.id == nombre for hijo in ast.walk(nodo))

    linea_flag = next(
        (n.lineno for n in ast.walk(arbol) if isinstance(n, ast.If) and _menciona(n.test, "FLAG_HELPER_DRIVER_UIA")),
        None,
    )
    assert linea_flag is not None
    linea_app = min(
        (
            n.lineno
            for n in ast.walk(arbol)
            if isinstance(n, ast.ImportFrom) and n.module is not None and n.module.startswith("sky_claw.app")
        ),
        default=10**9,
    )
    assert linea_flag < linea_app


@pytest.mark.parametrize(
    "modulo",
    [
        "sky_claw.local.tools.dyndolod_uia_driver_ejecutor",
        "sky_claw.local.tools.dyndolod_uia_driver_helper",
        "sky_claw.local.tools.dyndolod_uia_driver_windows",
    ],
)
def test_el_spec_congelado_declara_el_worker_del_driver(modulo):
    assert f'"{modulo}"' in SPEC.read_text(encoding="utf-8")


# =============================================================================
# Proceso descartable real
# =============================================================================


def _pedido(**cambios: object) -> PedidoDePaso:
    base: dict[str, object] = {
        "tipo": TipoDePaso.OBSERVAR,
        "tool": "TexGen",
        "exe_sha256": SHA_TEXGEN,
        "modo_de_juego": "SSE",
        "pid": 4242,
        "ejecutable": r"C:\Modding\DynDOLOD\TexGenx64.exe",
        "timeout_segundos": 0.5,
        "intervalo_segundos": 0.1,
        "fase": FaseDeObservacion.ARRANQUE,
        "accion_esperada": "texgen_start",
    }
    base.update(cambios)
    return PedidoDePaso(**base)  # type: ignore[arg-type]


@pytest.mark.skipif(sys.platform == "win32", reason="en Windows el helper real observaría de verdad")
async def test_el_helper_real_en_linux_responde_uia_no_disponible_sin_actuar():
    ejecutor = EjecutorDePasoPorHelper(gracia_externa_segundos=60.0)
    resultado = await ejecutor.ejecutar(
        _pedido(tipo=TipoDePaso.INVOCAR, fase=None, accion_esperada=None, accion_id="texgen_start")
    )
    assert resultado.estado is EstadoDePaso.UIA_NO_DISPONIBLE
    assert resultado.invocado is False


def _script(tmp_path: pathlib.Path, cuerpo: str) -> tuple[str, ...]:
    ruta = tmp_path / "helper_falso.py"
    ruta.write_text(textwrap.dedent(cuerpo), encoding="utf-8")
    return (sys.executable, str(ruta))


async def test_un_helper_colgado_se_mata_al_vencer_el_deadline_duro(tmp_path):
    comando = _script(tmp_path, "import time\ntime.sleep(60)\n")
    ejecutor = EjecutorDePasoPorHelper(comando=comando, gracia_externa_segundos=0.5)
    inicio = asyncio.get_running_loop().time()
    resultado = await ejecutor.ejecutar(_pedido(timeout_segundos=0.1, intervalo_segundos=0.1))
    assert resultado.estado is EstadoDePaso.SIN_RESPUESTA
    assert asyncio.get_running_loop().time() - inicio < 20


async def test_un_helper_que_sale_con_error_es_sin_respuesta(tmp_path):
    comando = _script(tmp_path, "import sys\nsys.stderr.write('boom')\nsys.exit(3)\n")
    resultado = await EjecutorDePasoPorHelper(comando=comando).ejecutar(_pedido())
    assert resultado.estado is EstadoDePaso.SIN_RESPUESTA
    assert "boom" in resultado.detalle


async def test_un_helper_que_devuelve_basura_es_sin_respuesta(tmp_path):
    comando = _script(
        tmp_path,
        """
        import pathlib, sys
        (pathlib.Path(sys.argv[1]) / "resultado_paso.json").write_text("{no json", encoding="utf-8")
        """,
    )
    resultado = await EjecutorDePasoPorHelper(comando=comando).ejecutar(_pedido())
    assert resultado.estado is EstadoDePaso.SIN_RESPUESTA


async def test_una_instantanea_de_otro_pid_es_sin_respuesta(tmp_path):
    ajeno = json.loads(resultado_de_paso_a_json(ResultadoDePaso(estado=EstadoDePaso.OK)))
    ajeno["instantanea"] = {"pid": 1, "ventanas": [], "valor_output": None}
    comando = _script(
        tmp_path,
        f"""
        import pathlib, sys
        (pathlib.Path(sys.argv[1]) / "resultado_paso.json").write_text({json.dumps(json.dumps(ajeno))}, encoding="utf-8")
        """,
    )
    resultado = await EjecutorDePasoPorHelper(comando=comando).ejecutar(_pedido())
    assert resultado.estado is EstadoDePaso.SIN_RESPUESTA


async def test_el_helper_lee_el_pedido_y_el_canal_se_borra(tmp_path):
    registro = tmp_path / "visto.txt"
    comando = _script(
        tmp_path,
        f"""
        import json, pathlib, sys
        directorio = pathlib.Path(sys.argv[1])
        pedido = json.loads((directorio / "paso.json").read_text(encoding="utf-8"))
        pathlib.Path({str(registro)!r}).write_text(str(directorio) + "|" + pedido["tipo"], encoding="utf-8")
        (directorio / "resultado_paso.json").write_text({json.dumps(resultado_de_paso_a_json(ResultadoDePaso(estado=EstadoDePaso.PLAZO_AGOTADO)))}, encoding="utf-8")
        """,
    )
    resultado = await EjecutorDePasoPorHelper(comando=comando).ejecutar(_pedido())
    assert resultado.estado is EstadoDePaso.PLAZO_AGOTADO
    directorio, tipo = registro.read_text(encoding="utf-8").split("|")
    assert tipo == "OBSERVAR"
    assert not pathlib.Path(directorio).exists()


# ---------------------------------------------------------------------------
# Los scripts de MEDICIÓN (H-8): solo lectura, y la familia está enumerada
# ---------------------------------------------------------------------------

SCRIPTS = RAIZ / "scripts"
#: Los scripts que importan la superficie UIA. Congelado por igualdad: uno nuevo rompe el ancla hasta que se audita.
SCRIPTS_QUE_TOCAN_LA_SUPERFICIE_UIA = {"dyndolod_medir_contrato_uia.py"}
#: Lo que un script de medición puede pedirle al puerto de observación: solo enumerar ventanas y controles.
METODOS_DE_LECTURA_PERMITIDOS_AL_SCRIPT = {"ventanas_de_proceso", "controles_de_ventana"}
#: Todos los métodos del puerto ``ObservadorUIA`` (tres, los tres de lectura).
METODOS_DEL_PUERTO = {"ventanas_de_proceso", "controles_de_ventana", "leer_valor"}


def _scripts_que_importan_la_superficie_uia(directorio: pathlib.Path = SCRIPTS) -> set[str]:
    encontrados: set[str] = set()
    for archivo in sorted(directorio.glob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        if any(modulo.startswith("sky_claw.local.tools.dyndolod_uia_") for modulo in _modulos_importados(arbol)):
            encontrados.add(archivo.name)
    return encontrados


def test_los_scripts_que_tocan_la_superficie_uia_estan_congelados():
    assert _scripts_que_importan_la_superficie_uia() == SCRIPTS_QUE_TOCAN_LA_SUPERFICIE_UIA


@pytest.mark.parametrize("script", sorted(SCRIPTS_QUE_TOCAN_LA_SUPERFICIE_UIA))
def test_un_script_de_medicion_no_nombra_ninguna_primitiva_que_actue_ni_importa_al_driver(script):
    nombres = _nombres_de_codigo(SCRIPTS / script)
    assert "ventanas_de_proceso" in nombres, "el detector no ve nada: el ancla pasaría vacía"
    prohibidas = PRIMITIVAS_MUTANTES | PRIMITIVAS_WIN32_PROHIBIDAS | PRIMITIVAS_AUTORIZADAS
    assert nombres & prohibidas == set(), sorted(nombres & prohibidas)
    arbol = ast.parse((SCRIPTS / script).read_text(encoding="utf-8"))
    assert not _importa_al_driver(arbol), sorted(m for m in _modulos_importados(arbol) if "dyndolod_uia_driver" in m)


@pytest.mark.parametrize("script", sorted(SCRIPTS_QUE_TOCAN_LA_SUPERFICIE_UIA))
def test_un_script_de_medicion_solo_le_pide_al_puerto_enumerar_ventanas_y_controles(script):
    arbol = ast.parse((SCRIPTS / script).read_text(encoding="utf-8"))
    llamados = {
        n.func.attr
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in METODOS_DEL_PUERTO
    }
    assert llamados == METODOS_DE_LECTURA_PERMITIDOS_AL_SCRIPT


# --- Review CodeRabbit #907: el detector tiene que ver TODAS las formas de importar ---------------------------------

FORMAS_DE_IMPORTAR_EL_DRIVER = {
    "from_modulo": "from sky_claw.local.tools.dyndolod_uia_driver import clasificar_pantalla",
    "import_modulo": "import sky_claw.local.tools.dyndolod_uia_driver",
    "import_como": "import sky_claw.local.tools.dyndolod_uia_driver as driver",
    "from_paquete": "from sky_claw.local.tools import dyndolod_uia_driver",
    "from_paquete_como": "from sky_claw.local.tools import dyndolod_uia_driver as driver",
    "from_paquete_varios": "from sky_claw.local.tools import dyndolod_uia_windows, dyndolod_uia_driver",
}
FORMAS_DE_IMPORTAR_LA_SUPERFICIE = {
    "from_modulo": "from sky_claw.local.tools.dyndolod_uia_windows import construir_observador_windows",
    "import_modulo": "import sky_claw.local.tools.dyndolod_uia_windows",
    "from_paquete": "from sky_claw.local.tools import dyndolod_uia_windows",
}


@pytest.mark.parametrize("fuente", FORMAS_DE_IMPORTAR_EL_DRIVER.values(), ids=FORMAS_DE_IMPORTAR_EL_DRIVER.keys())
def test_el_detector_ve_el_driver_importado_de_cualquier_forma(fuente):
    assert _importa_al_driver(ast.parse(fuente))


@pytest.mark.parametrize(
    "fuente",
    [
        "import os",
        "from sky_claw.local.tools import dyndolod_uia_windows",
        "from sky_claw.local.tools.dyndolod_uia_preflight import X",
    ],
)
def test_el_detector_no_confunde_la_superficie_de_lectura_con_el_driver(fuente):
    assert not _importa_al_driver(ast.parse(fuente))


@pytest.mark.parametrize(
    "fuente", FORMAS_DE_IMPORTAR_LA_SUPERFICIE.values(), ids=FORMAS_DE_IMPORTAR_LA_SUPERFICIE.keys()
)
def test_el_ancla_de_la_familia_ve_un_script_nuevo_que_importa_la_superficie_de_cualquier_forma(tmp_path, fuente):
    """Un script nuevo que importe la superficie UIA por cualquiera de las formas rompe el congelamiento."""
    (tmp_path / "nuevo.py").write_text(fuente + "\n", encoding="utf-8")
    (tmp_path / "ajeno.py").write_text("import os\n", encoding="utf-8")

    assert _scripts_que_importan_la_superficie_uia(tmp_path) == {"nuevo.py"}
