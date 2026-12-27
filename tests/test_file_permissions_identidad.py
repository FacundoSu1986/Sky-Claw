"""Quién es el usuario de Windows se le pregunta a la API, no a un proceso que tiene que arrancar.

Defecto: el SID y el nombre salían de ``powershell`` con ``timeout=10``. En frío PowerShell tarda más
(CI de Windows del 2026-12-26: cuatro corridas cortadas a los 10 s), la consulta devolvía ``None`` y
``_restrict_windows``, sin SID, destruye el archivo que iba a proteger.

La propiedad: *ninguna de las dos consultas de identidad abre un proceso*, así que no hay arranque que
pueda vencer. Lo que no cambia es el contrato: si Windows no contesta, devuelven ``None`` y quien las usa
falla cerrado. Qué ejecutables abre ``file_permissions`` está congelado por igualdad en
``tests/test_file_permissions_decodificacion_consola.py``.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sky_claw.app.security import file_permissions as fp

_SID = "S-1-5-21-111-222-333-1001"
_NOMBRE = "EQUIPO\\operador"

#: Las dos hermanas: (consulta de ``file_permissions``, función de la API que la responde, valor esperado).
_CONSULTAS = [
    pytest.param("_get_current_user_sid", "sid_de_la_cuenta", _SID, id="sid"),
    pytest.param("_get_current_user_name", "nombre_de_la_cuenta", _NOMBRE, id="nombre"),
]

solo_windows = pytest.mark.skipif(sys.platform != "win32", reason="La API de identidad solo existe en Windows")


def _proceso_en_frio(cmd: Any, *_args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    """Máquina donde ningún proceso llega a contestar a tiempo, sin esperar de verdad."""
    raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout") or 0)


@pytest.mark.parametrize(("consulta", "de_la_api", "esperado"), _CONSULTAS)
def test_la_identidad_no_depende_de_que_un_proceso_arranque_a_tiempo(
    monkeypatch: pytest.MonkeyPatch, consulta: str, de_la_api: str, esperado: str
) -> None:
    api = SimpleNamespace(**{de_la_api: lambda: esperado})
    monkeypatch.setattr(fp, "identidad_windows", api, raising=False)
    monkeypatch.setattr(subprocess, "run", _proceso_en_frio)

    assert getattr(fp, consulta)() == esperado


@pytest.mark.parametrize("respuesta", [OSError(5, "acceso denegado"), ""], ids=["error", "vacio"])
@pytest.mark.parametrize(("consulta", "de_la_api", "esperado"), _CONSULTAS)
def test_si_windows_no_contesta_la_consulta_devuelve_none(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    consulta: str,
    de_la_api: str,
    esperado: str,
    respuesta: OSError | str,
) -> None:
    def contestar() -> str:
        if isinstance(respuesta, OSError):
            raise respuesta
        return respuesta

    monkeypatch.setattr(fp.identidad_windows, de_la_api, contestar)

    with caplog.at_level(logging.WARNING):
        assert getattr(fp, consulta)() is None
    assert ("acceso denegado" in caplog.text) is isinstance(respuesta, OSError)


@pytest.mark.skipif(sys.platform == "win32", reason="El caso es justamente no estar en Windows")
@pytest.mark.parametrize(("consulta", "de_la_api", "esperado"), _CONSULTAS)
def test_fuera_de_windows_no_se_inventa_una_identidad(consulta: str, de_la_api: str, esperado: str) -> None:
    with pytest.raises(OSError, match="solo se puede consultar en Windows"):
        getattr(fp.identidad_windows, de_la_api)()
    assert getattr(fp, consulta)() is None


# ---------------------------------------------------------------------------
# Windows real: la API contesta, sin procesos, lo mismo que las herramientas del sistema
# ---------------------------------------------------------------------------


@solo_windows
def test_con_path_minimo_y_sin_poder_abrir_procesos_se_resuelven_sid_y_nombre(monkeypatch: pytest.MonkeyPatch) -> None:
    """PATH mínimo del proceso hijo real (sin ``WindowsPowerShell\\v1.0``) y ``Popen`` prohibido."""
    sys_root = os.environ["SYSTEMROOT"]
    monkeypatch.setenv("PATH", os.pathsep.join((str(Path(sys_root) / "System32"), sys_root)))
    monkeypatch.setattr(subprocess, "Popen", _proceso_en_frio)

    sid = fp._get_current_user_sid()
    nombre = fp._get_current_user_name()

    assert sid is not None and re.fullmatch(r"S-1-5(-\d+)+", sid), sid
    assert nombre is not None and re.fullmatch(r"[^\\]+\\[^\\]+", nombre), nombre


@solo_windows
def test_la_api_contesta_lo_mismo_que_whoami() -> None:
    """Fuente independiente: un SID bien formado pero ajeno le daría el archivo a otra cuenta."""

    def whoami(*argumentos: str) -> str:
        # Página del sistema con ``replace``: el nombre solo se compara si es ASCII.
        proceso = subprocess.run(["whoami", *argumentos], capture_output=True, timeout=60, check=True)
        return proceso.stdout.decode(**fp._DECODIFICACION_CONSOLA).strip()

    assert re.findall(r"\bS-1-[\d-]+", whoami("/user")) == [fp._get_current_user_sid()]
    nombre = fp._get_current_user_name()
    assert nombre is not None
    if nombre.isascii():
        assert whoami().casefold() == nombre.casefold()


@solo_windows
@pytest.mark.parametrize(
    ("funcion", "consultas"),
    [
        ("OpenProcessToken", ("_get_current_user_sid", "_get_current_user_name")),
        ("GetTokenInformation", ("_get_current_user_sid", "_get_current_user_name")),
        ("ConvertSidToStringSidW", ("_get_current_user_sid",)),
        ("LookupAccountSidW", ("_get_current_user_name",)),
    ],
)
def test_cada_llamada_de_la_api_que_falla_termina_en_none_y_cierra_el_token(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    funcion: str,
    consultas: tuple[str, ...],
) -> None:
    """Ninguna falla intermedia se convierte en una identidad a medias ni deja el handle abierto."""
    api = fp.identidad_windows
    abiertos: list[int] = []
    cerrados: list[int] = []
    abrir, cerrar = api._advapi32.OpenProcessToken, api._kernel32.CloseHandle

    def abrir_y_anotar(proceso: Any, acceso: Any, token: Any) -> int:
        resultado = abrir(proceso, acceso, token)
        abiertos.append(token._obj.value)
        return int(resultado)

    def cerrar_y_anotar(token: Any) -> int:
        cerrados.append(token.value)
        return int(cerrar(token))

    monkeypatch.setattr(api._advapi32, "OpenProcessToken", abrir_y_anotar)
    monkeypatch.setattr(api._kernel32, "CloseHandle", cerrar_y_anotar)
    monkeypatch.setattr(api._advapi32, funcion, lambda *_a: 0)

    for consulta in consultas:
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert getattr(fp, consulta)() is None
        assert funcion in caplog.text
    assert cerrados == abiertos
    assert len(abiertos) == (0 if funcion == "OpenProcessToken" else len(consultas))
