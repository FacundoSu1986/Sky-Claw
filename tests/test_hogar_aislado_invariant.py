"""Ancla: ningún proceso de la suite llega a la carpeta real del usuario (``~/.sky_claw``).

El mecanismo y su porqué están en ``tests/_hogar_aislado.py``. Acá se lo sostiene enumerando, no con un test por cada
escritor que ya apareció:

* **Un hijo nuevo no se escapa.** Hereda el entorno aislado sin que su test haga nada; si su ``env=`` lleva al hogar
  real, la guarda corta el lanzamiento y falla ese test. No hay lista de lanzadores que mantener: pasan todos por ahí.
* **Una forma nueva de lanzar procesos rompe** ``test_cada_forma_de_lanzar_procesos_tiene_su_receta``. Escribirle la
  receta la mete en los dos tests de comportamiento: el hijo nace en el hogar aislado y la guarda lo ve.
* **Un uso nuevo del hogar real rompe** ``test_los_que_usan_el_hogar_real_son_estos``: es una excepción y se decide.

Límite: la guarda no ve un proceso creado con ``ctypes`` si quien lo crea no lo avisa con ``sys.audit``. Hoy hay dos:

* ``usvfsCreateProcessHooked`` (``tests/_usvfs_native_fixture.py``, solo en la VM del gate) recibe el entorno aislado;
* ``CreateProcessWithTokenW`` (W01 de ``test_runtime_vault_operator_verifier.py``) arranca con el perfil de la cuenta, pero
  solo corre ``cmd.exe /c exit 0``.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import multiprocessing
import os
import pathlib
import re
import runpy
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest

from sky_claw.app.security.known_folders import directorio_de_perfil_de_la_cuenta
from sky_claw.config import Config
from tests.conftest import HOGAR

RAIZ = pathlib.Path(__file__).resolve().parents[1]

#: Lo que crea un proceso en la biblioteca estándar: es el universo del censo, no la lista de lo que se usa. ``os.fork``
#: queda afuera porque su hijo es una copia de este proceso, con el entorno ya aislado.
_LANZADORES = re.compile(
    r"subprocess\.(?:run|call|check_call|check_output|getoutput|getstatusoutput|Popen)"
    r"|asyncio\.(?:subprocess\.)?create_subprocess_(?:exec|shell)"
    r"|os\.(?:system|popen|startfile|spawn\w+|exec[lv]\w*|posix_spawnp?)"
    r"|multiprocessing\.(?:get_context|Process|Pool|Manager)"
    r"|concurrent\.futures\.(?:process\.)?ProcessPoolExecutor"
    r"|pty\.spawn|_winapi\.CreateProcess"
)

#: Quién usa el hogar REAL y cuántas veces. No es una lista para sumarse: cada entrada es una excepción que se decidió.
USOS_DEL_HOGAR_REAL = {
    # Solo lectura: compara contra las rutas de los worktrees que Codex registra en ``~/.codex``.
    "tests/test_worktree_convention_invariant.py": {"HOGAR.real": 1},
    # Smoke a pedido, nunca en CI: su sujeto es la instalación real de MO2 y del bridge de xEdit.
    "tests/test_xedit_bridge_smoke_real.py": {"HOGAR.restaurado": 1},
}


# --------------------------------------------------------------------------- recetas: una por forma de lanzar un proceso


async def _con_asyncio(guion: pathlib.Path) -> None:
    proceso = await asyncio.create_subprocess_exec(sys.executable, str(guion))
    assert await proceso.wait() == 0


def _con_multiprocessing(guion: pathlib.Path) -> None:
    # El destino es de la biblioteca estándar para que el hijo no reimporte este módulo y, con él, un conftest que aísla.
    proceso = multiprocessing.get_context("spawn").Process(target=runpy.run_path, args=(str(guion),))
    proceso.start()
    proceso.join(60)
    assert proceso.exitcode == 0


def _con_os_system(guion: pathlib.Path) -> None:
    orden = f'"{sys.executable}" "{guion}"'
    assert os.system(f'"{orden}"' if sys.platform == "win32" else orden) == 0


def _con_popen(guion: pathlib.Path) -> None:
    with subprocess.Popen([sys.executable, str(guion)]) as proceso:
        assert proceso.wait(60) == 0


RECETAS: dict[str, Callable[[pathlib.Path], object]] = {
    "asyncio.create_subprocess_exec": lambda guion: asyncio.run(_con_asyncio(guion)),
    "multiprocessing.get_context": _con_multiprocessing,
    "os.system": _con_os_system,
    "subprocess.Popen": _con_popen,
    "subprocess.check_output": lambda guion: subprocess.check_output([sys.executable, str(guion)]),
    "subprocess.run": lambda guion: subprocess.run([sys.executable, str(guion)], check=True),
}

#: Cada camino al hogar real por separado: si la guarda dejara de mirar uno, solo su caso lo delata. ``None`` la borra.
CAMINOS_AL_HOGAR_REAL: dict[str, dict[str, str | None]] = (
    {
        "USERPROFILE": {"USERPROFILE": str(HOGAR.real)},
        "HOME": {"HOME": str(HOGAR.real)},
        "HOMEDRIVE+HOMEPATH": {
            "HOMEDRIVE": HOGAR.real.drive,
            "HOMEPATH": str(HOGAR.real)[len(HOGAR.real.drive) :],
        },
        "LOCALAPPDATA": {"LOCALAPPDATA": str(HOGAR.real / "AppData" / "Local")},
        "APPDATA": {"APPDATA": str(HOGAR.real / "AppData" / "Roaming")},
    }
    if sys.platform == "win32"
    else {"HOME": {"HOME": str(HOGAR.real)}, "sin HOME": {"HOME": None}}
)


@pytest.fixture()
def guion(tmp_path: pathlib.Path) -> pathlib.Path:
    """Un hijo que deja escrito, al lado suyo, qué hogar le tocó."""
    ruta = tmp_path / "hijo.py"
    ruta.write_text(
        "import pathlib\n"
        "pathlib.Path(__file__).with_suffix('.hogar').write_text(str(pathlib.Path.home()), encoding='utf-8')\n",
        encoding="utf-8",
    )
    return ruta


# --------------------------------------------------------------------------- censo


def _nombre_completo(nodo: ast.expr, importados: dict[str, str]) -> str | None:
    """``sp.run`` -> ``subprocess.run`` si el módulo hizo ``import subprocess as sp``; ``None`` si no viene de un import."""
    if isinstance(nodo, ast.Name):
        return importados.get(nodo.id)
    if isinstance(nodo, ast.Attribute) and (base := _nombre_completo(nodo.value, importados)):
        return f"{base}.{nodo.attr}"
    return None


def _referencias(archivo: pathlib.Path) -> Iterator[str]:
    """Todo lo importado que el archivo nombra, se llame o no (``lanzar = subprocess.Popen`` también cuenta)."""
    nodos = list(ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))))
    importados: dict[str, str] = {}
    for nodo in nodos:
        if isinstance(nodo, ast.Import):
            for alias in nodo.names:
                raiz = alias.name.partition(".")[0]
                importados[alias.asname or raiz] = alias.name if alias.asname else raiz
        elif isinstance(nodo, ast.ImportFrom):
            for alias in nodo.names:
                importados[alias.asname or alias.name] = f"{nodo.module or ''}.{alias.name}"
    for nodo in nodos:
        if isinstance(nodo, (ast.Name, ast.Attribute)) and (nombre := _nombre_completo(nodo, importados)):
            yield nombre


@pytest.fixture(scope="module")
def referencias() -> dict[str, Counter[str]]:
    """Archivo de ``tests/`` -> qué nombra (menos esta ancla)."""
    return {
        archivo.relative_to(RAIZ).as_posix(): Counter(_referencias(archivo))
        for archivo in sorted((RAIZ / "tests").rglob("*.py"))
        if archivo != pathlib.Path(__file__).resolve()
    }


def test_cada_forma_de_lanzar_procesos_tiene_su_receta(referencias: dict[str, Counter[str]]) -> None:
    """Una forma nueva obliga a escribirle una receta, que prueba que hereda el aislado y que la guarda la ve."""
    usadas = {nombre for nombres in referencias.values() for nombre in nombres if _LANZADORES.fullmatch(nombre)}
    assert usadas == set(RECETAS)


def test_los_que_usan_el_hogar_real_son_estos(referencias: dict[str, Counter[str]]) -> None:
    """Fuera de esta lista nadie necesita el hogar real. Sumar una entrada es aceptar un riesgo: decidilo, no la copies."""
    usos = {
        archivo: {
            uso[1]: veces
            for nombre, veces in nombres.items()
            if (uso := re.fullmatch(r".*\.(HOGAR\.(?:real|restaurado|_\w+))", nombre))
        }
        for archivo, nombres in referencias.items()
    }
    assert {archivo: uso for archivo, uso in usos.items() if uso} == USOS_DEL_HOGAR_REAL


def test_ningun_archivo_de_la_suite_instala_un_gancho_de_auditoria(referencias: dict[str, Counter[str]]) -> None:
    """No se puede quitar y hace fallar tests ajenos al azar (el porqué está en ``HogarDeSesion._poner_la_guarda``).

    Si un test lo necesita, que lo instale en un proceso hijo, como ``test_windows_onefile_census``.
    """
    assert [archivo for archivo, nombres in referencias.items() if nombres["sys.addaudithook"]] == []


# --------------------------------------------------------------------------- comportamiento


def _hogar_de_la_cuenta() -> pathlib.Path:
    """El que dice el sistema operativo para esta cuenta, sin mirar el entorno."""
    if sys.platform == "win32":
        perfil = directorio_de_perfil_de_la_cuenta()
        assert perfil is not None
        return pathlib.Path(perfil)
    import pwd

    return pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir)


def test_la_sesion_corre_en_un_hogar_que_no_es_el_de_la_cuenta() -> None:
    assert pathlib.Path.home() == HOGAR.raiz
    assert _hogar_de_la_cuenta() != HOGAR.raiz


def test_sky_claw_se_importo_con_el_hogar_ya_aislado() -> None:
    """Lo que se congela al importar (y lo que se deriva de eso) no se arregla después: importa el orden en el conftest."""
    assert HOGAR.importados_antes == []
    assert HOGAR.raiz / ".sky_claw" == Config.DEFAULT_CONFIG_DIR


@pytest.mark.parametrize("forma", sorted(RECETAS))
def test_el_hijo_nace_en_el_hogar_aislado(forma: str, guion: pathlib.Path) -> None:
    RECETAS[forma](guion)

    assert guion.with_suffix(".hogar").read_text(encoding="utf-8") == str(HOGAR.raiz)


@pytest.mark.parametrize("camino", sorted(CAMINOS_AL_HOGAR_REAL))
@pytest.mark.parametrize("forma", sorted(RECETAS))
def test_la_guarda_corta_al_hijo_que_iria_al_hogar_real(
    forma: str, camino: str, guion: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform != "win32" and forma == "multiprocessing.get_context":
        pytest.skip("en POSIX multiprocessing no emite evento de auditoría; el hijo hereda el entorno aislado")
    for variable, valor in CAMINOS_AL_HOGAR_REAL[camino].items():
        if valor is None:
            monkeypatch.delenv(variable)
        else:
            monkeypatch.setenv(variable, valor)

    # ``suppress(Exception)``: el código probado suele atrapar los fallos de un lanzamiento y este no se puede perder.
    with pytest.raises(pytest.fail.Exception, match="hogar REAL"), contextlib.suppress(Exception):
        RECETAS[forma](guion)

    assert not guion.with_suffix(".hogar").exists()


def test_la_guarda_mira_el_entorno_que_el_test_le_arma_al_hijo(guion: pathlib.Path) -> None:
    """El de pytest está aislado: el que lleva al hogar real es el ``env=`` propio."""
    entorno = {**os.environ, "USERPROFILE": str(HOGAR.real), "HOME": str(HOGAR.real)}

    with pytest.raises(pytest.fail.Exception, match="hogar REAL"):
        subprocess.run([sys.executable, str(guion)], env=entorno, check=False)

    assert not guion.with_suffix(".hogar").exists()


def test_la_guarda_ve_a_quien_crea_el_proceso_por_su_cuenta_y_lo_avisa() -> None:
    """``wb315_job`` y el smoke del ejecutable no usan ``subprocess``: llaman a ``CreateProcessW`` y lo avisan ellos."""
    entorno = {"USERPROFILE": str(HOGAR.real), "HOME": str(HOGAR.real)}

    with pytest.raises(pytest.fail.Exception, match="hogar REAL"):
        sys.audit("subprocess.Popen", sys.executable, sys.executable, None, entorno)


def test_dos_hilos_pueden_instalar_su_traza_a_la_vez() -> None:
    """Es lo que hace coverage en cada hilo que nace, y cada test arranca al menos uno (el de su límite de tiempo).

    Con un gancho de auditoría escrito en Python, en 3.11 uno de los dos muere con ``RuntimeError: Cannot install a
    trace function while another trace function is being installed``.
    """

    def instalar() -> None:
        # Tantas veces, para que se crucen también con la máquina cargada. El bucle es de C (``map``): lo único que puede
        # ceder el turno a mitad de camino es un gancho, y sin ninguno el test cuesta milésimas en cualquier sistema.
        list(map(sys.settrace, [None] * 200_000))

    intervalo = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        with ThreadPoolExecutor(2) as hilos:
            for instalacion in [hilos.submit(instalar) for _ in range(2)]:
                instalacion.result()
    finally:
        sys.setswitchinterval(intervalo)


def test_en_posix_la_guarda_corta_al_hijo_sin_home_y_deja_pasar_a_ldconfig(monkeypatch: pytest.MonkeyPatch) -> None:
    """La regla de POSIX, probada en cualquier plataforma: el job POSIX del CI no corre este archivo."""
    sin_home = {"LC_ALL": "C", "LANG": "C"}

    with monkeypatch.context() as parche:
        parche.setattr(sys, "platform", "linux")
        HOGAR._vigilar("subprocess.Popen", ("/sbin/ldconfig", ["/sbin/ldconfig", "-p"], None, sin_home))
        with pytest.raises(pytest.fail.Exception, match="HOME .ausente"):
            HOGAR._vigilar("subprocess.Popen", (sys.executable, [sys.executable], None, sin_home))


def test_restaurado_devuelve_el_hogar_real_solo_mientras_dura_el_bloque() -> None:
    lanzamiento = ("subprocess.Popen", (sys.executable, [], None, None))
    antes = dict(os.environ)

    with HOGAR.restaurado():
        assert pathlib.Path.home() == HOGAR.real
        HOGAR._vigilar(*lanzamiento)  # guarda apagada: no corta (y no se lanza nada de verdad)

    assert dict(os.environ) == antes


def test_git_autoriza_este_checkout_y_ningun_otro() -> None:
    """Git no opera sobre un checkout de otro dueño si nadie lo autorizó, y la configuración del usuario quedó afuera."""
    salida = subprocess.run(
        ["git", "config", "--global", "--get-all", "safe.directory"], capture_output=True, text=True, check=True
    ).stdout
    assert [pathlib.Path(linea) for linea in salida.splitlines()] == [RAIZ]


#: Las cuatro formas en que la suite escribía en el hogar real, con las mismas API que usaban los tests que lo hacían, y
#: la de git, que con ``GIT_CONFIG_GLOBAL`` en el entorno ignora ``HOME`` y escribe donde diga esa variable.
_ESCRITORES = """
import os
import pathlib
import subprocess
import sys

from sky_claw.config import Config, SystemPaths


def _dejar_huella(carpeta):
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / "huella").write_text("", encoding="utf-8")


def test_un_proceso_hijo():
    codigo = "from sky_claw.config import SystemPaths as S; S.runtime_state_dir().mkdir(parents=True, exist_ok=True)"
    subprocess.run([sys.executable, "-c", codigo], check=True)


def test_despues_de_deshacer_el_monkeypatch(monkeypatch):
    monkeypatch.undo()
    _dejar_huella(SystemPaths.runtime_state_dir())
    for variable in ("LOCALAPPDATA", "APPDATA"):
        _dejar_huella(pathlib.Path(os.environ.get(variable, pathlib.Path.home())) / "Programa")


def test_el_hogar_por_fuera_de_system_paths():
    _dejar_huella(pathlib.Path.home() / ".sky_claw" / "tokens")


def test_una_ruta_congelada_al_importar():
    _dejar_huella(Config.DEFAULT_CONFIG_DIR)
    pathlib.Path("hogar.txt").write_text(str(pathlib.Path.home()), encoding="utf-8")


def test_la_configuracion_global_de_git():
    subprocess.run(["git", "config", "--global", "skyclaw.huella", "1"], check=True)
"""


def test_una_sesion_entera_no_toca_el_hogar_que_recibe_ni_deja_el_suyo(tmp_path: pathlib.Path) -> None:
    """Con el conftest real, en un pytest hijo cuyo hogar de partida es un canario vacío."""
    canario, temporal, sesion = (tmp_path / nombre for nombre in ("canario", "temporal", "sesion"))
    for carpeta in (canario, temporal, sesion):
        carpeta.mkdir()
    (sesion / "test_escritores.py").write_text(_ESCRITORES, encoding="utf-8")
    entorno = {
        **os.environ,
        **dict.fromkeys(("USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA"), str(canario)),
        **dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(temporal)),
        "GIT_CONFIG_GLOBAL": str(canario / "gitconfig-del-usuario"),
        "PYTHONPATH": os.pathsep.join(filter(None, (str(RAIZ), os.environ.get("PYTHONPATH")))),
    }

    corrida = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.conftest", "-p", "no:cacheprovider", "test_escritores.py"],
        cwd=sesion,
        env=entorno,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=100,
        check=False,
    )

    # El código además del texto: el guard de hilos del conftest sale con 3 DESPUÉS de imprimir el resumen.
    assert (corrida.returncode, "5 passed" in corrida.stdout) == (0, True), corrida.stdout + corrida.stderr
    assert list(canario.iterdir()) == []
    assert not pathlib.Path((sesion / "hogar.txt").read_text(encoding="utf-8")).exists()
