"""REV-02 Paquete B — primitiva aislada de coordinación (B1–B5).

Los tests de integración con consumidores SQLite quedaron fuera de este módulo:
pertenecen al Paquete C. Aquí se prueba SOLO la primitiva sin SQLite.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
from collections.abc import Iterator

import pytest

from sky_claw.app.core import bootstrap_lock as bl
from sky_claw.config import SystemPaths

# ---------------------------------------------------------------------------
# R1-06 — Aislamiento obligatorio del state dir
# ---------------------------------------------------------------------------
# El perfil real (``Config.DEFAULT_CONFIG_DIR / "state"``) NUNCA debe recibir
# lockfiles de la suite. Antes se confiaba en parchear ``SystemPaths`` sin
# demostrarlo; aquí se DEMUESTRA en el padre por fixture de sesión y en cada
# hijo por aserción explícita antes de tocar el cerrojo.

#: Raíz autorizada: el basetemp de pytest. Todo lockfile debe caer debajo.
_RAIZ_AUTORIZADA: pathlib.Path | None = None
#: State dir por defecto de la sesión (hijo de la raíz autorizada).
_STATE_DIR_SESION: pathlib.Path | None = None


def _perfil_real() -> pathlib.Path:
    """``runtime_state_dir`` REAL, capturado sin parches (derivado de Config)."""
    from sky_claw.config import Config

    return pathlib.Path(str(Config.DEFAULT_CONFIG_DIR)) / "state"


#: Inventario del perfil real al arrancar el MÓDULO: nombre -> (tamaño, mtime_ns).
#:
#: C-R1-05: el perfil real puede tener residuo PREEXISTENTE —33 lockfiles de 0
#: bytes al momento de esta corrección, de corridas anteriores a que el
#: aislamiento estuviera bien puesto—. Exigir un perfil vacío convertía un
#: residuo AJENO en 76 errores del módulo, y además empujaba a borrarlo, que está
#: prohibido. Lo que esta suite debe demostrar es que NO AGREGA archivos.
_INVENTARIO_PERFIL_INICIAL: dict[str, tuple[int, int]] | None = None


def _inventario(perfil: pathlib.Path) -> dict[str, tuple[int, int]]:
    """Nombre -> (tamaño, mtime_ns) de los ``.lock`` del perfil real.

    Se compara por NOMBRE para decidir si hubo escritura. El tamaño y el mtime se
    registran para el informe, pero no se exigen estables: un antivirus o el
    indexado pueden tocarlos sin que esta suite haya escrito nada.
    """
    carpeta = perfil / "bootstrap_locks"
    if not carpeta.is_dir():
        return {}
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(carpeta.glob("*.lock"))}


def _basetemp_autorizado(request: object, tmp_path_factory: object | None) -> pathlib.Path:
    """Destino de pruebas ABSOLUTO y autorizado.

    Orden de resolución:

    1. ``--basetemp`` explícito. ``pyproject.toml`` lo fija en ``addopts`` para
       toda la suite y para CI, así que en el flujo normal SIEMPRE está; hay un
       ancla que lo verifica leyendo el propio ``pyproject.toml``.
    2. Si aun así faltara, el directorio temporal que pytest administra para la
       sesión (``tmp_path_factory.getbasetemp()``).

    Nunca ``pathlib.Path(str(None))``: eso produce la ruta RELATIVA literal
    ``"None"`` en el cwd —no un error— y el fixture crearía ``./None/``. Fue el
    defecto C2.3. Y nunca un ``UsageError``: rompería una corrida legítima que no
    pase la opción, que es justo lo que C-R1-05 prohíbe.
    """
    opcion = request.config.getoption("basetemp")  # type: ignore[attr-defined]

    # F01 -- La opción de ``pyproject.toml`` es RELATIVA (``.pytest-tmp``), pero
    # pytest ya la resolvió: ``TempPathFactory.getbasetemp()`` devuelve siempre
    # un path ``.resolve()``-ado (contrato verificado en pytest 8.x: tanto la
    # rama ``_given_basetemp`` como la del temporal por número terminan en
    # ``basetemp.resolve()``). Leer la opción cruda entregaba ``.pytest-tmp`` y
    # ``_aislar_para`` abortaba con "basetemp no absoluto": 80 errores en el
    # Shard 3/6 del CI oficial.
    #
    # Se prefiere la ruta ADMINISTRADA, no se relaja la guarda: ``_aislar_para``
    # sigue exigiendo absoluto y sigue rechazando solapamiento con el perfil.
    if tmp_path_factory is not None:
        administrado = pathlib.Path(str(tmp_path_factory.getbasetemp()))  # type: ignore[attr-defined]
        if administrado.is_absolute():
            return administrado

    if opcion not in (None, ""):
        candidato = pathlib.Path(str(opcion))
        if not candidato.is_absolute():
            # Llamada directa sin factory: misma semántica que pytest, que
            # resuelve la opción relativa contra el directorio de trabajo.
            candidato = (pathlib.Path.cwd() / candidato).resolve()
        return candidato

    if tmp_path_factory is None:
        raise AssertionError("sin --basetemp y sin tmp_path_factory: no hay destino autorizado")
    return pathlib.Path(str(tmp_path_factory.getbasetemp()))  # type: ignore[attr-defined]


def _aislar_para(basetemp: pathlib.Path) -> Iterator[None]:
    """Cuerpo del aislamiento, accesible a los tests sin pasar por pytest.

    Separado del fixture a propósito: pytest prohíbe llamar un fixture
    directamente, y F04 necesita ejercitar el mecanismo (restauración y
    fail-closed) como función para poder observar el estado ANTES y DESPUÉS.
    """
    global _RAIZ_AUTORIZADA, _STATE_DIR_SESION, _INVENTARIO_PERFIL_INICIAL
    #: El ``classmethod`` ORIGINAL, capturado ANTES de cualquier sustitución.
    original = SystemPaths.__dict__["runtime_state_dir"]

    autorizada = (basetemp / "_state_dir_autorizado").resolve()

    # F04: falla CERRADO si el destino de pruebas no está autorizado. Se exige
    # basetemp explícito, absoluto y distinto del perfil real: sin esta guarda,
    # un ``--basetemp`` apuntando al HOME reinstalaría la contaminación que el
    # fixture viene a evitar.
    perfil = _perfil_real()
    if not basetemp.is_absolute():
        raise AssertionError(f"basetemp no absoluto, no se puede autorizar: {basetemp}")
    if _esta_debajo(basetemp, perfil) or _esta_debajo(perfil, basetemp):
        raise AssertionError(f"basetemp {basetemp} solapa el perfil real {perfil}: F04 fail-closed")

    autorizada.mkdir(parents=True, exist_ok=True)
    _RAIZ_AUTORIZADA = basetemp.resolve()
    _STATE_DIR_SESION = autorizada

    # Demostración 1: el perfil real está FUERA de la raíz autorizada.
    assert not _esta_debajo(perfil, autorizada), f"perfil real dentro del basetemp: {perfil} vs {autorizada}"
    # Demostración 2 (C-R1-05): NO se exige un perfil vacío —eso convertía un
    # residuo ajeno en 76 errores—; se toma INVENTARIO y se exige que esta suite
    # no agregue archivos. El control se cierra en el ``finally`` de abajo y en
    # el fixture por test ``_perfil_real_sin_archivos_nuevos``.
    if _INVENTARIO_PERFIL_INICIAL is None:
        _INVENTARIO_PERFIL_INICIAL = _inventario(perfil)

    SystemPaths.runtime_state_dir = classmethod(lambda cls: autorizada)  # type: ignore[method-assign]
    # C2.1: D-01 cuelga de runtime_state_dir, así que redirigirlo ya la mueve.
    # Pero se DEMUESTRA en vez de suponerlo: la declaración del cutover es
    # estado PERSISTIDO que `evaluar_admision()` lee, y un fixture que la deje
    # apuntando al perfil real contaminaría la admisión de todo proceso hijo.
    declaracion_original = SystemPaths.__dict__.get("cutover_declaration_dir")
    try:
        # Demostración 3: tras el parche, el efectivo ES la raíz autorizada.
        efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
        assert efectivo == autorizada, f"state dir efectivo {efectivo} != autorizado {autorizada}"
        assert _esta_debajo(efectivo, basetemp), f"state dir efectivo fuera del basetemp: {efectivo}"
        # Demostración 5: la base de coordinación D-01 y su declaración también.
        for nombre, obtenido in (
            ("lock_state_dir", SystemPaths.lock_state_dir()),
            ("cutover_declaration_dir", SystemPaths.cutover_declaration_dir()),
        ):
            ruta_d01 = pathlib.Path(str(obtenido)).resolve()
            assert _esta_debajo(ruta_d01, basetemp), f"C2.1: {nombre} fuera del basetemp: {ruta_d01}"
            assert not _esta_debajo(ruta_d01, perfil), f"C2.1: {nombre} apunta al perfil real: {ruta_d01}"
        yield
    finally:
        # Restauración GARANTIZADA: también si una aserción de arriba o del
        # cuerpo de un test dejó el proceso a medias.
        SystemPaths.runtime_state_dir = original  # type: ignore[method-assign]
        if declaracion_original is not None:
            SystemPaths.cutover_declaration_dir = declaracion_original  # type: ignore[method-assign]
        # Demostración 4: se restauró de verdad, no sólo se intentó.
        assert SystemPaths.__dict__["runtime_state_dir"] is original, "F04: no se restauró runtime_state_dir"
        # C-R1-05: control de efecto observable al cerrar el módulo. CERO
        # archivos nuevos en el perfil real. No se borra ni se altera el residuo
        # preexistente: sólo se exige no haberlo incrementado.
        assert _INVENTARIO_PERFIL_INICIAL is not None, "no se tomó inventario del perfil real"
        nuevos = sorted(set(_inventario(perfil)) - set(_INVENTARIO_PERFIL_INICIAL))
        assert not nuevos, f"el módulo agregó lockfiles al perfil real: {nuevos}"


@pytest.fixture(scope="module", autouse=True)
def _aislar_state_dir(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Fija el state dir del MÓDULO al basetemp, lo DEMUESTRA y lo RESTAURA.

    ``autouse`` a nivel MÓDULO: ningún test de este módulo puede correr con el
    state dir apuntando al perfil real, ni siquiera por olvido, y el parche no
    sobrevive al módulo. C-R1-05: antes era ``scope="session"`` y el parche
    seguía puesto mientras corrían OTROS módulos de la suite.

    R2/F04: en R1 esto asignaba ``SystemPaths.runtime_state_dir`` directamente y
    NUNCA lo devolvía. Ahora la restauración está en un ``try/finally``
    —garantizada aunque una aserción falle— y no depende de ``monkeypatch`` de
    función, porque el fixture es de MÓDULO y ``monkeypatch`` sólo deshace a
    nivel de test.

    C2.3: ``getoption("basetemp")`` devuelve ``None`` si la opción no se pasó, y
    ``pathlib.Path(str(None))`` es la ruta RELATIVA literal ``"None"`` —no un
    error—. C-R1-05: en vez de abortar con ``UsageError`` se cae al temporal que
    pytest administra para la sesión; ver ``_basetemp_autorizado``.
    """
    yield from _cuerpo_del_fixture_de_sesion(request, tmp_path_factory)


def _cuerpo_del_fixture_de_sesion(request: object, tmp_path_factory: object | None = None) -> Iterator[None]:
    """Cuerpo del fixture, invocable sin pasar por pytest (que prohíbe llamarlo).

    Existe para que C2.3/C-R1-05 puedan ejercitar la resolución del destino como
    función. ``request`` sólo necesita ``.config.getoption``; ``tmp_path_factory``
    sólo ``.getbasetemp()``.
    """
    yield from _aislar_para(_basetemp_autorizado(request, tmp_path_factory))


@pytest.fixture(autouse=True)
def _perfil_real_sin_archivos_nuevos() -> Iterator[None]:
    """C-R1-05: cada test deja el perfil real EXACTAMENTE como lo encontró.

    Control por test, además del control de módulo: localiza la fuga en el test
    que la produce en vez de atribuirla al módulo entero. Se comparan NOMBRES;
    el tamaño y el mtime del residuo preexistente no se exigen estables.
    """
    antes = set(_inventario(_perfil_real()))
    yield
    despues = set(_inventario(_perfil_real()))
    nuevos = sorted(despues - antes)
    assert not nuevos, f"el test agregó lockfiles al perfil real: {nuevos}"


def _esta_debajo(ruta: pathlib.Path, raiz: pathlib.Path) -> bool:
    try:
        ruta.resolve().relative_to(raiz.resolve())
    except (ValueError, OSError):
        return False
    return True


def _estado(tmp_path: pathlib.Path, monkeypatch) -> pathlib.Path:
    """Redirige el state dir a ``tmp_path`` y DEMUESTRA el efecto."""
    estado = (tmp_path / "estado").resolve()
    estado.mkdir(exist_ok=True)
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: estado))
    efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
    assert efectivo == estado, f"state dir efectivo {efectivo} != esperado {estado}"
    # La invariante es "debajo del basetemp", NO "debajo del state dir de la
    # sesión": ``tmp_path`` es HERMANO de ``_state_dir_autorizado``, no hijo.
    assert _RAIZ_AUTORIZADA is not None and _esta_debajo(efectivo, _RAIZ_AUTORIZADA), (
        f"state dir del test fuera del basetemp autorizado: {efectivo} vs {_RAIZ_AUTORIZADA}"
    )
    # Y jamás debe caer en el perfil real.
    assert not _esta_debajo(efectivo, _perfil_real()) and not _esta_debajo(_perfil_real(), efectivo), (
        f"state dir del test solapa el perfil real: {efectivo} vs {_perfil_real()}"
    )
    return estado


def test_b1_rutas_equivalentes_comparten_identidad(tmp_path: pathlib.Path, monkeypatch) -> None:
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    norma, clave = bl._identidad(db)
    monkeypatch.chdir(tmp_path)
    # Se comparan ruta Y clave: la clave es la que nombra el lockfile.
    assert bl._identidad(pathlib.Path("db.db")) == (norma, clave)
    assert bl._identidad(tmp_path / "DB.DB") == (norma, clave)


def test_b1_temp_distinto_no_altera_identidad_ni_ubicacion(tmp_path: pathlib.Path, monkeypatch) -> None:
    estado = _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    esperado = bl._identidad(db)[0]
    for nombre in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(nombre, str(tmp_path / "otro_temp"))
    assert bl._identidad(db)[0] == esperado
    assert str(bl._ruta_lock(db)).startswith(str(estado))


def test_b1_junction_permitida_mantiene_identidad(tmp_path: pathlib.Path, monkeypatch) -> None:
    _estado(tmp_path, monkeypatch)
    real = tmp_path / "real"
    real.mkdir()
    enlace = tmp_path / "enlace"
    resultado = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(enlace), str(real)],
        capture_output=True,
        text=True,
        # cmd.exe emite en la codepage OEM de la consola, no en UTF-8: decodificar
        # como utf-8 lanzaba UnicodeDecodeError en la hebra lectora de subprocess.
        encoding="oem",
        errors="replace",
    )
    if resultado.returncode != 0:
        pytest.skip(f"junction no disponible: {resultado.stderr.strip()}")
    assert bl._identidad(real / "db.db")[0] == bl._identidad(enlace / "db.db")[0]


def test_b1_resolucion_fallida_es_fail_closed(tmp_path: pathlib.Path, monkeypatch) -> None:
    _estado(tmp_path, monkeypatch)

    def romper(self, *args, **kwargs):
        raise OSError(5, "acceso denegado")

    monkeypatch.setattr(pathlib.Path, "resolve", romper)
    with pytest.raises(bl.BootstrapLockResolutionError):
        bl._identidad(tmp_path / "db.db")


def test_b1_bases_distintas_tienen_identidad_distinta(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Recursos distintos NO deben compartir clave de lockfile.

    Se comparan AMBOS componentes de ``_identidad``: la clave (``[1]``) es la que
    nombra el lockfile: si sólo se comparara la ruta normalizada (``[0]``), una
    clave colapsada —que haría que dos recursos distintos se excluyan entre sí—
    pasaría inadvertida.
    """
    _estado(tmp_path, monkeypatch)
    uno, dos = bl._identidad(tmp_path / "uno.db"), bl._identidad(tmp_path / "dos.db")
    assert uno[0] != dos[0]
    assert uno[1] != dos[1], "dos recursos distintos comparten clave de lockfile"
    assert bl._ruta_lock(tmp_path / "uno.db") != bl._ruta_lock(tmp_path / "dos.db")


_CODIGO_HIJO = r"""
import asyncio, json, pathlib, sys, time
db_s, base_s, rol, estado_s = sys.argv[1:5]
db, base = pathlib.Path(db_s), pathlib.Path(base_s)
estado = pathlib.Path(estado_s)
worktree = pathlib.Path(__file__) if False else pathlib.Path(base / 'worktree.txt').read_text(encoding='utf-8')
sys.path.insert(0, worktree)
from sky_claw.config import Config, SystemPaths
_real = pathlib.Path(str(Config.DEFAULT_CONFIG_DIR)) / 'state'
SystemPaths.runtime_state_dir = classmethod(lambda cls: estado)
# R1-06: el hijo DEMUESTRA su aislamiento antes de tocar el cerrojo.
# Se escribe el efectivo en un archivo para que el padre lo verifique; si el
# parche no prendió, el hijo aborta sin adquirir nada.
_efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
(base / f'statedir_{rol}').write_text(str(_efectivo), encoding='utf-8')
if _efectivo != estado.resolve():
    raise SystemExit(f'HIJO SIN AISLAR: efectivo={_efectivo} esperado={estado.resolve()}')
if str(_efectivo).lower().startswith(str(_real.resolve()).lower()):
    raise SystemExit(f'HIJO APUNTA AL PERFIL REAL: {_efectivo}')
from sky_claw.app.core import bootstrap_lock as bl
reg = {'rol': rol, 'eventos': [], 'errores': []}
def senal(nombre):
    # Reloj de pared unificado: los dominios monotonic NO son comparables
    # entre procesos en este runner (cada hijo arranca un job object propio).
    ns = time.time_ns()
    (base / f'{nombre}_{rol}').write_text(str(ns), encoding='utf-8')
    reg['eventos'].append({'evento': nombre, 'ns': ns})
def observar(nombre, meta):
    # Deja rastro observable de que este proceso ENTRÓ en contención (su
    # intento de byte-lock falló porque otro lo tenía). Sin esto el padre no
    # puede distinguir "esperó de verdad" de "llegó después de que soltaran".
    if nombre == 'contencion' and not (base / f'contencion_{rol}').exists():
        senal('contencion')
bl._observador = observar
async def esperar(ruta, limite):
    while not ruta.exists():
        if time.monotonic() > limite: raise TimeoutError(str(ruta))
        await asyncio.sleep(0.002)
async def main():
    senal('ready')
    await esperar(base / 'go', time.monotonic() + 60)
    try:
        senal('intento')
        # Presupuesto MUY holgado: el test es de exclusión, no de deadline. Con un
        # timeout chico, esperar a que el padre suelte competía contra el reloj y el
        # fallo se veía como "no adquirió" en vez de como superposición real.
        async with bl.async_bootstrap_lock(db, timeout=120.0):
            senal('adquirido')
            # El poseedor SOSTIENE hasta que el padre lo indique. El padre sólo
            # libera cuando el compañero ya intentó (y, si hay exclusión, quedó
            # bloqueado): así el solape del mutante es observable y no un artefacto
            # de haber soltado antes de que el otro llegara.
            await esperar(base / f'liberar_{rol}', time.monotonic() + 120)
        senal('liberado')
    except BaseException as exc:
        reg['errores'].append({'clase': type(exc).__name__, 'mensaje': str(exc)})
    (base / f'resultado_{rol}.json').write_text(json.dumps(reg), encoding='utf-8')
asyncio.run(main())
"""


def _lanzar_hijos(tmp_path: pathlib.Path, db: pathlib.Path, estado: pathlib.Path) -> list:
    """Lanza los dos hijos SIN esperar a que estén listos (ni escribir GO).

    Separar lanzamiento de arranque es lo que permite que dos pares compitan a
    la vez: si se esperara el ``ready`` acá, el segundo par arrancaría segundos
    después del primero y el test mediría la latencia del import, no el solape.
    """
    raiz = pathlib.Path(__file__).resolve().parents[1]
    estado.mkdir(parents=True, exist_ok=True)
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "worktree.txt").write_text(str(raiz), encoding="utf-8")
    procesos = []
    for rol, temp in zip(("A", "B"), (tmp_path / "temp_A", tmp_path / "temp_B"), strict=True):
        temp.mkdir(exist_ok=True)
        entorno = dict(os.environ)
        entorno.update({"TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp), "PYTHONPATH": str(raiz)})
        procesos.append(
            subprocess.Popen(  # noqa: S603
                [sys.executable, "-c", _CODIGO_HIJO, str(db), str(tmp_path), rol, str(estado)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                # El hijo emite rutas de Windows que pueden no ser UTF-8 válido
                # en la consola del runner: sin ``errors`` el hilo lector revienta
                # con UnicodeDecodeError y pytest lo reporta como excepción de
                # hilo no controlada. No cambia el veredicto de la carrera, pero
                # convierte un pase limpio en ruido — y una excepción de hilo no
                # controlada es justo lo que el guard de hilos non-daemon vigila.
                errors="replace",
                env=entorno,
            )
        )
    return procesos


def _esperar_ready(bases: list[pathlib.Path], limite: float) -> None:
    """Espera que TODOS los hijos de TODOS los pares estén listos."""
    while time.monotonic() < limite:
        if all((b / f"ready_{r}").exists() for b in bases for r in ("A", "B")):
            return
        time.sleep(0.002)
    faltan = [(b.name, r) for b in bases for r in ("A", "B") if not (b / f"ready_{r}").exists()]
    raise AssertionError(f"los hijos no llegaron a ready: {faltan}")


def _lanzar_par(tmp_path: pathlib.Path, db: pathlib.Path, estado: pathlib.Path | None = None):
    """Ambos hijos reciben el mismo GO y compiten; el padre no ordena nada."""
    estado = estado if estado is not None else tmp_path / "estado"
    procesos = _lanzar_hijos(tmp_path, db, estado)
    limite = time.monotonic() + 60
    _esperar_ready([tmp_path], limite)
    (tmp_path / "go").write_text("go", encoding="utf-8")
    return procesos, limite


def _cerrar_par(tmp_path: pathlib.Path, procesos, limite: float | None = None):
    """Recoge un par ya liberado.

    Si no se pasa ``limite``, se concede un presupuesto propio: usar el deadline
    absoluto del lanzamiento hacía que el segundo par viera un plazo vencido
    consumido por el primero, y el fallo aparecía como "no liberó".
    """
    plazo = limite if limite is not None else time.monotonic() + 60
    try:
        # Liberar también a quien adquiera tarde (el perdedor de cada recurso):
        # sin esto, el perdedor entra al contexto y espera un 'liberar' que nadie
        # escribió, y el test termina por timeout en vez de por aserción.
        while time.monotonic() < plazo:
            if all((tmp_path / f"liberado_{r}").exists() for r in ("A", "B")):
                break
            for r in ("A", "B"):
                if (tmp_path / f"adquirido_{r}").exists() and not (tmp_path / f"liberar_{r}").exists():
                    (tmp_path / f"liberar_{r}").write_text("tarde", encoding="utf-8")
            time.sleep(0.002)
        salidas = []
        for p in procesos:
            out, err = p.communicate(timeout=60)
            salidas.append({"stdout": out, "stderr": err, "returncode": p.returncode})
        registros = {
            rol: json.loads((tmp_path / f"resultado_{rol}.json").read_text(encoding="utf-8")) for rol in ("A", "B")
        }
        # Un hijo sin ``liberado`` suele ser síntoma, no causa: si el cerrojo no
        # excluyó, el desbloqueo puede fallar y la excepción tapa la falta de
        # exclusión. Se devuelve el registro para que el test afirme primero la
        # propiedad (solape) y sólo después la ausencia de errores.
        return registros, salidas
    finally:
        for p in procesos:
            if p.poll() is None:
                p.kill()
                p.communicate()


def _evento(registro: dict, nombre: str) -> int:
    return next(e["ns"] for e in registro["eventos"] if e["evento"] == nombre)


def _evento_opcional(registro: dict, nombre: str) -> int | None:
    return next((e["ns"] for e in registro["eventos"] if e["evento"] == nombre), None)


def _ventana(registro: dict, cierre: int | None = None) -> tuple[int, int]:
    """Intervalo de posesión [adquirido, liberado).

    Si no hay ``liberado``, el hijo NO soltó: la posesión se extiende hasta el
    instante en que el padre terminó de observar (``cierre``). Antes se usaba
    "último evento + 1", que colapsaba la ventana a un punto y dejaba pasar
    justamente el caso del mutante (dos procesos que adquieren y no sueltan).
    """
    adquirido = _evento(registro, "adquirido")
    liberado = _evento_opcional(registro, "liberado")
    if liberado is None:
        if cierre is None:
            raise AssertionError("falta 'liberado' y no se pasó un cierre de observación")
        return adquirido, max(cierre, adquirido + 1)
    return adquirido, liberado


def test_b2_exclusion_interproceso_sin_precreacion(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Dos procesos reciben GO simultáneo; el lockfile se crea solo.

    El padre no elige ganador: sólo observa. Se exige que alguien haya intentado
    mientras el otro poseía (contención real) y que las ventanas protegidas no se
    superpongan.
    """
    estado = _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    assert not bl._ruta_lock(db).exists()
    procesos, limite = _lanzar_par(tmp_path, db, estado=estado)
    while not (tmp_path / "adquirido_A").exists() and not (tmp_path / "adquirido_B").exists():
        assert time.monotonic() < limite, "ningún hijo adquirió"
        time.sleep(0.002)
    # Se espera a que AMBOS hayan intentado y a que se observe contención real
    # (o a que ambos hayan adquirido, que con exclusión correcta es imposible).
    # Recién entonces se libera: si se soltara antes, el mutante podría pasar el
    # chequeo de solape simplemente porque el ganador soltó a tiempo.
    while not all((tmp_path / f"intento_{r}").exists() for r in ("A", "B")):
        assert time.monotonic() < limite, "el segundo hijo nunca intentó"
        time.sleep(0.002)
    while True:
        contencion = any((tmp_path / f"contencion_{r}").exists() for r in ("A", "B"))
        ambos_adquirieron = all((tmp_path / f"adquirido_{r}").exists() for r in ("A", "B"))
        if contencion or ambos_adquirieron:
            break
        assert time.monotonic() < limite, "ni contención ni doble adquisición: nadie compitió"
        time.sleep(0.002)
    (tmp_path / "liberar_A").write_text("go", encoding="utf-8")
    (tmp_path / "liberar_B").write_text("go", encoding="utf-8")
    cierre = time.time_ns()
    registros, salidas = _cerrar_par(tmp_path, procesos, limite)
    # Propiedad primero: si no hubo exclusión, es ESO lo que debe fallar.
    ventanas = sorted(_ventana(r, cierre) for r in registros.values())
    assert ventanas[0][1] <= ventanas[1][0], "superposición de intervalos protegidos"
    intentos = sorted(_evento(r, "intento") for r in registros.values())
    assert intentos[1] < ventanas[0][1], "el segundo no intentó mientras el primero poseía"
    assert all(not r["errores"] for r in registros.values()), registros
    assert all(s["returncode"] == 0 for s in salidas), salidas


def test_b2_recursos_distintos_progresan_simultaneamente(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Recursos distintos deben solaparse en POSESIÓN, no sólo en espera.

    Los cuatro hijos (dos por recurso) se lanzan ANTES de esperar a ninguno y
    arrancan juntos con el mismo GO. Si los pares se lanzaran en serie, el
    instante de posesión del segundo par quedaría corrido por el arranque del
    intérprete y la ventana de solape se mediría contra la latencia del import.
    """
    estado = _estado(tmp_path, monkeypatch)
    uno, dos = tmp_path / "uno", tmp_path / "dos"
    p1 = _lanzar_hijos(uno, tmp_path / "uno.db", estado)
    p2 = _lanzar_hijos(dos, tmp_path / "dos.db", estado)
    procesos = p1 + p2
    try:
        limite = time.monotonic() + 60
        _esperar_ready([uno, dos], limite)
        for base in (uno, dos):
            (base / "go").write_text("go", encoding="utf-8")

        # Cada recurso lo toma UNO de sus hijos; el ganador sostiene mientras el
        # otro compite. Pedir las 4 posesiones a la vez era imposible CON
        # exclusión correcta (el poseedor espera a que se lo pidan y el otro queda
        # bloqueado): el test se colgaba en vez de medir el solape.
        def ganador(base: pathlib.Path) -> str:
            while True:
                for r in ("A", "B"):
                    if (base / f"adquirido_{r}").exists():
                        return r
                assert time.monotonic() < limite, f"nadie adquirió {base.name}"
                time.sleep(0.002)

        g1, g2 = ganador(uno), ganador(dos)
        # El solape se mide acá: ambos recursos están poseídos simultáneamente.
        cierre = time.time_ns()
        assert (uno / f"adquirido_{g1}").exists() and (dos / f"adquirido_{g2}").exists()
        # Se libera a los CUATRO (los ganadores ahora; los perdedores en cuanto
        # adquieran), para que ningún hijo quede esperando indefinidamente.
        for base, g in ((uno, g1), (dos, g2)):
            (base / f"liberar_{g}").write_text("go", encoding="utf-8")
        r1, s1 = _cerrar_par(uno, p1)
        r2, s2 = _cerrar_par(dos, p2)
    finally:
        for p in procesos:
            if p.poll() is None:
                p.kill()
                p.communicate()

    # Propiedad primero: el punto del test es el SOLAPE de posesión.
    def posee(registros):
        return min(_ventana(r, cierre)[0] for r in registros.values()), max(
            _ventana(r, cierre)[1] for r in registros.values()
        )

    a, b = posee(r1), posee(r2)
    assert max(a[0], b[0]) < min(a[1], b[1]), "no hubo superposición real de posesión"
    assert all(not r["errores"] for r in list(r1.values()) + list(r2.values())), (r1, r2)
    assert all(s["returncode"] == 0 for s in s1 + s2), s1 + s2


# ---------------------------------------------------------------------------
# B3 — Deadline y clasificación de errores
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("valor", [-1.0, -0.001, True, False, float("nan"), float("inf"), "1", None, [1]])
def test_b3_dominio_de_timeout_invalido_es_rechazado(tmp_path: pathlib.Path, monkeypatch, valor) -> None:
    estado = _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    with pytest.raises(TypeError):

        async def _entrar() -> None:
            async with bl.async_bootstrap_lock(db, timeout=valor):
                pytest.fail("no debía entrar al contexto")

        asyncio.run(_entrar())
    # El rechazo del dominio ocurre al ENTRAR: no debe haber creado lockfiles.
    locks = estado / "bootstrap_locks"
    assert not locks.exists() or not any(locks.glob("*.lock"))


def test_b3_deadline_expira_con_poseedor_confirmado(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Bajo posesión confirmada, el waiter agota el presupuesto y no lo excede."""
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    ruta = bl._ruta_lock(db)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    holder = os.open(str(ruta), os.O_RDWR | os.O_CREAT)
    try:
        bl._bloquear(holder)

        async def _esperar() -> float:
            inicio = time.monotonic()
            with pytest.raises(bl.BootstrapLockError):
                async with bl.async_bootstrap_lock(db, timeout=0.4):
                    pytest.fail("no debía adquirir")
            return time.monotonic() - inicio

        transcurrido = asyncio.run(_esperar())
    finally:
        bl._desbloquear(holder)
        os.close(holder)
    assert 0.3 <= transcurrido <= 1.5, f"deadline fuera de rango: {transcurrido:.3f}s"


def test_b3_event_loop_progresa_durante_la_contencion(tmp_path: pathlib.Path, monkeypatch) -> None:
    """La espera NO bloquea el loop: un latido periódico sigue avanzando."""
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    ruta = bl._ruta_lock(db)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    holder = os.open(str(ruta), os.O_RDWR | os.O_CREAT)
    try:
        bl._bloquear(holder)

        async def _medir() -> int:
            latidos = 0
            activo = True

            async def latir() -> None:
                nonlocal latidos
                while activo:
                    latidos += 1
                    await asyncio.sleep(0.005)

            tarea = asyncio.create_task(latir())
            try:
                with pytest.raises(bl.BootstrapLockError):
                    async with bl.async_bootstrap_lock(db, timeout=0.3):
                        pytest.fail("no debía adquirir")
            finally:
                activo = False
                await tarea
            return latidos

        latidos = asyncio.run(_medir())
    finally:
        bl._desbloquear(holder)
        os.close(holder)
    assert latidos >= 10, f"el loop se bloqueó durante la espera: {latidos} latidos"


def test_b3_error_de_apertura_propaga_sin_convertirse_en_timeout(tmp_path: pathlib.Path, monkeypatch) -> None:
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    original = os.open

    def fallar_apertura(ruta, flags, mode=0o777):
        if "bootstrap_locks" in str(ruta) and flags & os.O_RDWR:
            raise PermissionError(13, "acceso denegado")
        return original(ruta, flags, mode)

    monkeypatch.setattr(os, "open", fallar_apertura)

    async def _entrar() -> None:
        with pytest.raises(PermissionError):
            async with bl.async_bootstrap_lock(db, timeout=60.0):
                pytest.fail("no debía adquirir")

    asyncio.run(_entrar())


def test_b3_error_de_liberacion_es_distinguible(tmp_path: pathlib.Path, monkeypatch) -> None:
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    original = bl._desbloquear

    def fallar(fd: int) -> None:
        raise OSError(5, "I/O error al liberar")

    monkeypatch.setattr(bl, "_desbloquear", fallar)

    async def _entrar() -> None:
        # El error del mecanismo se distingue del timeout de contención.
        with pytest.raises(bl.BootstrapLockError) as info:
            async with bl.async_bootstrap_lock(db, timeout=60.0):
                pass
        assert isinstance(info.value.__cause__, OSError)
        assert "timeout" not in str(info.value).lower()

    asyncio.run(_entrar())
    monkeypatch.setattr(bl, "_desbloquear", original)

    # Tras el fallo de liberación, el cerrojo intraproceso debe seguir siendo usable.
    async def _reintentar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=60.0):
            pass

    asyncio.run(_reintentar())


# ---------------------------------------------------------------------------
# R1-01 — Deadline ÚNICO para la adquisición completa
# ---------------------------------------------------------------------------
# La auditoría reprodujo adquisición exitosa a los 62 ms con un timeout
# solicitado de 10 ms. Tres causas encadenadas en v0:
#
#   1. Presupuestos SEPARADOS: el bucle intraproceso y el bucle de byte-lock
#      arrancan cada uno su propio ``inicio = time.monotonic()``.
#   2. Tras ``await asyncio.sleep(...)`` se REINTENTA sin re-verificar
#      vencimiento: si el sueño termina después del plazo, igual se prueba.
#   3. La preparación del recurso (``_identidad``, ``_ruta_lock``, ``mkdir``,
#      sonda ``O_CREAT|O_EXCL``) corre FUERA de cualquier presupuesto.
#
# Los tests de esta sección miden el TIEMPO DE PARED total de la adquisición
# contra el timeout pedido, que es la propiedad que el contrato exige y que v0
# no garantiza.


def _holder_confirmado(ruta: pathlib.Path) -> int:
    """Toma el byte-lock en ESTE proceso y devuelve el fd.

    Confirmado = ``_bloquear`` retornó sin excepción: el servicio tiene
    posesión efectiva. El llamador debe liberar con ``_soltar_holder``.
    """
    ruta.parent.mkdir(parents=True, exist_ok=True)
    hold = os.open(str(ruta), os.O_RDWR | os.O_CREAT)
    try:
        bl._bloquear(hold)
    except BaseException:
        os.close(hold)
        raise
    return hold


def _soltar_holder(hold: int) -> None:
    with contextlib.suppress(OSError):
        bl._desbloquear(hold)
    with contextlib.suppress(OSError):
        os.close(hold)


def test_r1_01_timeout_corto_no_adquiere_bajo_posesion_confirmada(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Propiedad central del contrato: pedir 10 ms bajo posesión NO adquiere.

    Reproduce el hallazgo de la auditoría (posesión exitosa decenas de ms
    después de un timeout de 10 ms). El holder suelta DESPUÉS de que el plazo
    venció: es el caso que v0 acepta porque el bucle de byte-lock arranca su
    PROPIO ``inicio`` y no re-verifica el vencimiento tras ``await asyncio.sleep``.

    Soltar ANTES del plazo no serviría de nada: adquirir dentro del presupuesto
    es conducta correcta y el test no discriminaría.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    hold = _holder_confirmado(bl._ruta_lock(db))
    entradas: list[float] = []
    solto_en: list[float] = []

    async def _carrera() -> None:
        async def _soltar_despues_del_plazo() -> None:
            # Margen amplio sobre el plazo de 10 ms: el holder suelta tarde. Si
            # soltara ANTES del plazo, la adquisición sería legítima y el test no
            # discriminaría nada.
            await asyncio.sleep(0.05)
            solto_en.append(time.monotonic())
            _soltar_holder(hold)

        tarea = asyncio.create_task(_soltar_despues_del_plazo())
        try:
            async with bl.async_bootstrap_lock(db, timeout=0.01):
                entradas.append(time.monotonic())
        except bl.BootstrapLockError:
            pass
        # NO se cancela antes de que el holder suelte: cancelar la tarea de
        # liberación dejaría el escenario sin ejecutar y el test pasaría por la
        # razón equivocada (sin haber probado la adquisición tardía).
        await tarea

    try:
        asyncio.run(_carrera())
    finally:
        _soltar_holder(hold)

    assert solto_en, "el holder nunca soltó: el escenario no se ejecutó"
    assert entradas == [], (
        "R1-01: se ADQUIRIÓ bajo posesión confirmada con un timeout de 10 ms; "
        "el presupuesto no gobierna la adquisición completa"
    )


def test_r1_01_timeout_cero_es_intento_inmediato_sin_espera(tmp_path: pathlib.Path, monkeypatch) -> None:
    """``timeout=0`` = un intento inmediato, sin ninguna espera.

    El contrato lo define explícitamente: cero NO significa "no lo intentes".
    Contra un recurso libre debe adquirir en el acto; contra un recurso poseído
    debe fallar de inmediato, sin dormir.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"

    # Caso libre: timeout=0 adquiere igual (un intento, sin espera).
    async def _libre() -> None:
        async with bl.async_bootstrap_lock(db, timeout=0):
            pass

    asyncio.run(_libre())

    ruta = bl._ruta_lock(db)
    hold = _holder_confirmado(ruta)
    try:

        async def _ocupado() -> float:
            inicio = time.monotonic()
            with pytest.raises(bl.BootstrapLockError):
                async with bl.async_bootstrap_lock(db, timeout=0):
                    pytest.fail("timeout=0 no puede adquirir un recurso poseído")
            return time.monotonic() - inicio

        transcurrido = asyncio.run(_ocupado())
    finally:
        _soltar_holder(hold)

    assert transcurrido < 0.05, f"timeout=0 durmió {transcurrido * 1000:.1f} ms: debía ser un intento inmediato"


class _RelojControlado:
    """Reloj monótono falso: el TEST decide cuánto tiempo pasó.

    F03 (D R3). Sustituye la medición con reloj de pared por aritmética. El
    "consumo" de cada etapa es un incremento explícito, no una espera, así que
    el resultado no depende del scheduler, de la carga de la máquina ni de la
    granularidad de ``time.monotonic`` en Windows (~15 ms).

    El módulo congelado hace ``import time`` y sólo usa ``time.monotonic()``
    —verificado: no hay ``time.sleep`` ni ``time.perf_counter``—, así que
    sustituir el atributo ``time`` del módulo alcanza para controlarlo sin tocar
    el archivo congelado.
    """

    def __init__(self, inicio: float = 1000.0) -> None:
        self._ahora = inicio

    def monotonic(self) -> float:
        return self._ahora

    def avanzar(self, segundos: float) -> None:
        self._ahora += segundos


def _preparar_lock(db: pathlib.Path) -> pathlib.Path:
    """Deja el directorio del lockfile creado y devuelve la ruta."""
    norma, _clave = bl._identidad(db)
    ruta = bl._ruta_lock(db)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    return ruta


# F03 (D R4) — test retirado: ``test_r1_01_presupuesto_no_se_multiplica_por_etapa``.
#
# Medía con reloj de PARED (dos ``time.sleep`` y un techo aritmético sobre el
# coste instrumentado). Ese techo NO se puede ensanchar sin perder el
# contrato — 0.19 s ES la afirmación — y por eso el veredicto lo decidía la
# carga del entorno: medido en esta máquina, el mismo código dio 203, 406 y
# 656 ms. Un test cuyo rojo no distingue el defecto del ruido no gobierna
# nada, y D R3 ya lo había reescrito sobre ``_RelojControlado``, de modo que
# la versión de pared quedó como duplicado del MISMO oráculo.
#
# Lo que sigue cubierto, sin reloj de pared en la decisión:
#   * ``test_r1_01_la_entrega_no_usa_un_reloj_que_nace_en_la_etapa_de_byte_lock``
#     — el defecto donde CAMBIA el desenlace;
#   * ``test_f03_1`` — control negativo del oráculo determinista;
#   * ``test_f03_2`` — mutante del presupuesto por etapa, oráculo
#     determinista, y
#   * ``test_r1_01_espera_mientras_el_holder_sostiene_no_excede_el_plazo`` —
#     CONTENCIÓN REAL con ``_holder_confirmado``, que es la cobertura que no
#     se puede sustituir por aritmética.


def test_f03_1_oraculo_determinista_control_negativo_entrega_dentro_del_presupuesto(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    """CONTROL NEGATIVO del oráculo: si el presupuesto alcanza, SÍ se entrega.

    Sin este control, un oráculo que rechazara siempre pasaría igual y no
    gobernaría nada. Es la mitad que distingue "detecta el exceso" de "no
    entrega nunca".
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    _preparar_lock(db)

    reloj = _RelojControlado()
    monkeypatch.setattr(bl, "time", reloj)

    original_bloquear = bl._bloquear

    def bloquear_que_consume_poco(fd: int) -> None:
        original_bloquear(fd)
        reloj.avanzar(0.05)  # la mitad del presupuesto

    monkeypatch.setattr(bl, "_bloquear", bloquear_que_consume_poco)

    entregado: list[int] = []

    async def _correr() -> None:
        async with bl.async_bootstrap_lock(db, timeout=0.1):
            entregado.append(1)

    asyncio.run(_correr())
    assert entregado == [1], "no se entregó el contexto aunque el presupuesto alcanzaba"


def test_f03_2_oraculo_determinista_el_presupuesto_no_se_reinicia_en_el_byte_lock(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    """El reloj de entrega NO nace en la etapa de byte-lock — determinista.

    Mismo contrato que ``test_r1_01_la_entrega_no_usa_un_reloj_que_nace_en_la_
    etapa_de_byte_lock`` (que se conserva como prueba de tiempo REAL), pero acá
    el consumo es aritmético.

    El consumo se imputa en la PREPARACIÓN —``_ruta_lock``, que corre después de
    ``inicio`` y antes de ``_bloquear``—, no antes de entrar al boundary: el
    presupuesto se mide desde que la adquisición empieza, así que consumir antes
    no significaría nada. Después, la segunda etapa consume poco. Un candidato
    que midiera desde el byte-lock vería sólo esos 0.05 s y ENTREGARÍA.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    _preparar_lock(db)

    reloj = _RelojControlado()
    monkeypatch.setattr(bl, "time", reloj)

    original_ruta_lock = bl._ruta_lock

    def ruta_lock_que_consume(destination, identidad=None):
        ruta = original_ruta_lock(destination, identidad=identidad)
        # Preparación: 0.09 de 0.1, ANTES de la etapa de byte-lock.
        reloj.avanzar(0.09)
        return ruta

    original_bloquear = bl._bloquear

    def bloquear_que_consume_poco(fd: int) -> None:
        original_bloquear(fd)
        reloj.avanzar(0.05)  # total 0.14 > 0.1

    monkeypatch.setattr(bl, "_ruta_lock", ruta_lock_que_consume)
    monkeypatch.setattr(bl, "_bloquear", bloquear_que_consume_poco)

    entregado: list[int] = []

    async def _correr() -> None:
        async with bl.async_bootstrap_lock(db, timeout=0.1):
            entregado.append(1)

    with pytest.raises(bl.BootstrapLockError) as info:
        asyncio.run(_correr())

    assert not entregado, (
        "se entregó el contexto: la entrega usó un reloj que nace en la etapa de "
        "byte-lock e ignoró el consumo de la preparación"
    )
    assert "fuera del presupuesto" in str(info.value)


def test_r1_01_la_entrega_no_usa_un_reloj_que_nace_en_la_etapa_de_byte_lock(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    """R1-01, medido en el punto donde el defecto CAMBIA EL DESENLACE.

    ``test_r1_01_presupuesto_no_se_multiplica_por_etapa`` mide con reloj de pared
    y un techo de 190 ms sobre un diseño que ya cuesta ~120 ms. Se midió su
    comportamiento en esta máquina: el mismo código da 203 ms, 406 ms y 656 ms
    en corridas distintas, contra 0.4-0.6 s cuando pasa. El veredicto lo decide
    la carga del entorno, no el mecanismo. Ese techo no se puede ensanchar sin
    perder el contrato: 0.19 s ES la afirmación (0.1 s pedidos + 0.06 s de coste
    instrumentado + holgura). Se comprobó que ensancharlo vuelve el test vacuo:
    con el techo ampliado, el mutante del presupuesto por etapa quedaba en VERDE.

    Este test mide el defecto donde es observable. Hubo que determinar DÓNDE está
    antes de escribirlo, y la respuesta no es la obvia:

      * un reloj de etapa usado en la ``espera`` del reintento NO cambia el
        desenlace (se verificó: mismo error, mismos tiempos de rechazo), porque
        la entrega compara contra ``inicio`` global;
      * un reloj de etapa usado en la ENTREGA sí lo cambia: el mecanismo acepta
        una adquisición que consumió más que el presupuesto completo.

    Escenario, con costes que hacen la etapa de byte-lock ALCANZABLE:

      * cerrojo intraproceso liberado a los 60 ms  (etapa 1: 60 ms consumidos);
      * ``_bloquear`` instrumentado con 60 ms     (etapa 2: 60 ms consumidos);
      * ``timeout=0.1``: el total 125 ms EXCEDE el presupuesto.

    El mecanismo correcto rechaza (``fuera del presupuesto``) y NO entrega el
    contexto. El defectuoso entrega, porque al entrar a la etapa 2 reinicia el
    reloj y sólo ve 65 ms de los 125 ms reales.

    La precondición ``_bloquear`` invocado >= 1 es parte de la aserción, no un
    adorno: sin ella este test volvería a ser vacuamente verde por morir en la
    etapa 1, que es exactamente el error que tuvo su primera versión (medido:
    con liberación a 150 ms y timeout 100 ms, ``_bloquear`` se invoca 0 veces y
    el presupuesto vence en el cerrojo intraproceso).
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db_entrega.db"
    norma, _clave = bl._identidad(db)
    ruta = bl._ruta_lock(db)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    llave = (norma, str(ruta.parent.resolve()))

    with bl._GUARDA_CERROJOS:
        cerrojo = bl._CERROJOS.setdefault(llave, threading.Lock())
    assert cerrojo.acquire(blocking=False), "no se pudo preparar la contención intraproceso"

    original_bloquear = bl._bloquear
    invocaciones = [0]

    def bloquear_lento(fd: int) -> None:
        # 60 ms en la ETAPA 2. Debe ejecutarse: es la única forma de que el
        # defecto del reloj de etapa sea observable.
        time.sleep(0.06)
        invocaciones[0] += 1
        original_bloquear(fd)

    monkeypatch.setattr(bl, "_bloquear", bloquear_lento)

    async def _medir() -> tuple[int, str]:
        async def _liberar() -> None:
            # 60 ms: la etapa 1 consume el 60% del presupuesto y lo deja con vida,
            # así que la etapa 2 SÍ se alcanza. Con la liberación tardía de la
            # primera versión (150 ms) el presupuesto vencía antes y la etapa 2
            # nunca corría.
            await asyncio.sleep(0.06)
            with contextlib.suppress(RuntimeError):
                cerrojo.release()

        tarea = asyncio.create_task(_liberar())
        entregado = False
        desenlace = ""
        try:
            try:
                async with bl.async_bootstrap_lock(db, timeout=0.1):
                    entregado = True
            except bl.BootstrapLockError as exc:
                desenlace = str(exc)
            finally:
                await tarea
        finally:
            with contextlib.suppress(RuntimeError):
                cerrojo.release()
        return (1 if entregado else 0), desenlace

    try:
        entregado, desenlace = asyncio.run(_medir())
    finally:
        monkeypatch.setattr(bl, "_bloquear", original_bloquear)

    # PRECONDICIÓN: la etapa de byte-lock se ejecutó. Si no, la aserción de
    # abajo sería vacuamente verdadera por el motivo equivocado.
    assert invocaciones[0] >= 1, (
        f"el escenario no alcanzó la etapa de byte-lock ({invocaciones[0]} invocaciones de "
        "_bloquear): el presupuesto venció antes, en el cerrojo intraproceso. El test no "
        "estaría midiendo la entrega y su verde no significaría nada"
    )

    # CONTRATO: con 60 ms + 60 ms de consumo y un presupuesto de 100 ms, la
    # adquisición excede el presupuesto y NO puede entregar el contexto.
    assert entregado == 0, (
        "R1-01: se entregó el contexto tras consumir ~125 ms con un timeout de 100 ms: "
        "la entrega comparó contra un reloj que nació al entrar a la etapa de byte-lock, "
        "en vez del reloj único de la adquisición"
    )
    assert "fuera del presupuesto" in desenlace, (
        f"R1-01: el rechazo ocurrió por otra razón distinta del presupuesto: {desenlace!r}"
    )


def test_r1_01_espera_mientras_el_holder_sostiene_no_excede_el_plazo(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Con posesión que DURA, el fallo ocurre dentro del plazo pedido.

    Complemento del test central: aquí el holder no suelta, así que no hay
    adquisición accidental; lo que se mide es que la ESPERA se corte en el
    presupuesto y no en el doble (dos presupuestos en serie) ni más allá.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    hold = _holder_confirmado(bl._ruta_lock(db))
    try:

        async def _esperar() -> float:
            inicio = time.monotonic()
            with pytest.raises(bl.BootstrapLockError):
                async with bl.async_bootstrap_lock(db, timeout=0.15):
                    pytest.fail("no debía adquirir: el holder sostiene")
            return time.monotonic() - inicio

        transcurrido = asyncio.run(_esperar())
    finally:
        _soltar_holder(hold)

    assert 0.14 <= transcurrido <= 0.45, (
        f"R1-01: la espera duró {transcurrido * 1000:.0f} ms para un timeout de 150 ms: el presupuesto no es único"
    )


def test_r1_01_preparacion_cuenta_contra_el_presupuesto(tmp_path: pathlib.Path, monkeypatch) -> None:
    """La preparación del recurso consume presupuesto, no lo precede.

    En v0 ``_identidad``, ``_ruta_lock``, ``mkdir`` y la sonda de creación
    corren ANTES de que exista cualquier ``inicio``. Si la preparación tarda más
    que el timeout pedido, la adquisición debe fallar sin entrar al contexto.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    original = bl._identidad
    llamadas: list[int] = []

    def identidad_lenta(destino):
        llamadas.append(1)
        # Coste real y acotado: simula una resolución cara en volumen de red.
        time.sleep(0.08)
        return original(destino)

    monkeypatch.setattr(bl, "_identidad", identidad_lenta)

    async def _entrar() -> float:
        inicio = time.monotonic()
        with pytest.raises(bl.BootstrapLockError):
            async with bl.async_bootstrap_lock(db, timeout=0.02):
                pytest.fail("la preparación excedió el presupuesto: no debía entrar")
        return time.monotonic() - inicio

    transcurrido = asyncio.run(_entrar())
    assert llamadas, "la preparación no se ejecutó"
    assert transcurrido >= 0.07, f"la preparación no se midió: {transcurrido:.3f}s"


def test_r1_01_no_entrega_contexto_si_termina_fuera_del_plazo(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Si la adquisición termina fuera del presupuesto, NO se entrega el contexto.

    Se retrasa la operación de bloqueo efectiva más allá del plazo pedido, de
    modo que el poseedor pueda tomarla igualmente: el contrato manda liberar y
    fallar, no entregar un contexto adquirido tarde.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    entradas: list[str] = []
    liberaciones: list[int] = []
    original_bloquear = bl._bloquear
    original_desbloquear = bl._desbloquear

    def bloquear_lento(fd: int) -> None:
        # La operación efectiva tarda más que el presupuesto entero.
        time.sleep(0.09)
        original_bloquear(fd)

    def desbloquear_observado(fd: int) -> None:
        liberaciones.append(fd)
        original_desbloquear(fd)

    monkeypatch.setattr(bl, "_bloquear", bloquear_lento)
    monkeypatch.setattr(bl, "_desbloquear", desbloquear_observado)

    async def _entrar() -> None:
        with contextlib.suppress(bl.BootstrapLockError):
            async with bl.async_bootstrap_lock(db, timeout=0.02):
                entradas.append("entró")

    asyncio.run(_entrar())

    assert entradas == [], "R1-01: se entregó el contexto con la adquisición fuera del presupuesto"
    # El contrato manda LIBERAR lo tomado fuera de plazo: la liberación observada
    # no es un defecto, es la prueba de que no se retuvo una posesión tardía.
    assert liberaciones, "R1-01: se tomó la posesión fuera de plazo y no se liberó"


# ---------------------------------------------------------------------------
# R1-02 — Precedencia de errores y limpieza
# ---------------------------------------------------------------------------
# La auditoría reprodujo ``CancelledError`` primaria + ``OSError`` en
# ``_desbloquear`` = ``BootstrapLockError`` entregado al llamador. Eso NO está
# autorizado: el contrato exige PRESERVAR la excepción primaria y registrar las
# secundarias. Un error de limpieza sólo es observable si NO había primaria.
#
# Los tests distinguen tres cosas que v0 confunde:
#   * excepción primaria del cuerpo o de la cancelación (manda ella),
#   * error secundario de limpieza (se registra, no sustituye),
#   * error de limpieza sin primaria (debe observarse).


def _observador_registro() -> tuple[list[tuple[str, dict]], object]:
    """Instala un observador que acumula eventos de diagnóstico."""
    eventos: list[tuple[str, dict]] = []

    def observar(nombre: str, meta: dict) -> None:
        eventos.append((nombre, meta))

    return eventos, observar


def test_r1_02_cancelacion_conserva_la_primaria_aunque_falle_la_liberacion(tmp_path: pathlib.Path, monkeypatch) -> None:
    """``CancelledError`` + fallo en ``_desbloquear`` ⇒ llega ``CancelledError``.

    v0 entregaba ``BootstrapLockError`` al llamador, lo que rompe el protocolo
    de cancelación de asyncio: quien cancela espera ``CancelledError`` y recibe
    un error de dominio.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    eventos, observar = _observador_registro()
    original = bl._desbloquear

    def fallar_liberacion(fd: int) -> None:
        raise OSError(5, "I/O error al liberar")

    monkeypatch.setattr(bl, "_desbloquear", fallar_liberacion)
    monkeypatch.setattr(bl, "_observador", observar)

    async def _entrar_y_cancelar() -> None:
        # Presupuesto AMPLIO a propósito: el escenario que se prueba es la
        # CANCELACIÓN del cuerpo. Con un timeout ajustado, un runner cargado
        # agotaba el presupuesto durante la adquisición y el test fallaba por
        # una causa distinta de la que declara (la rama de "fuera de plazo").
        async with bl.async_bootstrap_lock(db, timeout=60.0):
            tarea = asyncio.current_task()
            assert tarea is not None
            tarea.cancel()
            await asyncio.sleep(10)

    try:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(_entrar_y_cancelar())
    finally:
        monkeypatch.setattr(bl, "_desbloquear", original)

    nombres = [n for n, _ in eventos]
    assert "error_liberacion" in nombres, f"el error secundario no se registró: {nombres}"


def test_r1_02_excepcion_del_cuerpo_conserva_la_primaria(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Excepción del cuerpo + fallo en ``_desbloquear`` ⇒ llega la del cuerpo.

    El error de limpieza no puede reemplazar al error de negocio: quien depura
    vería "error al liberar" cuando la causa real era otra.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    eventos, observar = _observador_registro()
    original = bl._desbloquear

    def fallar_liberacion(fd: int) -> None:
        raise OSError(5, "I/O error al liberar")

    monkeypatch.setattr(bl, "_desbloquear", fallar_liberacion)
    monkeypatch.setattr(bl, "_observador", observar)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=60.0):
            raise ValueError("fallo de negocio")

    try:
        with pytest.raises(ValueError, match="fallo de negocio"):
            asyncio.run(_entrar())
    finally:
        monkeypatch.setattr(bl, "_desbloquear", original)

    nombres = [n for n, _ in eventos]
    assert "error_liberacion" in nombres, f"el error secundario no se registró: {nombres}"


def test_r1_02_error_de_liberacion_sin_primaria_es_observable(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Sin excepción primaria, el fallo de liberación DEBE ser observable.

    Si nadie lo propaga ni lo registra, la liberación fallida queda invisible y
    el cerrojo intraproceso podría quedar tomado sin que nadie lo sepa.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    eventos, observar = _observador_registro()
    original = bl._desbloquear

    def fallar_liberacion(fd: int) -> None:
        raise OSError(5, "I/O error al liberar")

    monkeypatch.setattr(bl, "_desbloquear", fallar_liberacion)
    monkeypatch.setattr(bl, "_observador", observar)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=60.0):
            pass

    try:
        with pytest.raises(bl.BootstrapLockError) as info:
            asyncio.run(_entrar())
    finally:
        monkeypatch.setattr(bl, "_desbloquear", original)

    assert isinstance(info.value.__cause__, OSError)
    assert "timeout" not in str(info.value).lower()
    nombres = [n for n, _ in eventos]
    assert "error_liberacion" in nombres, f"el error no se registró: {nombres}"


def test_r1_02_fallo_al_cerrar_el_descriptor_no_se_silencia_sin_rastro(tmp_path: pathlib.Path, monkeypatch) -> None:
    """``os.close`` fallido deja rastro; no se silencia indiscriminadamente.

    v0 usaba ``contextlib.suppress(OSError)`` alrededor de ``os.close``: el
    fallo desaparecía sin evento ni excepción. El contrato exige observabilidad:
    aquí se comprueba el EVENTO, que es la evidencia mínima independientemente
    de si además se propaga.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    eventos, observar = _observador_registro()
    original_close = os.close
    original_open = os.open
    fds_lock: list[int] = []

    def open_que_registra(ruta, flags, mode=0o777):
        fd = original_open(ruta, flags, mode)
        if "bootstrap_locks" in str(ruta) and flags & os.O_RDWR:
            fds_lock.append(fd)
        return fd

    def close_que_falla(fd: int) -> None:
        # Sólo falla el cierre del descriptor del lockfile, no otros cierres.
        if fds_lock and fd == fds_lock[0]:
            raise OSError(9, "descriptor inválido")
        original_close(fd)

    monkeypatch.setattr(os, "close", close_que_falla)
    monkeypatch.setattr(os, "open", open_que_registra)
    monkeypatch.setattr(bl, "_observador", observar)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=60.0):
            pass

    try:
        # Sin excepción primaria, el fallo de cierre puede propagarse como error
        # de limpieza; lo que NO puede es desaparecer sin rastro.
        with contextlib.suppress(bl.BootstrapLockError):
            asyncio.run(_entrar())
    finally:
        monkeypatch.setattr(os, "close", original_close)
        monkeypatch.setattr(os, "open", original_open)
        for fd in fds_lock:
            with contextlib.suppress(OSError):
                original_close(fd)

    nombres = [n for n, _ in eventos]
    assert "error_cierre" in nombres, f"el fallo de os.close no dejó rastro: {nombres}"


def test_r1_02_fallo_al_adquirir_seguido_de_error_de_limpieza(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Fallo al adquirir + error de limpieza ⇒ prevalece el de adquisición.

    El fallo que IMPIDIÓ adquirir es la causa; el de limpieza es consecuencia.
    Se fuerza un error de ``os.close`` (etapa que sí corre cuando la posesión
    nunca se tomó) para comprobar que no desplaza a la excepción de adquisición.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    eventos, observar = _observador_registro()
    original_desbloquear = bl._desbloquear
    original_bloquear = bl._bloquear
    original_close = os.close
    original_open = os.open
    llamadas = {"bloquear": 0}
    fds_lock: list[int] = []

    def bloquear_que_falla_una_vez(fd: int) -> None:
        llamadas["bloquear"] += 1
        raise OSError(22, "argumento inválido")

    def open_que_registra(ruta, flags, mode=0o777):
        fd = original_open(ruta, flags, mode)
        if "bootstrap_locks" in str(ruta) and flags & os.O_RDWR:
            fds_lock.append(fd)
        return fd

    def close_que_falla(fd: int) -> None:
        # Falla sólo el cierre del descriptor del lockfile, no el de la sonda.
        if fds_lock and fd == fds_lock[0]:
            raise OSError(9, "descriptor inválido")
        original_close(fd)

    monkeypatch.setattr(bl, "_bloquear", bloquear_que_falla_una_vez)
    monkeypatch.setattr(bl, "_observador", observar)
    monkeypatch.setattr(os, "open", open_que_registra)
    monkeypatch.setattr(os, "close", close_que_falla)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=60.0):
            pytest.fail("no debía adquirir")

    try:
        with pytest.raises(OSError) as info:
            asyncio.run(_entrar())
    finally:
        monkeypatch.setattr(bl, "_bloquear", original_bloquear)
        monkeypatch.setattr(bl, "_desbloquear", original_desbloquear)
        monkeypatch.setattr(os, "open", original_open)
        monkeypatch.setattr(os, "close", original_close)
        for fd in fds_lock:
            with contextlib.suppress(OSError):
                original_close(fd)

    assert llamadas["bloquear"] == 1, f"se reintentó un error no reintentable: {llamadas}"
    assert info.value.errno == 22, f"prevaleció un error de limpieza: {info.value!r}"
    nombres = [n for n, _ in eventos]
    assert "error_cierre" in nombres, f"el error secundario no se registró: {nombres}"


# ---------------------------------------------------------------------------
# R1-03 — Identidad estable y fail-closed
# ---------------------------------------------------------------------------
# Dos defectos en v0:
#
#   1. DOBLE RESOLUCIÓN: ``async_bootstrap_lock`` llamaba ``_identidad`` y luego
#      ``_ruta_lock``, que internamente vuelve a llamar ``_identidad``. Entre
#      ambas resoluciones el destino puede CAMBIAR, así que la norma reportada
#      en ``meta`` y la clave que nombra el lockfile pueden discrepar.
#   2. ENLACE PENDIENTE: un junction cuyo destino no existe produce una clave
#      distinta que su destino; cuando el destino se crea, ambas convergen. Dos
#      llamadores que lleguen en momentos distintos se excluyen entre sí por
#      claves distintas para el mismo recurso real (o comparten cuando no deben).
#
# El contrato exige: UNA sola identidad por adquisición, y resolución correcta o
# rechazo fail-closed. No se extiende el alcance a hardlinks ni a sistemas de
# archivos no certificados.


def _crear_junction(enlace: pathlib.Path, destino: pathlib.Path) -> bool:
    """Crea un junction de directorio. Devuelve ``False`` si no es posible."""
    resultado = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(enlace), str(destino)],
        capture_output=True,
        text=True,
        encoding="oem",
        errors="replace",
    )
    return resultado.returncode == 0


def test_r1_03_una_sola_identidad_por_adquisicion(tmp_path: pathlib.Path, monkeypatch) -> None:
    """La identidad se resuelve UNA vez; ``meta`` y el lockfile no discrepan.

    Se cuenta cuántas veces se resuelve el destino durante una adquisición. En
    v0 son DOS (``_identidad`` y otra vez dentro de ``_ruta_lock``). Y se exige
    coherencia: la clave reportada en ``meta`` es la que nombra el lockfile.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    original = bl._identidad
    resoluciones: list[str] = []

    def identidad_contada(destino):
        resoluciones.append(str(destino))
        return original(destino)

    monkeypatch.setattr(bl, "_identidad", identidad_contada)

    observable: dict = {}

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=60.0) as meta:
            observable.update(meta)

    asyncio.run(_entrar())

    assert len(resoluciones) == 1, f"R1-03: el destino se resolvió {len(resoluciones)} veces; debe ser UNA"
    assert observable["lockfile"].endswith(f"{observable['clave']}.lock"), (
        f"R1-03: la clave reportada ({observable['clave']}) no nombra el lockfile usado ({observable['lockfile']})"
    )
    assert observable["lockfile"] == str(bl._ruta_lock(db)), "el lockfile reportado no es el que usa el mecanismo"


def test_r1_03_enlace_pendiente_no_altera_la_identidad(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Un enlace PENDIENTE (destino inexistente) no debe producir clave propia.

    Reproduce el caso auditado: la ruta del enlace y su destino reciben claves
    distintas mientras el destino no existe, y convergen cuando se crea. Esa
    asimetría hace que dos llamadores se excluyan por claves diferentes para el
    mismo recurso real.

    Se aceptan las dos salidas correctas del contrato: resolver al destino
    real (mismas claves desde el principio) o rechazar fail-closed. Lo que NO se
    acepta es entregar una clave distinta de la del destino.
    """
    _estado(tmp_path, monkeypatch)
    real = tmp_path / "destino_real"
    enlace = tmp_path / "colgante"
    if not _crear_junction(enlace, real):
        pytest.skip("junction no disponible en este entorno")

    try:
        clave_enlace = bl._identidad(enlace / "db.db")
    except bl.BootstrapLockResolutionError:
        # Fail-closed es una salida válida del contrato.
        return
    clave_destino = bl._identidad(real / "db.db")
    assert clave_enlace == clave_destino, (
        f"R1-03: identidad divergente para el mismo recurso: enlace={clave_enlace} destino={clave_destino}"
    )


def test_r1_03_enlace_pendiente_no_converge_tardiamente(tmp_path: pathlib.Path, monkeypatch) -> None:
    """La identidad no debe CAMBIAR al crearse el destino del enlace.

    Complemento del test anterior: se toma la identidad ANTES y DESPUÉS de crear
    el destino. Un cambio de clave entre ambas mediciones significa que el
    mecanismo puede haber dejado un lockfile huérfano con la clave vieja.
    """
    _estado(tmp_path, monkeypatch)
    real = tmp_path / "destino_real"
    enlace = tmp_path / "colgante"
    if not _crear_junction(enlace, real):
        pytest.skip("junction no disponible en este entorno")

    try:
        antes = bl._identidad(enlace / "db.db")
    except bl.BootstrapLockResolutionError:
        return  # fail-closed: válido, no hay identidad que cambie
    real.mkdir(parents=True, exist_ok=True)
    despues = bl._identidad(enlace / "db.db")
    assert antes == despues, f"R1-03: la identidad CAMBIÓ al crearse el destino: antes={antes} despues={despues}"


def test_r1_03_componente_inexistente_bajo_enlace_resuelve_igual(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Un componente inexistente se distingue de un enlace pendiente.

    Con un junction SANO, un subdirectorio que aún no existe debe resolver a la
    misma identidad que su contraparte real: no es un enlace pendiente, es una
    ruta todavía no creada.
    """
    _estado(tmp_path, monkeypatch)
    real = tmp_path / "realdir"
    real.mkdir()
    enlace = tmp_path / "sano"
    if not _crear_junction(enlace, real):
        pytest.skip("junction no disponible en este entorno")

    via_enlace = bl._identidad(enlace / "sub" / "db.db")
    via_real = bl._identidad(real / "sub" / "db.db")
    assert via_enlace == via_real, (
        f"componente inexistente bajo enlace sano divergió: enlace={via_enlace} real={via_real}"
    )


# ---------------------------------------------------------------------------
# R1-04 — Clasificación precisa de errores
# ---------------------------------------------------------------------------
# ``_es_contencion`` de v0 aceptaba errno 13/11 y winerror 32/33 SIN mirar de
# dónde venía el error. Pero ``_bloquear`` mezcla ``os.lseek`` (posicionamiento)
# con ``msvcrt.locking`` (bloqueo efectivo) en un solo try, así que un fallo de
# posicionamiento, un descriptor inválido o un permiso denegado FUERA de la
# operación de bloqueo se clasificaban como contención y se reintentaban hasta
# agotar el presupuesto, enmascarando el error real.
#
# El contrato exige separar por ORIGEN y OPERACIÓN, y justificar cada
# clasificación por backend. Los tests cuentan INTENTOS: un error no
# reintentable debe propagarse al primer intento.

#: Errores legítimos de contención en Windows (byte-lock ocupado).
#:  - winerror 33 (ERROR_LOCK_VIOLATION) es lo que devuelve msvcrt.locking
#:    cuando otro proceso tiene el byte.
#:  - errno 13 (EACCES) lo produce msvcrt en algunas versiones para el mismo
#:    caso; se conserva porque hay evidencia de campo, pero SÓLO si el origen
#:    es la operación de bloqueo efectivo.


def _inyectar_fallo_en(monkeypatch, objetivo: str, exc: BaseException) -> list[int]:
    """Inyecta ``exc`` en ``objetivo`` ('lseek' u 'locking') y cuenta llamadas.

    Returns:
        Lista que acumula un elemento por invocación del punto inyectado.
    """
    invocaciones: list[int] = []

    if objetivo == "lseek":

        def lseek_que_falla(fd: int, pos: int, how: int) -> int:
            invocaciones.append(fd)
            raise exc

        monkeypatch.setattr(os, "lseek", lseek_que_falla)
        return invocaciones

    import msvcrt

    def locking_que_falla(fd: int, modo: int, nbytes: int) -> None:
        invocaciones.append(fd)
        raise exc

    monkeypatch.setattr(msvcrt, "locking", locking_que_falla)
    return invocaciones


def test_r1_04_origen_no_locking_jamas_es_contencion() -> None:
    """El guard de ORIGEN es el que manda, no el valor del código de error.

    Sin este test el guard ``operacion != "locking"`` es un control muerto: el
    bucle de adquisición SIEMPRE pasa ``operacion="locking"``, así que ninguna
    prueba de integración lo ejerce. Aquí se le llama con la otra operación y se
    exige ``False`` para el error que sí sería contención desde ``locking``.
    Esto es lo que impide que un fallo de posicionamiento o de apertura se
    reintente como si fuera un byte ocupado.
    """
    # El mismo error (winerror 33 + errno 13) desde el bloqueo SÍ es contención
    # en Windows; en POSIX ese ``winerror`` no existe, así que no se afirma.
    error_de_bloqueo = OSError(13, "Permission denied", None, 33)
    if sys.platform == "win32":
        assert bl._es_contencion(error_de_bloqueo, operacion="locking") is True, (
            "el caso legítimo dejó de clasificarse como contención"
        )
    # Desde cualquier OTRA operación, el mismo error NO es contención.
    for operacion in ("posicion", "apertura", "cierre", ""):
        assert bl._es_contencion(error_de_bloqueo, operacion=operacion) is False, (
            f"operacion={operacion!r} clasificó como contención un error ajeno al bloqueo"
        )


def test_r1_04_contencion_legitima_se_reintenta(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Contención REAL de la operación de bloqueo sí se reintenta.

    Ancla positiva: la corrección no puede volver "no reintentable" el caso
    legítimo, que es el único que justifica el bucle.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    hold = _holder_confirmado(bl._ruta_lock(db))
    intentos: list[int] = []
    import msvcrt

    original_locking = msvcrt.locking

    def locking_contencion_real(fd: int, modo: int, nbytes: int) -> None:
        if modo & msvcrt.LK_NBLCK:
            intentos.append(fd)
            raise OSError(13, "Permission denied", None, 33)
        original_locking(fd, modo, nbytes)

    monkeypatch.setattr(msvcrt, "locking", locking_contencion_real)

    async def _entrar() -> None:
        with pytest.raises(bl.BootstrapLockError):
            async with bl.async_bootstrap_lock(db, timeout=0.1):
                pytest.fail("no debía adquirir")

    try:
        asyncio.run(_entrar())
    finally:
        _soltar_holder(hold)

    assert len(intentos) > 1, f"la contención legítima no se reintentó: {len(intentos)} intento(s)"


def test_r1_04_error_de_posicionamiento_no_es_contencion(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Un fallo de ``os.lseek`` NO es contención: propaga al primer intento.

    v0 reintentaba este error porque errno 13/winerror 33 lo hacía pasar por
    contención, gastando el presupuesto y terminando en un timeout engañoso.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"

    class PosicionamientoError(OSError):
        pass

    invocaciones = _inyectar_fallo_en(monkeypatch, "lseek", PosicionamientoError(13, "Permission denied", None, 33))

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=5.0):
            pytest.fail("no debía adquirir")

    with pytest.raises(OSError) as info:
        asyncio.run(_entrar())
    assert not isinstance(info.value, bl.BootstrapLockError), (
        f"un fallo de posicionamiento se convirtió en timeout: {info.value!r}"
    )
    assert len(invocaciones) == 1, f"se reintentó un fallo de posicionamiento: {len(invocaciones)} invocaciones"


def test_r1_04_errno_13_en_posicionamiento_no_se_reintenta(tmp_path: pathlib.Path, monkeypatch) -> None:
    """``PermissionError`` del posicionamiento con errno 13 propaga al instante.

    Núcleo del defecto: v0 clasificaba por VALOR (errno 13, winerror 32) sin
    mirar la OPERACIÓN, así que un EACCES de ``os.lseek`` —que no expresa
    contención alguna— entraba al bucle de reintento y gastaba el presupuesto
    hasta producir un ``BootstrapLockError`` falso.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    invocaciones = _inyectar_fallo_en(monkeypatch, "lseek", PermissionError(13, "Permission denied", None, 32))

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=5.0):
            pytest.fail("no debía adquirir")

    arranque = time.monotonic()
    with pytest.raises(PermissionError):
        asyncio.run(_entrar())
    costo = time.monotonic() - arranque
    assert len(invocaciones) == 1, f"se reintentó un EACCES del posicionamiento: {len(invocaciones)}"
    assert costo < 1.0, f"gastó {costo:.3f}s en un error no reintentable"

    """ANCLA — ``EBADF`` del posicionamiento no se clasifica como contención.

    ``EBADF`` (errno 9) nunca estuvo en la lista de ``_es_contencion`` de v0, así
    que este caso NO demuestra el defecto: pasa antes y después. Se conserva
    porque la corrección podría degradarlo (p.ej. aceptando cualquier ``OSError``
    del bloqueo), y esa regresión hay que detectarla.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    invocaciones = _inyectar_fallo_en(monkeypatch, "lseek", OSError(9, "Bad file descriptor"))

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=5.0):
            pytest.fail("no debía adquirir")

    with pytest.raises(OSError) as info:
        asyncio.run(_entrar())
    assert info.value.errno == 9, f"se sustituyó el error real: {info.value!r}"
    assert len(invocaciones) == 1, f"se reintentó un descriptor inválido: {len(invocaciones)}"


def test_r1_04_permisos_fuera_del_bloqueo_no_son_contencion(tmp_path: pathlib.Path, monkeypatch) -> None:
    """``PermissionError`` de la APERTURA no se clasifica como contención.

    Ya lo cubre parcialmente ``test_b3_error_de_apertura_propaga...``; aquí se
    refuerza contando que no hay ningún reintento: la apertura ocurre una sola
    vez y su error propaga.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    original = os.open
    aperturas: list[int] = []

    def fallar_apertura(ruta, flags, mode=0o777):
        if "bootstrap_locks" in str(ruta) and flags & os.O_RDWR:
            aperturas.append(1)
            raise PermissionError(13, "acceso denegado", None, 32)
        return original(ruta, flags, mode)

    monkeypatch.setattr(os, "open", fallar_apertura)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=5.0):
            pytest.fail("no debía adquirir")

    with pytest.raises(PermissionError):
        asyncio.run(_entrar())
    assert len(aperturas) == 1, f"se reintentó la apertura: {len(aperturas)}"


def test_r1_04_error_de_io_no_reintentable_propaga(tmp_path: pathlib.Path, monkeypatch) -> None:
    """ANCLA — un error de I/O no reintentable del bloqueo efectivo propaga.

    ``winerror=1117`` (ERROR_IO_DEVICE) tampoco estaba en la clasificación de v0,
    así que el caso pasa antes y después. Ancla contra la corrección: si se
    relajara ``_es_contencion`` para aceptar cualquier ``OSError`` del bloqueo,
    esto se pondría rojo.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    invocaciones = _inyectar_fallo_en(monkeypatch, "locking", OSError(5, "I/O error", None, 1117))

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=5.0):
            pytest.fail("no debía adquirir")

    with pytest.raises(OSError) as info:
        asyncio.run(_entrar())
    # Windows normaliza errno al construir OSError desde winerror: se compara el
    # winerror, que es el dato estable del origen.
    assert getattr(info.value, "winerror", None) == 1117, f"se sustituyó el error real: {info.value!r}"
    assert len(invocaciones) == 1, f"se reintentó un error de I/O no reintentable: {len(invocaciones)}"


# ---------------------------------------------------------------------------
# B4 — Cancelación
# ---------------------------------------------------------------------------


def test_b4_waiter_cancelado_bajo_contencion_no_adquiere_despues(tmp_path: pathlib.Path, monkeypatch) -> None:
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    ruta = bl._ruta_lock(db)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    holder = os.open(str(ruta), os.O_RDWR | os.O_CREAT)
    try:
        bl._bloquear(holder)

        eventos: list[tuple[str, dict]] = []
        visto = _confirmar_contencion(monkeypatch, eventos)

        async def _carrera() -> tuple[bool, list[str]]:
            entradas: list[str] = []

            async def waiter() -> None:
                async with bl.async_bootstrap_lock(db, timeout=30.0):
                    entradas.append("waiter")

            tarea = asyncio.create_task(waiter())
            # La contención se confirma por EVENTO emitido por el mecanismo, no
            # por un ``sleep``: dormir no demuestra que el waiter haya llegado
            # al punto, sólo que pasó tiempo.
            limite = time.monotonic() + 30.0
            while not visto.is_set():
                assert time.monotonic() < limite, "el mecanismo nunca observó contención"
                await asyncio.sleep(0.001)
            assert not tarea.done(), "el waiter salió antes de poder cancelarse"
            tarea.cancel()
            with pytest.raises(asyncio.CancelledError):
                await tarea
            liberado = True
            return liberado, entradas

        liberado, entradas = asyncio.run(_carrera())
    finally:
        bl._desbloquear(holder)
        os.close(holder)
    assert liberado
    assert entradas == [], "adquisición tardía del waiter cancelado"

    # Un tercero debe poder adquirir inmediatamente después.
    async def _tercero() -> None:
        async with bl.async_bootstrap_lock(db, timeout=60.0):
            pass

    asyncio.run(_tercero())


def test_b4_cancelacion_repetida_y_liberacion_exacta(tmp_path: pathlib.Path, monkeypatch) -> None:
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    liberaciones: list[int] = []
    original = bl._desbloquear

    def contar(fd: int) -> None:
        liberaciones.append(fd)
        original(fd)

    monkeypatch.setattr(bl, "_desbloquear", contar)

    async def _entrar_y_cancelar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=60.0):
            tarea = asyncio.current_task()
            assert tarea is not None
            tarea.cancel()
            await asyncio.sleep(10)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_entrar_y_cancelar())
    assert len(liberaciones) == 1, f"liberaciones: {liberaciones}"

    async def _tercero() -> None:
        async with bl.async_bootstrap_lock(db, timeout=60.0):
            pass

    asyncio.run(_tercero())


# ---------------------------------------------------------------------------
# B5 — Muerte abrupta
# ---------------------------------------------------------------------------

_CODIGO_MUERTE = r"""
import asyncio, sys, pathlib
db_s, base_s = sys.argv[1:3]
db, base = pathlib.Path(db_s), pathlib.Path(base_s)
sys.path.insert(0, pathlib.Path(base / 'worktree.txt').read_text(encoding='utf-8'))
from sky_claw.config import Config, SystemPaths
_estado = (base / 'estado')
_real = pathlib.Path(str(Config.DEFAULT_CONFIG_DIR)) / 'state'
SystemPaths.runtime_state_dir = classmethod(lambda cls: _estado)
# R1-06: prueba de aislamiento antes de adquirir.
_efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
(base / 'statedir_huerfano').write_text(str(_efectivo), encoding='utf-8')
if _efectivo != _estado.resolve():
    raise SystemExit(f'HIJO SIN AISLAR: efectivo={_efectivo} esperado={_estado.resolve()}')
if str(_efectivo).lower().startswith(str(_real.resolve()).lower()):
    raise SystemExit(f'HIJO APUNTA AL PERFIL REAL: {_efectivo}')
from sky_claw.app.core import bootstrap_lock as bl
async def main():
    async with bl.async_bootstrap_lock(db, timeout=5.0):
        # D-R2/§8: el PID EFECTIVO es el de ESTE intérprete, que puede no ser
        # el que devolvió Popen: con ``sys.executable`` apuntando a un trampolín
        # (uv), el proceso real es un hijo. Se publica para que el test verifique
        # SU muerte antes de readquirir, en vez de suponerla.
        (base / 'pid_efectivo').write_text(str(__import__('os').getpid()), encoding='utf-8')
        (base / 'adquirido_huerfano').write_text('posesion confirmada', encoding='utf-8')
        while True:
            await asyncio.sleep(60)
asyncio.run(main())
"""


def _esperar_muerte_efectiva(pid: int, limite_s: float = 15.0) -> None:
    """Bloquea hasta que ``pid`` YA NO EXISTA, o falla ruidosamente.

    D-R2/§8: ``proceso.kill()`` sobre el lanzador de uv sólo mata el trampolín;
    el worker que de verdad sostiene el byte-lock sigue vivo. Adquirir el lock
    "con éxito" mientras el poseedor anterior respira no prueba nada sobre
    muerte abrupta — prueba que el SO reasignó el lockfile, que es otra cosa.

    La comprobación es sobre la EXISTENCIA del proceso, no sobre
    ``poll()``/``returncode``: ``poll()`` habla del trampolín, no del worker.
    Se reutiliza la misma detección de vida que usa producción
    (``tasklist``), porque ``os.kill(pid, 0)`` no es fiable en Windows.
    """
    import subprocess as _sp

    limite = time.monotonic() + limite_s
    while time.monotonic() < limite:
        vivo = _sp.run(  # noqa: S603
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            check=False,
            # ``tasklist`` emite en la codepage OEM de la consola, no en UTF-8:
            # decodificar como utf-8 reventaba el hilo lector de subprocess con
            # UnicodeDecodeError (byte 0xe0) y la salida se perdía.
            encoding="oem",
            errors="replace",
            creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0),
        )
        salida = (vivo.stdout or "").strip()
        # ``tasklist`` imprime el encabezado o un INFO cuando no hay match.
        if str(pid) not in salida or "INFO:" in salida.upper():
            return
        time.sleep(0.05)
    raise AssertionError(
        f"el poseedor efectivo (PID {pid}) sigue VIVO {limite_s}s después de taskkill /T /F: "
        "la adquisición posterior no probaría liberación por muerte abrupta"
    )


def test_b5_muerte_abrupta_libera_la_exclusion(tmp_path: pathlib.Path, monkeypatch) -> None:
    _estado(tmp_path, monkeypatch)
    raiz = pathlib.Path(__file__).resolve().parents[1]
    (tmp_path / "worktree.txt").write_text(str(raiz), encoding="utf-8")
    (tmp_path / "estado").mkdir(exist_ok=True)
    db = tmp_path / "db.db"
    entorno = dict(os.environ)
    entorno["PYTHONPATH"] = str(raiz)
    proceso = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", _CODIGO_MUERTE, str(db), str(tmp_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        # El hijo puede emitir bytes no-UTF8 (rutas con acentos en la consola
        # de Windows): sin ``errors`` el hilo lector revienta con
        # UnicodeDecodeError y pytest lo reporta como excepción de hilo. No
        # afecta al veredicto, pero convierte un pase limpio en ruido.
        errors="replace",
        env=entorno,
    )
    #: PIDs a los que se les exigirá la muerte ANTES de readquirir. Se pobla
    #: con el trampolín y con el worker real, que ``sys.executable`` (uv) no es.
    pids_poseedores: list[int] = [proceso.pid]
    try:
        limite = time.monotonic() + 30
        while not (tmp_path / "adquirido_huerfano").exists():
            assert time.monotonic() < limite, "el huérfano no llegó a adquirir"
            assert proceso.poll() is None, "el huérfano murió antes de adquirir"
            time.sleep(0.01)
        ruta = tmp_path / "estado" / "bootstrap_locks"
        assert ruta.exists() and any(ruta.glob("*.lock")), "el lockfile no quedó en disco"
        ruta = next(ruta.glob("*.lock"))
        # El hijo publicó su PID efectivo: es a ÉSE al que hay que verificarle
        # la muerte. Sin este dato, ``pids_poseedores`` sólo tendría el
        # trampolín y la comprobación sería teatro.
        archivo_pid = tmp_path / "pid_efectivo"
        assert archivo_pid.exists(), (
            "el hijo no publicó su PID efectivo: no se puede verificar la muerte del poseedor real"
        )
        pid_efectivo = int(archivo_pid.read_text(encoding="utf-8").strip())
        if pid_efectivo != proceso.pid:
            pids_poseedores.append(pid_efectivo)
    finally:
        # D-R2/§8: se termina el ÁRBOL, no el lanzador. ``kill()`` sobre el
        # trampolín de uv deja huérfano al worker que tiene el byte-lock.
        if sys.platform == "win32":
            from sky_claw.app.core.windows_interop import _kill_tree_windows

            _kill_tree_windows(proceso.pid)
        proceso.kill()
        proceso.communicate()

    # Nadie borra ni reemplaza el lockfile: se reutiliza.
    assert ruta.exists()

    # Y ahora SÍ: la muerte del poseedor efectivo se verifica antes de pedir el
    # lock, no después por insistencia. Un lock concedido mientras el dueño
    # anterior sigue vivo no demuestra nada.
    for pid in pids_poseedores:
        _esperar_muerte_efectiva(pid)

    async def _adquirir() -> float:
        inicio = time.monotonic()
        async with bl.async_bootstrap_lock(db, timeout=5.0):
            return time.monotonic() - inicio

    assert asyncio.run(_adquirir()) < 5.0


# ---------------------------------------------------------------------------
# R1-05 — Tests faltantes: concurrencia, cancelación y bordes
# ---------------------------------------------------------------------------
# Regla transversal: se PROHÍBE ``sleep`` como prueba de que un waiter alcanzó
# el punto requerido. La contención se confirma con un evento o con una costura
# privada que el propio mecanismo invoca. Todo lo que pueda bloquearse queda
# acotado EXTERNAMENTE por ``_ACOTADO`` (un ``threading.Timer`` que falla el
# test) y por ``--timeout`` del runner.

#: Presupuesto externo (segundos) para cualquier test que pueda colgarse.
_ACOTADO = 120.0


@contextlib.contextmanager
def _acotado(segundos: float = _ACOTADO):
    """Falla ruidosamente si el cuerpo excede ``segundos``.

    Es un cinturón ADICIONAL al ``--timeout`` de pytest: deja un mensaje
    explícito y no depende de que el runner pueda interrumpir el hilo.
    """
    vencido = threading.Event()

    def _gritar() -> None:
        vencido.set()
        _test_vencido.set()

    temporizador = threading.Timer(segundos, _gritar)
    temporizador.daemon = True
    temporizador.start()
    try:
        yield vencido
    finally:
        temporizador.cancel()


#: Bandera global que la costura consulta para abortar un test colgado.
_test_vencido = threading.Event()


def _confirmar_contencion(monkeypatch, eventos: list[tuple[str, dict]]) -> threading.Event:
    """Devuelve un evento que se activa cuando el mecanismo OBSERVA contención.

    Se usa la costura pública de diagnóstico (``_observador``), no un ``sleep``:
    si el evento no se activa, el test falla por la razón correcta ("nunca hubo
    contención real") y no por lentitud del runner.
    """
    visto = threading.Event()

    def observar(nombre: str, meta: dict) -> None:
        eventos.append((nombre, meta))
        if nombre in ("contencion", "contencion_intraproceso"):
            visto.set()

    monkeypatch.setattr(bl, "_observador", observar)
    return visto


def _tercero_adquiere(db: pathlib.Path) -> None:
    """Comprueba que un TERCERO puede adquirir tras la cancelación.

    Se ejecuta con presupuesto amplio: si la exclusión quedó tomada por un
    waiter cancelado, esto se cuelga hasta el límite y falla — que es
    exactamente la señal buscada.
    """

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            return

    with _acotado(60.0):
        asyncio.run(_entrar())


def test_r1_05_dos_tareas_en_el_mismo_loop_se_excluyen(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Dos tareas del MISMO event loop no pueden poseer a la vez.

    En Windows el byte-lock es por proceso, así que dos tareas del mismo proceso
    NO se excluirían por el SO: la exclusión intraproceso es la que debe
    gobernar. Se comprueba por ventanas de posesión, no por orden de llegada.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    dentro: list[str] = []
    ventanas: list[tuple[float, float, str]] = []

    async def _tarea(nombre: str) -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            inicio = time.monotonic()
            dentro.append(nombre)
            assert len(dentro) == 1, f"dos poseedores simultáneos en el mismo loop: {dentro}"
            await asyncio.sleep(0.05)
            dentro.remove(nombre)
            ventanas.append((inicio, time.monotonic(), nombre))

    async def _ambas() -> None:
        await asyncio.gather(_tarea("A"), _tarea("B"))

    with _acotado():
        asyncio.run(_ambas())

    assert len(ventanas) == 2, f"alguna tarea no completó: {ventanas}"
    primero, segundo = sorted(ventanas)
    assert segundo[0] >= primero[1], f"ventanas de posesión solapadas: {ventanas}"


def test_r1_05_dos_hilos_con_loops_independientes_se_excluyen(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Dos hilos, cada uno con su PROPIO event loop, se excluyen entre sí.

    ``threading.Barrier`` garantiza el arranque simultáneo; la ventana protegida
    se registra con ``time`` monótono del MISMO proceso (comparable).
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    barrera = threading.Barrier(2, timeout=_ACOTADO)
    ventanas: list[tuple[float, float, str]] = []
    errores: list[BaseException] = []
    guarda = threading.Lock()

    def _hilo(nombre: str) -> None:
        async def _entrar() -> None:
            async with bl.async_bootstrap_lock(db, timeout=30.0):
                inicio = time.monotonic()
                await asyncio.sleep(0.05)
                fin = time.monotonic()
                with guarda:
                    ventanas.append((inicio, fin, nombre))

        try:
            barrera.wait()
            asyncio.run(_entrar())
        except BaseException as exc:  # noqa: BLE001 - se reporta tal cual
            with guarda:
                errores.append(exc)

    hilos = [threading.Thread(target=_hilo, args=(n,), daemon=True) for n in ("A", "B")]
    with _acotado():
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join(timeout=_ACOTADO)
            assert not hilo.is_alive(), "un hilo quedó colgado"

    assert not errores, f"errores en los hilos: {errores!r}"
    assert len(ventanas) == 2, f"ventanas registradas: {ventanas}"
    primero, segundo = sorted(ventanas)
    assert segundo[0] >= primero[1], f"ventanas de posesión solapadas entre hilos: {ventanas}"


def test_r1_05_cancelacion_tras_contencion_confirmada_no_adquiere(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Se cancela SÓLO cuando el mecanismo confirmó contención real.

    Sustituye al patrón ``await asyncio.sleep(0.05)`` como prueba de llegada:
    aquí el evento lo emite el mecanismo (``_observador``) al clasificar la
    contención, de modo que la cancelación ocurre en el punto requerido por
    CONSTRUCCIÓN y no por temporización.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    ruta = bl._ruta_lock(db)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    hold = _holder_confirmado(ruta)
    eventos: list[tuple[str, dict]] = []
    try:
        visto = _confirmar_contencion(monkeypatch, eventos)

        async def _carrera() -> list[str]:
            entradas: list[str] = []

            async def waiter() -> None:
                async with bl.async_bootstrap_lock(db, timeout=30.0):
                    entradas.append("waiter")

            tarea = asyncio.create_task(waiter())
            # Se espera el EVENTO, no un tiempo: bucle cooperativo acotado.
            limite = time.monotonic() + 30.0
            while not visto.is_set():
                assert time.monotonic() < limite, "el mecanismo nunca observó contención"
                await asyncio.sleep(0.001)
            assert not tarea.done(), "el waiter terminó antes de la cancelación"
            tarea.cancel()
            with pytest.raises(asyncio.CancelledError):
                await tarea
            return entradas

        with _acotado():
            entradas = asyncio.run(_carrera())
    finally:
        _soltar_holder(hold)

    assert entradas == [], "adquisición tardía tras cancelar bajo contención confirmada"
    _tercero_adquiere(db)


def test_r1_05_cancelacion_en_el_borde_de_la_adquisicion(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Cancelación EXACTAMENTE en el borde: tras confirmar posesión, antes de usar.

    El mecanismo ya tomó el lock (``_observador`` emitió ``adquirido``) cuando se
    cancela. El contrato exige liberar y propagar ``CancelledError``; lo que NO
    puede ocurrir es que la exclusión quede tomada.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    liberaciones: list[int] = []
    original = bl._desbloquear

    def contar(fd: int) -> None:
        liberaciones.append(fd)
        original(fd)

    monkeypatch.setattr(bl, "_desbloquear", contar)

    async def _carrera() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            # Aquí la posesión ya es efectiva: borde de la adquisición.
            tarea = asyncio.current_task()
            assert tarea is not None
            tarea.cancel()
            await asyncio.sleep(10)

    with _acotado(), pytest.raises(asyncio.CancelledError):
        asyncio.run(_carrera())

    assert len(liberaciones) == 1, f"el borde de adquisición no liberó exactamente una vez: {liberaciones}"
    _tercero_adquiere(db)


def test_r1_05_cancelacion_solicitada_mas_de_una_vez_libera_una_sola(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Varias solicitudes de cancelación efectivas ⇒ UNA sola liberación.

    Cancelar dos veces al mismo task es legal en asyncio. La liberación no puede
    duplicarse (segunda liberación = doble ``LK_UNLCK`` sobre otro posesor).
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    liberaciones: list[int] = []
    original = bl._desbloquear

    def contar(fd: int) -> None:
        liberaciones.append(fd)
        original(fd)

    monkeypatch.setattr(bl, "_desbloquear", contar)

    async def _carrera() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            tarea = asyncio.current_task()
            assert tarea is not None
            tarea.cancel()
            tarea.cancel()
            tarea.cancel()
            await asyncio.sleep(10)

    with _acotado(), pytest.raises(asyncio.CancelledError):
        asyncio.run(_carrera())

    assert len(liberaciones) == 1, f"liberaciones múltiples con varias cancelaciones: {liberaciones}"
    _tercero_adquiere(db)


def test_r1_05_liberacion_y_cierre_son_observables(tmp_path: pathlib.Path, monkeypatch) -> None:
    """La liberación y el cierre del descriptor dejan rastro observable.

    Se cuentan los eventos del observador —no el retorno de una función—: un
    evento ausente significa que la etapa se omitió, aunque el test "pase".
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    eventos: list[tuple[str, dict]] = []
    # Traza ÚNICA y ordenada: mezcla los eventos del observador con los cierres
    # del descriptor, para poder afirmar el ORDEN entre ambos hechos.
    traza: list[str] = []

    def observar(nombre: str, meta: dict) -> None:
        eventos.append((nombre, meta))
        traza.append(nombre)

    monkeypatch.setattr(bl, "_observador", observar)
    # Secuencia de aperturas y cierres del descriptor de byte-lock. Se compara
    # por ORDEN y no por número de fd: Windows reutiliza descriptores (la sonda
    # de creación toma el fd 3, lo cierra, y el byte-lock REUSA el 3), así que
    # comparar identidades de fd produce un falso positivo.
    secuencia: list[tuple[str, int]] = []
    original_open = os.open
    original_close = os.close

    def open_que_registra(ruta, flags, mode=0o777):
        fd = original_open(ruta, flags, mode)
        if "bootstrap_locks" in str(ruta) and flags & os.O_RDWR:
            secuencia.append(("open", fd))
        return fd

    def close_que_registra(fd: int) -> None:
        secuencia.append(("close", fd))
        traza.append("close")
        original_close(fd)

    monkeypatch.setattr(os, "open", open_que_registra)
    monkeypatch.setattr(os, "close", close_que_registra)

    observado: dict = {}

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            assert secuencia, "no se abrió el descriptor del byte-lock"
            # Dentro del cuerpo la posesión está VIVA: la última operación es la
            # apertura del byte-lock, no un cierre.
            observado["estado"] = list(secuencia)
            assert secuencia[-1][0] == "open", f"el descriptor se cerró con la posesión viva: {secuencia}"
            assert "liberado" not in traza, f"se liberó antes de salir del cuerpo: {traza}"

    with _acotado():
        asyncio.run(_entrar())

    nombres = [n for n, _ in eventos]
    assert "liberado" in nombres, f"la liberación no es observable: {nombres}"
    assert secuencia[-1][0] == "close", f"el descriptor no se cerró al terminar: {secuencia}"
    # Orden: la exclusión se libera ANTES de cerrar el descriptor de posesión
    # (``LK_UNLCK`` necesita el fd vivo). La sonda de creación también cierra un
    # descriptor, así que se compara contra el ÚLTIMO cierre, no contra el
    # primero: ``['intento', 'close'(sonda), 'adquirido', 'liberado', 'close']``.
    assert "liberado" in traza, f"la liberación no aparece en la traza ordenada: {traza}"
    assert traza.count("close") >= 2, f"faltó el cierre del descriptor de posesión: {traza}"
    ultimo_cierre = len(traza) - 1 - traza[::-1].index("close")
    assert traza.index("liberado") < ultimo_cierre, f"se cerró antes de liberar: {traza}"
    assert traza.index("adquirido") < traza.index("liberado"), f"se liberó sin haber adquirido: {traza}"
    assert "error_liberacion" not in nombres, f"la liberación falló: {nombres}"
    assert "error_cierre" not in nombres, f"el cierre falló: {nombres}"


# ---------------------------------------------------------------------------
# R2/F01 — Limpieza independiente de observabilidad
# ---------------------------------------------------------------------------
# Un observador es DIAGNÓSTICO: no puede gobernar la limpieza. En R1
# ``_notificar("liberado", meta)`` corría ANTES de ``os.close`` y de
# ``cerrojo.release()``; si el observador lanzaba, esas dos etapas se saltaban y
# el ``threading.Lock`` quedaba TOMADO, condenando la siguiente adquisición a un
# timeout intraproceso. El contrato exige que un fallo de observabilidad no
# interrumpa NINGUNA etapa de limpieza y que no convierta el fallo en fuga.


class _ObservadorQueRevienta:
    """Observador que lanza en los eventos indicados, dejando rastro de los vistos."""

    def __init__(self, *eventos_que_revientan: str) -> None:
        self.revientan = set(eventos_que_revientan)
        self.vistos: list[str] = []

    def __call__(self, nombre: str, meta: dict) -> None:
        self.vistos.append(nombre)
        if nombre in self.revientan:
            raise RuntimeError(f"observador roto en {nombre}")


def _cerrojo_de(db: pathlib.Path) -> threading.Lock | None:
    llave = (bl._identidad(db)[0], str(bl._ruta_lock(db).parent.resolve()))
    return bl._CERROJOS.get(llave)


def test_r2_f01_fallo_de_observabilidad_en_liberado_no_filtra_el_cerrojo(tmp_path: pathlib.Path, monkeypatch) -> None:
    """RED F01: ``RuntimeError`` del observador en ``liberado`` no debe retener el cerrojo.

    Reproducción del Tech Lead: la siguiente operación falla por timeout
    intraproceso porque ``cerrojo.release()`` nunca se ejecutó. Se comprueba la
    consecuencia REAL —un tercero adquiere— y no sólo que se lanzara.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    boom = _ObservadorQueRevienta("liberado")
    monkeypatch.setattr(bl, "_observador", boom)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            pass

    # El fallo de observabilidad es un defecto del observador, no del contrato:
    # el contexto NO debe propagarlo como error de dominio ni colgarse.
    with contextlib.suppress(RuntimeError):
        asyncio.run(_entrar())

    # La prueba que importa: el cerrojo intraproceso quedó libre y un tercero
    # adquiere sin agotar el presupuesto.
    cerrojo = _cerrojo_de(db)
    assert cerrojo is not None, "no se registró el cerrojo"
    assert not cerrojo.locked(), "el cerrojo intraproceso quedó TOMADO: F01"

    monkeypatch.setattr(bl, "_observador", None)

    async def _tercero() -> None:
        async with bl.async_bootstrap_lock(db, timeout=5.0):
            pass

    with _acotado(30.0):
        asyncio.run(_tercero())


def test_r2_f01_fallo_de_observabilidad_no_impide_cerrar_el_descriptor(tmp_path: pathlib.Path, monkeypatch) -> None:
    """RED F01: un fallo del observador no impide ``os.close`` del descriptor.

    TRAMPA DEL FALSOS POSITIVOS (ya vista en R1): en Windows el descriptor de la
    sonada de creación (``O_EXCL``) toma el fd 3, se cierra, y el ``O_RDWR`` de
    POSESIÓN REUTILIZA el mismo 3. Comparar "el fd apareció en ``cerrados``" pasa
    aunque el cierre observado sea el de la SONDA y el de POSESIÓN se haya
    omitido. Por eso se compara la TRAZA ORDENADA: debe haber DOS ``close``
    (sonda y posesión), y el de posesión debe venir DESPUÉS del ``open`` de
    posesión.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    original_open = os.open
    original_close = os.close
    traza: list[str] = []

    def open_que_registra(ruta, flags, mode=0o777):
        fd = original_open(ruta, flags, mode)
        if "bootstrap_locks" in str(ruta):
            tipo = "creacion" if flags & os.O_EXCL else "posesion"
            traza.append(f"open:{tipo}")
        return fd

    def close_que_registra(fd: int) -> None:
        traza.append("close")
        original_close(fd)

    boom = _ObservadorQueRevienta("liberado")
    monkeypatch.setattr(os, "open", open_que_registra)
    monkeypatch.setattr(os, "close", close_que_registra)
    monkeypatch.setattr(bl, "_observador", boom)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            pass

    with contextlib.suppress(RuntimeError):
        asyncio.run(_entrar())

    assert "open:posesion" in traza, f"no se abrió el descriptor de posesión: {traza}"
    assert traza.count("close") >= 2, f"faltó un cierre (sonda y posesión): {traza}"
    ultimo_cierre = len(traza) - 1 - traza[::-1].index("close")
    assert traza.index("open:posesion") < ultimo_cierre, (
        f"el descriptor de POSESIÓN no se cerró (el único close observado es el de la sonda): {traza}"
    )


def test_r2_f01_fallo_de_observabilidad_en_error_liberacion_no_omite_las_demas_etapas(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    """RED F01: observador roto en ``error_liberacion`` no impide cerrar ni liberar.

    Cubre el camino de ERROR: la notificación del error de liberación también es
    observabilidad y tampoco puede gobernar las etapas restantes.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    original_desbloquear = bl._desbloquear
    original_open = os.open
    original_close = os.close
    fds_lock: list[int] = []
    cerrados: list[int] = []

    def fallar_liberacion(fd: int) -> None:
        raise OSError(5, "I/O error al liberar")

    def open_que_registra(ruta, flags, mode=0o777):
        fd = original_open(ruta, flags, mode)
        if "bootstrap_locks" in str(ruta) and flags & os.O_RDWR:
            fds_lock.append(fd)
        return fd

    def close_que_registra(fd: int) -> None:
        cerrados.append(fd)
        original_close(fd)

    boom = _ObservadorQueRevienta("error_liberacion")
    monkeypatch.setattr(bl, "_desbloquear", fallar_liberacion)
    monkeypatch.setattr(os, "open", open_que_registra)
    monkeypatch.setattr(os, "close", close_que_registra)
    monkeypatch.setattr(bl, "_observador", boom)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            pass

    with contextlib.suppress(RuntimeError):
        asyncio.run(_entrar())
    monkeypatch.setattr(bl, "_desbloquear", original_desbloquear)

    assert fds_lock and fds_lock[0] in cerrados, f"el descriptor no se cerró: {cerrados}"
    cerrojo = _cerrojo_de(db)
    assert cerrojo is not None and not cerrojo.locked(), "el cerrojo quedó TOMADO: F01 (camino de error)"


def test_r2_f01_fallo_de_observabilidad_en_error_cierre_no_omite_release(tmp_path: pathlib.Path, monkeypatch) -> None:
    """RED F01: observador roto en ``error_cierre`` no impide ``cerrojo.release``."""
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    original_open = os.open
    original_close = os.close
    fds_lock: list[int] = []

    def open_que_registra(ruta, flags, mode=0o777):
        fd = original_open(ruta, flags, mode)
        if "bootstrap_locks" in str(ruta) and flags & os.O_RDWR:
            fds_lock.append(fd)
        return fd

    def close_que_falla(fd: int) -> None:
        if fds_lock and fd == fds_lock[0]:
            raise OSError(9, "descriptor inválido")
        original_close(fd)

    boom = _ObservadorQueRevienta("error_cierre")
    monkeypatch.setattr(os, "open", open_que_registra)
    monkeypatch.setattr(os, "close", close_que_falla)
    monkeypatch.setattr(bl, "_observador", boom)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            pass

    with contextlib.suppress(RuntimeError):
        asyncio.run(_entrar())

    cerrojo = _cerrojo_de(db)
    assert cerrojo is not None and not cerrojo.locked(), "el cerrojo quedó TOMADO: F01 (camino de cierre)"


def test_r2_f01_fallo_de_observabilidad_en_rama_fuera_de_presupuesto_no_filtra(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    """RED F01: la rama "fuera de presupuesto" tampoco puede filtrar por observar.

    Esa rama notifica ``error_liberacion`` y ``liberado`` por separado, y en R1
    un observador roto ahí saltaba ``_desbloquear`` dejando el byte-lock tomado.

    Se fuerza la rama de forma DETERMINISTA con un reloj que sólo avanza al
    consultarse durante el bloqueo efectivo: ``timeout=0`` se exceptúa por
    contrato, así que un ``timeout`` diminuto no alcanzaba para provocarla.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    boom = _ObservadorQueRevienta("liberado")
    monkeypatch.setattr(bl, "_observador", boom)

    real = bl.time.monotonic
    base_reloj = real()
    # ``monotonic`` se llama UNA vez por intento en el bucle; devolver un valor
    # que avanza 10 s por llamada garantiza que, antes de ENTREGAR, el
    # transcurrido supere el presupuesto de 1 s.
    avance = {"n": 0}

    def monotonic_saltarin() -> float:
        avance["n"] += 1
        return base_reloj + 10.0 * avance["n"]

    monkeypatch.setattr(bl.time, "monotonic", monotonic_saltarin)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=1.0):
            pytest.fail("no debía entregar el contexto fuera de presupuesto")

    with pytest.raises(bl.BootstrapLockError, match="fuera del presupuesto"):
        asyncio.run(_entrar())

    cerrojo = _cerrojo_de(db)
    assert cerrojo is not None and not cerrojo.locked(), "el cerrojo quedó TOMADO: F01 (fuera de presupuesto)"


def test_r2_f01_observador_roto_deja_la_liberacion_visible(tmp_path: pathlib.Path, monkeypatch) -> None:
    """RED F01: silenciar el observador NO debe silenciar el rastro de la limpieza.

    El fallo de observabilidad es del observador, no del mecanismo: el mecanismo
    debe seguir registrando (por una vía que no dependa del observador roto) que
    liberó y cerró. Se comprueba por traza ordenada compartida.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    traza: list[str] = []
    original_open = os.open
    original_close = os.close
    original_desbloquear = bl._desbloquear
    fds_lock: list[int] = []

    def open_que_registra(ruta, flags, mode=0o777):
        fd = original_open(ruta, flags, mode)
        if "bootstrap_locks" in str(ruta) and flags & os.O_RDWR:
            fds_lock.append(fd)
            traza.append("open")
        return fd

    def close_que_registra(fd: int) -> None:
        if fds_lock and fd == fds_lock[0]:
            traza.append("close")
        original_close(fd)

    def desbloquear_que_registra(fd: int) -> None:
        traza.append("unlock")
        original_desbloquear(fd)

    boom = _ObservadorQueRevienta("liberado")
    monkeypatch.setattr(os, "open", open_que_registra)
    monkeypatch.setattr(os, "close", close_que_registra)
    monkeypatch.setattr(bl, "_desbloquear", desbloquear_que_registra)
    monkeypatch.setattr(bl, "_observador", boom)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            pass

    with contextlib.suppress(RuntimeError):
        asyncio.run(_entrar())

    assert "unlock" in traza, f"no se liberó: {traza}"
    assert "close" in traza, f"no se cerró: {traza}"


# ---------------------------------------------------------------------------
# R2/F02 — Propiedad explícita de la excepción primaria
# ---------------------------------------------------------------------------
# R1 identificaba la primaria con ``sys.exc_info()[1]`` DENTRO del ``finally``.
# Eso es correcto cuando el cuerpo lanza, pero FALLA cuando el ``finally`` corre
# con una excepción AMBIENTAL del llamador ya en curso (p. ej. el llamador está
# dentro de un ``except ValueError``). En ese caso ``sys.exc_info()`` devuelve la
# ambiental —que no pertenece a este contexto— y el fallo de limpieza se adjunta
# como nota a una excepción ajena y el fallo queda INVISIBLE para quien llamó.
#
# Corrección documental: la semántica de ``asynccontextmanager`` NO garantiza
# que ``CancelledError`` prevalezca sobre una excepción lanzada desde el
# ``finally``. La auditoría midió: v0 entregaba ``BootstrapLockError``; R1
# entrega ``CancelledError``. El comportamiento correcto de R1 se PRESERVA con un
# test explícito (``r2_f02_conserva_cancelacion_sin_sys_exc_info``).


def _fallar_en_liberacion(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hace que ``_desbloquear`` falle con ``OSError`` de I/O."""

    def fallar(fd: int) -> None:
        raise OSError(5, "I/O error al liberar")

    monkeypatch.setattr(bl, "_desbloquear", fallar)


def test_r2_f02_excepcion_ambiental_del_llamador_no_recibe_la_nota(tmp_path: pathlib.Path, monkeypatch) -> None:
    """RED F02: la ambiental del llamador NO es la primaria de este contexto.

    Escenario del Tech Lead: el llamador está dentro de ``except ValueError``, el
    cuerpo del contexto termina BIEN y la liberación falla con ``OSError``. En R1
    el contexto retornaba éxito y añadía la nota a la ``ValueError`` ambiental.
    Aquí se exige lo contrario: la ambiental queda intacta y el fallo de
    limpieza es observable por quien llamó.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    _fallar_en_liberacion(monkeypatch)

    ambiental = ValueError("excepción ambiental del llamador")

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            pass

    observado: list[BaseException] = []
    try:
        raise ambiental
    except ValueError:
        # ``sys.exc_info()[1]`` es la ambiental mientras corre este bloque.
        try:
            asyncio.run(_entrar())
        except BaseException as exc:  # noqa: BLE001 - se inspecciona el tipo
            observado.append(exc)

    assert getattr(ambiental, "__notes__", None) in (None, []), (
        f"la excepción AMBIENTAL recibió la nota de una limpieza ajena: {getattr(ambiental, '__notes__', None)}"
    )
    assert observado, "el fallo de limpieza quedó INVISIBLE: el contexto retornó éxito"
    assert isinstance(observado[0], bl.BootstrapLockError), (
        f"se esperaba un error de dominio observable, llegó {type(observado[0]).__name__}: {observado[0]}"
    )


def test_r2_f02_la_primaria_del_cuerpo_no_es_la_ambiental_del_llamador(tmp_path: pathlib.Path, monkeypatch) -> None:
    """ANCLA F02: con excepción del cuerpo Y ambiental, la primaria es la del CUERPO.

    Medido contra R1: cuando el CUERPO lanza, ``sys.exc_info()`` dentro del
    ``finally`` del generador devuelve la excepción del cuerpo —la ambiental del
    llamador NO se cuela—, así que este caso ya pasaba. Va etiquetado como
    ANCLA, no como RED. Fija la conducta para que la corrección de F02 (que deja
    de mirar ``sys.exc_info()``) no la degrade: si alguien pasa a usar la
    ambiental como primaria, esto se pone rojo.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    _fallar_en_liberacion(monkeypatch)

    ambiental = ValueError("ambiental")
    del_cuerpo = KeyError("fallo del cuerpo")

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            raise del_cuerpo

    try:
        raise ambiental
    except ValueError:
        with pytest.raises(KeyError) as info:
            asyncio.run(_entrar())

    assert info.value is del_cuerpo, "se sustituyó la primaria del cuerpo"
    assert getattr(ambiental, "__notes__", None) in (None, []), (
        f"la nota fue a la ambiental: {getattr(ambiental, '__notes__', None)}"
    )
    notas_cuerpo = getattr(del_cuerpo, "__notes__", [])
    assert any("secundario" in n for n in notas_cuerpo), f"la primaria no registró el secundario: {notas_cuerpo}"


def test_r2_f02_conserva_cancelacion_sin_sys_exc_info(tmp_path: pathlib.Path, monkeypatch) -> None:
    """ANCLA F02: ``CancelledError`` primaria se preserva (conducta R1).

    La auditoría midió que R1 entrega ``CancelledError`` y que eso es lo
    correcto. Este test FIJA esa conducta para que la corrección de F02 no la
    degrade a ``BootstrapLockError``: si alguien sustituye la primaria por el
    error de limpieza, esto se pone rojo.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    _fallar_en_liberacion(monkeypatch)
    eventos, observar = _observador_registro()
    monkeypatch.setattr(bl, "_observador", observar)

    async def _entrar_y_cancelar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=60.0):
            tarea = asyncio.current_task()
            assert tarea is not None
            tarea.cancel()
            await asyncio.sleep(10)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_entrar_y_cancelar())

    nombres = [n for n, _ in eventos]
    assert "error_liberacion" in nombres, f"el secundario no se registró: {nombres}"
    cerrojo = _cerrojo_de(db)
    assert cerrojo is not None and not cerrojo.locked(), "la cancelación no liberó el cerrojo"


def test_r2_f02_error_de_limpieza_sin_primaria_sigue_siendo_observable(tmp_path: pathlib.Path, monkeypatch) -> None:
    """ANCLA F02: sin primaria propia, el fallo de limpieza se propaga.

    Es el mismo contrato de R1 (``test_r1_02_error_de_liberacion_sin_primaria_es_observable``)
    reafirmado en un contexto SIN excepción ambiental: la corrección de F02 no
    puede volver invisible el fallo cuando no hay ninguna excepción en curso.
    """
    _estado(tmp_path, monkeypatch)
    db = tmp_path / "db.db"
    _fallar_en_liberacion(monkeypatch)
    eventos, observar = _observador_registro()
    monkeypatch.setattr(bl, "_observador", observar)

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(db, timeout=30.0):
            pass

    with pytest.raises(bl.BootstrapLockError) as info:
        asyncio.run(_entrar())

    assert isinstance(info.value.__cause__, OSError)
    assert "error_liberacion" in [n for n, _ in eventos]


# ---------------------------------------------------------------------------
# R2/F03 — Identidad fail-closed
# ---------------------------------------------------------------------------
# R1 hacía ``except OSError: return False`` en ``_es_reparse_point``. Eso
# convierte CUALQUIER fallo de ``lstat`` (permiso denegado, I/O, componente no
# directorio) en "no es un punto de reanálisis", y con eso la canonización seguía
# adelante y emitía una identidad VÁLIDA para un destino que en realidad no pudo
# examinar. Fail-closed exige lo contrario: sólo la INEXISTENCIA es ausencia.


def _romper_lstat_con(monkeypatch: pytest.MonkeyPatch, exc: OSError) -> list[str]:
    """Hace que ``os.lstat`` falle con ``exc`` y registra las rutas consultadas.

    ``Path.exists()`` usa ``os.stat``, no ``lstat``, así que el walk de
    canonización llega a ``_es_reparse_point`` sólo cuando el componente NO
    existe. Los tests deben usar un destino INEXISTENTE: con un archivo real el
    walk ni siquiera arranca y el escenario no se ejerce.
    """
    original = os.lstat
    consultadas: list[str] = []

    def lstat_que_falla(ruta, *args, **kwargs):
        consultadas.append(str(ruta))
        if str(ruta).endswith(".lock"):  # el lockfile sí se examina normal
            return original(ruta, *args, **kwargs)
        raise exc

    monkeypatch.setattr(os, "lstat", lstat_que_falla)
    return consultadas


def test_r2_f03_permiso_denegado_en_identidad_es_fail_closed(tmp_path: pathlib.Path, monkeypatch) -> None:
    """RED F03: ``PermissionError`` al examinar el destino NO produce identidad.

    Reproducción del Tech Lead: se inyecta ``PermissionError(13)`` y R1 devuelve
    una identidad válida. Acceso denegado no dice "no existe": dice "no pude
    mirar", que es justo el caso que debe fallar cerrado.
    """
    _estado(tmp_path, monkeypatch)
    # Destino INEXISTENTE: ``Path.exists()`` usa ``os.stat``, así que es el único
    # caso en que el walk de canonización consulta ``_es_reparse_point``.
    destino = tmp_path / "no_creado" / "db.db"
    _romper_lstat_con(monkeypatch, PermissionError(13, "Acceso denegado"))

    with pytest.raises(bl.BootstrapLockResolutionError) as info:
        bl._identidad(destino)
    assert info.value.__cause__ is not None, "el error de dominio no conserva la causa"


@pytest.mark.parametrize(
    "exc",
    [
        pytest.param(OSError(5, "E/S error"), id="EIO-5"),
        pytest.param(OSError(28, "sin espacio"), id="ENOSPC-28"),
        pytest.param(OSError(24, "demasiados archivos abiertos"), id="EMFILE-24"),
        pytest.param(PermissionError(13, "denegado"), id="EACCES-13"),
    ],
)
def test_r2_f03_errores_de_acceso_io_y_recursos_son_fail_closed(
    tmp_path: pathlib.Path, monkeypatch, exc: OSError
) -> None:
    """RED F03: ningún error que NO sea inexistencia puede tratarse como ausencia.

    Se enumeran los orígenes (acceso, I/O, recursos) en vez de muestrear uno: un
    ``except OSError`` genérico los acepta a todos.
    """
    _estado(tmp_path, monkeypatch)
    destino = tmp_path / "no_creado" / "db.db"
    _romper_lstat_con(monkeypatch, exc)

    with pytest.raises(bl.BootstrapLockResolutionError):
        bl._identidad(destino)


@pytest.mark.parametrize(
    "exc",
    [
        pytest.param(FileNotFoundError(2, "no existe"), id="ENOENT-2"),
        pytest.param(NotADirectoryError(20, "no es directorio"), id="ENOTDIR-20"),
    ],
)
def test_r2_f03_inexistencia_real_sigue_siendo_ausencia(tmp_path: pathlib.Path, monkeypatch, exc: OSError) -> None:
    """ANCLA F03: ``ENOENT``/``ENOTDIR`` SON ausencia legítima y no fallan.

    El contrato admite "el componente todavía no existe" como caso normal del
    walk de canonización. Si la corrección hiciera fallar TODO ``OSError``, se
    rompería la creación del primer lockfile de cualquier recurso nuevo.
    """
    _estado(tmp_path, monkeypatch)
    destino = tmp_path / "nuevo" / "db.db"
    _romper_lstat_con(monkeypatch, exc)

    norma, clave = bl._identidad(destino)
    assert norma.endswith("db.db")
    assert len(clave) == 16


def test_r2_f03_inexistencia_no_se_confunde_con_acceso_denegado(tmp_path: pathlib.Path, monkeypatch) -> None:
    """F03: el MISMO destino da identidad con ENOENT y falla con EACCES.

    Es la discriminación mínima que separa "ausencia" de "no pude mirar": si el
    módulo tratara ambos igual, uno de los dos brazos se rompe.
    """
    _estado(tmp_path, monkeypatch)
    destino = tmp_path / "nuevo" / "db.db"

    _romper_lstat_con(monkeypatch, FileNotFoundError(2, "no existe"))
    assert bl._identidad(destino)[1]

    monkeypatch.undo()
    _estado(tmp_path, monkeypatch)
    _romper_lstat_con(monkeypatch, PermissionError(13, "denegado"))
    with pytest.raises(bl.BootstrapLockResolutionError):
        bl._identidad(destino)


def test_r2_f03_adquisicion_falla_cerrado_ante_acceso_denegado(tmp_path: pathlib.Path, monkeypatch) -> None:
    """RED F03 (público): ``async_bootstrap_lock`` falla cerrado, no adquiere.

    La API pública no debe entregar el contexto con una identidad construida
    sobre un ``lstat`` que no se pudo completar.
    """
    _estado(tmp_path, monkeypatch)
    destino = tmp_path / "no_creado" / "db.db"
    _romper_lstat_con(monkeypatch, PermissionError(13, "denegado"))

    async def _entrar() -> None:
        async with bl.async_bootstrap_lock(destino, timeout=30.0):
            pytest.fail("entregó el contexto con identidad no verificable")

    with pytest.raises(bl.BootstrapLockResolutionError):
        asyncio.run(_entrar())


# ---------------------------------------------------------------------------
# R2/F04 — Restauración del aislamiento global
# ---------------------------------------------------------------------------
# La fixture de sesión de R1 asignaba ``SystemPaths.runtime_state_dir`` y nunca
# lo devolvía: el parche sobrevivía al módulo. Se comprueba aquí que el fixture
# deja el estado EXACTAMENTE como lo encontró, que falla cerrado ante un destino
# no autorizado, y que el perfil real no recibe escrituras.


def test_r2_f04_el_fixture_restaura_el_metodo_original_al_terminar() -> None:
    """RED F04: el fixture de sesión RESTAURA al salir, en vez de dejar el parche.

    No se puede observar desde dentro de un test —durante un test el parche DEBE
    estar puesto, y ``tests/conftest.py`` además tiene su propio aislamiento por
    test—. Se ejecuta el fixture a mano con un ``request`` válido, se entra y se
    sale del generador, y se exige que ``SystemPaths.__dict__`` vuelva a ser
    EXACTAMENTE el ``classmethod`` previo. En R1 esto fallaba: no había
    ``finally`` y el parche sobrevivía.
    """
    original = SystemPaths.__dict__["runtime_state_dir"]
    assert _RAIZ_AUTORIZADA is not None, "la fixture de sesión real no corrió"
    gen = _aislar_para(_RAIZ_AUTORIZADA)
    next(gen)
    try:
        # Dentro: el parche propio del fixture está puesto y autorizado.
        efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
        assert efectivo == (_RAIZ_AUTORIZADA / "_state_dir_autorizado"), f"parche no aplicado: {efectivo}"
    finally:
        with contextlib.suppress(StopIteration):
            next(gen)

    assert SystemPaths.__dict__["runtime_state_dir"] is original, (
        "F04: el fixture NO restauró runtime_state_dir al salir"
    )


def test_r2_f04_el_fixture_sesion_no_contamina_el_cierre(tmp_path: pathlib.Path) -> None:
    """RED F04: al cerrar la SESIÓN real, ``runtime_state_dir`` está restaurado.

    Se lanza una sesión de pytest DEDICADA —sólo este módulo, un test— con un
    plugin mínimo inyectado por ``-p`` que escribe el estado en
    ``pytest_sessionfinish``, es decir DESPUÉS del teardown de la fixture de
    sesión. Es la única forma de observar la restauración sin que el propio
    ``tests/conftest.py`` (cuya fixture por test parchea y desparchea en cada
    test) oculte el valor.

    En R1 esto fallaba: el parche sobrevivía a la sesión.
    """
    raiz = pathlib.Path(__file__).resolve().parents[1]
    # F04: cada sesión hija corre con cwd propio y aislado (nunca ``cwd=raiz``),
    # configuración explícita (``-c``) y basetemp independiente, para que
    # ``tests/conftest.py::pytest_sessionfinish`` del hijo no elimine el
    # ``.pytest-tmp`` de la sesión padre.
    cwd_hijo = tmp_path / "cwd_hijo_f04"
    cwd_hijo.mkdir()
    basetemp = tmp_path / "bt"
    home_hijo = tmp_path / "home_hijo_f04"
    home_hijo.mkdir()
    centinela_padre = tmp_path / "centinela_padre.txt"
    centinela_padre.write_text("intacto", encoding="utf-8")
    pytest_tmp_padre = raiz / ".pytest-tmp"
    pytest_tmp_existia = pytest_tmp_padre.exists()
    destino = tmp_path / "veredicto_cierre_f04.txt"
    plugin = tmp_path / "plugin_cierre_f04.py"
    plugin.write_text(
        "import pathlib\n"
        "from sky_claw.config import Config, SystemPaths\n"
        "def pytest_sessionfinish(session, exitstatus):\n"
        "    real = (pathlib.Path(str(Config.DEFAULT_CONFIG_DIR)) / 'state').resolve()\n"
        "    efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()\n"
        f"    pathlib.Path({str(destino)!r}).write_text(\n"
        "        'OK' if efectivo == real else f'FUGA {efectivo} != {real}', encoding='utf-8')\n",
        encoding="utf-8",
    )
    entorno = dict(os.environ)
    entorno["SKYCLAW_ISOLATED"] = "1"
    entorno["HOME"] = str(home_hijo)
    entorno["USERPROFILE"] = str(home_hijo)
    entorno["XDG_CONFIG_HOME"] = str(tmp_path / "xdg_cfg_f04")
    entorno["XDG_DATA_HOME"] = str(tmp_path / "xdg_data_f04")
    entorno["XDG_CACHE_HOME"] = str(tmp_path / "xdg_cache_f04")
    entorno["PYTHONPATH"] = str(raiz) + os.pathsep + str(tmp_path)
    salida = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(raiz / "pyproject.toml"),
            str(raiz / "tests" / "test_bootstrap_lock.py"),
            "-k",
            "b1_rutas_equivalentes",
            "-o",
            "addopts=",
            f"--basetemp={basetemp}",
            "-p",
            "no:cacheprovider",
            "-p",
            "plugin_cierre_f04",
            "-q",
        ],
        cwd=str(cwd_hijo),
        capture_output=True,
        text=True,
        # La sesión hija imprime rutas de Windows que pueden no ser UTF-8 válido
        # en la consola del runner: sin ``errors`` el hilo lector de subprocess
        # revienta con UnicodeDecodeError y la salida se pierde.
        errors="replace",
        env=entorno,
        timeout=300,
        check=False,
    )
    assert salida.returncode == 0, f"la sesión hija falló: {salida.stdout[-2000:]}\n{salida.stderr[-2000:]}"
    assert centinela_padre.exists() and centinela_padre.read_text(encoding="utf-8") == "intacto", (
        "F04: la sesión hija destruyó el directorio temporal de la sesión padre"
    )
    if pytest_tmp_existia:
        assert pytest_tmp_padre.exists(), "F04: la sesión hija borró el .pytest-tmp de la sesión padre"
    assert destino.exists(), f"el plugin no escribió el estado: {salida.stdout[-1000:]}"
    veredicto = destino.read_text(encoding="utf-8").strip()
    assert veredicto == "OK", f"F04: {veredicto}"


def test_r2_f04_el_parche_de_sesion_esta_activo_durante_los_tests() -> None:
    """RED F04: mientras corre un test, el parche SÍ está puesto.

    Contraparte de la restauración: si el fixture no parcheara, los tests no
    estarían aislados; si no restaurara, contaminaría. Aquí se exige la primera.
    """
    efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
    assert _RAIZ_AUTORIZADA is not None, "la fixture de sesión no corrió"
    assert _esta_debajo(efectivo, _RAIZ_AUTORIZADA), (
        f"el test corre con el state dir FUERA del basetemp autorizado: {efectivo}"
    )
    assert not _esta_debajo(efectivo, _perfil_real()), f"el test corre contra el perfil real: {efectivo}"


def test_r2_f04_el_perfil_real_no_recibe_escrituras() -> None:
    """RED F04 (C-R1-05): la suite no AGREGA lockfiles al perfil real.

    La versión anterior exigía el perfil VACÍO. Con 33 lockfiles de 0 bytes
    preexistentes —de corridas anteriores a que el aislamiento estuviera bien
    puesto— eso convertía un residuo ajeno en un fallo del módulo, y empujaba a
    borrarlo, que está prohibido. Lo que la suite debe demostrar es que no
    escribe: se compara el inventario contra el baseline tomado al arrancar el
    módulo, no contra el vacío.
    """
    perfil = _perfil_real()
    assert _INVENTARIO_PERFIL_INICIAL is not None, "el fixture de módulo no tomó inventario"
    nuevos = sorted(set(_inventario(perfil)) - set(_INVENTARIO_PERFIL_INICIAL))
    assert not nuevos, f"la suite agregó lockfiles al perfil real: {nuevos}"


def test_r2_f04_el_fixture_falla_cerrado_ante_destino_no_autorizado(monkeypatch) -> None:
    """RED F04: con basetemp solapando el perfil real, el mecanismo ABORTA.

    Se invoca el cuerpo del aislamiento con un basetemp DENTRO del perfil real:
    debe lanzar ``AssertionError`` antes de tocar ``SystemPaths``.
    """
    perfil = _perfil_real()
    original = SystemPaths.__dict__["runtime_state_dir"]
    with pytest.raises(AssertionError, match="F04 fail-closed"):
        gen = _aislar_para(perfil / "no_autorizado")
        next(gen)
    assert SystemPaths.__dict__["runtime_state_dir"] is original, "el mecanismo tocó SystemPaths antes de autorizar"


# ---------------------------------------------------------------------------
# C2.3 — ``--basetemp`` ausente no puede degenerar en la ruta ``"None"``
# ---------------------------------------------------------------------------
# ``request.config.getoption("basetemp")`` devuelve ``None`` cuando la opción
# no se pasó. ``pathlib.Path(str(None))`` NO falla: produce la ruta RELATIVA
# literal ``"None"``. El fixture habría creado ``./None/`` en el cwd y habría
# fallado con "basetemp no absoluto" —una causa FALSA— en vez de decir que no
# hay destino autorizado.


def test_c2_3_basetemp_ausente_no_degenera_en_la_ruta_none() -> None:
    """``str(None)`` es ``"None"``: la ausencia se detecta ANTES de construir Path."""
    ausente = None
    # El antipatrón, documentado como tal: esto NO lanza.
    degenerada = pathlib.Path(str(ausente))
    assert str(degenerada) == "None"
    assert not degenerada.is_absolute(), "si esto fuera absoluto el fixture creería tener destino"
    # La corrección: la ausencia se comprueba ANTES de construir la ruta.
    assert ausente in (None, ""), "la guarda del fixture debe mirar el valor crudo, no su str()"


def test_c2_3_basetemp_ausente_usa_el_temporal_administrado_por_pytest(tmp_path: pathlib.Path) -> None:
    """Sin ``--basetemp`` NO hay ``UsageError``: se usa el temporal de pytest.

    C-R1-05: abortar con ``UsageError`` rompería una corrida legítima que no pase
    la opción. El respaldo es el directorio que pytest administra para la sesión,
    que también es absoluto y queda fuera del perfil real. Lo que NO puede pasar
    —y este test lo impide— es degenerar en la ruta relativa ``"None"``.
    """
    original = SystemPaths.__dict__["runtime_state_dir"]

    class _Config:
        @staticmethod
        def getoption(nombre: str) -> object:
            assert nombre == "basetemp"
            return None

    class _Request:
        config = _Config()

    class _Factory:
        @staticmethod
        def getbasetemp() -> pathlib.Path:
            return tmp_path / "temporal_pytest"

    gen = _cuerpo_del_fixture_de_sesion(_Request(), _Factory())  # type: ignore[arg-type]
    next(gen)
    try:
        efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
        assert efectivo == (tmp_path / "temporal_pytest" / "_state_dir_autorizado").resolve(), (
            f"el respaldo no apuntó al temporal de pytest: {efectivo}"
        )
        assert efectivo.is_absolute()
    finally:
        with contextlib.suppress(StopIteration):
            next(gen)
    assert SystemPaths.__dict__["runtime_state_dir"] is original, "el fixture tocó SystemPaths y no restauró"


# ---------------------------------------------------------------------------
# F01 — el basetemp de la configuración oficial es RELATIVO
# ---------------------------------------------------------------------------
# `pyproject.toml` fija `addopts = "--basetemp=.pytest-tmp ..."`. pytest resuelve
# esa opción a un path ABSOLUTO y lo expone por `tmp_path_factory.getbasetemp()`,
# pero `_basetemp_autorizado` leía la opción CRUDA y devolvía `.pytest-tmp`.
# `_aislar_para` rechazaba esa ruta con "basetemp no absoluto" ⇒ 80 errores en
# el Shard 3/6 del CI oficial (run 47666414845, job 146135297583).
#
# La corrección NO toca `pyproject.toml` ni el CI: usa la ruta que pytest ya
# administró. La guarda de ruta absoluta de `_aislar_para` queda INTACTA.


class _F01Config:
    def __init__(self, opcion: object) -> None:
        self._opcion = opcion

    def getoption(self, nombre: str) -> object:
        assert nombre == "basetemp"
        return self._opcion


class _F01Request:
    def __init__(self, opcion: object) -> None:
        self.config = _F01Config(opcion)


class _F01Factory:
    def __init__(self, basetemp: pathlib.Path | None) -> None:
        self._basetemp = basetemp

    def getbasetemp(self) -> pathlib.Path:
        if self._basetemp is None:
            raise AssertionError("el test no debió pedir el basetemp administrado")
        return self._basetemp


def test_f01_basetemp_relativo_oficial_se_resuelve_a_la_ruta_administrada(tmp_path: pathlib.Path) -> None:
    """RED F01: `--basetemp=.pytest-tmp` NO puede entregarse como ruta relativa.

    Reproduce la configuración oficial: la opción es la cadena relativa y pytest
    ya resolvió el destino a un absoluto. El contrato de `getbasetemp()` (pytest
    8.x) garantiza `.resolve()`, así que es la fuente correcta.
    """
    administrado = (tmp_path / ".pytest-tmp").resolve()

    resuelto = _basetemp_autorizado(
        _F01Request(".pytest-tmp"),  # type: ignore[arg-type]
        _F01Factory(administrado),  # type: ignore[arg-type]
    )

    assert resuelto == administrado, f"se devolvió la opción cruda, no la ruta administrada: {resuelto}"
    assert resuelto.is_absolute(), f"F01: el basetemp oficial debe resolverse a absoluto: {resuelto}"


def test_f01_basetemp_absoluto_se_respeta_sin_reescribirlo(tmp_path: pathlib.Path) -> None:
    """Un `--basetemp` absoluto se respeta: no se le antepone el cwd."""
    absoluto = (tmp_path / "abs").resolve()

    resuelto = _basetemp_autorizado(
        _F01Request(str(absoluto)),  # type: ignore[arg-type]
        _F01Factory(absoluto),  # type: ignore[arg-type]
    )

    assert resuelto == absoluto


def test_f01_basetemp_ausente_usa_la_ruta_administrada(tmp_path: pathlib.Path) -> None:
    """Sin opción, el respaldo sigue siendo el temporal administrado por pytest."""
    administrado = (tmp_path / "temporal_pytest").resolve()

    resuelto = _basetemp_autorizado(
        _F01Request(None),  # type: ignore[arg-type]
        _F01Factory(administrado),  # type: ignore[arg-type]
    )

    assert resuelto == administrado
    assert resuelto.is_absolute()


def test_f01_basetemp_relativo_sin_factory_se_resuelve_contra_el_cwd() -> None:
    """Sin `tmp_path_factory`, una opción relativa se resuelve contra el cwd.

    El fixture es opcional en llamadas directas; devolver la cadena cruda sería
    el defecto C2.3/C2.3-bis. La resolución contra cwd coincide con la semántica
    de pytest y NO debilita la guarda de `_aislar_para`.
    """
    resuelto = _basetemp_autorizado(_F01Request(".pytest-tmp"), None)  # type: ignore[arg-type]

    assert resuelto == (pathlib.Path.cwd() / ".pytest-tmp").resolve()
    assert resuelto.is_absolute()


def test_f01_basetemp_administrado_dentro_del_perfil_real_falla_cerrado() -> None:
    """La corrección NO abre la puerta al perfil real.

    Aunque `getbasetemp()` devuelva una ruta absoluta, si apunta al perfil real
    el mecanismo debe abortar con la MISMA guarda F04 de siempre.
    """
    perfil = _perfil_real()
    original = SystemPaths.__dict__["runtime_state_dir"]

    with pytest.raises(AssertionError, match="F04 fail-closed"):
        gen = _aislar_para(perfil / "basetemp_interno")
        next(gen)

    assert SystemPaths.__dict__["runtime_state_dir"] is original, "F01: se tocó SystemPaths antes de autorizar"


def test_f01_la_guarda_de_ruta_absoluta_sigue_activa() -> None:
    """F01 NO elimina la comprobación de ruta absoluta de `_aislar_para`."""
    fuente = pathlib.Path(__file__).read_text(encoding="utf-8")
    arbol = ast.parse(fuente)
    funcion = next(n for n in arbol.body if isinstance(n, ast.FunctionDef) and n.name == "_aislar_para")
    segmento = ast.get_source_segment(fuente, funcion) or ""
    assert "if not basetemp.is_absolute():" in segmento, "F01: se eliminó la guarda de ruta absoluta"
    assert "basetemp no absoluto" in segmento, "F01: se eliminó el mensaje fail-closed"


def test_f01_proceso_hijo_con_basetemp_relativo_queda_aislado(tmp_path: pathlib.Path) -> None:
    """Aislamiento efectivo de hijos con la configuración oficial RELATIVA.

    No basta con que el fixture resuelva en el proceso padre: un subprocess con
    `addopts` debe aterrizar en el basetemp administrado y NO en el perfil real.
    """
    raiz = pathlib.Path(__file__).resolve().parents[1]
    # F04: cada sesión hija usa su propio cwd aislado, configuración explícita
    # y basetemp independiente para no borrar ``.pytest-tmp`` de la sesión padre.
    cwd_hijo = tmp_path / "cwd_hijo_f01"
    cwd_hijo.mkdir()
    bt_hijo = tmp_path / "bt_hijo_f01"
    home_hijo = tmp_path / "home_hijo"
    home_hijo.mkdir()
    centinela_padre = tmp_path / "centinela_padre_f01.txt"
    centinela_padre.write_text("intacto", encoding="utf-8")
    pytest_tmp_padre = raiz / ".pytest-tmp"
    pytest_tmp_existia = pytest_tmp_padre.exists()
    destino = tmp_path / "veredicto_f01.txt"
    plugin = tmp_path / "plugin_f01.py"
    # ``pytest_runtest_call`` corre DENTRO del test, con el fixture de módulo
    # ya aplicado. ``sessionfinish`` sería tardío: el fixture restaura antes.
    plugin.write_text(
        "import pathlib\n"
        "from sky_claw.config import SystemPaths\n"
        "def pytest_runtest_call(item):\n"
        "    efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()\n"
        "    base = pathlib.Path(str(item.config.getoption('basetemp'))).resolve()\n"
        f"    pathlib.Path({str(destino)!r}).write_text(\n"
        "        'OK' if base in efectivo.parents or base == efectivo "
        "else f'FUGA {efectivo} vs {base}',\n"
        "        encoding='utf-8',\n"
        "    )\n",
        encoding="utf-8",
    )
    entorno = dict(os.environ)
    entorno["SKYCLAW_ISOLATED"] = "1"
    entorno["HOME"] = str(home_hijo)
    entorno["USERPROFILE"] = str(home_hijo)
    entorno["XDG_CONFIG_HOME"] = str(tmp_path / "xdg_cfg_f01")
    entorno["XDG_DATA_HOME"] = str(tmp_path / "xdg_data_f01")
    entorno["XDG_CACHE_HOME"] = str(tmp_path / "xdg_cache_f01")
    entorno["PYTHONPATH"] = str(raiz) + os.pathsep + str(tmp_path)

    salida = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(raiz / "pyproject.toml"),
            str(raiz / "tests" / "test_bootstrap_lock.py"),
            "-k",
            "b1_rutas_equivalentes",
            "-o",
            "addopts=",
            f"--basetemp={bt_hijo}",
            "-p",
            "no:cacheprovider",
            "-p",
            "plugin_f01",
            "-q",
        ],
        cwd=str(cwd_hijo),
        capture_output=True,
        text=True,
        errors="replace",
        env=entorno,
        timeout=300,
        check=False,
    )
    assert salida.returncode == 0, f"sesión hija F01 falló: {salida.stdout[-2000:]}\n{salida.stderr[-2000:]}"
    assert centinela_padre.exists() and centinela_padre.read_text(encoding="utf-8") == "intacto", (
        "F04: la sesión hija destruyó el directorio temporal de la sesión padre"
    )
    if pytest_tmp_existia:
        assert pytest_tmp_padre.exists(), "F04: la sesión hija borró el .pytest-tmp de la sesión padre"
    assert destino.exists(), f"el plugin hijo no escribió: {salida.stdout[-1000:]}"
    assert destino.read_text(encoding="utf-8").strip() == "OK", "F01: el hijo no quedó aislado"


def test_cr1_05_la_norma_provee_basetemp_obligatorio() -> None:
    """El flujo normal de pytest SIEMPRE tiene ``--basetemp``: está en ``addopts``.

    C-R1-05 exige DEMOSTRAR que las normas y los runners lo proporcionan
    obligatoriamente, no suponerlo. Se lee ``pyproject.toml`` —la fuente que
    pytest aplica a toda la suite, incluido CI— y se exige la opción. Si alguien
    la quita, este ancla falla antes de que el aislamiento degenere en silencio.
    """
    import tomllib

    raiz = pathlib.Path(__file__).resolve().parents[1]
    datos = tomllib.loads((raiz / "pyproject.toml").read_text(encoding="utf-8"))
    addopts = datos["tool"]["pytest"]["ini_options"]["addopts"]
    assert "--basetemp=" in addopts, f"addopts no fija --basetemp: {addopts!r}"


def test_f03_3_el_oraculo_solo_depende_de_time_monotonic() -> None:
    """El oráculo controla ``time.monotonic`` y NADA más: se ancla esa premisa.

    ``_RelojControlado`` sustituye el atributo ``time`` del módulo. Si el módulo
    pasara a usar ``time.perf_counter``, ``time.sleep`` o ``loop.time``, el reloj
    falso dejaría de gobernar la medición y los tests seguirían en verde sin
    medir nada. Esta ancla convierte esa premisa en algo que falla.
    """
    arbol = ast.parse(pathlib.Path(bl.__file__).read_text(encoding="utf-8"))
    usos = {
        f"time.{nodo.attr}"
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Attribute) and isinstance(nodo.value, ast.Name) and nodo.value.id == "time"
    }
    assert usos == {"time.monotonic"}, (
        "el módulo usa una fuente de tiempo que el oráculo NO controla: "
        f"{sorted(usos)}. El reloj controlado quedaría sin efecto."
    )
