"""M-03: Tests for fail-closed DACL post-validation in file_permissions.py.

These tests focus exclusively on the M-03 hardening: after the icacls
hardening command returns successfully, a second `icacls <path>` call
parses the effective DACL and rejects any non-owner ACE. On failure,
the artifact is destroyed (files only — directories are preserved)
and PermissionError is raised.

Companion test file: tests/test_file_permissions.py covers the
icacls/SID-fallback strategy with verify mocked to pass.
"""

from __future__ import annotations

import ast
import inspect
import itertools
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import sky_claw.app.security.file_permissions as fp_mod
from sky_claw.app.security.file_permissions import (
    EtiquetaIntegridadInseguraError,
    _dacl_is_owner_only,
    restrict_to_owner,
    restrict_to_owner_async,
)
from sky_claw.local.frozen_runtime.clones import MicEvaluationResult, MicEvaluationStatus

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _completed(stdout: str = "", returncode: int = 0) -> MagicMock:
    """Build a `subprocess.CompletedProcess`-like MagicMock with explicit stdout."""
    m = MagicMock(spec=subprocess.CompletedProcess)
    m.stdout = stdout
    m.stderr = ""
    m.returncode = returncode
    return m


def _verify_stdout_owner_only(path: Path, identifier: str = "DESKTOP-ABC\\testuser") -> str:
    return f"{path} {identifier}:(F)\n\nSuccessfully processed 1 files; Failed processing 0 files\n"


@pytest.fixture
def force_windows():
    """Make file_permissions._IS_WINDOWS True regardless of host so the
    Windows hardening branch runs on POSIX CI too."""
    with patch.object(fp_mod, "_IS_WINDOWS", True):
        yield


# ---------------------------------------------------------------------------
# Pure parser unit tests (no subprocess, no fs side effects)
# ---------------------------------------------------------------------------


class TestDaclParser:
    """Unit tests for _dacl_is_owner_only — locale-independent ACE matcher."""

    def test_accepts_owner_only_with_domain(self):
        output = (
            "C:\\path\\to\\file DESKTOP-ABC\\alice:(F)\n\nSuccessfully processed 1 files; Failed processing 0 files\n"
        )
        assert _dacl_is_owner_only(output, ["alice"]) is True

    def test_accepts_owner_only_bare_username(self):
        output = "C:\\path alice:(F)\n"
        assert _dacl_is_owner_only(output, ["alice"]) is True

    def test_case_insensitive(self):
        output = "C:\\path DESKTOP\\Alice:(F)\n"
        assert _dacl_is_owner_only(output, ["alice"]) is True

    def test_accepts_sid_with_asterisk(self):
        output = "C:\\path *S-1-5-21-123-456-789-1001:(F)\n"
        assert _dacl_is_owner_only(output, ["S-1-5-21-123-456-789-1001"]) is True

    def test_accepts_sid_without_asterisk(self):
        output = "C:\\path S-1-5-21-123-456-789-1001:(F)\n"
        assert _dacl_is_owner_only(output, ["S-1-5-21-123-456-789-1001"]) is True

    def test_rejects_everyone(self):
        output = "C:\\path alice:(F)\n         Everyone:(F)\n"
        assert _dacl_is_owner_only(output, ["alice"]) is False

    def test_rejects_builtin_users(self):
        output = "C:\\path alice:(F)\n         BUILTIN\\Users:(R)\n"
        assert _dacl_is_owner_only(output, ["alice"]) is False

    def test_rejects_inherited_administrators(self):
        output = "C:\\path alice:(F)\n         BUILTIN\\Administrators:(F)\n"
        assert _dacl_is_owner_only(output, ["alice"]) is False

    def test_rejects_nt_authority_system(self):
        output = "C:\\path alice:(F)\n         NT AUTHORITY\\SYSTEM:(F)\n"
        assert _dacl_is_owner_only(output, ["alice"]) is False

    def test_rejects_empty_output(self):
        # No ACE found at all — icacls grant didn't apply.
        assert _dacl_is_owner_only("", ["alice"]) is False

    def test_rejects_no_ace_only_summary(self):
        assert (
            _dacl_is_owner_only(
                "Successfully processed 1 files; Failed processing 0 files\n",
                ["alice"],
            )
            is False
        )

    def test_empty_allowed_list_rejects(self):
        output = "C:\\path alice:(F)\n"
        assert _dacl_is_owner_only(output, []) is False

    def test_path_with_colon_in_first_line_does_not_match(self):
        # The regex must not treat `C:` (drive letter colon) as an ACE identifier.
        # The first line has both the path AND the ACE — only the ACE should match.
        output = "C:\\Users\\alice\\secret.bin DESKTOP\\alice:(F)\n"
        assert _dacl_is_owner_only(output, ["alice"]) is True

    def test_rejects_domain_collision(self):
        # Same bare name under two distinct domain prefixes → collision → reject.
        # Protects against a pre-existing OTHERDOMAIN\alice ACE that hardening
        # didn't remove surviving alongside the legitimate CORP\alice grant.
        output = "C:\\path CORP\\alice:(F)\n         EVIL\\alice:(F)\n"
        assert _dacl_is_owner_only(output, ["alice"]) is False

    def test_accepts_same_qualified_form_twice(self):
        # icacls sometimes emits the same principal for inherited + explicit ACEs.
        # Two identical qualified forms for the same bare name must not trigger
        # the domain-collision guard.
        output = "C:\\path CORP\\alice:(F)\n         CORP\\alice:(OI)(CI)(IO)(F)\n"
        assert _dacl_is_owner_only(output, ["alice"]) is True

    def test_exact_full_match_bypasses_bare_fallback(self):
        # When the allowed list contains the fully-qualified name, exact matching
        # is used and the bare-fallback / collision guard is bypassed entirely.
        output = "C:\\path CORP\\alice:(F)\n"
        assert _dacl_is_owner_only(output, ["CORP\\alice"]) is True


# ---------------------------------------------------------------------------
# Sync end-to-end (mocked subprocess) — fail-closed cleanup
# ---------------------------------------------------------------------------


class TestSyncFailClosed:
    """End-to-end sync tests covering the verify + cleanup contract."""

    def test_passes_when_verify_reports_owner_only(self, tmp_path, force_windows):
        target = tmp_path / "good.bin"
        target.write_bytes(b"secret")

        def fake_run(cmd, **kwargs):
            if "/grant:r" in cmd:
                return _completed()
            # verify
            return _completed(stdout=_verify_stdout_owner_only(target))

        with (
            patch("getpass.getuser", return_value="testuser"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            restrict_to_owner(target)

        assert target.exists()
        assert target.read_bytes() == b"secret"

    def test_fails_closed_when_verify_returns_extra_ace(self, tmp_path, force_windows):
        """Hardening succeeds but verify shows Everyone:(F) → file destroyed, raise."""
        target = tmp_path / "leaky.bin"
        target.write_bytes(b"secret")

        bad_verify = _completed(
            stdout=(
                f"{target} DESKTOP\\testuser:(F)\n"
                "         Everyone:(F)\n\n"
                "Successfully processed 1 files; Failed processing 0 files\n"
            )
        )

        def fake_run(cmd, **kwargs):
            if "/grant:r" in cmd:
                return _completed()
            return bad_verify

        with (
            patch("getpass.getuser", return_value="testuser"),
            patch("subprocess.run", side_effect=fake_run),
            pytest.raises(PermissionError, match="artifact destroyed to prevent leak"),
        ):
            restrict_to_owner(target)

        assert not target.exists(), "fail-closed must destroy the leaky artifact"

    def test_fails_closed_when_verify_reports_inherited_administrators(self, tmp_path, force_windows):
        target = tmp_path / "inherited.bin"
        target.write_bytes(b"secret")

        bad_verify = _completed(stdout=(f"{target} testuser:(F)\n         BUILTIN\\Administrators:(F)\n"))

        def fake_run(cmd, **kwargs):
            if "/grant:r" in cmd:
                return _completed()
            return bad_verify

        with (
            patch("getpass.getuser", return_value="testuser"),
            patch("subprocess.run", side_effect=fake_run),
            pytest.raises(PermissionError),
        ):
            restrict_to_owner(target)

        assert not target.exists()

    def test_fails_closed_when_verify_subprocess_errors(self, tmp_path, force_windows):
        """Hardening succeeds but the verify icacls call itself errors → destroy + raise."""
        target = tmp_path / "stubborn.bin"
        target.write_bytes(b"secret")

        def fake_run(cmd, **kwargs):
            if "/grant:r" in cmd:
                return _completed()
            # verify call fails
            raise subprocess.CalledProcessError(returncode=5, cmd=cmd)

        with (
            patch("getpass.getuser", return_value="testuser"),
            patch("subprocess.run", side_effect=fake_run),
            pytest.raises(PermissionError, match="icacls verification failed"),
        ):
            restrict_to_owner(target)

        assert not target.exists()

    def test_fails_closed_when_verify_times_out(self, tmp_path, force_windows):
        target = tmp_path / "slow.bin"
        target.write_bytes(b"secret")

        def fake_run(cmd, **kwargs):
            if "/grant:r" in cmd:
                return _completed()
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)

        with (
            patch("getpass.getuser", return_value="testuser"),
            patch("subprocess.run", side_effect=fake_run),
            pytest.raises(PermissionError),
        ):
            restrict_to_owner(target)

        assert not target.exists()

    def test_fails_closed_when_verify_returns_empty(self, tmp_path, force_windows):
        """Verify returns no ACE tokens at all → fail closed."""
        target = tmp_path / "empty_dacl.bin"
        target.write_bytes(b"secret")

        def fake_run(cmd, **kwargs):
            if "/grant:r" in cmd:
                return _completed()
            return _completed(stdout="\nSuccessfully processed 1 files\n")

        with (
            patch("getpass.getuser", return_value="testuser"),
            patch("subprocess.run", side_effect=fake_run),
            pytest.raises(PermissionError),
        ):
            restrict_to_owner(target)

        assert not target.exists()

    def test_directory_preserved_on_fail(self, tmp_path, force_windows):
        """Per design: directories raise but are NOT rmtree'd (preserves vault data)."""
        target = tmp_path / "vault_dir"
        target.mkdir()
        sentinel = target / "important.db"
        sentinel.write_bytes(b"do not delete me")

        bad_verify = _completed(stdout=f"{target} Everyone:(F)\n")

        def fake_run(cmd, **kwargs):
            if "/grant:r" in cmd:
                return _completed()
            return bad_verify

        with (
            patch("getpass.getuser", return_value="testuser"),
            patch("subprocess.run", side_effect=fake_run),
            pytest.raises(PermissionError),
        ):
            restrict_to_owner(target)

        assert target.exists() and sentinel.exists(), "vault dir contents must be preserved"
        assert sentinel.read_bytes() == b"do not delete me"


# ---------------------------------------------------------------------------
# Async parity — the threaded variant must propagate the same contract
# ---------------------------------------------------------------------------


class TestAsyncFailClosed:
    async def test_async_passes_when_verify_owner_only(self, tmp_path, force_windows):
        target = tmp_path / "async_good.bin"
        target.write_bytes(b"secret")

        def fake_run(cmd, **kwargs):
            if "/grant:r" in cmd:
                return _completed()
            return _completed(stdout=_verify_stdout_owner_only(target))

        with (
            patch("getpass.getuser", return_value="testuser"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            await restrict_to_owner_async(target)

        assert target.exists()

    async def test_async_fails_closed_on_extra_ace(self, tmp_path, force_windows):
        target = tmp_path / "async_leaky.bin"
        target.write_bytes(b"secret")

        bad_verify = _completed(stdout=f"{target} DESKTOP\\testuser:(F)\n         Everyone:(F)\n")

        def fake_run(cmd, **kwargs):
            if "/grant:r" in cmd:
                return _completed()
            return bad_verify

        with (
            patch("getpass.getuser", return_value="testuser"),
            patch("subprocess.run", side_effect=fake_run),
            pytest.raises(PermissionError, match="artifact destroyed"),
        ):
            await restrict_to_owner_async(target)

        assert not target.exists()

    async def test_async_fails_closed_on_verify_error(self, tmp_path, force_windows):
        target = tmp_path / "async_stubborn.bin"
        target.write_bytes(b"secret")

        def fake_run(cmd, **kwargs):
            if "/grant:r" in cmd:
                return _completed()
            raise subprocess.CalledProcessError(returncode=5, cmd=cmd)

        with (
            patch("getpass.getuser", return_value="testuser"),
            patch("subprocess.run", side_effect=fake_run),
            pytest.raises(PermissionError),
        ):
            await restrict_to_owner_async(target)

        assert not target.exists()


# ---------------------------------------------------------------------------
# P3 (rig 2026-12-07): la línea de etiqueta de integridad (MIC) no es una ACE
# ---------------------------------------------------------------------------
#
# Con ``~\.sky_claw`` bajo una carpeta con etiqueta Low heredada, ``icacls <ruta>``
# imprime, además de la DACL, la línea ``Mandatory Label\Low Mandatory Level:(I)(NW)``.
# Esa etiqueta vive en la SACL —``/inheritance:r`` no la quita— y el parser la tomaba
# por la ACE de otro principal: ``_fail_closed`` BORRABA el secreto (y governance
# regeneraba la clave HMAC). La propiedad que fijan estos tests: *la etiqueta se
# reconoce por su estructura y se evalúa aparte por Win32; nunca destruye nada*.

#: Principal que icacls imprime para la etiqueta, por nivel e idioma. El NOMBRE se
#: traduce en Windows localizados; los tokens de permisos (``NW``/``NR``/``NX``,
#: ``I``/``OI``/``CI``) no. Los nombres no ingleses son ilustrativos —el parser no
#: los mira, y justamente eso es lo que se verifica—.
_NOMBRES_ETIQUETA: dict[tuple[str, str], str] = {
    ("Low", "en"): "Mandatory Label\\Low Mandatory Level",
    ("Medium", "en"): "Mandatory Label\\Medium Mandatory Level",
    ("High", "en"): "Mandatory Label\\High Mandatory Level",
    ("Low", "es"): "Etiqueta obligatoria\\Nivel obligatorio bajo",
    ("Medium", "es"): "Etiqueta obligatoria\\Nivel obligatorio medio",
    ("High", "es"): "Etiqueta obligatoria\\Nivel obligatorio alto",
    ("Low", "de"): "Verbindliche Beschriftung\\Niedrige Verbindlichkeitsstufe",
    ("Medium", "de"): "Verbindliche Beschriftung\\Mittlere Verbindlichkeitsstufe",
    ("High", "de"): "Verbindliche Beschriftung\\Hohe Verbindlichkeitsstufe",
}
_NIVELES = ("Low", "Medium", "High")
_IDIOMAS = ("en", "es", "de")
_RESUMEN_POR_IDIOMA = {
    "en": "Successfully processed 1 files; Failed processing 0 files",
    "es": "Se procesaron correctamente 1 archivos; error al procesar 0 archivos",
    "de": "1 Dateien erfolgreich verarbeitet, bei 0 Dateien ist ein Verarbeitungsfehler aufgetreten.",
}
#: Formas en que la etiqueta aparece. ``(I)(NW)`` sobre un archivo y
#: ``(I)(OI)(CI)(NW)`` sobre una carpeta son las del rig real (heredadas); la
#: explícita es la que deja ``icacls /setintegritylevel (OI)(CI)L``; las dos últimas
#: cubren políticas con más de un bit, en grupos separados o con coma.
_FORMAS_ETIQUETA: dict[str, tuple[str, str]] = {
    # nombre: (permisos de la etiqueta, permisos del dueño en la DACL)
    "archivo_heredada": ("(I)(NW)", "(F)"),
    "carpeta_heredada": ("(I)(OI)(CI)(NW)", "(OI)(CI)(F)"),
    "carpeta_explicita": ("(OI)(CI)(NW)", "(OI)(CI)(F)"),
    "politica_en_grupos": ("(NW)(NR)(NX)", "(F)"),
    "politica_con_coma": ("(I)(NW,NR)", "(F)"),
}
_PRINCIPAL_DUENO = "DESKTOP-ABC\\testuser"
_SANGRIA = " " * 35


def _salida_icacls(
    ruta: str,
    *,
    idioma: str = "en",
    etiqueta: tuple[str, str] | None = None,
    permisos_dueno: str = "(F)",
    extra: str = "",
) -> str:
    """Salida de ``icacls <ruta>`` con DACL owner-only y, opcionalmente, la etiqueta.

    *etiqueta* es ``(nivel, permisos)``; *extra* agrega líneas de DACL tal cual.
    """
    lineas = [f"{ruta} {_PRINCIPAL_DUENO}:{permisos_dueno}"]
    if extra:
        lineas.append(extra)
    if etiqueta is not None:
        nivel, permisos = etiqueta
        lineas.append(f"{_SANGRIA}{_NOMBRES_ETIQUETA[(nivel, idioma)]}:{permisos}")
    return "\n".join(lineas) + f"\n\n{_RESUMEN_POR_IDIOMA[idioma]}\n"


#: Grilla completa nivel × idioma × forma. Se ENUMERA, no se muestrea: el test de
#: abajo congela que la grilla cubra el producto entero.
_CASOS_CON_ETIQUETA = [
    pytest.param(nivel, idioma, forma, id=f"{nivel}-{idioma}-{forma}")
    for nivel, idioma, forma in itertools.product(_NIVELES, _IDIOMAS, _FORMAS_ETIQUETA)
]


def test_la_grilla_de_etiquetas_cubre_todos_los_niveles_e_idiomas():
    """Ancla: nadie saca un nivel o un idioma de la grilla sin romper este test."""
    assert set(_NOMBRES_ETIQUETA) == set(itertools.product(_NIVELES, _IDIOMAS))
    assert len(_CASOS_CON_ETIQUETA) == len(_NIVELES) * len(_IDIOMAS) * len(_FORMAS_ETIQUETA)
    assert set(_IDIOMAS) == set(_RESUMEN_POR_IDIOMA)


# --- Familia de parsers: toda función que recibe la salida cruda de icacls -----------


def _parsers_de_salida_icacls() -> set[str]:
    """Detecta por introspección toda función del módulo que parsea ``icacls_output``."""
    return {
        nombre
        for nombre, funcion in inspect.getmembers(fp_mod, inspect.isfunction)
        if funcion.__module__ == fp_mod.__name__ and "icacls_output" in inspect.signature(funcion).parameters
    }


#: Para cada parser, qué tiene que contestar ante una DACL owner-only con etiqueta.
#: Un parser nuevo rompe el ancla hasta que se le escribe su veredicto, y el
#: veredicto lo mete en la grilla de comportamiento.
_VEREDICTO_CON_ETIQUETA: dict[str, Callable[[str, str], bool]] = {
    "_iterar_aces_icacls": lambda salida, _p: (
        [a.es_etiqueta_integridad for a in fp_mod._iterar_aces_icacls(salida)] == [False, True]
    ),
    "_dacl_is_owner_only": lambda salida, _p: fp_mod._dacl_is_owner_only(salida, ["testuser"]) is True,
    "_parse_aces_with_perms": lambda salida, permisos_dueno: (
        fp_mod._parse_aces_with_perms(salida) == [(_PRINCIPAL_DUENO.lower(), permisos_dueno)]
    ),
    "_dacl_owner_has_inherited_full_control": lambda salida, permisos_dueno: (
        fp_mod._dacl_owner_has_inherited_full_control(
            salida, [_PRINCIPAL_DUENO], require_inheritance="(OI)" in permisos_dueno
        )
        is True
    ),
    "_salida_declara_etiqueta_integridad": lambda salida, _p: (
        fp_mod._salida_declara_etiqueta_integridad(salida) is True
    ),
    # Guarda de legibilidad (U+FFFD en un principal): con una etiqueta localizada
    # pero legible NO lanza; si lanzara, bloquearía toda DACL con etiqueta.
    "_exigir_aces_legibles": lambda salida, _p: fp_mod._exigir_aces_legibles(Path("C:/rig/.sky_claw"), salida) is None,
    # Principal completo de la línea de la ruta: con etiqueta sigue siendo el dueño.
    "_principal_de_la_linea_de_ruta": lambda salida, _p: (
        fp_mod._principal_de_la_linea_de_ruta(Path("C:/rig/.sky_claw"), salida) == _PRINCIPAL_DUENO
    ),
    # Sacar la ruta no pierde ni inventa ACE: las mismas dos, dueño y etiqueta.
    "_sin_la_ruta": lambda salida, _p: (
        list(fp_mod._iterar_aces_icacls(fp_mod._sin_la_ruta(Path("C:/rig/.sky_claw"), salida)))
        == list(fp_mod._iterar_aces_icacls(salida))
    ),
}


def test_la_familia_de_parsers_de_icacls_esta_congelada():
    """Ancla enumerante: todo parser de la salida de icacls tiene veredicto con etiqueta.

    El defecto del rig estaba en DOS parsers gemelos (``_dacl_is_owner_only`` y
    ``_parse_aces_with_perms``); un tercero que aparezca sin tratar la etiqueta
    reintroduce el borrado. Se detecta por la firma, no por una lista a mano.
    """
    assert (
        _parsers_de_salida_icacls()
        == set(_VEREDICTO_CON_ETIQUETA)
        == {
            "_iterar_aces_icacls",
            "_dacl_is_owner_only",
            "_parse_aces_with_perms",
            "_dacl_owner_has_inherited_full_control",
            "_salida_declara_etiqueta_integridad",
            "_exigir_aces_legibles",
            "_principal_de_la_linea_de_ruta",
            "_sin_la_ruta",
        }
    )


@pytest.mark.parametrize("parser", sorted(_VEREDICTO_CON_ETIQUETA))
@pytest.mark.parametrize(("nivel", "idioma", "forma"), _CASOS_CON_ETIQUETA)
def test_cada_parser_separa_la_etiqueta_en_todo_nivel_e_idioma(parser, nivel, idioma, forma):
    """La etiqueta (Low, Medium o High; inglés o localizada) no es otro principal."""
    permisos_etiqueta, permisos_dueno = _FORMAS_ETIQUETA[forma]
    salida = _salida_icacls(
        "C:\\rig\\.sky_claw",
        idioma=idioma,
        etiqueta=(nivel, permisos_etiqueta),
        permisos_dueno=permisos_dueno,
    )
    assert _VEREDICTO_CON_ETIQUETA[parser](salida, permisos_dueno), salida


@pytest.mark.parametrize("idioma", _IDIOMAS)
def test_sin_etiqueta_nada_cambia(idioma):
    """Caso sin etiqueta: DACL owner-only aceptada y ninguna etiqueta declarada."""
    salida = _salida_icacls("C:\\home\\.sky_claw", idioma=idioma, permisos_dueno="(OI)(CI)(F)")
    assert fp_mod._dacl_is_owner_only(salida, ["testuser"]) is True
    assert fp_mod._dacl_owner_has_inherited_full_control(salida, [_PRINCIPAL_DUENO], require_inheritance=True)
    assert fp_mod._parse_aces_with_perms(salida) == [(_PRINCIPAL_DUENO.lower(), "(OI)(CI)(F)")]
    assert fp_mod._salida_declara_etiqueta_integridad(salida) is False


@pytest.mark.parametrize("idioma", _IDIOMAS)
@pytest.mark.parametrize("fuga", ["Everyone:(R)", "BUILTIN\\Usuarios:(I)(RX)", "EVIL\\testuser:(F)"])
def test_separar_la_etiqueta_no_esconde_una_fuga_real(idioma, fuga):
    """Etiqueta Low + una ACE ajena: la DACL sigue rechazada (y el artefacto se destruye)."""
    salida = _salida_icacls(
        "C:\\rig\\secreto.bin",
        idioma=idioma,
        etiqueta=("Low", "(I)(NW)"),
        extra=f"{_SANGRIA}{fuga}",
    )
    assert fp_mod._dacl_is_owner_only(salida, ["testuser"]) is False
    assert fp_mod._dacl_owner_has_inherited_full_control(salida, [_PRINCIPAL_DUENO], require_inheritance=False) is False


def test_la_etiqueta_se_reconoce_por_estructura_y_no_por_el_texto():
    """El nombre de la etiqueta con derechos de DACL es un principal ajeno; los tokens mandan.

    Un principal que se LLAME como la etiqueta pero tenga derechos de DACL ``(F)`` no
    puede colarse como etiqueta. Y una etiqueta con un nombre que el código no conoce
    (otro idioma) se reconoce igual por sus tokens ``NW``/``NR``/``NX``.
    """
    disfrazada = _salida_icacls("C:\\x", extra=f"{_SANGRIA}Mandatory Label\\Low Mandatory Level:(F)")
    assert fp_mod._salida_declara_etiqueta_integridad(disfrazada) is False
    assert fp_mod._dacl_is_owner_only(disfrazada, ["testuser"]) is False

    desconocida = _salida_icacls("C:\\x", extra=f"{_SANGRIA}Etichetta obbligatoria\\Livello basso:(I)(NW)")
    assert fp_mod._salida_declara_etiqueta_integridad(desconocida) is True
    assert fp_mod._dacl_is_owner_only(desconocida, ["testuser"]) is True

    # Mezclar un derecho de DACL con un token de política no es una etiqueta.
    mixta = _salida_icacls("C:\\x", extra=f"{_SANGRIA}Otro\\Principal:(NW)(F)")
    assert fp_mod._salida_declara_etiqueta_integridad(mixta) is False
    assert fp_mod._dacl_is_owner_only(mixta, ["testuser"]) is False


# --- Clasificación de MicEvaluationStatus: toda la enum, sin huecos -----------------


def test_todo_estado_mic_esta_clasificado_como_aceptado_o_rechazado():
    """Ancla: un estado nuevo en ``MicEvaluationStatus`` rompe el test hasta clasificarlo."""
    aceptados = fp_mod._ESTADOS_MIC_ACEPTADOS
    rechazados = fp_mod._ESTADOS_MIC_RECHAZADOS
    assert not (aceptados & rechazados)
    assert aceptados | rechazados == {estado.value for estado in MicEvaluationStatus}
    # Sin etiqueta, Medium o High (aunque High+NR/NX sea "incompatible" para ejecutar MO2,
    # para un secreto owner-only es MÁS estricto que Medium: no es una fuga).
    assert aceptados == {"UNLABELED_DEFAULT_MEDIUM", "VERIFIED_COMPATIBLE", "INCOMPATIBLE_POLICY"}
    assert rechazados == {"INCOMPATIBLE_LOW", "INDETERMINATE", "MISSING", "NOT_APPLICABLE_NON_WINDOWS"}


# --- Familia de verificadores: toda función que corre ``icacls <ruta>`` -------------


def _verificadores_que_leen_la_dacl() -> dict[str, ast.FunctionDef]:
    """Funciones del módulo que llaman ``subprocess.run(["icacls", <ruta>], ...)`` (2 elementos)."""
    arbol = ast.parse(textwrap.dedent(inspect.getsource(fp_mod)))
    encontrados: dict[str, ast.FunctionDef] = {}
    for funcion in ast.walk(arbol):
        if not isinstance(funcion, ast.FunctionDef):
            continue
        for nodo in ast.walk(funcion):
            if (
                isinstance(nodo, ast.Call)
                and isinstance(nodo.func, ast.Attribute)
                and nodo.func.attr == "run"
                and nodo.args
                and isinstance(nodo.args[0], ast.List)
                and len(nodo.args[0].elts) == 2
                and isinstance(nodo.args[0].elts[0], ast.Constant)
                and nodo.args[0].elts[0].value == "icacls"
            ):
                encontrados[funcion.name] = funcion
    return encontrados


def test_todo_verificador_de_la_dacl_evalua_la_etiqueta():
    """Ancla enumerante (hermanos): las DOS superficies que aceptan una DACL —la
    verificación normal y la del camino degradado— evalúan la etiqueta aparte.

    Si la etiqueta se evaluara solo en una, la otra volvería a aceptar Low (o a
    destruir el artefacto devolviendo ``False``).
    """
    verificadores = _verificadores_que_leen_la_dacl()
    assert set(verificadores) == {"_verify_dacl", "_effective_dacl_grants_inherited_owner_only"}
    for nombre, funcion in verificadores.items():
        llamadas = {
            nodo.func.id for nodo in ast.walk(funcion) if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name)
        }
        assert "_exigir_etiqueta_integridad_segura" in llamadas, nombre
        # Hermano: la que comparara la salida cruda volvería a partir las cuentas con espacios.
        assert "_sin_la_ruta" in llamadas, nombre


# --- Comportamiento end-to-end por cada salida de éxito de _restrict_windows -------

_SID = "S-1-5-21-1-2-3-1001"

#: Las tres salidas de éxito de ``_restrict_windows``: grant por nombre + verify,
#: grant por SID + verify, y grant por SID con exit != 0 + verificador degradado.
_SALIDAS_DE_EXITO = ("usuario", "sid", "sid_degradado")


def _fake_run_para(salida_de_exito: str, salida_verify: str) -> Callable[..., MagicMock]:
    """``subprocess.run`` simulado que fuerza *salida_de_exito* y devuelve *salida_verify*."""

    def fake_run(cmd, **kwargs):
        if "powershell" in cmd[0].lower():
            m = MagicMock()
            m.stdout = f"{_SID}\n" if "User.Value" in " ".join(cmd) else f"{_PRINCIPAL_DUENO}\n"
            return m
        if cmd[0] == "whoami":
            m = MagicMock(returncode=0)
            m.stdout = ""
            return m
        if "/grant:r" in cmd:
            por_sid = cmd[cmd.index("/grant:r") + 1].startswith("*")
            if salida_de_exito == "usuario" or (por_sid and salida_de_exito == "sid"):
                return _completed()
            raise subprocess.CalledProcessError(1332, "icacls")
        if cmd[0] == "icacls":
            return _completed(stdout=salida_verify)
        raise AssertionError(f"llamada inesperada: {cmd}")

    return fake_run


#: ``SYSTEM_MANDATORY_LABEL_NO_WRITE_UP``: la política que impide escribir a un proceso de
#: integridad menor. Es la que trae toda etiqueta que fija ``icacls /setintegritylevel``.
_NW = 0x1


def _resultado_mic(estado: MicEvaluationStatus, mascara: int | None = _NW) -> MicEvaluationResult:
    return MicEvaluationResult(
        status=estado, effective_rid=None, validated_on_windows=True, detail=f"simulado {estado}", mask=mascara
    )


def _preparar_objetivo(tmp_path: Path, tipo: str) -> tuple[Path, Path, str]:
    """Crea ``<tmp>/rig/.sky_claw`` (carpeta) o ``<tmp>/rig/.sky_claw/clave.bin`` (archivo)."""
    rig = tmp_path / "rig"
    carpeta = rig / ".sky_claw"
    carpeta.mkdir(parents=True)
    (carpeta / "vault_salt.bin").write_bytes(b"sal")
    if tipo == "carpeta":
        return rig, carpeta, "(OI)(CI)(F)"
    archivo = carpeta / "clave.bin"
    archivo.write_bytes(b"secreto")
    return rig, archivo, "(F)"


@pytest.mark.parametrize("tipo", ["archivo", "carpeta"])
@pytest.mark.parametrize("estado", list(MicEvaluationStatus), ids=lambda e: e.value)
@pytest.mark.parametrize("salida_de_exito", _SALIDAS_DE_EXITO)
def test_etiqueta_evaluada_aparte_en_toda_salida_de_exito(tmp_path, force_windows, salida_de_exito, estado, tipo):
    """Toda salida de éxito × todo estado MIC × archivo/carpeta.

    Aceptado → no se lanza nada. Rechazado → ``EtiquetaIntegridadInseguraError`` y el
    artefacto (y lo que hay dentro de la carpeta) queda intacto: nunca se destruye.
    """
    rig, objetivo, permisos_dueno = _preparar_objetivo(tmp_path, tipo)
    salida = _salida_icacls(
        str(objetivo),
        etiqueta=("Low", "(I)(OI)(CI)(NW)" if tipo == "carpeta" else "(I)(NW)"),
        permisos_dueno=permisos_dueno,
    )
    contenido = {p: p.read_bytes() for p in rig.rglob("*") if p.is_file()}

    def evaluar(ruta):
        # Solo el árbol del rig tiene la etiqueta simulada; sus ancestros no.
        dentro = Path(ruta) == rig or rig in Path(ruta).parents
        return _resultado_mic(estado if dentro else MicEvaluationStatus.UNLABELED_DEFAULT_MEDIUM)

    with (
        patch("getpass.getuser", return_value="testuser"),
        patch("subprocess.run", side_effect=_fake_run_para(salida_de_exito, salida)),
        patch("sky_claw.local.frozen_runtime.clones.evaluar_etiqueta_mic_archivo", side_effect=evaluar),
        patch("sky_claw.local.frozen_runtime.clones.evaluar_herencia_mic_hijos_directos", side_effect=evaluar),
    ):
        if estado.value in fp_mod._ESTADOS_MIC_ACEPTADOS:
            restrict_to_owner(objetivo)
        else:
            with pytest.raises(EtiquetaIntegridadInseguraError) as info:
                restrict_to_owner(objetivo)
            assert isinstance(info.value, PermissionError)
            mensaje = str(info.value)
            assert "destroyed" not in mensaje
            assert "No se borró nada" in mensaje
            assert info.value.estado == estado.value
            if estado is MicEvaluationStatus.INCOMPATIBLE_LOW:
                # La acción concreta apunta a la raíz del árbol etiquetado, no al hijo.
                assert info.value.raiz_etiquetada == rig
                assert f'icacls "{rig}" /setintegritylevel (OI)(CI)M' in mensaje
                # El detalle de ``clones`` (habla de ejecutables/USVFS) no va al usuario.
                assert info.value.detalle not in mensaje

    assert {p: p.read_bytes() for p in rig.rglob("*") if p.is_file()} == contenido


@pytest.mark.parametrize("salida_de_exito", _SALIDAS_DE_EXITO)
def test_sin_etiqueta_no_se_consulta_la_sacl(tmp_path, force_windows, salida_de_exito):
    """Sin línea de etiqueta no se carga ni se llama al lector Win32 (comportamiento previo)."""
    _rig, objetivo, permisos_dueno = _preparar_objetivo(tmp_path, "archivo")
    salida = _salida_icacls(str(objetivo), permisos_dueno=permisos_dueno)
    with (
        patch("getpass.getuser", return_value="testuser"),
        patch("subprocess.run", side_effect=_fake_run_para(salida_de_exito, salida)),
        patch("sky_claw.local.frozen_runtime.clones.evaluar_etiqueta_mic_archivo") as lector,
    ):
        restrict_to_owner(objetivo)
    lector.assert_not_called()


def test_carpeta_con_etiqueta_low_solo_heredable_se_rechaza(tmp_path, force_windows):
    """Carpeta Medium cuya etiqueta heredable es Low: lo que se cree adentro sería Low."""
    _rig, objetivo, permisos_dueno = _preparar_objetivo(tmp_path, "carpeta")
    salida = _salida_icacls(str(objetivo), etiqueta=("Low", "(OI)(CI)(IO)(NW)"), permisos_dueno=permisos_dueno)
    with (
        patch("getpass.getuser", return_value="testuser"),
        patch("subprocess.run", side_effect=_fake_run_para("usuario", salida)),
        patch(
            "sky_claw.local.frozen_runtime.clones.evaluar_etiqueta_mic_archivo",
            return_value=_resultado_mic(MicEvaluationStatus.UNLABELED_DEFAULT_MEDIUM),
        ),
        patch(
            "sky_claw.local.frozen_runtime.clones.evaluar_herencia_mic_hijos_directos",
            return_value=_resultado_mic(MicEvaluationStatus.INCOMPATIBLE_LOW),
        ),
        pytest.raises(EtiquetaIntegridadInseguraError, match="setintegritylevel"),
    ):
        restrict_to_owner(objetivo)
    assert objetivo.is_dir()


def test_si_el_lector_mic_no_carga_falla_cerrado_sin_borrar(tmp_path, force_windows):
    """Si el lector Win32 no se puede importar, no se acepta la etiqueta ni se borra nada."""
    _rig, objetivo, permisos_dueno = _preparar_objetivo(tmp_path, "archivo")
    salida = _salida_icacls(str(objetivo), etiqueta=("Low", "(I)(NW)"), permisos_dueno=permisos_dueno)
    with (
        patch("getpass.getuser", return_value="testuser"),
        patch("subprocess.run", side_effect=_fake_run_para("usuario", salida)),
        patch.dict(sys.modules, {"sky_claw.local.frozen_runtime.clones": None}),
        pytest.raises(EtiquetaIntegridadInseguraError) as info,
    ):
        restrict_to_owner(objetivo)
    assert info.value.estado == "INDETERMINATE"
    assert objetivo.read_bytes() == b"secreto"


#: Estados aceptados que provienen de una etiqueta EXPLÍCITA (traen la máscara de la ACE).
_ESTADOS_CON_ETIQUETA_EXPLICITA = (MicEvaluationStatus.VERIFIED_COMPATIBLE, MicEvaluationStatus.INCOMPATIBLE_POLICY)


@pytest.mark.parametrize("lector", ["propia", "heredable"])
@pytest.mark.parametrize("estado", _ESTADOS_CON_ETIQUETA_EXPLICITA, ids=lambda e: e.value)
@pytest.mark.parametrize("mascara", [0x0, 0x2, 0x4, 0x6, None], ids=lambda m: f"mask={m}")
def test_etiqueta_explicita_sin_no_write_up_se_rechaza_sin_borrar(tmp_path, force_windows, lector, estado, mascara):
    """Una etiqueta explícita sin NO_WRITE_UP deja escribir a un proceso Low del mismo usuario.

    Con la DACL owner-only, el único freno a un proceso Low es NO_WRITE_UP: sin él (High
    con solo NR/NX, o cualquier nivel con máscara 0) el secreto queda MÁS expuesto que sin
    etiqueta (Medium implícito ya trae NO_WRITE_UP). Máscara desconocida (``None``) falla
    cerrado. Vale para la etiqueta propia y para la heredable de una carpeta.
    """
    _rig, objetivo, permisos_dueno = _preparar_objetivo(tmp_path, "carpeta")
    salida = _salida_icacls(str(objetivo), etiqueta=("High", "(OI)(CI)(NR)"), permisos_dueno=permisos_dueno)
    sin_nw = _resultado_mic(estado, mascara)
    medium = _resultado_mic(MicEvaluationStatus.UNLABELED_DEFAULT_MEDIUM, None)
    with (
        patch("getpass.getuser", return_value="testuser"),
        patch("subprocess.run", side_effect=_fake_run_para("usuario", salida)),
        patch(
            "sky_claw.local.frozen_runtime.clones.evaluar_etiqueta_mic_archivo",
            return_value=sin_nw if lector == "propia" else medium,
        ),
        patch(
            "sky_claw.local.frozen_runtime.clones.evaluar_herencia_mic_hijos_directos",
            return_value=sin_nw if lector == "heredable" else medium,
        ),
        pytest.raises(EtiquetaIntegridadInseguraError) as info,
    ):
        restrict_to_owner(objetivo)
    assert "NO_WRITE_UP" in info.value.detalle
    assert (objetivo / "vault_salt.bin").read_bytes() == b"sal"


@pytest.mark.parametrize("estado", _ESTADOS_CON_ETIQUETA_EXPLICITA, ids=lambda e: e.value)
@pytest.mark.parametrize("mascara", [0x1, 0x3, 0x5, 0x7], ids=lambda m: f"mask={m}")
def test_etiqueta_explicita_con_no_write_up_se_acepta(tmp_path, force_windows, estado, mascara):
    """Con NO_WRITE_UP la etiqueta explícita es al menos tan estricta como Medium implícito."""
    _rig, objetivo, permisos_dueno = _preparar_objetivo(tmp_path, "archivo")
    salida = _salida_icacls(str(objetivo), etiqueta=("High", "(NW)"), permisos_dueno=permisos_dueno)
    with (
        patch("getpass.getuser", return_value="testuser"),
        patch("subprocess.run", side_effect=_fake_run_para("usuario", salida)),
        patch(
            "sky_claw.local.frozen_runtime.clones.evaluar_etiqueta_mic_archivo",
            return_value=_resultado_mic(estado, mascara),
        ),
    ):
        restrict_to_owner(objetivo)


def test_si_no_se_sabe_si_es_carpeta_falla_cerrado_sin_borrar(tmp_path):
    """Sin saber si es carpeta no se puede evaluar la etiqueta heredable: se rechaza, no se asume archivo."""
    _rig, objetivo, _permisos = _preparar_objetivo(tmp_path, "carpeta")
    with (
        patch.object(Path, "is_dir", side_effect=OSError("bloqueado por el antivirus")),
        patch(
            "sky_claw.local.frozen_runtime.clones.evaluar_etiqueta_mic_archivo",
            return_value=_resultado_mic(MicEvaluationStatus.UNLABELED_DEFAULT_MEDIUM, None),
        ),
        pytest.raises(EtiquetaIntegridadInseguraError) as info,
    ):
        fp_mod._exigir_etiqueta_integridad_segura(objetivo)
    assert info.value.estado == "INDETERMINATE"
    assert (objetivo / "vault_salt.bin").read_bytes() == b"sal"


# ---------------------------------------------------------------------------
# Real-icacls integration test — only runs on Windows hosts
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="icacls is Windows-only")
class TestRealIcacls:
    """End-to-end with a real icacls invocation. Smoke test for the
    locale-tolerant parser + the live DACL state on the developer's box.

    These tests skip themselves if the host's icacls cannot apply an
    owner-only DACL to a tmp_path target — observed on some domain-joined
    or restricted Windows hosts where both the username-based grant and
    the SID-based fallback return exit 1332. That environmental failure
    is not a regression of M-03; the mocked tests above already cover
    every fail-closed path.
    """

    def test_real_dacl_validation_passes_with_owner_only(self, tmp_path):
        target = tmp_path / "real_secret.bin"
        target.write_bytes(b"x" * 32)
        try:
            restrict_to_owner(target)
        except PermissionError as exc:
            pytest.skip(f"icacls cannot harden tmp_path on this host: {exc}")
        assert target.exists()
        assert target.read_bytes() == b"x" * 32

    async def test_real_async_dacl_validation_passes(self, tmp_path):
        target = tmp_path / "real_async_secret.bin"
        target.write_bytes(b"y" * 32)
        try:
            await restrict_to_owner_async(target)
        except PermissionError as exc:
            pytest.skip(f"icacls cannot harden tmp_path on this host: {exc}")
        assert target.exists()


def _fijar_etiqueta_o_saltear(carpeta: Path, nivel: str) -> None:
    """Reproduce el rig: etiqueta heredable ``(OI)(CI)<nivel>`` sobre *carpeta*.

    Fijar la etiqueta exige WRITE_OWNER; si el ACL heredado solo da Modify (p. ej.
    una unidad de datos), el dueño se concede Full Control primero (tiene WRITE_DAC
    implícito sobre lo que creó). Si el host igual no lo permite, se saltea.
    """
    sid = fp_mod._get_current_user_sid()
    if sid is None:
        pytest.skip("no se pudo resolver el SID del usuario actual")
    pasos = (
        ["icacls", str(carpeta), "/grant", f"*{sid}:(OI)(CI)(F)"],
        ["icacls", str(carpeta), "/setintegritylevel", f"(OI)(CI){nivel}"],
    )
    for paso in pasos:
        res = subprocess.run(paso, capture_output=True, text=True, timeout=30, check=False)
        if res.returncode != 0:
            pytest.skip(f"el host no permite {' '.join(paso[2:])}: {res.stdout.strip()} {res.stderr.strip()}")


@pytest.mark.skipif(sys.platform != "win32", reason="etiquetas MIC e icacls solo existen en Windows")
class TestRealEtiquetaIntegridad:
    """El síntoma real del rig 2026-12-07, con icacls y la SACL de verdad."""

    def test_archivo_bajo_arbol_low_no_se_destruye_y_explica_la_salida(self, tmp_path):
        rig = tmp_path / "rig"
        rig.mkdir()
        _fijar_etiqueta_o_saltear(rig, "L")
        archivo = rig / "clave.bin"
        archivo.write_bytes(b"z" * 32)

        with pytest.raises(EtiquetaIntegridadInseguraError) as info:
            restrict_to_owner(archivo)

        assert archivo.read_bytes() == b"z" * 32, "la etiqueta Low no puede destruir el secreto"
        assert info.value.estado == "INCOMPATIBLE_LOW"
        assert info.value.raiz_etiquetada == rig
        assert f'icacls "{rig}" /setintegritylevel (OI)(CI)M' in str(info.value)

    def test_carpeta_bajo_arbol_low_se_preserva(self, tmp_path):
        rig = tmp_path / "rig"
        carpeta = rig / ".sky_claw"
        carpeta.mkdir(parents=True)
        _fijar_etiqueta_o_saltear(rig, "L")
        (carpeta / "vault_salt.bin").write_bytes(b"s" * 32)

        with pytest.raises(EtiquetaIntegridadInseguraError):
            restrict_to_owner(carpeta)

        assert (carpeta / "vault_salt.bin").read_bytes() == b"s" * 32

    def test_etiqueta_medium_explicita_se_acepta(self, tmp_path):
        """Tras la acción sugerida (``/setintegritylevel (OI)(CI)M``) el endurecimiento pasa."""
        rig = tmp_path / "rig"
        rig.mkdir()
        _fijar_etiqueta_o_saltear(rig, "M")
        archivo = rig / "clave.bin"
        archivo.write_bytes(b"m" * 32)

        restrict_to_owner(archivo)
        restrict_to_owner(rig)

        assert archivo.read_bytes() == b"m" * 32


@pytest.mark.parametrize(
    ("ace_flags", "espera_rechazo"),
    [
        (0x01 | 0x04 | 0x08, True),  # (OI)(NP)(IO): los archivos hijos heredan Low
        (0x02 | 0x08, True),  # (CI)(IO): las carpetas hijas heredan Low
        (0x01 | 0x02, True),  # (OI)(CI)
        (0x00, False),  # Low solo efectiva sobre la carpeta: no se hereda
    ],
    ids=["OI-NP-IO", "CI-IO", "OI-CI", "sin-herencia"],
)
def test_herencia_a_hijos_inmediatos_cuenta_aunque_tenga_np(tmp_path, monkeypatch, ace_flags, espera_rechazo):
    """``NP`` solo corta después del primer nivel: los hijos inmediatos heredan igual."""
    # Arrange
    from sky_claw.local.frozen_runtime import clones as clones_mod

    monkeypatch.setattr(
        clones_mod,
        "_leer_aces_etiqueta_mic",
        lambda _p: (
            clones_mod._EstadoLecturaMic.OK,
            (clones_mod._MicAceObservada(rid=0x1000, ace_flags=ace_flags, mask=0x1),),
            "",
        ),
    )

    # Act
    res = clones_mod.evaluar_herencia_mic_hijos_directos(tmp_path)

    # Assert
    if espera_rechazo:
        assert res.status is MicEvaluationStatus.INCOMPATIBLE_LOW
    else:
        assert res.status is MicEvaluationStatus.UNLABELED_DEFAULT_MEDIUM


# --- Principal completo: la línea de la ruta trae ``<ruta> <cuenta>`` sin separador ------------------------------------

#: Rutas y cuentas reales de Windows que un corte por espacios o por paréntesis parte mal.
_CARPETAS_CONFLICTIVAS = ("simple", "Mis datos", "Program Files (x86)", "copia (1) final")
_CUENTAS_CONFLICTIVAS = ("alice", "Juan Perez", "Ana (trabajo)", "Ana (trabajo) Diaz")


def _restringir_simulado(archivo: Path, *, cuenta: str, ace: str, salida_de_exito: str) -> None:
    """Corre ``_restrict_windows`` real con la cuenta *cuenta* y un ``icacls <ruta>`` que muestra *ace*."""
    base = _fake_run_para(salida_de_exito, f"{archivo} {ace}\n\nSe procesaron 1 archivos\n")

    def fake_run(cmd, **kwargs):
        resultado = base(cmd, **kwargs)
        if "powershell" in cmd[0].lower() and "User.Value" not in " ".join(cmd):
            resultado.stdout = f"PC\\{cuenta}\n"
        return resultado

    with (
        patch.object(fp_mod.getpass, "getuser", return_value=cuenta),
        patch.object(fp_mod.subprocess, "run", side_effect=fake_run),
    ):
        fp_mod._restrict_windows(archivo)


def _archivo_protegido(tmp_path: Path, carpeta: str) -> Path:
    archivo = tmp_path / carpeta / "vault_salt.bin"
    archivo.parent.mkdir()
    archivo.write_bytes(b"sal")
    return archivo


@pytest.mark.parametrize("salida_de_exito", _SALIDAS_DE_EXITO)
@pytest.mark.parametrize("carpeta", _CARPETAS_CONFLICTIVAS)
@pytest.mark.parametrize("cuenta", _CUENTAS_CONFLICTIVAS)
def test_el_dueno_se_reconoce_entero_y_su_secreto_no_se_destruye(tmp_path, cuenta, carpeta, salida_de_exito):
    archivo = _archivo_protegido(tmp_path, carpeta)

    _restringir_simulado(archivo, cuenta=cuenta, ace=f"PC\\{cuenta}:(F)", salida_de_exito=salida_de_exito)

    assert archivo.read_bytes() == b"sal"


@pytest.mark.parametrize("salida_de_exito", _SALIDAS_DE_EXITO)
@pytest.mark.parametrize("carpeta", _CARPETAS_CONFLICTIVAS)
@pytest.mark.parametrize("ajena", ["OTRO\\Juan alice", "OTRO\\Ana (trabajo) alice"])
def test_una_cuenta_ajena_que_termina_como_el_dueno_se_rechaza(tmp_path, ajena, carpeta, salida_de_exito):
    """Quedarse con la última palabra convertía ``OTRO\\Juan alice`` en ``alice``: un secreto legible por otro pasaba."""
    archivo = _archivo_protegido(tmp_path, carpeta)

    with pytest.raises(PermissionError):
        _restringir_simulado(archivo, cuenta="alice", ace=f"{ajena}:(F)", salida_de_exito=salida_de_exito)

    assert not archivo.exists()


@pytest.mark.parametrize("salida_de_exito", _SALIDAS_DE_EXITO)
@pytest.mark.parametrize("ajena", ["OTRO\\Ana (trabajo)", "OTRO\\(x)", "OTRO\\Ana (trabajo) alice"])
def test_una_cuenta_ajena_con_parentesis_no_se_saltea(tmp_path, ajena, salida_de_exito):
    """Con el dueño ya reconocido, una segunda ACE cuyo nombre termina en ``)`` se ignoraba en silencio."""
    archivo = _archivo_protegido(tmp_path, "simple")
    ace = f"PC\\alice:(F)\n{' ' * len(str(archivo))} {ajena}:(R)"

    with pytest.raises(PermissionError):
        _restringir_simulado(archivo, cuenta="alice", ace=ace, salida_de_exito=salida_de_exito)

    assert not archivo.exists()
