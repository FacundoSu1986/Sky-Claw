"""Tests for the zero-config AutoDetector."""

from __future__ import annotations

import asyncio
import pathlib
import threading
from collections.abc import Awaitable, Callable
from unittest.mock import patch

import pytest

from sky_claw.local.auto_detect import (
    AutoDetector,
    _parse_steam_library_folders,
    _read_registry_value,
)

# Márgenes de los tests de aislamiento del loop. Son techos de seguridad, no la
# medida del test: la sincronización es por eventos y en el camino correcto
# nunca se esperan completos. Holgados a propósito, para que un runner de CI
# cargado no los confunda con un loop bloqueado.
_MARGEN_HOLGADO_S = 10.0
_ESPERA_DEL_LATIDO_S = 5.0

# ---------------------------------------------------------------------------
# find_mo2
# ---------------------------------------------------------------------------


class TestFindMo2:
    @pytest.mark.asyncio
    async def test_finds_mo2_in_common_path(self, tmp_path: pathlib.Path) -> None:
        mo2_dir = tmp_path / "MO2"
        mo2_dir.mkdir()
        (mo2_dir / "ModOrganizer.exe").touch()

        with patch("sky_claw.local.auto_detect._MO2_COMMON", (str(mo2_dir),)):
            result = await AutoDetector.find_mo2()

        assert result == mo2_dir

    @pytest.mark.asyncio
    async def test_returns_none_when_not_found(self) -> None:
        with patch("sky_claw.local.auto_detect._MO2_COMMON", ()):
            result = await AutoDetector.find_mo2()

        assert result is None

    @pytest.mark.asyncio
    async def test_finds_mo2_in_appdata(self, tmp_path: pathlib.Path) -> None:
        mo2_dir = tmp_path / "ModOrganizer" / "MyInstance"
        mo2_dir.mkdir(parents=True)
        (mo2_dir / "ModOrganizer.exe").touch()

        with (
            patch("sky_claw.local.auto_detect._MO2_COMMON", ()),
            patch("sky_claw.local.auto_detect._local_appdata", return_value=tmp_path),
        ):
            result = await AutoDetector.find_mo2()

        assert result == mo2_dir


# ---------------------------------------------------------------------------
# find_skyrim
# ---------------------------------------------------------------------------


class TestFindSkyrim:
    @pytest.mark.asyncio
    async def test_finds_skyrim_via_registry(self, tmp_path: pathlib.Path) -> None:
        skyrim_dir = tmp_path / "Skyrim Special Edition"
        skyrim_dir.mkdir()
        (skyrim_dir / "SkyrimSE.exe").touch()

        with patch(
            "sky_claw.local.auto_detect._read_registry_value",
            return_value=str(skyrim_dir),
        ):
            result = await AutoDetector.find_skyrim()

        assert result == skyrim_dir

    @pytest.mark.asyncio
    async def test_finds_skyrim_via_steam(self, tmp_path: pathlib.Path) -> None:
        # Build a fake Steam library with Skyrim.
        steam_dir = tmp_path / "Steam"
        apps_dir = steam_dir / "steamapps"
        apps_dir.mkdir(parents=True)

        skyrim_dir = apps_dir / "common" / "Skyrim Special Edition"
        skyrim_dir.mkdir(parents=True)
        (skyrim_dir / "SkyrimSE.exe").touch()

        vdf_content = f'"libraryfolders"\n{{\n  "0"\n  {{\n    "path"\t\t"{steam_dir}"\n  }}\n}}'
        vdf_path = apps_dir / "libraryfolders.vdf"
        vdf_path.write_text(vdf_content, encoding="utf-8")

        with (
            patch("sky_claw.local.auto_detect._read_registry_value", return_value=None),
            patch("sky_claw.local.auto_detect._STEAM_DEFAULT_PATHS", (str(steam_dir),)),
        ):
            result = await AutoDetector.find_skyrim()

        assert result == skyrim_dir

    @pytest.mark.asyncio
    async def test_finds_skyrim_common_path(self, tmp_path: pathlib.Path) -> None:
        skyrim_dir = tmp_path / "Skyrim Special Edition"
        skyrim_dir.mkdir()
        (skyrim_dir / "SkyrimSE.exe").touch()

        with (
            patch("sky_claw.local.auto_detect._read_registry_value", return_value=None),
            patch("sky_claw.local.auto_detect._STEAM_DEFAULT_PATHS", ()),
            patch("sky_claw.local.auto_detect._SKYRIM_COMMON", (str(skyrim_dir),)),
        ):
            result = await AutoDetector.find_skyrim()

        assert result == skyrim_dir

    @pytest.mark.asyncio
    async def test_returns_none_when_not_found(self) -> None:
        with (
            patch("sky_claw.local.auto_detect._read_registry_value", return_value=None),
            patch("sky_claw.local.auto_detect._STEAM_DEFAULT_PATHS", ()),
            patch("sky_claw.local.auto_detect._SKYRIM_COMMON", ()),
        ):
            result = await AutoDetector.find_skyrim()

        assert result is None


# ---------------------------------------------------------------------------
# aislamiento del I/O síncrono
# ---------------------------------------------------------------------------


class TestAsyncIoIsolation:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("detector", "inner_name"),
        (
            (AutoDetector.find_mo2, "_find_mo2_inner"),
            (AutoDetector.find_skyrim, "_find_skyrim_inner"),
            (AutoDetector.find_loot, "_find_loot_inner"),
            (AutoDetector.find_xedit, "_find_xedit_inner"),
        ),
    )
    async def test_la_deteccion_lenta_no_bloquea_el_event_loop(
        self,
        detector: Callable[[], Awaitable[pathlib.Path | None]],
        inner_name: str,
    ) -> None:
        # Sincronizado por eventos, no por un plazo corto: el observador
        # recién empieza a medir cuando la operación lenta ya arrancó. Si el
        # detector la corriera en el hilo del loop, el latido no llegaría hasta
        # liberarla y el observador vencería con margen amplio (5 s). Un plazo
        # de 300 ms contado desde el arranque del observador fallaba en runners
        # de Windows cargados aunque la detección no bloqueara el loop.
        liberar = threading.Event()
        operacion_iniciada = threading.Event()
        latido_ejecutado = threading.Event()
        latido_observado: list[bool] = []

        def operacion_lenta() -> None:
            operacion_iniciada.set()
            liberar.wait(timeout=_MARGEN_HOLGADO_S)

        def observar_latido() -> None:
            operacion_iniciada.wait(timeout=_MARGEN_HOLGADO_S)
            latido_observado.append(latido_ejecutado.wait(timeout=_ESPERA_DEL_LATIDO_S))
            liberar.set()

        async def latido() -> None:
            await asyncio.sleep(0)
            latido_ejecutado.set()

        observador = threading.Thread(target=observar_latido, daemon=True)
        observador.start()
        try:
            with patch.object(AutoDetector, inner_name, side_effect=operacion_lenta):
                tarea = asyncio.create_task(detector())
                await asyncio.gather(tarea, latido())
        finally:
            liberar.set()
            observador.join(timeout=_MARGEN_HOLGADO_S)

        assert latido_observado == [True]

    @pytest.mark.asyncio
    async def test_find_mo2_aplica_timeout_a_una_operacion_sincrona(self) -> None:
        # La operación solo se libera en el ``finally``, después de comprobar
        # que el timeout la abandonó: no depende de que el loop llegue al
        # timeout antes de que venza un temporizador.
        liberar = threading.Event()
        operacion_finalizada = threading.Event()

        def operacion_lenta() -> None:
            try:
                liberar.wait(timeout=_MARGEN_HOLGADO_S)
            finally:
                operacion_finalizada.set()

        try:
            with (
                patch.object(AutoDetector, "_find_mo2_inner", side_effect=operacion_lenta),
                patch("sky_claw.local.auto_detect._SEARCH_TIMEOUT", 0.02),
                pytest.raises(asyncio.TimeoutError),
            ):
                await AutoDetector.find_mo2()
            assert not operacion_finalizada.is_set()
        finally:
            liberar.set()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("detector", "inner_name"),
        (
            (AutoDetector.find_mo2, "_find_mo2_inner"),
            (AutoDetector.find_skyrim, "_find_skyrim_inner"),
            (AutoDetector.find_loot, "_find_loot_inner"),
            (AutoDetector.find_xedit, "_find_xedit_inner"),
        ),
    )
    async def test_el_probe_corre_en_un_hilo_daemon(
        self,
        detector: Callable[[], Awaitable[pathlib.Path | None]],
        inner_name: str,
    ) -> None:
        """El probe síncrono debe ejecutarse en un hilo *daemon*.

        `asyncio.to_thread` despacha al default executor, cuyos hilos son
        NON-daemon: `asyncio.run` los joinea sin timeout al cerrar, así que
        una syscall de filesystem/registro colgada bloquearía el shutdown del
        proceso pese al timeout. Un hilo daemon se abandona al salir el
        intérprete y no retiene el cierre.
        """
        hilos: list[threading.Thread] = []

        def _capturar() -> None:
            hilos.append(threading.current_thread())
            return None

        with patch.object(AutoDetector, inner_name, side_effect=_capturar):
            await detector()

        assert hilos, "el probe no corrió fuera del event loop"
        assert hilos[0].daemon is True

    @pytest.mark.asyncio
    async def test_worker_colgado_tras_timeout_es_daemon(self) -> None:
        """Un probe que se cuelga tras el timeout no debe dejar vivo un hilo
        non-daemon que bloquee el shutdown de ``asyncio.run``.

        Verifica el núcleo del bug: el timeout NO cancela al worker (sigue
        vivo en la syscall), pero al ser daemon no retiene el cierre.
        """
        liberar = threading.Event()
        hilo_worker: list[threading.Thread] = []

        def operacion_colgada() -> None:
            hilo_worker.append(threading.current_thread())
            liberar.wait(timeout=_MARGEN_HOLGADO_S)

        try:
            with (
                patch.object(AutoDetector, "_find_mo2_inner", side_effect=operacion_colgada),
                patch("sky_claw.local.auto_detect._SEARCH_TIMEOUT", 0.02),
                pytest.raises(asyncio.TimeoutError),
            ):
                await AutoDetector.find_mo2()

            assert hilo_worker, "el probe no llegó a correr"
            assert hilo_worker[0].is_alive(), "el worker debería seguir colgado"
            assert hilo_worker[0].daemon is True
        finally:
            liberar.set()
            if hilo_worker:
                hilo_worker[0].join(timeout=_MARGEN_HOLGADO_S)


# ---------------------------------------------------------------------------
# find_loot / find_xedit
# ---------------------------------------------------------------------------


class TestFindTools:
    @pytest.mark.asyncio
    async def test_finds_loot(self, tmp_path: pathlib.Path) -> None:
        loot_dir = tmp_path / "LOOT"
        loot_dir.mkdir()
        (loot_dir / "LOOT.exe").touch()

        with patch("sky_claw.local.auto_detect._LOOT_COMMON", (str(loot_dir),)):
            result = await AutoDetector.find_loot()

        assert result == loot_dir / "LOOT.exe"

    @pytest.mark.asyncio
    async def test_loot_not_found(self) -> None:
        with (
            patch("sky_claw.local.auto_detect._LOOT_COMMON", ()),
            patch("shutil.which", return_value=None),
        ):
            result = await AutoDetector.find_loot()

        assert result is None

    @pytest.mark.asyncio
    async def test_finds_xedit(self, tmp_path: pathlib.Path) -> None:
        xedit_dir = tmp_path / "SSEEdit"
        xedit_dir.mkdir()
        (xedit_dir / "SSEEdit.exe").touch()

        with patch("sky_claw.local.auto_detect._XEDIT_COMMON", (str(xedit_dir),)):
            result = await AutoDetector.find_xedit()

        assert result == xedit_dir / "SSEEdit.exe"

    @pytest.mark.asyncio
    async def test_xedit_not_found(self) -> None:
        with (
            patch("sky_claw.local.auto_detect._XEDIT_COMMON", ()),
            patch("shutil.which", return_value=None),
        ):
            result = await AutoDetector.find_xedit()

        assert result is None


# ---------------------------------------------------------------------------
# detect_all
# ---------------------------------------------------------------------------


class TestDetectAll:
    @pytest.mark.asyncio
    async def test_detect_all_returns_dict(self, tmp_path: pathlib.Path) -> None:
        mo2_dir = tmp_path / "MO2"
        mo2_dir.mkdir()
        (mo2_dir / "ModOrganizer.exe").touch()

        with (
            patch("sky_claw.local.auto_detect._MO2_COMMON", (str(mo2_dir),)),
            patch("sky_claw.local.auto_detect._read_registry_value", return_value=None),
            patch("sky_claw.local.auto_detect._STEAM_DEFAULT_PATHS", ()),
            patch("sky_claw.local.auto_detect._SKYRIM_COMMON", ()),
            patch("sky_claw.local.auto_detect._LOOT_COMMON", ()),
            patch("sky_claw.local.auto_detect._XEDIT_COMMON", ()),
            patch("shutil.which", return_value=None),
        ):
            result = await AutoDetector.detect_all()

        assert isinstance(result, dict)
        assert result["mo2_root"] == str(mo2_dir)
        assert result["skyrim_path"] is None
        assert result["loot_exe"] is None
        assert result["xedit_exe"] is None

    @pytest.mark.asyncio
    async def test_detect_all_handles_timeout(self) -> None:
        """detect_all doesn't crash even if individual detectors time out."""

        # El probe de MO2 queda retenido hasta el ``finally``: el timeout de
        # 10 ms vence siempre antes, aunque el loop se demore en un runner
        # cargado (con ``time.sleep(0.10)`` la carrera dependía del reloj).
        liberar = threading.Event()

        def _slow() -> None:
            liberar.wait(timeout=_MARGEN_HOLGADO_S)

        try:
            with (
                patch.object(AutoDetector, "_find_mo2_inner", side_effect=_slow),
                patch("sky_claw.local.auto_detect._SEARCH_TIMEOUT", 0.01),
                patch("sky_claw.local.auto_detect._read_registry_value", return_value=None),
                patch("sky_claw.local.auto_detect._STEAM_DEFAULT_PATHS", ()),
                patch("sky_claw.local.auto_detect._SKYRIM_COMMON", ()),
                patch("sky_claw.local.auto_detect._LOOT_COMMON", ()),
                patch("sky_claw.local.auto_detect._XEDIT_COMMON", ()),
                patch("shutil.which", return_value=None),
            ):
                result = await AutoDetector.detect_all()

            # MO2 should be None (timed out), others should still work.
            assert result["mo2_root"] is None
        finally:
            liberar.set()


# ---------------------------------------------------------------------------
# Steam VDF parser
# ---------------------------------------------------------------------------


class TestSteamVdfParser:
    def test_parse_library_folders(self, tmp_path: pathlib.Path) -> None:
        vdf = tmp_path / "libraryfolders.vdf"
        vdf.write_text(
            '"libraryfolders"\n{\n  "0"\n  {\n    "path"\t\t"C:\\\\Steam"\n  }\n}\n',
            encoding="utf-8",
        )
        result = _parse_steam_library_folders(vdf)
        assert len(result) == 1
        assert result[0] == pathlib.Path("C:\\Steam")

    def test_missing_vdf_returns_empty(self, tmp_path: pathlib.Path) -> None:
        result = _parse_steam_library_folders(tmp_path / "nonexistent.vdf")
        assert result == []


# ---------------------------------------------------------------------------
# Registry helper
# ---------------------------------------------------------------------------


class TestRegistryHelper:
    def test_returns_none_without_winreg(self) -> None:
        with patch("sky_claw.local.auto_detect._HAS_WINREG", False):
            result = _read_registry_value(0, "SOME\\KEY", "Value")
        assert result is None


# ---------------------------------------------------------------------------
# SYSTEM_PROMPT updated
# ---------------------------------------------------------------------------


class TestSystemPromptZeroConfig:
    def test_system_prompt_spanish(self) -> None:
        from sky_claw.app_context import SYSTEM_PROMPT

        assert "español" in SYSTEM_PROMPT.lower()

    def test_system_prompt_default_profile(self) -> None:
        from sky_claw.app_context import _build_system_prompt

        assert "perfil 'Default'" in _build_system_prompt("Default")

    def test_system_prompt_offers_install(self) -> None:
        from sky_claw.app_context import SYSTEM_PROMPT

        assert "instalarla" in SYSTEM_PROMPT
