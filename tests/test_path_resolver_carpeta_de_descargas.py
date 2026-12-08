"""La carpeta de descargas sale de la instancia MO2, igual que ``mods`` (rig MVP del 2026-12-07, F5).

Sin ``--staging-dir`` el default era ``<C:>\\MO2Portable\\downloads``: una carpeta fuera de la instancia del rig,
fuera del sandbox del instalador (el zip aprobado nunca pudo instalarse) y en la unidad del sistema. MO2 declara la
carpeta en ``[Settings] download_directory`` con default ``%BASE_DIR%/downloads`` (``PathSettings::downloads()``, la
misma semántica que ``mods()``), así que Sky-Claw la lee de ahí en vez de inventar una.
"""

from __future__ import annotations

import os
import pathlib
from unittest.mock import patch

from sky_claw.app.core.path_resolver import PathResolutionService, parsear_metadata_instancia_mo2
from sky_claw.app.security.path_validator import PathValidator


def _formato_qt(path: pathlib.Path) -> str:
    return str(path).replace("\\", "/")


def _ini(**settings: str) -> str:
    lineas = ["[General]", "gameName=Skyrim Special Edition", "", "[Settings]"]
    lineas += [f"{clave}={valor}" for clave, valor in settings.items()]
    lineas += ["", "[Geometry]", "MainWindow_state=@ByteArray(\\x1\\xd9\\x0\\x0\\xff)"]
    return "\n".join(lineas) + "\n"


def _mismo(a: pathlib.Path | None, b: pathlib.Path) -> bool:
    return a is not None and os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


class TestParseoDeDownloadDirectory:
    def test_sin_claves_las_descargas_cuelgan_del_directorio_del_ini(self, tmp_path: pathlib.Path) -> None:
        metadata = parsear_metadata_instancia_mo2(_ini(), tmp_path)

        assert metadata is not None
        assert _mismo(metadata.descargas, tmp_path / "downloads")

    def test_base_directory_arrastra_las_descargas(self, tmp_path: pathlib.Path) -> None:
        base = tmp_path / "datos"
        metadata = parsear_metadata_instancia_mo2(_ini(base_directory=_formato_qt(base)), tmp_path)

        assert metadata is not None
        assert _mismo(metadata.descargas, base / "downloads")

    def test_download_directory_absoluto_manda(self, tmp_path: pathlib.Path) -> None:
        propia = tmp_path / "otra_unidad" / "Descargas MO2"
        metadata = parsear_metadata_instancia_mo2(_ini(download_directory=_formato_qt(propia)), tmp_path)

        assert metadata is not None
        assert _mismo(metadata.descargas, propia)

    def test_download_directory_con_base_dir_se_expande(self, tmp_path: pathlib.Path) -> None:
        base = tmp_path / "datos"
        metadata = parsear_metadata_instancia_mo2(
            _ini(base_directory=_formato_qt(base), download_directory="%BASE_DIR%/bajadas"),
            tmp_path,
        )

        assert metadata is not None
        assert _mismo(metadata.descargas, base / "bajadas")

    def test_download_directory_relativo_no_rompe_mods(self, tmp_path: pathlib.Path) -> None:
        """Una carpeta de descargas inutilizable no puede tumbar la resolución de ``mods``: queda en ``None``."""
        metadata = parsear_metadata_instancia_mo2(_ini(download_directory="relativa/downloads"), tmp_path)

        assert metadata is not None
        assert metadata.descargas is None
        assert _mismo(metadata.mods, tmp_path / "mods")


class TestGetterDelServicio:
    """``get_mo2_downloads_dir`` sigue a la instancia y NUNCA degrada a otra carpeta en silencio."""

    def _servicio(self, sandbox: pathlib.Path, instalacion: pathlib.Path) -> PathResolutionService:
        return PathResolutionService(PathValidator(roots=[sandbox]), mo2_install_dir=instalacion)

    def _portable(self, raiz: pathlib.Path, **settings: str) -> pathlib.Path:
        raiz.mkdir(parents=True, exist_ok=True)
        (raiz / "ModOrganizer.exe").write_bytes(b"MZ")
        (raiz / "mods").mkdir(exist_ok=True)
        (raiz / "ModOrganizer.ini").write_text(_ini(**settings), encoding="utf-8")
        return raiz

    def test_portable_sin_declaracion_usa_base_downloads(self, tmp_path: pathlib.Path) -> None:
        instancia = self._portable(tmp_path / "mo2")

        with patch.dict(os.environ, {}, clear=True):
            resultado = self._servicio(tmp_path, instancia).get_mo2_downloads_dir()

        assert _mismo(resultado, instancia / "downloads")

    def test_portable_con_download_directory_propio_dentro_del_sandbox(self, tmp_path: pathlib.Path) -> None:
        propia = tmp_path / "bajadas"
        instancia = self._portable(tmp_path / "mo2", download_directory=_formato_qt(propia))

        with patch.dict(os.environ, {}, clear=True):
            resultado = self._servicio(tmp_path, instancia).get_mo2_downloads_dir()

        assert _mismo(resultado, propia)

    def test_download_directory_fuera_del_sandbox_no_degrada_a_otra_carpeta(self, tmp_path: pathlib.Path) -> None:
        """Si MO2 baja a otra carpeta, entregar en ``<base>/downloads`` sería un split-brain: ``None``."""
        sandbox = tmp_path / "sandbox"
        afuera = tmp_path / "afuera" / "downloads"
        instancia = self._portable(sandbox / "mo2", download_directory=_formato_qt(afuera))

        with patch.dict(os.environ, {}, clear=True):
            resultado = self._servicio(sandbox, instancia).get_mo2_downloads_dir()

        assert resultado is None

    def test_sin_ini_la_instalacion_portable_legacy_es_la_base(self, tmp_path: pathlib.Path) -> None:
        instancia = tmp_path / "mo2"
        instancia.mkdir()

        with patch.dict(os.environ, {"LOCALAPPDATA": str(tmp_path / "sin_instancias")}, clear=True):
            resultado = self._servicio(tmp_path, instancia).get_mo2_downloads_dir()

        assert _mismo(resultado, instancia / "downloads")

    def test_sin_instalacion_conocida_es_none(self, tmp_path: pathlib.Path) -> None:
        servicio = PathResolutionService(PathValidator(roots=[tmp_path]))

        with (
            patch.dict(os.environ, {"LOCALAPPDATA": str(tmp_path / "sin_instancias")}, clear=True),
            patch.object(servicio, "detect_mo2_path", return_value=None),
        ):
            assert servicio.get_mo2_downloads_dir() is None
