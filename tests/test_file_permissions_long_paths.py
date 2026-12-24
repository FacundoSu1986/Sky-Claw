"""Pruebas de rutas largas Windows (> 260), espacios, Unicode y fallback PowerShell."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from sky_claw.app.security import file_permissions as fp
from sky_claw.local.mo2.vfs_manifest import write_worker_manifest


def _crear_ruta_larga(base: Path, carpeta: str, largo_minimo: int = 270) -> Path:
    """Construye una ruta física real que supera MAX_PATH (260 unidades UTF-16)."""
    actual = base / carpeta
    while len(str(actual / ("a" * 36) / ("b" * 36) / "manifiesto.json")) < largo_minimo:
        actual = actual / "segmento_de_ruta_larga_para_prueba"
    actual.mkdir(parents=True, exist_ok=True)
    return actual


def test_ruta_icacls_solo_prefija_rutas_largas() -> None:
    corta = Path(r"G:\Tests_Agentes\corta.json")
    assert fp._ruta_icacls(corta) == str(corta)
    larga = Path(r"G:\Tests_Agentes" + r"\subcarpeta_larga_para_superar_limite" * 8 + r"\archivo.json")
    assert len(str(larga)) >= 260
    normalizada = fp._ruta_icacls(larga)
    assert normalizada.startswith("\\\\?\\")
    assert normalizada.endswith(r"\archivo.json")
    # Idempotente si ya trae \\?\.
    assert fp._ruta_icacls(Path(normalizada)) == normalizada


def test_principal_de_linea_de_ruta_con_prefijo_extendido_espacios_y_unicode() -> None:
    ruta = Path(r"G:\Destinos Usuario Ñandú Árbol" + r"\sub carpeta" * 24 + r"\secreto.bin")
    prefijada = fp._ruta_icacls(ruta)
    assert prefijada.startswith("\\\\?\\")
    salida = f"{prefijada} EQUIPO\\Juan Perez:(F)\n\nSe procesaron correctamente 1 archivos\n"
    assert fp._principal_de_la_linea_de_ruta(ruta, salida) == r"EQUIPO\Juan Perez"
    assert fp._dacl_is_owner_only(fp._sin_la_ruta(ruta, salida), [r"EQUIPO\Juan Perez"]) is True
    assert fp._dacl_is_owner_only(fp._sin_la_ruta(ruta, salida), [r"OTRO\Intruso"]) is False
    assert (
        fp._dacl_owner_has_inherited_full_control(
            fp._sin_la_ruta(ruta, salida), [r"OTRO\Juan Perez"], require_inheritance=False
        )
        is False
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Solo Windows NTFS real")
def test_fallback_powershell_resuelve_sid_y_nombre_sin_v10_en_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reproduce PATH mínimo de e2e58c: System32;SystemRoot sin WindowsPowerShell\\v1.0."""
    sys_root = os.environ["SystemRoot"]
    monkeypatch.setenv("PATH", os.pathsep.join((str(Path(sys_root) / "System32"), sys_root)))
    sid = fp._get_current_user_sid()
    nombre = fp._get_current_user_name()
    assert sid is not None and sid.startswith("S-1-5-"), sid
    assert nombre is not None and "\\" in nombre, nombre


@pytest.mark.skipif(sys.platform != "win32", reason="Solo Windows NTFS real")
@pytest.mark.parametrize(
    "carpeta",
    [
        "usuario_dest_e2e58c_repro",
        "Carpeta Destino Ñandú Árbol con espacios",
    ],
)
def test_restrict_to_owner_en_ruta_larga_real_con_path_minimo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, carpeta: str
) -> None:
    """Reproduce e2e58c sobre NTFS real (> 260 chars), espacios y Unicode."""
    sys_root = os.environ["SystemRoot"]
    monkeypatch.setenv("PATH", os.pathsep.join((str(Path(sys_root) / "System32"), sys_root)))
    directorio = _crear_ruta_larga(tmp_path, carpeta, largo_minimo=285)
    archivo = directorio / ".743bf431-838a-4ec9-b54f-cc81da36863d.json.ed6c44402ded4ae69e2c9906d87bf5fd.tmp"
    assert len(str(archivo)) > 266, f"ruta inesperadamente corta: {len(str(archivo))}"
    Path(fp._ruta_icacls(archivo)).write_bytes(b'{"control": true}')
    fp.restrict_to_owner(archivo)
    assert Path(fp._ruta_icacls(archivo)).read_bytes() == b'{"control": true}'

    # También endurece un directorio en ruta larga con espacios/Unicode.
    sub = directorio / "subcarpeta_dir"
    Path(fp._ruta_icacls(sub)).mkdir(exist_ok=True)
    fp.restrict_to_owner(sub)
    assert Path(fp._ruta_icacls(sub)).is_dir()


@pytest.mark.skipif(sys.platform != "win32", reason="Solo Windows NTFS real")
def test_write_worker_manifest_en_ruta_larga_real_con_path_minimo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reproduce el flujo exacto broker.submit -> write_worker_manifest -> restrict_to_owner."""
    from unittest.mock import MagicMock

    sys_root = os.environ["SystemRoot"]
    monkeypatch.setenv("PATH", os.pathsep.join((str(Path(sys_root) / "System32"), sys_root)))
    directorio = _crear_ruta_larga(tmp_path, "usuario_dest_manifest_repro", largo_minimo=290)
    destino = directorio / "743bf431-838a-4ec9-b54f-cc81da36863d.json"
    assert len(str(destino) + "." + "0" * 32 + ".tmp") > 266
    manifest = MagicMock()
    manifest.to_dict.return_value = {"protocol_version": 1, "ok": True}
    write_worker_manifest(destino, manifest, secret=b"secreto-prueba-g59", hardener=fp.restrict_to_owner)
    assert Path(fp._ruta_icacls(destino)).is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="Solo Windows NTFS real")
def test_fail_closed_destruye_artefacto_en_ruta_larga_si_verificacion_falla(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directorio = _crear_ruta_larga(tmp_path, "fail_closed_larga Ñandú", largo_minimo=270)
    archivo = directorio / "secreto_filtrado.tmp"
    archivo_fs = Path(fp._ruta_icacls(archivo))
    archivo_fs.write_bytes(b"secreto")
    real_run = subprocess.run

    def interceptar(cmd: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[object]:
        if isinstance(cmd, list) and cmd and cmd[0] == "icacls" and "/grant:r" not in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{cmd[1]} Everyone:(F)\n", stderr="")
        return real_run(cmd, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fp.subprocess, "run", interceptar)
    with pytest.raises(PermissionError, match="Owner-only ACL enforcement failed"):
        fp.restrict_to_owner(archivo)
    assert not archivo_fs.exists()
