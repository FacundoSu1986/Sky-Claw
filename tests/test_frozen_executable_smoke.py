"""Contrato del smoke de arranque del ejecutable congelado en CI."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import scripts.smoke_frozen_executable as smoke
from scripts.smoke_frozen_executable import (
    DEFAULT_TIMEOUT_SECONDS,
    FrozenExecutableSmokeError,
    _construir_entorno_aislado,
    _decodificar_salida,
    _run_smoke_command,
    main,
    smoke_frozen_executable,
)


def _rutas_de_salida(tmp_path: Path) -> tuple[Path, Path, Path]:
    salida = tmp_path / "stdout.bin"
    error = tmp_path / "stderr.bin"
    crash_log = tmp_path / ".sky_claw" / "logs" / "crash.log"
    return salida, error, crash_log


def test_entorno_temporal_descarta_config_y_secretos_conocidos(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("USERPROFILE", "C:/usuario-real")
    monkeypatch.setenv("OPENAI_API_KEY", "secreto-de-prueba")
    monkeypatch.setenv("GITHUB_TOKEN", "token-de-prueba")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "clave-de-prueba")
    monkeypatch.setenv("DOCKER_AUTH_CONFIG", "json-de-credenciales")
    monkeypatch.setenv("SSH_AUTH_SOCK", "socket-del-agente")
    monkeypatch.setenv("SKY_CLAW_MO2_ROOT", "C:/config-real")
    monkeypatch.setenv("PYTHONPATH", "C:/modulos-externos")
    perfil = tmp_path / "perfil"
    temporal = tmp_path / "temp"

    entorno = _construir_entorno_aislado(perfil, temporal)

    assert Path(entorno["USERPROFILE"]) == perfil
    assert Path(entorno["HOME"]) == perfil
    assert Path(entorno["APPDATA"]).is_dir()
    assert Path(entorno["LOCALAPPDATA"]).is_dir()
    assert Path(entorno["TEMP"]) == temporal
    assert Path(entorno["TMP"]) == temporal
    assert {
        "OPENAI_API_KEY",
        "GITHUB_TOKEN",
        "AWS_ACCESS_KEY_ID",
        "DOCKER_AUTH_CONFIG",
        "SSH_AUTH_SOCK",
        "SKY_CLAW_MO2_ROOT",
        "PYTHONPATH",
    }.isdisjoint(entorno)


def test_smoke_arranca_un_ejecutable_real_con_home_aislado() -> None:
    # El intérprete sirve como ejecutable real de prueba: --help termina en cero
    # en Windows y POSIX, sin requerir un binario Sky-Claw dentro de pytest.
    smoke_frozen_executable(Path(sys.executable))


def test_codigo_de_salida_no_cero_incluye_salida_y_crash_log(tmp_path: Path) -> None:
    _, _, crash_log = _rutas_de_salida(tmp_path)
    codigo = (
        "import pathlib,sys;"
        "p=pathlib.Path(sys.argv[1]);p.parent.mkdir(parents=True,exist_ok=True);"
        "p.write_text('fallo de arranque empaquetado',encoding='utf-8');"
        "print('salida normal');"
        "print('ImportError: modulo ausente',file=sys.stderr);"
        "sys.exit(17)"
    )

    with pytest.raises(FrozenExecutableSmokeError) as error:
        _run_smoke_command(
            [sys.executable, "-c", codigo, str(crash_log)],
            cwd=tmp_path,
            env=os.environ.copy(),
            timeout_s=DEFAULT_TIMEOUT_SECONDS,
            stdout_path=tmp_path / "stdout.bin",
            stderr_path=tmp_path / "stderr.bin",
            crash_log=crash_log,
        )

    mensaje = str(error.value)
    assert "código 17" in mensaje
    assert "salida normal" in mensaje
    assert "ImportError: modulo ausente" in mensaje
    assert "fallo de arranque empaquetado" in mensaje


def test_salida_diagnostica_se_lee_con_limite(tmp_path: Path) -> None:
    salida, error, crash_log = _rutas_de_salida(tmp_path)
    codigo = "import sys;sys.stdout.write('x'*20000);sys.stderr.write('y'*20000);sys.exit(17)"

    with pytest.raises(FrozenExecutableSmokeError) as fallo:
        _run_smoke_command(
            [sys.executable, "-c", codigo],
            cwd=tmp_path,
            env=os.environ.copy(),
            timeout_s=DEFAULT_TIMEOUT_SECONDS,
            stdout_path=salida,
            stderr_path=error,
            crash_log=crash_log,
        )

    assert len(str(fallo.value)) < 9_000
    assert "código 17" in str(fallo.value)


def test_timeout_mata_el_arbol_y_devuelve_diagnostico_acotado(tmp_path: Path) -> None:
    marcador = tmp_path / "descendiente-sobrevivio.txt"
    pid_file = tmp_path / "descendiente.pid"
    hijo = "import pathlib,sys,time;time.sleep(2.5);pathlib.Path(sys.argv[1]).write_text('sobrevivio',encoding='utf-8')"
    padre = (
        "import pathlib,subprocess,sys,time;"
        "child=subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]],"
        "creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0));"
        "pathlib.Path(sys.argv[3]).write_text(str(child.pid),encoding='ascii');"
        "print('stdout parcial',flush=True);"
        "print('stderr parcial',file=sys.stderr,flush=True);"
        "time.sleep(30)"
    )
    salida, error, crash_log = _rutas_de_salida(tmp_path)
    comando = [sys.executable, "-c", padre, hijo, str(marcador), str(pid_file)]
    inicio = time.monotonic()
    with pytest.raises(FrozenExecutableSmokeError) as timeout:
        _run_smoke_command(
            comando,
            cwd=tmp_path,
            env=os.environ.copy(),
            timeout_s=1.5,
            stdout_path=salida,
            stderr_path=error,
            crash_log=crash_log,
        )

    assert timeout.value.cleanup_warning is None
    assert "superó el timeout" in str(timeout.value)
    assert pid_file.is_file(), "el proceso padre no llegó a crear el descendiente"
    assert int(pid_file.read_text(encoding="ascii")) > 0
    assert "stdout parcial" in salida.read_bytes().decode("utf-8")
    assert "stderr parcial" in error.read_bytes().decode("utf-8")

    limite = time.monotonic() + 2.0
    while not marcador.exists() and time.monotonic() < limite:
        time.sleep(0.05)
    assert not marcador.exists(), "un proceso descendiente sobrevivió al timeout del smoke"
    assert time.monotonic() - inicio < 15, "el timeout o la limpieza del árbol no respetaron su límite"


def test_timeout_invalido_se_rechaza_antes_de_lanzar(monkeypatch: pytest.MonkeyPatch) -> None:
    lanzado = False

    def no_debe_lanzar(*args: object, **kwargs: object) -> subprocess.Popen[bytes]:
        nonlocal lanzado
        lanzado = True
        raise AssertionError("no se debe invocar el proceso con un timeout inválido")

    monkeypatch.setattr(smoke.subprocess, "Popen", no_debe_lanzar)

    with pytest.raises(FrozenExecutableSmokeError, match="timeout debe ser finito y mayor que cero"):
        smoke_frozen_executable(Path(sys.executable), timeout_s=float("nan"))

    assert lanzado is False


def test_salida_de_consola_windows_decodifica_utf8_y_cp1252() -> None:
    assert _decodificar_salida("café".encode()) == "café"
    assert _decodificar_salida(b"caf\xe9") == "café"


def test_main_retorna_cero_y_muestra_aprobacion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    llamada: dict[str, object] = {}

    def aprobado(ejecutable: Path, *, timeout_s: float) -> None:
        llamada["ejecutable"] = ejecutable
        llamada["timeout_s"] = timeout_s

    monkeypatch.setattr(smoke, "smoke_frozen_executable", aprobado)
    ejecutable = tmp_path / "SkyClawApp.exe"

    assert main([str(ejecutable)]) == 0
    assert llamada == {"ejecutable": ejecutable, "timeout_s": DEFAULT_TIMEOUT_SECONDS}
    assert "aprobado" in capsys.readouterr().out


def test_main_retorna_uno_y_muestra_fallo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    def fallido(*args: object, **kwargs: object) -> None:
        raise FrozenExecutableSmokeError("causa de prueba")

    monkeypatch.setattr(smoke, "smoke_frozen_executable", fallido)

    assert main([str(tmp_path / "SkyClawApp.exe")]) == 1
    assert "causa de prueba" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "win32", reason="autoridad nativa del smoke de Windows")
def test_smoke_espera_el_job_si_la_raiz_sale_antes(tmp_path: Path) -> None:
    assert not hasattr(smoke, "_taskkill_arbol"), "prohibido ejecutar fuera del Job"
    marca = tmp_path / "hijo-esperado.txt"
    hijo = "import pathlib,sys,time;time.sleep(.25);pathlib.Path(sys.argv[1]).write_bytes(b'ok')"
    padre = "import subprocess,sys;subprocess.Popen([sys.executable,'-c',*sys.argv[1:]])"
    salida, error, crash_log = _rutas_de_salida(tmp_path)
    _run_smoke_command(
        [sys.executable, "-c", padre, hijo, str(marca)],
        cwd=tmp_path,
        env=os.environ.copy(),
        timeout_s=DEFAULT_TIMEOUT_SECONDS,
        stdout_path=salida,
        stderr_path=error,
        crash_log=crash_log,
    )
    assert marca.read_bytes() == b"ok"


@pytest.mark.skipif(sys.platform != "win32", reason="autoridad nativa del smoke de Windows")
def test_smoke_vence_con_raiz_cerrada_y_descendiente_activo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert not hasattr(smoke, "_taskkill_arbol"), "prohibido ejecutar fuera del Job"
    cuentas = []
    consultar = smoke._cuentas

    def observar(api, job):
        row = consultar(api, job)
        cuentas.append((row.total, row.activos))
        return row

    monkeypatch.setattr(smoke, "_cuentas", observar)
    listo = tmp_path / "nacio.txt"
    tardio = tmp_path / "sobrevivio.txt"
    hijo = (
        "import pathlib,sys,time;pathlib.Path(sys.argv[1]).write_bytes(b'ok');"
        "time.sleep(3);pathlib.Path(sys.argv[2]).write_bytes(b'fuera')"
    )
    padre = "import subprocess,sys;subprocess.Popen([sys.executable,'-c',*sys.argv[1:]])"
    salida, error, crash_log = _rutas_de_salida(tmp_path)
    with pytest.raises(FrozenExecutableSmokeError, match="superó el timeout") as exc:
        _run_smoke_command(
            [sys.executable, "-c", padre, hijo, str(listo), str(tardio)],
            cwd=tmp_path,
            env=os.environ.copy(),
            timeout_s=2,
            stdout_path=salida,
            stderr_path=error,
            crash_log=crash_log,
        )
    assert exc.value.cleanup_warning is None
    assert listo.read_bytes() == b"ok"
    assert cuentas[0] == (1, 1)
    assert cuentas[-1][0] >= 2 and cuentas[-1][1] == 0
    assert any(total >= 2 and activos > 0 for total, activos in cuentas[1:-1])
    assert not tardio.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="autoridad nativa del smoke de Windows")
@pytest.mark.parametrize("funcion", ["UpdateProcThreadAttribute", "IsProcessInJob", "QueryInformationJobObject"])
def test_smoke_sin_pertenencia_no_llega_a_ejecutar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, funcion: str
) -> None:
    """Un fallo de la API jamás autoriza el modo sin Job o un segundo arranque."""
    assert hasattr(smoke, "_kernel_smoke")
    kernel = smoke._kernel_smoke()

    def rechazar(*args):
        raise OSError("prueba de contención")

    monkeypatch.setattr(kernel, funcion, rechazar)
    monkeypatch.setattr(smoke, "_kernel_smoke", lambda: kernel)
    monkeypatch.setattr(smoke.subprocess, "Popen", lambda *a, **k: pytest.fail("intento fuera del Job"))
    salida, error, crash_log = _rutas_de_salida(tmp_path)
    punto = tmp_path / "inicio.txt"
    with pytest.raises(FrozenExecutableSmokeError, match="prueba de contención"):
        _run_smoke_command(
            [sys.executable, "-c", "import pathlib,sys;pathlib.Path(sys.argv[1]).touch()", str(punto)],
            cwd=tmp_path,
            env=os.environ.copy(),
            timeout_s=2,
            stdout_path=salida,
            stderr_path=error,
            crash_log=crash_log,
        )
    assert not punto.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="autoridad nativa del smoke de Windows")
def test_smoke_conserva_error_si_no_confirma_vaciado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert hasattr(smoke, "_kernel_smoke")
    kernel = smoke._kernel_smoke()

    def fallar(*args):
        raise OSError("cierre no acreditado")

    monkeypatch.setattr(kernel, "TerminateJobObject", fallar)
    monkeypatch.setattr(smoke, "_kernel_smoke", lambda: kernel)
    salida, error, crash_log = _rutas_de_salida(tmp_path)
    with pytest.raises(FrozenExecutableSmokeError, match="superó el timeout") as exc:
        _run_smoke_command(
            [sys.executable, "-c", "import time; time.sleep(2)"],
            cwd=tmp_path,
            env=os.environ.copy(),
            timeout_s=0.1,
            stdout_path=salida,
            stderr_path=error,
            crash_log=crash_log,
        )
    assert "cierre no acreditado" in (exc.value.cleanup_warning or "")


@pytest.mark.parametrize("externo", [None, "0", "1"])
def test_la_ayuda_del_ejecutable_queda_aislada_del_llavero_del_operador(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, externo: str | None
) -> None:
    from sky_claw.aislamiento import BACKEND_QUE_FALLA, ENV_BACKEND_KEYRING, ENV_PERFIL_AISLADO

    # El parser construye Config antes de mostrar --help. El llavero de Windows
    # es global para la cuenta, aunque se reemplacen HOME y USERPROFILE.
    if externo is None:
        monkeypatch.delenv(ENV_PERFIL_AISLADO, raising=False)
        monkeypatch.delenv(ENV_BACKEND_KEYRING, raising=False)
    else:
        monkeypatch.setenv(ENV_PERFIL_AISLADO, externo)
        monkeypatch.setenv(ENV_BACKEND_KEYRING, "backend_ajeno.Keyring")
    monkeypatch.setenv("SKYCLAW_SECRETO", "valor-sintetico")
    originales = dict(os.environ)
    entorno = _construir_entorno_aislado(tmp_path / "perfil", tmp_path / "temporal")
    assert "SKYCLAW_SECRETO" not in entorno
    assert os.environ == originales
    assert entorno.get(ENV_PERFIL_AISLADO) == "1"
    assert entorno.get(ENV_BACKEND_KEYRING) == BACKEND_QUE_FALLA
    assert Path(entorno["TMPDIR"]) == tmp_path / "temporal"
