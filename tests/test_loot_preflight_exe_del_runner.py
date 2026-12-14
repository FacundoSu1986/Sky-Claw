"""El preflight de LOOT mide el MISMO binario que el runner va a lanzar, y lo vuelve a medir si cambia.

Revisión adversarial del PR #1192 (servicio único de LOOT). Dos defectos, los dos sobre la regla roja
compuesta del preflight (enlaces presentes + LOOT confirmado <0.29 ⇒ bloqueo):

1. **Otro binario.** El runner productivo (``BrokeredLootRunner`` / guardia rearmable) elige su ``LOOT.exe``
   con ``_loot_vigente`` de ``AppContext`` (``LOOT_EXE`` → ``loot_exe`` de la config → CLI → MO2). El
   preflight del servicio compartido sólo miraba ``LOOT_EXE`` y caía a un ``loot.exe`` desnudo: versión
   «desconocida», amarillo, y el bloqueo rojo desaparecía. Antes del PR el agente pasaba el exe correcto.
2. **Caché de por vida.** El preflight cacheaba la versión una sola vez («la versión instalada no cambia
   durante la vida del servicio»). Con el servicio vivo toda la sesión, instalar o actualizar LOOT a mitad
   de sesión dejaba la decisión vieja: un amarillo falso tras instalar un 0.28, un rojo falso tras pasar a
   0.29.1.

La propiedad: *el preflight le pregunta al runner que va a correr qué binario va a lanzar* (una sola
fuente), y *la versión se cachea por identidad del binario* (ruta, tamaño, fecha), sin cachear un
«desconocido». El ancla de familia: todo runner VFS-aware (los que implementan ``for_profile``) contesta
``loot_exe_efectivo``.
"""

from __future__ import annotations

import ast
import json
import os
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from sky_claw.app.agent.tools.system_tools import run_loot_sort
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.orchestrator.orchestration_composition import build_orchestration_composition
from sky_claw.local.mo2.brokered_loot import BrokeredLootRunner, VfsRequiredLootRunner
from sky_claw.local.tools.loot_service import LootSortingService
from sky_claw.local.validators.preflight import PreflightService

RAIZ = pathlib.Path(__file__).resolve().parents[1]

#: El "VERSIONINFO" de los binarios de prueba: la versión sale del contenido del archivo, así que
#: reescribirlo es actualizar LOOT (cambian tamaño y fecha, como en un instalador real).
VERSIONES: dict[bytes, tuple[int, int, int]] = {
    b"LOOT-0.28.0": (0, 28, 0),
    b"LOOT-0.29.1-release": (0, 29, 1),
}

PERFIL = "Requiem"


class _Detector:
    """Doble de ``detect_loot_version``: lee la "versión" del contenido y anota qué binario midió."""

    def __init__(self) -> None:
        self.medidos: list[pathlib.Path] = []
        self.fallar_una_vez = False

    async def __call__(self, exe: pathlib.Path, **_kwargs: Any) -> tuple[int, int, int] | None:
        self.medidos.append(pathlib.Path(exe))
        if self.fallar_una_vez:
            self.fallar_una_vez = False
            return None
        try:
            return VERSIONES.get(pathlib.Path(exe).read_bytes())
        except OSError:
            return None


@pytest.fixture
def detector() -> Any:
    doble = _Detector()
    # Los dos nombres: el módulo de origen y la referencia que ``preflight`` importa a nivel módulo. Así el
    # doble anota TODO binario que se mida, también el que el código anterior medía por su cuenta.
    with (
        patch("sky_claw.local.loot.version.detect_loot_version", doble),
        patch("sky_claw.local.validators.preflight.detect_loot_version", doble),
    ):
        yield doble


@pytest.fixture
def con_enlaces() -> Any:
    """Un enlace (no crítico) en la infraestructura: sólo, es amarillo; con LOOT <0.29, rojo compuesto."""
    enlace = SimpleNamespace(severity="warning", kind="symlink", path="/mods/Enlazado", remediation="quitarlo")
    sensor = SimpleNamespace(check=lambda: [enlace])
    with patch("sky_claw.local.validators.preflight_sensors.build_vfs_sensor", return_value=sensor):
        yield


def _instalar(destino: pathlib.Path, contenido: bytes) -> pathlib.Path:
    destino.parent.mkdir(parents=True, exist_ok=True)
    previo = destino.stat().st_mtime_ns if destino.exists() else None
    destino.write_bytes(contenido)
    if previo is not None:
        # Un instalador real deja otra fecha; garantizarla aunque el reloj del FS sea grueso.
        os.utime(destino, ns=(previo + 2_000_000_000, previo + 2_000_000_000))
    return destino


def _mo2(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """Instalación MO2 con install y datos SEPARADOS (instancia no portable) y perfil no Default."""
    rutas = {
        "install": tmp_path / "MO2",
        "datos": tmp_path / "AppData" / "ModOrganizer" / "Skyrim",
        "juego": tmp_path / "Skyrim Special Edition",
    }
    (rutas["datos"] / "profiles" / PERFIL).mkdir(parents=True)
    (rutas["juego"] / "Data").mkdir(parents=True)
    rutas["install"].mkdir()
    return rutas


def _runner_vfs(rutas: dict[str, pathlib.Path], loot_exe: pathlib.Path) -> BrokeredLootRunner:
    return BrokeredLootRunner(
        broker=MagicMock(),
        instance_id="instancia-prueba",
        install_root=rutas["install"],
        data_root=rutas["datos"],
        profile=PERFIL,
        game_data_dir=rutas["juego"] / "Data",
        loot_exe=loot_exe,
        timeout=5,
        mutation_targets=lambda: (),
    )


def _resolver_sin_loot_exe() -> MagicMock:
    """Resolver de la sesión SIN la variable ``LOOT_EXE`` (el caso de quien configuró LOOT en la config)."""
    resolver = MagicMock()
    resolver.get_skyrim_path_raw.return_value = None
    resolver.get_skyrim_path.return_value = None
    resolver.get_mo2_instance_data_root.return_value = None
    resolver.has_explicit_mo2_install_selection.return_value = False
    resolver.detect_mo2_path.return_value = None
    resolver.get_mo2_mods_path_best_effort.return_value = None
    resolver.get_loot_exe.return_value = None
    resolver.get_active_profile.return_value = PERFIL
    return resolver


def _servicio(tmp_path: pathlib.Path, runner: Any, resolver: Any | None = None) -> LootSortingService:
    """Construido como en ``AppContext``: runner VFS inyectado, ``require_vfs`` y el resolver de la sesión."""
    return LootSortingService(
        snapshot_manager=FileSnapshotManager(tmp_path / "snapshots"),
        path_resolver=resolver if resolver is not None else _resolver_sin_loot_exe(),
        loot_runner=runner,
        require_vfs=runner is not None,
        profile=PERFIL,
    )


def _composicion_roja(reporte: Any) -> bool:
    return any(c.name == "composition" and c.status.value == "red" for c in reporte.checks)


# ---------------------------------------------------------------------------
# Defecto 1: el preflight mide el binario del runner, no otro
# ---------------------------------------------------------------------------


async def test_el_preflight_mide_el_binario_del_runner_y_bloquea_el_loot_viejo(
    tmp_path: pathlib.Path, detector: _Detector, con_enlaces: None
) -> None:
    """El caso de la revisión: LOOT 0.28 configurado (no por ``LOOT_EXE``) + enlaces ⇒ ROJO, no amarillo."""
    rutas = _mo2(tmp_path)
    loot_configurado = _instalar(tmp_path / "Herramientas" / "LOOT" / "LOOT.exe", b"LOOT-0.28.0")
    servicio = _servicio(tmp_path, _runner_vfs(rutas, loot_configurado))

    reporte = await servicio._ensure_preflight().run()

    assert detector.medidos == [loot_configurado.resolve()]
    assert _composicion_roja(reporte)
    assert reporte.blocks_mutations


async def test_instalar_loot_a_mitad_de_sesion_rearma_el_runner_y_mide_el_nuevo(
    tmp_path: pathlib.Path, detector: _Detector, con_enlaces: None
) -> None:
    """Arranque sin LOOT (guardia rearmable). Se instala un 0.28: la próxima corrida lo mide y bloquea."""
    rutas = _mo2(tmp_path)
    destino = tmp_path / "Herramientas" / "LOOT" / "LOOT.exe"

    def _reconstruir(perfil: str) -> BrokeredLootRunner | VfsRequiredLootRunner:
        if not destino.is_file():
            return VfsRequiredLootRunner("F8 guard: falta LOOT.")
        return _runner_vfs(rutas, destino)

    guardia = VfsRequiredLootRunner("F8 guard: falta LOOT.").rearmable(_reconstruir, perfil=PERFIL)
    servicio = _servicio(tmp_path, guardia)

    antes = await servicio._ensure_preflight().run()
    assert not antes.blocks_mutations, "sin LOOT la versión es desconocida: se advierte, no se bloquea"

    _instalar(destino, b"LOOT-0.28.0")
    despues = await servicio._ensure_preflight().run()

    assert detector.medidos[-1] == destino.resolve()
    assert _composicion_roja(despues)
    # El sort reusa el MISMO runner que se armó para contestar la pregunta.
    assert servicio._ensure_loot_runner(PERFIL) is guardia
    assert guardia._runner is not None and guardia._runner.loot_exe == destino.resolve()


# ---------------------------------------------------------------------------
# Defecto 2: la versión se cachea por identidad del binario, nunca de por vida
# ---------------------------------------------------------------------------


async def test_actualizar_loot_a_mitad_de_sesion_levanta_el_bloqueo(
    tmp_path: pathlib.Path, detector: _Detector, con_enlaces: None
) -> None:
    """Rama sin runner inyectado (``LOOT_EXE``): un 0.28 bloquea; tras actualizar a 0.29.1, ya no."""
    loot = _instalar(tmp_path / "LOOT" / "LOOT.exe", b"LOOT-0.28.0")
    resolver = _resolver_sin_loot_exe()
    resolver.get_loot_exe.return_value = loot
    servicio = _servicio(tmp_path, None, resolver)

    assert (await servicio._ensure_preflight().run()).blocks_mutations

    _instalar(loot, b"LOOT-0.29.1-release")
    despues = await servicio._ensure_preflight().run()

    assert not _composicion_roja(despues)
    assert not despues.blocks_mutations


async def test_una_version_desconocida_no_se_cachea(
    tmp_path: pathlib.Path, detector: _Detector, con_enlaces: None
) -> None:
    """Una lectura fallida no puede quedar como decisión de la sesión: la próxima corrida vuelve a medir."""
    rutas = _mo2(tmp_path)
    loot = _instalar(tmp_path / "LOOT" / "LOOT.exe", b"LOOT-0.28.0")
    servicio = _servicio(tmp_path, _runner_vfs(rutas, loot))
    detector.fallar_una_vez = True

    assert not (await servicio._ensure_preflight().run()).blocks_mutations
    assert (await servicio._ensure_preflight().run()).blocks_mutations


async def test_el_mismo_binario_no_se_vuelve_a_medir(
    tmp_path: pathlib.Path, detector: _Detector, con_enlaces: None
) -> None:
    """La caché sigue sirviendo mientras el binario sea el mismo (review Copilot PR #240)."""
    rutas = _mo2(tmp_path)
    loot = _instalar(tmp_path / "LOOT" / "LOOT.exe", b"LOOT-0.28.0")
    servicio = _servicio(tmp_path, _runner_vfs(rutas, loot))

    for _ in range(3):
        assert (await servicio._ensure_preflight().run()).blocks_mutations

    assert detector.medidos == [loot.resolve()]


async def test_preflight_service_sin_cache_propia_delega_en_el_detector() -> None:
    """``cachear_version=False``: la caché la maneja el detector (el del servicio de LOOT, por identidad)."""
    versiones = iter([(0, 28, 0), (0, 29, 1)])
    llamadas: list[int] = []

    async def _detectar() -> tuple[int, int, int] | None:
        llamadas.append(1)
        return next(versiones)

    servicio = PreflightService(loot_version_detector=_detectar, cachear_version=False)
    await servicio.run()
    await servicio.run()

    assert len(llamadas) == 2
    assert servicio.loot_version == (0, 29, 1), "el ActionManifest registra la versión de ESTA corrida"


async def test_preflight_service_por_defecto_conserva_su_cache() -> None:
    """Los demás preflights (xEdit, DynDOLOD, …) no cambian: por defecto se detecta una sola vez."""
    llamadas: list[int] = []

    async def _detectar() -> tuple[int, int, int] | None:
        llamadas.append(1)
        return (0, 29, 1)

    servicio = PreflightService(loot_version_detector=_detectar)
    await servicio.run()
    await servicio.run()

    assert len(llamadas) == 1


# ---------------------------------------------------------------------------
# Las dos superficies sobre la MISMA instancia ven el mismo bloqueo
# ---------------------------------------------------------------------------


async def test_la_gui_y_el_agente_bloquean_igual_sobre_la_misma_instancia(
    tmp_path: pathlib.Path, detector: _Detector, con_enlaces: None
) -> None:
    rutas = _mo2(tmp_path)
    loot_configurado = _instalar(tmp_path / "Herramientas" / "LOOT" / "LOOT.exe", b"LOOT-0.28.0")
    servicio = _servicio(tmp_path, _runner_vfs(rutas, loot_configurado))
    composicion = build_orchestration_composition(
        scraper=MagicMock(),
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=MagicMock(),
        path_resolver=MagicMock(),
        path_validator=MagicMock(),
        event_bus=MagicMock(),
        profile_name=PERFIL,
        hitl_guard=MagicMock(),
        loot_runner=None,
        require_vfs=False,
        patch_advisor_llm=None,
        grass_runtime_deps_provider=MagicMock(),
        plugin_limit_guard=MagicMock(),
        scan_asset_conflicts=MagicMock(),
        scan_asset_conflicts_json=MagicMock(),
        loot_service=servicio,
    )
    estrategia = composicion.tool_dispatcher._strategies["execute_loot_sorting"]

    gui = await estrategia.execute({"profile_name": PERFIL, "update_masterlist": False})
    agente = json.loads(await run_loot_sort(servicio, profile=PERFIL))

    for respuesta in (gui, agente):
        assert respuesta["success"] is False
        assert "0.28.0" in respuesta["message"]
    assert gui["failure_reason"] == "precondition_failed"
    assert set(detector.medidos) == {loot_configurado.resolve()}


# ---------------------------------------------------------------------------
# Ancla de familia: todo runner VFS-aware contesta qué binario va a lanzar
# ---------------------------------------------------------------------------


def _clases_con_metodo(nombre: str) -> set[str]:
    clases: set[str] = set()
    for ruta in (RAIZ / "sky_claw").rglob("*.py"):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"), filename=str(ruta))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.ClassDef) and any(
                isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef) and m.name == nombre for m in nodo.body
            ):
                clases.add(f"{ruta.relative_to(RAIZ).as_posix()}::{nodo.name}")
    return clases


def test_todo_runner_vfs_aware_contesta_que_binario_va_a_lanzar() -> None:
    """``for_profile`` es lo que el servicio usa para reconocer un runner VFS-aware
    (``_is_per_profile_runner``). Uno nuevo sin ``loot_exe_efectivo`` dejaría al preflight sin
    poder medir su binario: el censo se congela por igualdad y las dos familias deben coincidir."""
    con_for_profile = _clases_con_metodo("for_profile")
    assert {c for c in con_for_profile if "LootRunner" in c} == {
        "sky_claw/local/mo2/brokered_loot.py::BrokeredLootRunner",
        "sky_claw/local/mo2/brokered_loot.py::VfsRequiredLootRunner",
    }
    assert _clases_con_metodo("loot_exe_efectivo") == {c for c in con_for_profile if "LootRunner" in c}
