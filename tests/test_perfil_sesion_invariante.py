"""Ancla del invariante del perfil MO2 de sesión.

Por qué existe: el PR #454 creó la flag ``--profile`` y un perfil único de sesión
(``_resolve_mo2_profile``), lo cableó a la familia FOMOD y dejó al resto del árbol
en el literal ``"Default"``. La auditoría post-merge de #452–#458 encontró tres
consecuencias que la suite entera (4487 tests en verde) no detectaba:

- de los ocho tools del registry que operan sobre un perfil, solo
  ``install_mod_from_archive`` recibía el de la sesión;
- ``_bootloader.py`` construía el ``SupervisorAgent`` sin ``profile_name``, así que
  agente y GUI trabajaban sobre perfiles distintos en el mismo proceso;
- ``app_context`` hardcodeaba ``profile="Default"`` en el runner de LOOT —el que
  MUTA ``plugins.txt``/``loadorder.txt``— y en la sincronización inicial.

El ancla que debía atajarlo (``test_app_context_profile.py``) falla por **muestrear**:
afirma que tres strings están en el fuente de ``_start_full_inner``, y pasaba en verde
con los ``profile="Default"`` que quedaban en esa misma función.

Estos tests enumeran en vez de muestrear (ver "La regla que más se viola" en
``AGENTS.md``). La propiedad que congelan es del MECANISMO, no del proceso:

    el perfil de sesión solo aísla si NINGÚN camino puede elegir otro.

De ahí las cuatro familias de abajo: la superficie que el LLM ve, el
comportamiento observable de cada tool, los literales en los call sites y los
constructores del supervisor.
"""

from __future__ import annotations

import ast
import inspect
import json
import pathlib
from collections.abc import AsyncIterator
from typing import Any

import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry, system_tools
from sky_claw.app.security.path_validator import PathViolationError
from sky_claw.local.fomod.installer import InstallResult
from sky_claw.local.mo2.vfs import CambioDeEstado
from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService
from tests._candado_libre import GestorQueConcede

RAIZ = pathlib.Path(__file__).resolve().parents[1]
PAQUETE = RAIZ / "sky_claw"

#: Perfil de sesión usado por los tests de comportamiento. Deliberadamente NO es
#: "Default": el defecto original era invisible justo porque el valor correcto y el
#: fallback coincidían en la instalación típica.
PERFIL = "Requiem"


# ---------------------------------------------------------------------------
# 1. Superficie: el LLM no elige el perfil
# ---------------------------------------------------------------------------


def _registry(**kwargs: Any) -> AsyncToolRegistry:
    base: dict[str, Any] = {"registry": None, "mo2": None, "sync_engine": None}
    base.update(kwargs)
    return AsyncToolRegistry(**base)


def test_ningun_params_model_expone_profile_al_llm() -> None:
    """El perfil queda fijo durante la sesión (spec de #454): exponerlo como
    argumento del tool contradice ese contrato y devuelve al LLM la capacidad de
    elegir el perfil equivocado. Un tool nuevo que lo reexponga rompe acá."""
    expuestos = {
        nombre: sorted(td.params_model.model_fields)
        for nombre, td in _registry()._tools.items()
        if td.params_model is not None and "profile" in td.params_model.model_fields
    }

    assert expuestos == {}, f"tools que devuelven la elección del perfil al LLM: {expuestos}"


def test_el_perfil_de_sesion_se_valida_al_construir_el_registry() -> None:
    """Al sacar ``profile`` de los schemas se va también su ``pattern`` de pydantic,
    que era lo que rechazaba ``"Default; rm -rf /"``. La defensa no desaparece: se
    muda al constructor, que es el único punto por el que entra ahora."""
    with pytest.raises(PathViolationError):
        _registry(mo2_profile="Default; rm -rf /")
    with pytest.raises(PathViolationError):
        _registry(mo2_profile="../escape")


# ---------------------------------------------------------------------------
# 2. Comportamiento: la familia completa usa el perfil de sesión
# ---------------------------------------------------------------------------


def _familia_por_introspeccion() -> set[str]:
    """Handlers de ``system_tools`` que reciben un perfil MO2.

    Se deriva del código, no de una lista escrita a mano: agregar un handler con
    parámetro ``profile`` mete el nombre acá solo y rompe la igualdad literal de
    :data:`FAMILIA_DEL_PERFIL` hasta que alguien decida qué hacer con él.
    """
    encontrados = set()
    for nombre, obj in vars(system_tools).items():
        if not inspect.iscoroutinefunction(obj) or nombre.startswith("_"):
            continue
        if "profile" in inspect.signature(obj).parameters:
            encontrados.add(nombre)
    return encontrados


#: Igualdad literal, no subconjunto: es la diferencia entre atajar al hermano que
#: falta y atajar solo a los que ya conocíamos.
FAMILIA_DEL_PERFIL = {
    "analyze_esp_conflicts",
    "check_load_order",
    "detect_conflicts",
    # ADR 0016 (H-1, PR B): la tool de la etapa 6 dejó de llamar con el perfil
    # literal `"agent-tool"` —que no es un perfil de MO2— y recibe el de sesión.
    # Entra a la familia por introspección, no por decisión de esta lista.
    "generate_bashed_patch",
    "install_mod_from_archive",
    "launch_game",
    "run_loot_sort",
    "toggle_mod",
    # ``uninstall_mod`` SALIÓ a propósito: ``mods/`` es de la instancia, así que quita la entrada de TODOS
    # los perfiles y no recibe ninguno (``test_desinstalar_mod_papelera.py`` lo prueba sobre disco).
}


def test_la_familia_del_perfil_esta_congelada() -> None:
    assert _familia_por_introspeccion() == FAMILIA_DEL_PERFIL


class _FakeMO2:
    """Registra el perfil con el que se invocó CADA operación de MO2."""

    def __init__(self) -> None:
        self.root = pathlib.Path.home() / "MO2Portable"
        self.install_root = self.root
        self.data_root = self.root
        self.mods_dir = self.root / "mods"
        self.perfiles_vistos: list[tuple[str, str]] = []

    async def read_modlist(self, profile: str) -> AsyncIterator[tuple[str, bool]]:
        self.perfiles_vistos.append(("read_modlist", profile))
        return
        yield  # pragma: no cover — hace de esto un generador asíncrono vacío

    async def add_mod_to_modlist(self, mod_name: str, profile: str = "Default") -> None:
        self.perfiles_vistos.append(("add_mod_to_modlist", profile))

    async def inspeccionar_cambio_de_estado(self, mod_name: str, profile: str, enable: bool) -> CambioDeEstado:
        self.perfiles_vistos.append(("inspeccionar_cambio_de_estado", profile))
        return CambioDeEstado(nombre=mod_name, ya_esta=False)

    async def toggle_mod_in_modlist(self, mod_name: str, profile: str, enable: bool) -> None:
        self.perfiles_vistos.append(("toggle_mod_in_modlist", profile))

    async def launch_game(self, profile: str) -> dict[str, str]:
        self.perfiles_vistos.append(("launch_game", profile))
        return {"status": "launched"}


class _FakeHITL:
    async def request_approval(self, **kwargs: Any) -> Any:
        from sky_claw.app.security.hitl import Decision

        return Decision.APPROVED


class _FakeFomodInstaller:
    file_state_provider = None

    async def install(self, **kwargs: Any) -> InstallResult:
        return InstallResult(mod_name="TestMod", files_copied=["a.esp"], installed=True)


class _FakeLootService:
    """El servicio único de LOOT: registra el perfil con el que la tool le pide
    ordenar, en el MISMO registro que mira el oráculo de MO2."""

    def __init__(self, mo2: _FakeMO2) -> None:
        self._mo2 = mo2

    async def sort_load_order(self, params: Any) -> dict[str, Any]:
        self._mo2.perfiles_vistos.append(("sort_load_order", params.profile_name))
        return {"success": True, "message": "", "return_code": 0, "sorted_plugins": []}


class _FakeXEditRunner:
    pass


class _FakeRegistry:
    async def find_missing_masters_for_mods(self, mods: list[str]) -> list[Any]:
        return []


#: Una receta por miembro de :data:`FAMILIA_DEL_PERFIL`: con qué argumentos se
#: invoca el tool. El perfil NO aparece en ningún lado — ese es justamente el punto.
#: Un handler nuevo sin receta rompe :func:`test_toda_la_familia_tiene_receta`, y la
#: receta lo mete automáticamente en el test de comportamiento.
RECETAS: dict[str, dict[str, Any]] = {
    "analyze_esp_conflicts": {},
    "check_load_order": {},
    "detect_conflicts": {},
    "generate_bashed_patch": {},
    "install_mod_from_archive": {
        "archive_path": str(pathlib.Path.home() / "Modding" / "TestMod.zip"),
        "selections": {},
    },
    "launch_game": {},
    "run_loot_sort": {},
    "toggle_mod": {"mod_name": "TestMod", "enable": True},
}


def test_toda_la_familia_tiene_receta() -> None:
    assert set(RECETAS) == FAMILIA_DEL_PERFIL


@pytest.mark.parametrize("tool", sorted(RECETAS))
async def test_el_tool_usa_el_perfil_de_sesion(tool: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ninguna operación de MO2 puede ver un perfil distinto al de la sesión.

    Se afirma sobre lo que el tool le pidió a MO2, no sobre el fuente del wiring:
    un lambda que ignore ``self._mo2_profile`` pasa cualquier ancla textual y muere
    acá.
    """
    mo2 = _FakeMO2()

    def plugins_del_perfil(instancia: _FakeMO2, profile: str) -> list[str]:
        instancia.perfiles_vistos.append(("plugins.txt", profile))
        return []

    monkeypatch.setattr(system_tools, "plugins_activos_xedit", plugins_del_perfil)
    registry = _registry(
        registry=_FakeRegistry(),
        mo2=mo2,
        hitl=_FakeHITL(),
        fomod_installer=_FakeFomodInstaller(),
        loot_service=_FakeLootService(mo2),
        xedit_runner=_FakeXEditRunner(),
        lock_manager=GestorQueConcede(),
        mo2_profile=PERFIL,
    )

    # La etapa 6 asistida no le pide nada a MO2 ni devuelve `profile` en el payload: su
    # perfil compone rutas DENTRO del servicio. Se observa en el único punto donde el
    # handler decide —el enrutado de fase de ADR 0016—, porque espiar el servicio no
    # relaja el oráculo: si el lambda ignorara `self._mo2_profile`, acá se vería
    # "Default". Para las demás tools la lista queda vacía y no aporta nada.
    perfiles_del_servicio: list[str] = []
    original = WryeBashPipelineService.ejecutar_fase_asistida

    async def espia(self: Any, *, profile: str, **kwargs: Any) -> dict[str, Any]:
        perfiles_del_servicio.append(profile)
        return {"success": False, "reason": "SinRutasResolubles"}

    monkeypatch.setattr(WryeBashPipelineService, "ejecutar_fase_asistida", espia)
    try:
        salida = await registry.execute(tool, RECETAS[tool])
    finally:
        monkeypatch.setattr(WryeBashPipelineService, "ejecutar_fase_asistida", original)

    # Igualdad, no "ninguno distinto": la versión laxa pasaba VACUAMENTE si el handler
    # no llamaba al enrutado (lista vacía ⊆ cualquier cosa). Para la etapa 6 el perfil
    # sólo se puede observar ahí, así que el número de llamadas ES parte del oráculo.
    esperados = [PERFIL] if tool == "generate_bashed_patch" else []
    assert perfiles_del_servicio == esperados, (
        f"{tool} enrutó la etapa {len(perfiles_del_servicio)} vez/veces con "
        f"{perfiles_del_servicio}; se esperaba {esperados}"
    )
    equivocados = [(op, visto) for op, visto in mo2.perfiles_vistos if visto != PERFIL]
    assert not equivocados, f"{tool} operó sobre otro perfil: {equivocados}"
    # Una tool que rechaza antes de llegar a MO2 (sin candado de mods, sin HITL) no prueba nada de su perfil.
    assert mo2.perfiles_vistos or perfiles_del_servicio, f"{tool} no llegó a operar: {salida}"
    # Los tools que devuelven el perfil en su payload también tienen que nombrar el
    # de la sesión: es lo que el LLM lee y repite al operador.
    payload = json.loads(salida)
    if isinstance(payload, dict) and "profile" in payload:
        assert payload["profile"] == PERFIL


def test_el_servicio_unico_de_loot_se_construye_con_el_perfil_y_el_resolver_de_la_sesion() -> None:
    """A3 (#1176 / §R7.5.15), desde el servicio único: la instancia que reciben el
    agente y la GUI se construye con el perfil de la sesión y con el resolver de la
    sesión —los MISMOS objetos que recibe el registry—.

    Sin el perfil, el resolver de load order del servicio caía a ``"Default"``
    aunque la corrida fuera en otro perfil, y la evidencia del sort quedaba bajo un
    perfil distinto del que el guard de grass exige. La raíz de DATOS (no
    ``install_root``) la aporta el resolver de la sesión, que es el que la deriva
    de la metadata de la instancia. ``AppContext`` es demasiado pesado para
    construirlo acá: se compara sobre la llamada REAL que el arranque ejecuta (la
    misma variable va al servicio y al registry), y la costura del registry se
    verifica por comportamiento en ``test_el_tool_usa_el_perfil_de_sesion``.
    """
    arbol = ast.parse((RAIZ / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))

    def _llamada(nombre: str) -> ast.Call:
        (nodo,) = [
            n
            for n in ast.walk(arbol)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == nombre
        ]
        return nodo

    def _nombre(nodo: ast.Call, kwarg: str) -> str:
        (valor,) = [kw.value for kw in nodo.keywords if kw.arg == kwarg]
        assert isinstance(valor, ast.Name), ast.unparse(valor)
        return valor.id

    servicio = _llamada("LootSortingService")
    registry = _llamada("AsyncToolRegistry")
    assert _nombre(servicio, "profile") == _nombre(registry, "mo2_profile")
    assert _nombre(servicio, "path_resolver") == _nombre(registry, "path_resolver")


# ---------------------------------------------------------------------------
# 3. Call sites: ningún literal de perfil en el wiring
# ---------------------------------------------------------------------------

#: Llamadas con un perfil literal, contadas por módulo. Se congela el CONTEO y no
#: solo el nombre: agregar un segundo call site dentro de un módulo ya listado es el
#: punto de extensión más probable, y con un set de nombres pasaría sin romper nada
#: (mismo criterio que ``tests/test_db_connection_invariant.py``).
LITERALES_ESPERADOS: dict[str, int] = {
    # Vacío a propósito desde ADR 0016 (PR B). La única exención que quedaba era
    # `profile="agent-tool"` en `system_tools.generate_bashed_patch`: no era un perfil
    # de MO2 sino una etiqueta de identidad para el manifiesto del journal, y el PR B la
    # retiró junto con el cableado — la tool ahora compone `profiles/<perfil>/plugins.txt`
    # con el perfil de sesión, así que el literal habría resuelto rutas de un perfil
    # inexistente (H-1). La única excepción es Stage 6 en el perfil de la copia
    # descartable, ligado a la receta, la atestación y el snapshot del laboratorio.
    "sky_claw/local/mo2/wb315_candidate_lab.py": 5,
}

_KWARGS_DE_PERFIL = {"profile", "profile_name", "source_profile"}


def _call_sites_con_perfil_literal(archivo: pathlib.Path) -> list[tuple[int, str, str]]:
    try:
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
    except SyntaxError:  # pragma: no cover — el gate de ruff ya lo atajaría
        return []
    hallados = []
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.Call):
            continue
        for kw in nodo.keywords:
            if kw.arg in _KWARGS_DE_PERFIL and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                hallados.append((nodo.lineno, kw.arg, kw.value.value))
    return hallados


def test_el_wiring_no_pasa_perfiles_literales() -> None:
    real: dict[str, int] = {}
    detalle: dict[str, list[tuple[int, str, str]]] = {}
    for archivo in sorted(PAQUETE.rglob("*.py")):
        hallados = _call_sites_con_perfil_literal(archivo)
        if hallados:
            clave = str(archivo.relative_to(RAIZ)).replace("\\", "/")
            real[clave] = len(hallados)
            detalle[clave] = hallados

    assert real == LITERALES_ESPERADOS, (
        "cambió el conjunto de call sites con perfil literal; decidí si el nuevo "
        f"participa del perfil de sesión o es una exención consciente: {detalle}"
    )
    assert {valor for _, _, valor in detalle["sky_claw/local/mo2/wb315_candidate_lab.py"]} == {"WB315RC"}


def test_ninguna_linea_de_comando_fija_el_perfil() -> None:
    """Hermano posicional: los runners que invocan un binario arman ``--profile`` y
    su valor como dos elementos de una lista, así que el ancla de kwargs de arriba no
    los ve. ``SynthesisRunner`` tenía ``["--profile", "Default"]`` mientras el
    servicio que lo construye YA resolvía el perfil activo para su resolver de
    fuentes — el patch se generaba contra un perfil y sus fuentes contra otro.

    Se barre TODO el paquete, no solo Synthesis: cualquier runner futuro que fije el
    perfil en su línea de comando rompe acá.
    """
    fijos: list[str] = []
    for archivo in sorted(PAQUETE.rglob("*.py")):
        try:
            arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.List | ast.Tuple):
                continue
            for anterior, siguiente in zip(nodo.elts, nodo.elts[1:], strict=False):
                es_flag = isinstance(anterior, ast.Constant) and anterior.value in ("--profile", "--profile-name")
                if es_flag and isinstance(siguiente, ast.Constant):
                    clave = str(archivo.relative_to(RAIZ)).replace("\\", "/")
                    fijos.append(f"{clave}:{siguiente.lineno} → {siguiente.value!r}")

    assert fijos == [], f"perfil fijo en una línea de comando: {fijos}"


def test_todo_caller_de_la_familia_pasa_el_perfil() -> None:
    """Los handlers de la familia reciben ``profile`` keyword-only y sin default:
    un caller que lo omita revienta con ``TypeError`` recién en runtime.

    Ese hueco NO lo tapa ningún gate: ``sky_claw.app.agent.*`` tiene
    ``ignore_errors = true`` en la config de mypy (``pyproject.toml``), así que el
    type-check no ve ``system_tools.py``. Y el ancla de literales de arriba solo
    mira kwargs con valor constante, así que una llamada que directamente omita el
    argumento le pasa por al lado (hallazgo de review de Qodo, #460).

    Se enumeran TODAS las llamadas del paquete a esos nombres. Solo se miran
    llamadas por nombre pelado: ``mo2.launch_game(...)`` es el método de
    ``MO2Controller``, otra función que casualmente comparte nombre.
    """
    sin_perfil: list[str] = []
    for archivo in sorted(PAQUETE.rglob("*.py")):
        try:
            arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call) or not isinstance(nodo.func, ast.Name):
                continue
            if nodo.func.id not in FAMILIA_DEL_PERFIL:
                continue
            if not any(kw.arg == "profile" for kw in nodo.keywords):
                clave = str(archivo.relative_to(RAIZ)).replace("\\", "/")
                sin_perfil.append(f"{clave}:{nodo.lineno} → {nodo.func.id}")

    assert sin_perfil == [], f"callers de la familia que no pasan el perfil: {sin_perfil}"


# ---------------------------------------------------------------------------
# 4. Constructores del supervisor y del resolver
# ---------------------------------------------------------------------------


def test_toda_construccion_del_resolver_declara_su_perfil() -> None:
    """``PathResolutionService`` es la fuente del perfil para LOOT, DynDOLOD,
    Pandora, Wrye Bash y Synthesis (todos leen ``get_active_profile()``).

    Hoy hay una sola construcción en el paquete y pasa el perfil del supervisor,
    pero eso es un hecho verificado una vez, no un invariante: un resolver nuevo
    construido sin perfil devolvería el fallback y esos cinco runners volverían a
    divergir del perfil de sesión sin que nada se ponga rojo (hallazgo de review de
    Qodo, #460). Este ancla lo congela.
    """
    sin_perfil: list[str] = []
    for archivo in sorted(PAQUETE.rglob("*.py")):
        try:
            arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call):
                continue
            objetivo = nodo.func
            nombre = objetivo.attr if isinstance(objetivo, ast.Attribute) else getattr(objetivo, "id", "")
            if nombre != "PathResolutionService":
                continue
            if not any(kw.arg == "profile_name" for kw in nodo.keywords):
                clave = str(archivo.relative_to(RAIZ)).replace("\\", "/")
                sin_perfil.append(f"{clave}:{nodo.lineno}")

    assert sin_perfil == [], f"PathResolutionService construido sin perfil explícito en {sin_perfil}"


def test_ancla_api_publica_de_la_deteccion_de_runner_por_perfil() -> None:
    """La rama sin lock de ``run_loot_sort`` consume la detección de runner por
    perfil desde el alias público de ``loot_service``, que es su fuente única.

    Si un rename interno rompiera el alias, este test lo atrapa en import time y no
    en la corrida real; y si alguien duplicara la detección en ``system_tools``,
    reabriría el desfasaje que el helper existe para cerrar (mismo criterio que
    ``test_ancla_api_publica_de_los_helpers_de_lock`` para T-31).
    """
    import sky_claw.local.tools.loot_service as loot_service

    assert loot_service.es_runner_por_perfil is loot_service._is_per_profile_runner


def test_ninguna_fuente_del_perfil_evade_la_validacion() -> None:
    """El perfil entra por tres puertas y las tres validan.

    ``--profile`` (vía ``_resolve_mo2_profile``) y el constructor del registry ya lo
    hacían. ``MO2_PROFILE`` como ÚNICA fuente —resolver standalone, supervisor sin
    perfil inyectado— llegaba crudo hasta rutas ``profiles/<perfil>/…`` y hasta el
    argumento ``--profile`` del CLI de Synthesis, que este PR cableó por primera vez
    (hallazgo de review de Qodo, #460). La documentación afirmaba que un nombre con
    separadores aborta el arranque: con este cierre eso pasa a ser cierto por las
    tres puertas, no por dos.
    """
    from types import SimpleNamespace
    from unittest.mock import patch

    from sky_claw.app.core.path_resolver import resolver_perfil_activo
    from sky_claw.app_context import _resolve_mo2_profile

    malicioso = "../../etc"

    # Puerta 1: la flag del CLI.
    with pytest.raises(PathViolationError):
        _resolve_mo2_profile(SimpleNamespace(profile=malicioso))

    # Puerta 2: el constructor del registry.
    with pytest.raises(PathViolationError):
        _registry(mo2_profile=malicioso)

    # Puerta 3: el entorno como única fuente — la que quedaba abierta.
    with patch.dict("os.environ", {"MO2_PROFILE": malicioso}, clear=True), pytest.raises(PathViolationError):
        resolver_perfil_activo(None)

    # Y un perfil inyectado malformado tampoco pasa por ser inyectado.
    with pytest.raises(PathViolationError):
        resolver_perfil_activo(malicioso)


def test_las_dos_resoluciones_de_perfil_coinciden_ante_cli_y_entorno_en_conflicto() -> None:
    """Las dos superficies resuelven el perfil por caminos distintos —``AppContext``
    para las tools del agente, ``PathResolver`` para LOOT/DynDOLOD/Pandora/Wrye
    Bash/Synthesis— y tienen que llegar al mismo valor.

    El caso que las separaba era exactamente este: ``--profile`` y ``MO2_PROFILE``
    seteados a la vez con valores distintos. ``AppContext`` daba prioridad al CLI y
    ``get_active_profile()`` a la variable de entorno, así que el perfil inyectado
    se perdía y la divergencia GUI↔agente sobrevivía al wiring correcto.
    """
    from types import SimpleNamespace
    from unittest.mock import patch

    from sky_claw.app.core.path_resolver import resolver_perfil_activo
    from sky_claw.app_context import _resolve_mo2_profile

    with patch.dict("os.environ", {"MO2_PROFILE": "PerfilDelEntorno"}):
        del_app_context = _resolve_mo2_profile(SimpleNamespace(profile=PERFIL))
        del_path_resolver = resolver_perfil_activo(del_app_context)

        assert del_app_context == PERFIL
        assert del_path_resolver == PERFIL

    # Sin CLI, la variable de entorno sigue siendo la fuente en AMBOS caminos.
    with patch.dict("os.environ", {"MO2_PROFILE": "PerfilDelEntorno"}):
        sin_cli = _resolve_mo2_profile(SimpleNamespace(profile=""))

        assert sin_cli == "PerfilDelEntorno"
        assert resolver_perfil_activo(None) == "PerfilDelEntorno"


def test_toda_construccion_del_supervisor_declara_su_perfil() -> None:
    """El defecto era exactamente este: ``_bootloader.py`` construía el supervisor
    sin ``profile_name`` cuatro líneas después de que ``start_full`` resolviera el
    perfil de la sesión. Se enumeran TODAS las construcciones del paquete."""
    sin_perfil: list[str] = []
    for archivo in sorted(PAQUETE.rglob("*.py")):
        try:
            arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call):
                continue
            objetivo = nodo.func
            nombre = objetivo.attr if isinstance(objetivo, ast.Attribute) else getattr(objetivo, "id", "")
            if nombre != "SupervisorAgent":
                continue
            declara = any(kw.arg == "profile_name" for kw in nodo.keywords) or bool(nodo.args)
            if not declara:
                clave = str(archivo.relative_to(RAIZ)).replace("\\", "/")
                sin_perfil.append(f"{clave}:{nodo.lineno}")

    assert sin_perfil == [], f"SupervisorAgent construido sin perfil explícito en {sin_perfil}"
