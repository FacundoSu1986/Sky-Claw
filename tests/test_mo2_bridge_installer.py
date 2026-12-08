"""Distribución atómica del plugin mínimo dentro de una instancia MO2."""

from __future__ import annotations

import collections
import json
import logging
import os
import pathlib

import pytest

from sky_claw.local.mo2 import bridge_installer
from sky_claw.local.mo2.bridge_installer import MO2BridgeInstaller, MO2BridgeInstallError
from sky_claw.local.tools import _dir_rollback


def _fixture(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    mo2 = tmp_path / "MO2"
    (mo2 / "plugins").mkdir(parents=True)
    (mo2 / "ModOrganizer.exe").write_bytes(b"mo2")
    worker = tmp_path / "SkyClawApp.exe"
    worker.write_bytes(b"worker")
    return mo2, worker


def test_instala_bundle_y_config_fija_sin_secretos(tmp_path: pathlib.Path) -> None:
    mo2, worker = _fixture(tmp_path)
    hardened: list[pathlib.Path] = []
    installer = MO2BridgeInstaller(hardener=hardened.append)
    descriptor = tmp_path / "state" / "portable-main.json"

    installed = installer.install(
        mo2_root=mo2,
        worker_executable=worker,
        worker_prefix=("--vfs-worker",),
        descriptor_path=descriptor,
        instance_id="portable-main",
    )

    assert installed == (mo2 / "plugins" / "skyclaw_bridge").resolve()
    assert (installed / "__init__.py").is_file()
    assert (installed / "protocol.py").is_file()
    config = json.loads((installed / "bridge_config.json").read_text(encoding="utf-8"))
    assert config["worker_executable"] == str(worker.resolve())
    assert config["descriptor_path"] == str(descriptor.resolve())
    assert "token" not in config
    assert any(path.name == "bridge_config.json" for path in hardened)
    assert not (installed / "__pycache__").exists()


def test_reinstalacion_reemplaza_bundle_sin_dejar_backup(tmp_path: pathlib.Path) -> None:
    mo2, worker = _fixture(tmp_path)
    installer = MO2BridgeInstaller(hardener=lambda _path: None)
    descriptor = tmp_path / "state" / "portable-main.json"
    first = installer.install(
        mo2_root=mo2,
        worker_executable=worker,
        worker_prefix=("--vfs-worker",),
        descriptor_path=descriptor,
        instance_id="portable-main",
    )
    (first / "obsoleto.txt").write_text("old", encoding="utf-8")

    second = installer.install(
        mo2_root=mo2,
        worker_executable=worker,
        worker_prefix=("--vfs-worker", "--verbose"),
        descriptor_path=descriptor,
        instance_id="portable-main",
    )

    assert not (second / "obsoleto.txt").exists()
    assert not list((mo2 / "plugins").glob(".skyclaw_bridge.*.backup"))
    config = json.loads((second / "bridge_config.json").read_text(encoding="utf-8"))
    assert config["worker_prefix"] == ["--vfs-worker", "--verbose"]


def test_rechaza_instancia_o_worker_inexistente(tmp_path: pathlib.Path) -> None:
    installer = MO2BridgeInstaller(hardener=lambda _path: None)

    with pytest.raises(MO2BridgeInstallError, match="ModOrganizer.exe"):
        installer.install(
            mo2_root=tmp_path / "no-mo2",
            worker_executable=tmp_path / "no-worker.exe",
            worker_prefix=("--vfs-worker",),
            descriptor_path=tmp_path / "descriptor.json",
            instance_id="portable-main",
        )


# ---------------------------------------------------------------------------
# Fallos de filesystem (rig 2026-12-07: `install-vfs-bridge` dio WinError 5 3 de 3 veces)
# ---------------------------------------------------------------------------
#
# La causa raíz del rig no está determinada (lo más probable: el token del lanzador). Estos tests fijan lo que SÍ es
# del código: todo paso que muta el disco está dentro del manejo de errores, los renames reintentan el bloqueo
# transitorio de AV/indexer (el mismo WinError 5/32 que `_dir_rollback` ya tolera), el error ORIGINAL nunca queda
# tapado por una limpieza que falla, y no borrar el backup después de un swap exitoso es un aviso, no un fallo.

_PREFIJO_DE_RESIDUO = ".skyclaw_bridge."


@pytest.fixture
def sin_espera(monkeypatch: pytest.MonkeyPatch) -> None:
    """El reintento real espera ~1 s en total; en los tests se conserva el número de intentos y se quita la espera."""
    monkeypatch.setattr(_dir_rollback, "_FS_BACKOFF_SECONDS", 0)


def _bloqueo(marca: str) -> PermissionError:
    """El ``PermissionError`` que da Windows ante un handle ajeno (WinError 5), con una marca para reconocerlo."""
    return PermissionError(13, f"Acceso denegado ({marca})")


def _instalar(installer: MO2BridgeInstaller, mo2: pathlib.Path, worker: pathlib.Path) -> pathlib.Path:
    return installer.install(
        mo2_root=mo2,
        worker_executable=worker,
        worker_prefix=("--vfs-worker",),
        descriptor_path=mo2.parent / "state" / "portable-main.json",
        instance_id="portable-main",
    )


def _con_bridge_previo(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, MO2BridgeInstaller]:
    """Una instancia con un bridge ya instalado y marcado, para ver si sobrevive a la reinstalación fallida."""
    mo2, worker = _fixture(tmp_path)
    installer = MO2BridgeInstaller(hardener=lambda _path: None)
    previo = _instalar(installer, mo2, worker)
    (previo / "marca_del_bridge_anterior.txt").write_text("anterior", encoding="utf-8")
    return mo2, worker, installer


def _residuos(mo2: pathlib.Path) -> list[str]:
    return sorted(p.name for p in (mo2 / "plugins").iterdir() if p.name.startswith(_PREFIJO_DE_RESIDUO))


def test_si_no_se_puede_crear_plugins_es_un_error_de_instalacion_con_la_ruta_y_el_error_original(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_espera: None, caplog: pytest.LogCaptureFixture
) -> None:
    mo2 = tmp_path / "MO2"
    mo2.mkdir()
    (mo2 / "ModOrganizer.exe").write_bytes(b"mo2")
    worker = tmp_path / "SkyClawApp.exe"
    worker.write_bytes(b"worker")
    plugins = (mo2 / "plugins").resolve()
    mkdir_real = pathlib.Path.mkdir
    intentos: list[pathlib.Path] = []

    def mkdir_bloqueado(self: pathlib.Path, *args: object, **kwargs: object) -> None:
        if self == plugins:
            intentos.append(self)
            raise _bloqueo("bloqueo-original")
        mkdir_real(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(pathlib.Path, "mkdir", mkdir_bloqueado)

    with (
        caplog.at_level(logging.ERROR, logger=bridge_installer.logger.name),
        pytest.raises(MO2BridgeInstallError) as error,
    ):
        _instalar(MO2BridgeInstaller(hardener=lambda _path: None), mo2, worker)

    assert "bloqueo-original" in str(error.value) and str(plugins) in str(error.value)
    assert len(intentos) == _dir_rollback._FS_RETRIES, "el mkdir de plugins pasa por el reintento"
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert str(plugins) in log and "bloqueo-original" in log


def test_los_renames_del_swap_reintentan_un_bloqueo_transitorio_y_la_instalacion_termina(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_espera: None
) -> None:
    mo2, worker, installer = _con_bridge_previo(tmp_path)
    replace_real = os.replace
    fallos: collections.Counter[tuple[str, str]] = collections.Counter()

    def replace_con_bloqueo_transitorio(origen: str | os.PathLike[str], destino: str | os.PathLike[str]) -> None:
        clave = (pathlib.Path(origen).name, pathlib.Path(destino).name)
        if fallos[clave] < 2:
            fallos[clave] += 1
            raise _bloqueo("transitorio")
        replace_real(origen, destino)

    monkeypatch.setattr(bridge_installer.os, "replace", replace_con_bloqueo_transitorio)

    instalado = _instalar(installer, mo2, worker)

    assert sorted(fallos.values()) == [2, 2], "los dos renames (bridge→backup y staging→bridge) reintentaron"
    assert not (instalado / "marca_del_bridge_anterior.txt").exists(), "quedó instalado el bundle nuevo"
    assert (instalado / "bridge_config.json").is_file()
    assert _residuos(mo2) == []


def test_si_el_swap_falla_siempre_se_restaura_el_bridge_anterior_y_se_reporta_el_error_original(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_espera: None
) -> None:
    mo2, worker, installer = _con_bridge_previo(tmp_path)
    replace_real = os.replace
    intentos_del_swap: list[str] = []

    def replace_que_falla_el_swap(origen: str | os.PathLike[str], destino: str | os.PathLike[str]) -> None:
        if pathlib.Path(origen).name.endswith(".tmp"):
            intentos_del_swap.append(str(origen))
            raise _bloqueo("bloqueo-original")
        replace_real(origen, destino)

    monkeypatch.setattr(bridge_installer.os, "replace", replace_que_falla_el_swap)

    with pytest.raises(MO2BridgeInstallError, match="bloqueo-original"):
        _instalar(installer, mo2, worker)

    assert len(intentos_del_swap) == _dir_rollback._FS_RETRIES, "el swap pasa por el reintento"
    destino = mo2 / "plugins" / "skyclaw_bridge"
    assert (destino / "marca_del_bridge_anterior.txt").read_text(encoding="utf-8") == "anterior"
    assert _residuos(mo2) == [], "ni staging ni backup quedan tirados"


def test_si_tambien_falla_restaurar_el_backup_el_error_es_el_original_y_dice_donde_quedo_el_bridge_anterior(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_espera: None, caplog: pytest.LogCaptureFixture
) -> None:
    mo2, worker, installer = _con_bridge_previo(tmp_path)
    replace_real = os.replace

    def replace_sin_swap_ni_restauracion(origen: str | os.PathLike[str], destino: str | os.PathLike[str]) -> None:
        nombre = pathlib.Path(origen).name
        if nombre.endswith(".tmp"):
            raise _bloqueo("bloqueo-original")
        if nombre.endswith(".backup"):
            raise _bloqueo("restauracion-rota")
        replace_real(origen, destino)

    monkeypatch.setattr(bridge_installer.os, "replace", replace_sin_swap_ni_restauracion)

    with (
        caplog.at_level(logging.WARNING, logger=bridge_installer.logger.name),
        pytest.raises(MO2BridgeInstallError) as error,
    ):
        _instalar(installer, mo2, worker)

    backups = [p for p in (mo2 / "plugins").iterdir() if p.name.endswith(".backup")]
    assert len(backups) == 1, "el bridge anterior NO se borra si no se pudo devolver a su lugar"
    assert (backups[0] / "marca_del_bridge_anterior.txt").read_text(encoding="utf-8") == "anterior"
    mensaje = str(error.value)
    assert "bloqueo-original" in mensaje, "el error de la restauración no tapa el original"
    assert str(backups[0]) in mensaje, "el operador sabe dónde quedó su bridge anterior"
    assert "restauracion-rota" in "\n".join(r.getMessage() for r in caplog.records)


def test_si_falla_limpiar_el_staging_tras_un_error_no_tapa_el_error_original(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_espera: None, caplog: pytest.LogCaptureFixture
) -> None:
    mo2, worker = _fixture(tmp_path)
    replace_real = os.replace
    rmtree_real = bridge_installer.rmtree_link_aware

    def replace_que_falla_el_swap(origen: str | os.PathLike[str], destino: str | os.PathLike[str]) -> None:
        if pathlib.Path(origen).name.endswith(".tmp"):
            raise _bloqueo("bloqueo-original")
        replace_real(origen, destino)

    def rmtree_que_falla_en_el_staging(ruta: pathlib.Path, **kwargs: bool) -> int:
        if ruta.name.endswith(".tmp"):
            raise _bloqueo("limpieza-rota")
        return rmtree_real(ruta, **kwargs)

    monkeypatch.setattr(bridge_installer.os, "replace", replace_que_falla_el_swap)
    monkeypatch.setattr(bridge_installer, "rmtree_link_aware", rmtree_que_falla_en_el_staging)

    with (
        caplog.at_level(logging.WARNING, logger=bridge_installer.logger.name),
        pytest.raises(MO2BridgeInstallError) as error,
    ):
        _instalar(MO2BridgeInstaller(hardener=lambda _path: None), mo2, worker)

    assert "bloqueo-original" in str(error.value)
    assert "limpieza-rota" not in str(error.value)
    staging = [p for p in (mo2 / "plugins").iterdir() if p.name.endswith(".tmp")]
    assert len(staging) == 1
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "limpieza-rota" in log and str(staging[0]) in log, "el residuo queda reportado con su ruta"


def test_si_no_se_puede_borrar_el_backup_tras_un_swap_exitoso_queda_instalado_con_aviso_y_residuo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_espera: None, caplog: pytest.LogCaptureFixture
) -> None:
    """Hoy era un falso negativo: el bridge nuevo ya estaba en su lugar y la instalación se reportaba como fallida."""
    mo2, worker, installer = _con_bridge_previo(tmp_path)
    rmtree_real = bridge_installer.rmtree_link_aware
    intentos: list[pathlib.Path] = []

    def rmtree_que_falla_en_el_backup(ruta: pathlib.Path, **kwargs: bool) -> int:
        if ruta.name.endswith(".backup"):
            intentos.append(ruta)
            raise _bloqueo("backup-bloqueado")
        return rmtree_real(ruta, **kwargs)

    monkeypatch.setattr(bridge_installer, "rmtree_link_aware", rmtree_que_falla_en_el_backup)

    with caplog.at_level(logging.WARNING, logger=bridge_installer.logger.name):
        instalado = _instalar(installer, mo2, worker)

    assert instalado == (mo2 / "plugins" / "skyclaw_bridge").resolve()
    assert not (instalado / "marca_del_bridge_anterior.txt").exists(), "quedó instalado el bundle nuevo"
    assert len(intentos) == _dir_rollback._FS_RETRIES, "la limpieza del backup también reintenta"
    residuos = _residuos(mo2)
    assert len(residuos) == 1 and residuos[0].endswith(".backup")
    avisos = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any(residuos[0] in r.getMessage() and "backup-bloqueado" in r.getMessage() for r in avisos)
