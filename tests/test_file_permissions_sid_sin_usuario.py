"""Verificación de la concesión por SID en un proceso sin nombre de entorno."""

from __future__ import annotations

import getpass
import subprocess
from pathlib import Path

import pytest

from sky_claw.app.security import file_permissions as fp

_SID = "S-1-5-21-11-22-33-1001"
_NOMBRE = r"EQUIPO\operador"


def _simular_windows(
    monkeypatch: pytest.MonkeyPatch,
    archivo: Path,
    salida: str,
    *,
    nombre: str = _NOMBRE,
    codigo: int = 0,
) -> list[str]:
    """Simula únicamente el límite con Windows. Se ejecuta el verificador de producción."""
    concesiones: list[str] = []

    def sin_nombre() -> str:
        raise OSError("sesión sin nombre en el entorno")

    def ejecutar(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "powershell" and "User.Value" in cmd[-1]:
            texto = _SID
        elif cmd[0] == "powershell" and "GetCurrent().Name" in cmd[-1]:
            texto = nombre
        elif cmd[0] == "whoami":
            texto = ""
        elif cmd[0] == "icacls" and "/grant:r" in cmd:
            concesiones.append(cmd[cmd.index("/grant:r") + 1])
            if codigo:
                raise subprocess.CalledProcessError(codigo, cmd)
            texto = ""
        elif cmd == ["icacls", str(archivo)]:
            texto = f"{archivo} {salida}\n\nSe procesaron correctamente 1 archivos\n"
        else:
            pytest.fail(f"comando no previsto en el doble de Windows {cmd!r}")
        return subprocess.CompletedProcess(cmd, 0, stdout=texto + "\n")

    monkeypatch.setattr(fp, "_IS_WINDOWS", True)
    monkeypatch.setattr(getpass, "getuser", sin_nombre)
    monkeypatch.setattr(subprocess, "run", ejecutar)
    return concesiones


@pytest.mark.parametrize("codigo", [0, 1332])
@pytest.mark.parametrize("carpeta", [False, True])
@pytest.mark.parametrize("principal", [_NOMBRE, _NOMBRE.lower(), _SID, "*" + _SID])
def test_sin_nombre_de_entorno_verifica_sid_o_cuenta_calificada(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, principal: str, carpeta: bool, codigo: int
) -> None:
    destino = tmp_path / "estado de prueba"
    if carpeta:
        destino.mkdir()
    else:
        destino.write_bytes(b"control")
    permisos = "(OI)(CI)(F)" if carpeta else "(F)"
    concesiones = _simular_windows(monkeypatch, destino, f"{principal}:{permisos}", codigo=codigo)

    fp.restrict_to_owner(destino)

    assert concesiones == [f"*{_SID}:{permisos}"]
    assert destino.is_dir() if carpeta else destino.read_bytes() == b"control"


@pytest.mark.parametrize("codigo", [0, 1332])
@pytest.mark.parametrize(
    ("nombre", "salida"),
    [
        (_NOMBRE, r"OTRO\operador:(F)"),
        (_NOMBRE, "operador:(F)"),
        (_NOMBRE, _NOMBRE + ":(F)\n    OTRO\\operador:(F)"),
        (_NOMBRE, _NOMBRE + ":(F)\n    Everyone:(F)"),
        (_NOMBRE, _SID + ":(R)"),
        (_NOMBRE, _NOMBRE + ":(R)"),
        (_NOMBRE, ""),
        ("", _NOMBRE + ":(F)"),
        ("operador", "operador:(F)"),
        ("EQUIPO\\opera\ufffddor", _NOMBRE + ":(F)"),
    ],
)
def test_sin_nombre_de_entorno_rechaza_prueba_incompleta_o_ajena(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nombre: str, salida: str, codigo: int
) -> None:
    destino = tmp_path / "testigo.bin"
    destino.write_bytes(b"testigo")
    _simular_windows(monkeypatch, destino, salida, nombre=nombre, codigo=codigo)

    with pytest.raises(PermissionError, match="Owner-only ACL enforcement failed"):
        fp.restrict_to_owner(destino)
    assert not destino.exists()


@pytest.mark.parametrize("codigo", [0, 1332])
@pytest.mark.parametrize("permisos", ["(F)", "(OI)(F)", "(CI)(F)", "(OI)(CI)(R)"])
def test_sin_nombre_de_entorno_exige_herencia_completa_en_carpeta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, permisos: str, codigo: int
) -> None:
    destino = tmp_path / "datos"
    destino.mkdir()
    testigo = destino / "testigo.bin"
    testigo.write_bytes(b"testigo")
    _simular_windows(monkeypatch, destino, f"{_SID}:{permisos}", codigo=codigo)

    with pytest.raises(PermissionError, match="Owner-only ACL enforcement failed"):
        fp.restrict_to_owner(destino)
    assert testigo.read_bytes() == b"testigo"


@pytest.mark.parametrize("codigo", [0, 1332])
def test_sin_nombre_de_entorno_no_decide_con_principales_ilegibles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codigo: int
) -> None:
    destino = tmp_path / "testigo.bin"
    destino.write_bytes(b"testigo")
    _simular_windows(monkeypatch, destino, "EQUIPO\\opera\ufffddor:(F)", codigo=codigo)

    with pytest.raises(fp.SalidaIcaclsIlegibleError):
        fp.restrict_to_owner(destino)
    assert destino.read_bytes() == b"testigo"


@pytest.mark.parametrize("codigo", [0, 1332])
def test_sin_nombre_de_entorno_propaga_el_rechazo_de_integridad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codigo: int
) -> None:
    destino = tmp_path / "testigo.bin"
    destino.write_bytes(b"testigo")
    salida = _NOMBRE + ":(F)\n    Mandatory Label\\Low Mandatory Level:(I)(NW)"
    _simular_windows(monkeypatch, destino, salida, codigo=codigo)

    def rechazar(ruta: Path) -> None:
        assert ruta == destino
        raise RuntimeError("rechazo de integridad simulado")

    monkeypatch.setattr(fp, "_exigir_etiqueta_integridad_segura", rechazar)
    with pytest.raises(RuntimeError, match="rechazo de integridad simulado"):
        fp.restrict_to_owner(destino)
    assert destino.read_bytes() == b"testigo"
