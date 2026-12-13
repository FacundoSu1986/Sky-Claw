"""Decodificación de la salida de consola en ``file_permissions`` (``PYTHONUTF8=1``).

Defecto reproducido en el seco del rig BodySlide 4c: en Windows en español
(consola cp850) y con ``PYTHONUTF8=1``, ``text=True`` sin ``encoding`` decodifica
con UTF-8 estricto. ``whoami /groups`` emite ``INFORMACIÓN`` con ``Ó`` = ``0xE0``;
el hilo lector de ``subprocess`` (Windows) muere con ``UnicodeDecodeError``,
``result.stdout`` queda en ``None`` y ``re.search`` lanza ``TypeError`` FUERA del
``try`` → ``restrict_to_owner`` aborta y BodySlide termina en ``EXECUTION_ERROR``.

La propiedad del mecanismo: *toda* llamada a una herramienta de consola de este
módulo (``whoami``, ``powershell``, ``icacls``) decodifica con la página de
códigos del sistema —la misma que ``text=True`` usa sin modo UTF-8, que es como
corre normalmente Windows— y con ``errors="replace"``, así que el modo UTF-8 del
intérprete no cambia la decodificación y ningún byte puede dejar ``stdout`` en
``None``. El ancla AST enumera las llamadas del módulo; el censo del paquete
congela las que quedan fuera.

El fake de ``subprocess.run`` emula al CPython de Windows en modo UTF-8: sin
``encoding`` explícito decodifica como UTF-8, con ``errors`` estricto salvo que
se pida otro, y si la decodificación falla devuelve ``stdout=None`` (lo que
deja el hilo lector muerto), en vez de lanzar.
"""

from __future__ import annotations

import ast
import locale
import pathlib
import subprocess
from collections.abc import Callable
from typing import Any

import pytest

import sky_claw.app.security.file_permissions as fp_mod

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_MODULO = _RAIZ / "sky_claw" / "app" / "security" / "file_permissions.py"

_LOGON_SID = "S-1-5-5-0-12345"
_USER_SID = "S-1-5-21-111-222-333-1001"

# Salidas reales en español, en los bytes que entrega una consola cp850.
_WHOAMI_CP850 = (
    "INFORMACIÓN DE GRUPO\r\n"
    "--------------------\r\n"
    "\r\n"
    "Nombre de grupo                         Tipo                  SID\r\n"
    "======================================= ===================== ============\r\n"
    "Todos                                   Grupo bien conocido   S-1-1-0\r\n"
    f"NT AUTHORITY\\LogonSessionId_0_12345     Id. de inicio de sesión {_LOGON_SID}\r\n"
).encode("cp850")
_NOMBRE_CP850 = "PC-JOSÉ\\José\r\n".encode("cp850")
_ICACLS_CP850 = (
    "C:\\datos\\secreto.db PC\\User:(F)\r\n\r\nSe procesó correctamente 1 archivos; error al procesar 0 archivos\r\n"
).encode("cp850")


def _emular_windows_utf8(salidas: dict[str, bytes]) -> tuple[Callable[..., Any], list[dict[str, Any]]]:
    """``subprocess.run`` falso con la semántica de CPython en Windows bajo ``PYTHONUTF8=1``."""
    llamadas: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        llamadas.append({"cmd": cmd, **kwargs})
        crudo = salidas[cmd[0]]
        modo_texto = kwargs.get("text") or kwargs.get("encoding") or kwargs.get("errors")
        if not modo_texto:
            return subprocess.CompletedProcess(cmd, 0, stdout=crudo, stderr=b"")
        encoding = kwargs.get("encoding") or "utf-8"  # modo UTF-8: la "preferida" es UTF-8
        errors = kwargs.get("errors") or "strict"
        try:
            stdout: str | None = crudo.decode(encoding, errors=errors)
        except UnicodeDecodeError:
            stdout = None  # el hilo lector murió: Windows deja stdout en None
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    return fake_run, llamadas


@pytest.fixture
def consola_cp850(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    fake_run, llamadas = _emular_windows_utf8(
        {
            "whoami": _WHOAMI_CP850,
            "icacls": _ICACLS_CP850,
            # powershell responde según el comando pedido.
        }
    )

    def con_powershell(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if cmd[0] == "powershell":
            salida = _USER_SID.encode("ascii") if cmd[-1].endswith(".User.Value") else _NOMBRE_CP850
            fake_ps, registro = _emular_windows_utf8({"powershell": salida})
            resultado = fake_ps(cmd, **kwargs)
            llamadas.extend(registro)
            return resultado
        return fake_run(cmd, **kwargs)

    monkeypatch.setattr(fp_mod.subprocess, "run", con_powershell)
    return llamadas


def _contrato_de_decodificacion(llamadas: list[dict[str, Any]]) -> None:
    assert llamadas, "no se ejecutó ninguna herramienta de consola"
    for llamada in llamadas:
        assert llamada.get("encoding") == locale.getencoding(), llamada["cmd"]
        assert llamada.get("errors") == "replace", llamada["cmd"]


# ---------------------------------------------------------------------------
# Comportamiento: cada herramienta de consola del módulo
# ---------------------------------------------------------------------------


def test_logon_sid_sobrevive_a_bytes_cp850_en_modo_utf8(consola_cp850: list[dict[str, Any]]) -> None:
    """El caso del rig: ``whoami /groups`` con ``0xE0`` devuelve el SID, no ``TypeError``."""
    # Arrange: fixture con la salida cp850 real. Act:
    sid = fp_mod._get_current_logon_sid()
    # Assert
    assert sid == _LOGON_SID
    _contrato_de_decodificacion(consola_cp850)


def test_sid_de_usuario_decodifica_con_el_contrato(consola_cp850: list[dict[str, Any]]) -> None:
    assert fp_mod._get_current_user_sid() == _USER_SID
    _contrato_de_decodificacion(consola_cp850)


def test_nombre_de_usuario_no_ascii_no_se_pierde_en_modo_utf8(consola_cp850: list[dict[str, Any]]) -> None:
    """Antes: ``stdout=None`` → ``.strip()`` → ``None`` silencioso (se perdía el nombre)."""
    nombre = fp_mod._get_current_user_name()
    assert nombre == _NOMBRE_CP850.decode(locale.getencoding(), errors="replace").strip()
    _contrato_de_decodificacion(consola_cp850)


def test_verify_dacl_con_resumen_localizado_cp850(consola_cp850: list[dict[str, Any]], tmp_path: pathlib.Path) -> None:
    """``icacls`` en español (``procesó``) no deja ``stdout`` en ``None`` dentro de ``_verify_dacl``."""
    fp_mod._verify_dacl(tmp_path / "secreto.db", ["PC\\User"])  # no lanza
    _contrato_de_decodificacion(consola_cp850)
    assert {c["cmd"][0] for c in consola_cp850} == {"icacls", "whoami"}


def test_verificador_degradado_con_resumen_localizado_cp850(
    consola_cp850: list[dict[str, Any]], tmp_path: pathlib.Path
) -> None:
    """Hermano de ``_verify_dacl`` en el camino degradado: misma salida, mismo veredicto."""
    assert fp_mod._effective_dacl_grants_inherited_owner_only(
        tmp_path / "secreto.db", ["PC\\User"], require_inheritance=False
    )
    _contrato_de_decodificacion(consola_cp850)


# ---------------------------------------------------------------------------
# Anclas: enumeran, no muestrean
# ---------------------------------------------------------------------------


def _llamadas_subprocess(arbol: ast.AST) -> list[ast.Call]:
    return [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        and isinstance(nodo.func, ast.Attribute)
        and isinstance(nodo.func.value, ast.Name)
        and nodo.func.value.id == "subprocess"
        and nodo.func.attr in {"run", "check_output", "Popen", "check_call", "call"}
    ]


def _claves(llamada: ast.Call) -> dict[str | None, ast.expr]:
    return {kw.arg: kw.value for kw in llamada.keywords}


def test_toda_llamada_de_consola_del_modulo_usa_el_contrato() -> None:
    """Ninguna llamada de ``file_permissions`` decodifica por su cuenta.

    Cada llamada es de una de dos clases, congeladas por igualdad: lee texto y
    pasa ``**_DECODIFICACION_CONSOLA`` (sin ``text``/``encoding``/``errors``/
    ``universal_newlines`` a mano), o corre en bytes y no decodifica nada (el
    endurecimiento ``icacls /grant``, cuya salida no se lee). Una llamada nueva
    rompe el ancla hasta que se decide su clase.
    """
    arbol = ast.parse(_MODULO.read_text(encoding="utf-8"))
    con_contrato: list[str] = []
    en_bytes = 0
    for llamada in _llamadas_subprocess(arbol):
        claves = _claves(llamada)
        manuales = {"text", "encoding", "errors", "universal_newlines"} & set(claves)
        assert not manuales, f"línea {llamada.lineno}: decodificación manual {manuales}"
        desempaquetado = claves.get(None)
        if isinstance(desempaquetado, ast.Name) and desempaquetado.id == "_DECODIFICACION_CONSOLA":
            primer = llamada.args[0]
            assert isinstance(primer, ast.List) and isinstance(primer.elts[0], ast.Constant)
            con_contrato.append(str(primer.elts[0].value))
        else:
            assert desempaquetado is None, f"línea {llamada.lineno}: desempaquetado desconocido"
            en_bytes += 1
    assert sorted(con_contrato) == ["icacls", "icacls", "powershell", "powershell", "whoami"]
    assert en_bytes == 2


def test_el_contrato_de_decodificacion_es_el_esperado() -> None:
    """Página del sistema (independiente del modo UTF-8) + ``replace``: nunca ``None``."""
    assert {"encoding": locale.getencoding(), "errors": "replace"} == fp_mod._DECODIFICACION_CONSOLA


def test_censo_de_subprocesos_en_texto_sin_errors_en_el_paquete() -> None:
    """Llamadas de ``sky_claw/`` con ``text=True`` y sin ``errors``: congeladas por igualdad.

    Las dos que quedan leen ``git rev-parse HEAD`` (hex ASCII): ningún modo de
    decodificación puede fallar sobre esa salida. Una llamada nueva en texto sin
    ``errors`` rompe el censo hasta que se decide si tolera la salida que lee.
    """
    encontradas: set[str] = set()
    for archivo in sorted((_RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for llamada in _llamadas_subprocess(arbol):
            claves = _claves(llamada)
            texto = any(
                k in {"text", "universal_newlines", "encoding"}
                and not (isinstance(v, ast.Constant) and v.value in (False, None))
                for k, v in claves.items()
            )
            if texto and "errors" not in claves:
                encontradas.add(f"{archivo.relative_to(_RAIZ).as_posix()}:{llamada.lineno}")
    assert encontradas == {
        "sky_claw/local/native_parallax/research/run_exp_m4.py:213",
        "sky_claw/local/native_parallax/research/run_exp_m5.py:209",
    }
