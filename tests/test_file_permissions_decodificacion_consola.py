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


def test_nombre_de_usuario_no_ascii_no_rompe_en_modo_utf8(consola_cp850: list[dict[str, Any]]) -> None:
    """Antes: ``stdout=None`` → ``AttributeError`` tragado. Ahora no lanza y respeta el contrato.

    El valor depende de la página del host: legible → el nombre; con U+FFFD →
    ``None`` (un nombre ilegible no sirve para un match exacto). Los casos con
    página fija están en la sección "Windows en español (cp1252 sobre cp850)".
    """
    nombre = fp_mod._get_current_user_name()
    decodificado = _NOMBRE_CP850.decode(locale.getencoding(), errors="replace").strip()
    esperado = None if "\ufffd" in decodificado else decodificado
    assert nombre == esperado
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
# Windows en español: la consola escribe cp850 y el contrato lee cp1252 (ANSI)
# ---------------------------------------------------------------------------

_ICACLS_PLANTILLA = (
    "C:\\datos\\secreto.db {dueno}:(F)\r\n                    {otro}:(R)\r\n\r\nSe procesó correctamente 1 archivos\r\n"
)


@pytest.fixture
def windows_espanol(monkeypatch: pytest.MonkeyPatch) -> Callable[[str, str], None]:
    """Fija la página ANSI de un Windows en español y monta whoami/powershell/icacls en cp850."""
    monkeypatch.setattr(fp_mod, "_DECODIFICACION_CONSOLA", {"encoding": "cp1252", "errors": "replace"})

    def montar(nombre_propio: str, icacls: str) -> None:
        salidas = {"whoami": _WHOAMI_CP850, "icacls": icacls.encode("cp850")}

        def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
            crudo = nombre_propio.encode("cp850") if cmd[0] == "powershell" else salidas[cmd[0]]
            if "encoding" not in kwargs:  # llamada en bytes (endurecimiento): sin decodificar
                return subprocess.CompletedProcess(cmd, 0, stdout=crudo, stderr=b"")
            return subprocess.CompletedProcess(cmd, 0, stdout=crudo.decode(**_kwargs_dec(kwargs)), stderr="")

        monkeypatch.setattr(fp_mod.subprocess, "run", fake_run)

    return montar


def _kwargs_dec(kwargs: dict[str, Any]) -> dict[str, str]:
    return {"encoding": kwargs["encoding"], "errors": kwargs["errors"]}


def test_nombre_con_caracter_sin_ansi_devuelve_none(windows_espanol: Callable[[str, str], None]) -> None:
    """cp850 ``É`` (0x90) no existe en cp1252 → U+FFFD → el nombre no se usa para comparar."""
    windows_espanol("PC\\JOSÉ", "")
    assert fp_mod._get_current_user_name() is None


def test_nombre_con_caracter_con_ansi_se_conserva(windows_espanol: Callable[[str, str], None]) -> None:
    """cp850 ``é`` (0x82) es ``‚`` en cp1252: mojibake, pero el mismo que icacls (match consistente)."""
    windows_espanol("PC\\José", "")
    assert fp_mod._get_current_user_name() == "PC\\José".encode("cp850").decode("cp1252")


def test_colision_por_reemplazo_no_acepta_una_ace_ajena_en_el_camino_degradado(
    windows_espanol: Callable[[str, str], None], tmp_path: pathlib.Path
) -> None:
    """``PC\\JOSÉ`` (dueño) y ``PC\\JOSÅ`` (otra cuenta) colapsan a ``PC\\JOS\ufffd``.

    Sin la guarda, el verificador degradado comparaba texto reemplazado contra texto
    reemplazado y aceptaba la ACE ajena (fail-open). Debe lanzar sin destruir.
    """
    archivo = tmp_path / "secreto.db"
    archivo.write_bytes(b"sal")
    windows_espanol("PC\\JOSÉ", _ICACLS_PLANTILLA.format(dueno="PC\\JOSÉ", otro="PC\\JOSÅ"))
    permitidos = [a for a in (fp_mod._get_current_user_name(), _USER_SID) if a]
    with pytest.raises(fp_mod.SalidaIcaclsIlegibleError):
        fp_mod._effective_dacl_grants_inherited_owner_only(archivo, permitidos, require_inheritance=False)
    assert archivo.read_bytes() == b"sal"


def test_colision_por_reemplazo_en_verify_dacl_lanza_sin_destruir(
    windows_espanol: Callable[[str, str], None], tmp_path: pathlib.Path
) -> None:
    """Hermano de ``_verify_dacl``: aun con una lista de permitidos que contenga U+FFFD, no acepta ni borra."""
    archivo = tmp_path / "secreto.db"
    archivo.write_bytes(b"sal")
    windows_espanol("PC\\JOSÉ", _ICACLS_PLANTILLA.format(dueno="PC\\JOSÉ", otro="PC\\JOSÅ"))
    with pytest.raises(fp_mod.SalidaIcaclsIlegibleError):
        fp_mod._verify_dacl(archivo, ["PC\\JOS\ufffd"])
    assert archivo.read_bytes() == b"sal"


def test_colision_por_minusculas_no_acepta_una_ace_ajena_en_el_camino_degradado(
    windows_espanol: Callable[[str, str], None], tmp_path: pathlib.Path
) -> None:
    """``PC\\JÜ`` (dueño) y ``PC\\Jè`` (otra cuenta) se leen ``PC\\Jš``/``PC\\JŠ``: sin U+FFFD.

    Al pasar a minúsculas ambos son ``pc\\jš``. El verificador degradado compara el
    nombre de la consola contra la consola: sin la guarda aceptaba la ACE ajena con
    Control Total (fail-open). Debe lanzar sin destruir.
    """
    archivo = tmp_path / "secreto.db"
    archivo.write_bytes(b"sal")
    salida = "C:\\datos\\secreto.db PC\\JÜ:(F)\r\n                    PC\\Jè:(F)\r\n"
    windows_espanol("PC\\JÜ", salida)
    permitidos = [a for a in (fp_mod._get_current_user_name(), _USER_SID) if a]
    with pytest.raises(fp_mod.SalidaIcaclsIlegibleError):
        fp_mod._effective_dacl_grants_inherited_owner_only(archivo, permitidos, require_inheritance=False)
    assert archivo.read_bytes() == b"sal"


def test_dueno_con_espacios_e_ilegible_en_la_linea_de_la_ruta_lanza_sin_destruir(
    windows_espanol: Callable[[str, str], None], tmp_path: pathlib.Path
) -> None:
    """El parser se queda con el último token de la línea de la ruta: ``PC\\JOSÉ Smith`` → ``Smith``.

    La guarda debe mirar el principal COMPLETO (entre la ruta y ``:(``), si no
    ``_verify_dacl`` rechaza al dueño y ``_fail_closed`` borra el artefacto.
    """
    archivo = tmp_path / "secreto.db"
    archivo.write_bytes(b"sal")
    windows_espanol("PC\\User", f"{archivo} PC\\JOSÉ Smith:(F)\r\n")
    with pytest.raises(fp_mod.SalidaIcaclsIlegibleError):
        fp_mod._verify_dacl(archivo, ["PC\\User"])
    assert archivo.read_bytes() == b"sal"


def test_ruta_ilegible_con_dueno_legible_no_bloquea() -> None:
    """Un U+FFFD en la RUTA (no en el principal) no es un principal ilegible."""
    ruta = pathlib.Path("C:/datos/JOSÉ/secreto.db")
    ruta_leida = str(ruta).encode("cp850").decode("cp1252", errors="replace")
    assert "\ufffd" in ruta_leida  # la ruta sí llegó ilegible
    fp_mod._exigir_aces_legibles(ruta, f"{ruta_leida} PC\\User:(F)\r\n")  # no lanza


def test_resumen_localizado_ilegible_no_bloquea_la_verificacion(
    windows_espanol: Callable[[str, str], None], tmp_path: pathlib.Path
) -> None:
    """La guarda mira solo principales: un U+FFFD en el resumen no cambia el veredicto."""
    salida = "C:\\datos\\secreto.db PC\\User:(F)\r\n\r\nÉxito: 1 archivos\r\n"
    windows_espanol("PC\\User", salida)
    fp_mod._verify_dacl(tmp_path / "secreto.db", ["PC\\User"])  # no lanza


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


def test_todo_verificador_de_dacl_corre_la_guarda_de_legibilidad() -> None:
    """Las funciones que leen ``icacls <ruta>`` (sin ``/grant``) llaman a ``_exigir_aces_legibles``.

    El conjunto se detecta por AST y se congela por igualdad: un tercer lector de
    icacls sin la guarda rompe el ancla.
    """
    arbol = ast.parse(_MODULO.read_text(encoding="utf-8"))
    lectores: set[str] = set()
    con_guarda: set[str] = set()
    for funcion in (n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef)):
        for llamada in _llamadas_subprocess(funcion):
            primer = llamada.args[0] if llamada.args else None
            if (
                isinstance(primer, ast.List)
                and isinstance(primer.elts[0], ast.Constant)
                and primer.elts[0].value == "icacls"
                and isinstance(_claves(llamada).get(None), ast.Name)
            ):
                lectores.add(funcion.name)
        if any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_exigir_aces_legibles"
            for n in ast.walk(funcion)
        ):
            con_guarda.add(funcion.name)
    assert lectores == {"_verify_dacl", "_effective_dacl_grants_inherited_owner_only"}
    assert lectores <= con_guarda


def test_el_verificador_degradado_exige_principales_ascii() -> None:
    """Solo el degradado compara consola contra consola: su guarda va con ``solo_ascii=True``.

    Congelado por igualdad: quién pide ASCII y quién no.
    """
    arbol = ast.parse(_MODULO.read_text(encoding="utf-8"))
    modo: dict[str, bool] = {}
    for funcion in (n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef)):
        for n in ast.walk(funcion):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_exigir_aces_legibles":
                kw = {k.arg: k.value for k in n.keywords}
                valor = kw.get("solo_ascii")
                modo[funcion.name] = isinstance(valor, ast.Constant) and valor.value is True
    assert modo == {"_verify_dacl": False, "_effective_dacl_grants_inherited_owner_only": True}


# ---------------------------------------------------------------------------
# Ningún llamador destruye ante un principal ilegible
# ---------------------------------------------------------------------------


def test_la_excepcion_de_salida_ilegible_no_es_un_oserror() -> None:
    """Propiedad de la clase, no de cada llamador.

    Varios llamadores de ``restrict_to_owner`` capturan ``PermissionError``/``OSError``
    y destruyen o regeneran por su cuenta (``governance`` borra la clave HMAC). Si la
    excepción heredara de ``OSError``, todos esos caminos la tratarían como una fuga
    probada. Fuera de esa jerarquía recorre los mismos caminos que el ``TypeError``
    de antes del fix: falla cerrado sin una ruta de borrado nueva.
    """
    assert not issubclass(fp_mod.SalidaIcaclsIlegibleError, OSError)


def test_governance_conserva_la_clave_hmac_ante_un_principal_ilegible(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gemelo de la etiqueta Low: la clave existente se conserva y el error se propaga."""
    from sky_claw.app.security.governance import GovernanceManager

    GovernanceManager._instance = None
    gov = GovernanceManager(base_path=str(tmp_path))
    clave = b"k" * 32
    gov._hmac_key_path.write_bytes(clave)

    def _principal_ilegible(path: pathlib.Path) -> None:
        raise fp_mod.SalidaIcaclsIlegibleError(path, ["pc\\jos�"])

    monkeypatch.setattr("sky_claw.app.security.governance.restrict_to_owner", _principal_ilegible)

    with pytest.raises(fp_mod.SalidaIcaclsIlegibleError):
        gov._get_or_create_hmac_key()

    assert gov._hmac_key_path.read_bytes() == clave
    assert not gov._hmac_key_path.with_suffix(".tmp").exists()
