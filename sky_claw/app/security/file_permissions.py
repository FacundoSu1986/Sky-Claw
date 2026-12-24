"""Cross-platform file permission enforcement.

On Windows, uses icacls to restrict file access to the current user
AND post-validates the effective DACL.  On POSIX, uses os.chmod with
restrictive permissions.

**Windows** is fail-closed: if the DACL cannot be verified as owner-only
after hardening, the file artifact is destroyed (unlinked) and a
``PermissionError`` is raised.  Directories are never recursively deleted —
callers handle higher-level cleanup.

**POSIX** raises ``PermissionError`` on ``os.chmod`` failure but does *not*
unlink the file — the chmod failure itself indicates a permission problem on
the filesystem, not a leaked secret.

**Etiqueta de integridad (MIC)** — ``icacls <ruta>`` también imprime la etiqueta
obligatoria del objeto (``Mandatory Label\\Low Mandatory Level:(I)(NW)``). No es
una ACE de otro principal: vive en la SACL, ``/inheritance:r`` no la quita, y su
nombre se traduce según el idioma de Windows. Se reconoce por sus tokens de
política (``NW``/``NR``/``NX``) y se evalúa aparte leyendo la SACL por Win32: sin
etiqueta, Medium o High se acepta; Low (u otra no verificable) lanza
:class:`EtiquetaIntegridadInseguraError` **sin destruir nada**.
"""

from __future__ import annotations

import asyncio
import getpass
import locale
import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path as _Path
from typing import TYPE_CHECKING

from sky_claw.sin_consola import creationflags_sin_consola

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from sky_claw.local.frozen_runtime.clones import MicEvaluationResult

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"
# Mismo umbral que frozen_runtime.clones._WIN32_LONG_PATH_THRESHOLD (248 UTF-16).
_WIN32_LONG_PATH_THRESHOLD = 248


def _longitud_utf16(texto: str) -> int:
    """Devuelve el número de unidades de código UTF-16 (límite real de MAX_PATH en Win32)."""
    return len(texto.encode("utf-16-le", "surrogatepass")) // 2


def _ruta_icacls(path: Path) -> str:
    """Normaliza rutas largas (>= 248 UTF-16) con ``\\\\?\\`` para ``icacls`` y Win32.

    Las rutas cortas se devuelven sin prefijo para no alterar compatibilidad ni
    los mensajes de diagnóstico. Si la ruta ya trae ``\\\\?\\``, se preserva tal cual.
    """
    cruda = os.fspath(path)
    if cruda.startswith("\\\\?\\"):
        return cruda
    absoluta = os.path.normpath(os.path.abspath(cruda))
    if absoluta.startswith("\\\\?\\") or _longitud_utf16(absoluta) < _WIN32_LONG_PATH_THRESHOLD:
        return cruda
    if absoluta.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absoluta[2:]
    return "\\\\?\\" + absoluta


def _ruta_fs(path: Path) -> Path:
    """Devuelve un ``Path`` apto para E/S en rutas largas en Windows (con ``\\\\?\\`` si aplica)."""
    if not _IS_WINDOWS:
        return path
    normalizada = _ruta_icacls(path)
    return path if normalizada == os.fspath(path) else _Path(normalizada)


def _ejecutable_powershell() -> str | None:
    """Resuelve ``powershell.exe`` aun cuando ``PATH`` omite ``System32\\WindowsPowerShell\\v1.0``."""
    if not _IS_WINDOWS:
        return None
    if shutil.which("powershell") is not None:
        return None
    sys_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if not sys_root:
        return None
    candidato = _Path(sys_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidato) if candidato.is_file() else None


class EtiquetaIntegridadInseguraError(PermissionError):
    """La DACL quedó owner-only, pero la etiqueta de integridad (MIC) no es segura.

    No es una fuga hacia otro principal: con una etiqueta Low cualquier proceso de
    integridad baja del MISMO usuario (un navegador en sandbox, por ejemplo) puede
    escribir el artefacto. Nunca se destruye el artefacto por esto: borrarlo no
    arregla la etiqueta de la carpeta de la que se hereda y sí pierde el secreto
    (la sal del vault, la clave HMAC de la whitelist…). Subclase de
    ``PermissionError`` para que todo caller siga fallando cerrado.
    """

    def __init__(
        self,
        ruta: Path,
        *,
        estado: str,
        detalle: str,
        raiz_etiquetada: Path | None = None,
    ) -> None:
        self.ruta = ruta
        self.estado = estado
        self.detalle = detalle
        self.raiz_etiquetada = raiz_etiquetada
        super().__init__(self._componer_mensaje())

    def _componer_mensaje(self) -> str:
        if self.estado == "INCOMPATIBLE_LOW":
            # Sin ``detalle``: el de ``clones`` habla de ejecutables, USVFS y Clones, y
            # confundiría sobre un secreto. Queda en el log y en el atributo.
            raiz = self.raiz_etiquetada or self.ruta
            return (
                f"'{self.ruta}' quedó con permisos solo para tu usuario, pero Windows le aplica una "
                f"etiqueta de integridad Low (la carpeta más alta del árbol con esa etiqueta es "
                f"'{raiz}'): con ella cualquier proceso de integridad baja de tu usuario puede "
                "modificarlo. No se borró nada. Para seguir: mové HOME o la instancia de MO2 fuera de "
                f"'{raiz}', o subí su etiqueta a Medium con: "
                f'icacls "{raiz}" /setintegritylevel (OI)(CI)M'
            )
        return (
            f"'{self.ruta}' quedó con permisos solo para tu usuario, pero no se pudo confirmar que su "
            f"etiqueta de integridad de Windows sea segura ({self.estado}: {self.detalle}). No se borró "
            f'nada. Revisala con: icacls "{self.ruta}". Si muestra un nivel Low o varias etiquetas, '
            "mové HOME o la instancia de MO2 fuera de ese árbol, o fijá Medium en la carpeta raíz "
            'del árbol con: icacls "<carpeta raíz>" /setintegritylevel (OI)(CI)M.'
        )


# Decodificación de TODA salida de consola de este módulo (whoami, powershell,
# icacls). ``text=True`` a secas usa la codificación "preferida", que con
# ``PYTHONUTF8=1`` pasa a ser UTF-8 estricto: en Windows en español (cp850) un
# byte como ``0xE0`` mata el hilo lector de ``subprocess`` y deja ``stdout`` en
# ``None``. ``locale.getencoding()`` es la página ANSI del sistema SIN importar el
# modo UTF-8: es la misma que ``text=True`` usaba fuera de ese modo, así que la
# lectura queda IGUAL que antes. Ojo: estas herramientas probablemente escriben en
# la página OEM (cp850), no en la ANSI (cp1252); un nombre no ASCII se lee con
# mojibake igual que antes (NO_VERIFICADO en Windows real). ``errors="replace"``
# garantiza que ningún byte deje ``stdout`` en ``None``; a cambio, un byte sin
# carácter ANSI (cp850 ü/ì/Å/É/Ø) se vuelve U+FFFD, y dos nombres distintos
# podrían colisionar. Por eso un identificador con U+FFFD nunca se compara:
# :func:`_exigir_aces_legibles` lanza sin destruir. El mojibake sin U+FFFD también
# colisiona al pasar a minúsculas (cp850 ``JÜ``/``Jè`` → ``jš``), así que el
# verificador degradado, que compara consola contra consola, exige ASCII. Ancla:
# ``tests/test_file_permissions_decodificacion_consola.py``.
_DECODIFICACION_CONSOLA: dict[str, str] = {"encoding": locale.getencoding(), "errors": "replace"}
_CARACTER_REEMPLAZADO = "\ufffd"


class SalidaIcaclsIlegibleError(RuntimeError):
    """``icacls`` mostró un principal con caracteres que no se pudieron decodificar.

    Un identificador con U+FFFD no se puede comparar: dos cuentas distintas
    (``JOSÉ``/``JOSÅ`` en cp850 leídos como cp1252) colapsan al mismo texto, y
    aceptarlo sería un fail-open. Tampoco prueba una fuga, así que NO se destruye
    el artefacto: se lanza y el llamador decide.

    NO hereda de ``OSError``/``PermissionError`` a propósito: varios llamadores de
    ``restrict_to_owner`` capturan esa jerarquía y destruyen o regeneran por su
    cuenta (``governance`` borra la clave HMAC). Así recorre los mismos caminos que
    el ``TypeError`` de antes del fix y no abre ninguna ruta de borrado nueva.
    """

    def __init__(self, ruta: Path, identificadores: list[str]) -> None:
        self.ruta = ruta
        self.identificadores = identificadores
        super().__init__(
            f"No se pudo verificar la DACL de {ruta}: icacls mostró principales ilegibles "
            f"{identificadores!r} (página de códigos de la consola distinta de la del sistema)."
        )


def restrict_to_owner(path: Path) -> None:
    """Restrict *path* so only the current user can read/write it.

    On Windows, uses ``icacls`` to set owner-only permissions and then
    post-validates the effective DACL. On POSIX, opens the file with
    ``O_NOFOLLOW`` and uses ``fchmod`` on the descriptor so the operation
    is atomic against symlink swap races.

    T1-04 — Symlink hardening (review PR #141): refuse symlinks and use
    no-follow descriptor-based chmod on POSIX so the TOCTOU window described
    in the docstring is actually closed.

    **PR #141 review fixes**:

    1. ``is_symlink()`` se chequea ANTES de ``exists()`` — para un dangling
       symlink ``exists()`` retorna False y antes hubieramos vuelto silenciosamente.
       Ahora cualquier symlink (incluso colgante) lanza ``PermissionError``.
    2. POSIX path ahora usa ``os.open(O_NOFOLLOW)`` + ``os.fchmod(fd)``.
       El kernel rechaza el open si el path es un symlink en el ultimo
       componente, cerrando la ventana TOCTOU entre el check y el chmod.

    Raises:
        PermissionError: si *path* es un symlink (incluso colgante), o si
            el estado owner-only no puede ser aplicado o verificado. Files
            son unlinked antes de raise para que un artefacto leaky nunca
            persista; directorios se preservan (callers manejan cleanup).
        EtiquetaIntegridadInseguraError: (subclase de ``PermissionError``) la
            DACL quedó owner-only pero la etiqueta de integridad de Windows es
            Low o no se pudo verificar. NO se destruye nada; el mensaje dice
            qué carpeta corregir.
        SalidaIcaclsIlegibleError: (NO es ``PermissionError``) icacls mostró un
            principal ilegible (U+FFFD) y la DACL no se pudo verificar. NO se
            destruye nada.
    """
    # T1-04 (review): is_symlink ANTES de exists. lstat() no sigue el link,
    # asi que detecta dangling symlinks tambien (para esos exists()==False
    # y hubieramos retornado silenciosamente — bug del fix original).
    ruta_fs = _ruta_fs(path)
    try:
        is_link = ruta_fs.is_symlink()
    except OSError:
        is_link = False
    if is_link:
        logger.error("Refusing to harden symlink %s — possible TOCTOU attack", path)
        raise PermissionError(f"Refusing to harden symlink {path} — possible TOCTOU attack")

    if not ruta_fs.exists():
        return

    if _IS_WINDOWS:
        _restrict_windows(path)
    else:
        _restrict_posix_atomic(path)


def _restrict_posix_atomic(path: Path) -> None:
    """Atomic owner-only chmod on POSIX using ``O_NOFOLLOW`` + ``fchmod``.

    Cierra el TOCTOU residual entre ``is_symlink()`` y ``chmod``: si un
    atacante race-swapea *path* a un symlink despues del check, el
    ``os.open(..., O_NOFOLLOW)`` falla con ``ELOOP`` y abortamos. Sin esto,
    ``os.chmod`` por path seguiria el symlink y cambiaria permisos del target.

    En plataformas sin ``O_NOFOLLOW`` (Windows runtime real, aunque
    `_restrict_windows` se usa alli), cae a ``os.chmod`` con la proteccion
    de pre-check ``is_symlink()`` ya hecha por el caller.
    """
    mode = 0o700 if path.is_dir() else 0o600

    # Si O_NOFOLLOW no esta disponible (Windows runtime), usar chmod no-atomic.
    # En produccion el path windows ya va por icacls; este branch solo se
    # ejecuta si un test fuerza _IS_WINDOWS=False en Windows.
    if not hasattr(os, "O_NOFOLLOW"):
        try:
            os.chmod(path, mode)
        except OSError as exc:
            logger.error("chmod(%s, %o) failed: %s", path, mode, exc)
            raise PermissionError(f"Owner-only chmod failed for {path}") from exc
        return

    # O_NOFOLLOW: rechaza si el ultimo componente es un symlink (ELOOP).
    # O_RDONLY + (O_DIRECTORY si es dir): suficiente para fchmod.
    flags = os.O_RDONLY | os.O_NOFOLLOW
    if path.is_dir() and hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        # ELOOP (40): symlink race entre is_symlink() y open. Fail closed.
        logger.error("open(%s, O_NOFOLLOW) failed: %s", path, exc)
        raise PermissionError(f"Owner-only open failed for {path} (symlink race?)") from exc

    try:
        os.fchmod(fd, mode)
    except OSError as exc:
        logger.error("fchmod(%s, %o) failed: %s", path, mode, exc)
        raise PermissionError(f"Owner-only fchmod failed for {path}") from exc
    finally:
        os.close(fd)


def _get_current_user_sid() -> str | None:
    """Return the current user's SID string via PowerShell, or None on failure.

    Using the SID directly with icacls ``*SID:(F)`` syntax avoids the
    username→SID lookup that fails with exit 1332 on domain-joined machines
    and service accounts.
    """
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value",
            ],
            executable=_ejecutable_powershell(),
            capture_output=True,
            **_DECODIFICACION_CONSOLA,
            timeout=10,
            check=True,
            creationflags=creationflags_sin_consola(),
        )
        sid = result.stdout.strip()
        return sid if sid else None
    except Exception as exc:
        logger.warning("Could not resolve current user SID: %s", exc)
        return None


def _get_current_user_name() -> str | None:
    """Return the current user's fully-qualified ``DOMAIN\\user`` name, or None.

    Unlike the bare ``getpass.getuser()`` name, this is domain-qualified, so the
    degrade-path verifier can require an *exact* owner match and reject a
    same-bare-name account from a different domain (e.g. ``OTHERDOMAIN\\alice``).
    """
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "[System.Security.Principal.WindowsIdentity]::GetCurrent().Name",
            ],
            executable=_ejecutable_powershell(),
            capture_output=True,
            **_DECODIFICACION_CONSOLA,
            timeout=10,
            check=True,
            creationflags=creationflags_sin_consola(),
        )
        name = result.stdout.strip()
        if _CARACTER_REEMPLAZADO in name:
            # Nombre ilegible: no sirve para un match EXACTO (podría colisionar con
            # otra cuenta). El verificador degradado sigue con el SID solo.
            logger.warning("Current user name is not decodable in the system code page; using SID only")
            return None
        return name or None
    except Exception as exc:
        logger.warning("Could not resolve current user name: %s", exc)
        return None


def _get_current_logon_sid() -> str | None:
    """Return the current process's logon-session SID (``S-1-5-5-X-Y``), or None.

    The logon SID identifies *this* sign-in session.  It lets the owner-only
    check tolerate a transient session-local ACE while rejecting ACEs for
    *other* logon sessions (stale, or planted by another sign-in), which are
    not the owner.  Best-effort via ``whoami /groups``.
    """
    try:
        result = subprocess.run(
            ["whoami", "/groups"],
            capture_output=True,
            **_DECODIFICACION_CONSOLA,
            timeout=10,
            check=True,
            creationflags=creationflags_sin_consola(),
        )
    except Exception as exc:
        logger.warning("Could not resolve current logon-session SID: %s", exc)
        return None
    match = re.search(r"\bS-1-5-5-\d+-\d+\b", result.stdout)
    return match.group(0) if match else None


def _logon_session_key(identifier: str) -> str | None:
    """Extract the session key (``X_Y``) from a logon-session identifier.

    Accepts the SID form ``S-1-5-5-X-Y`` or the icacls name form
    ``…\\LogonSessionId_0_<n>`` (both locale-independent).  Returns ``None`` when
    *identifier* is not a logon-session principal.
    """
    ident = identifier.lstrip("*").lower()
    if ident.startswith("s-1-5-5-"):
        return ident[len("s-1-5-5-") :].replace("-", "_")
    bare = ident.split("\\")[-1]
    if bare.startswith("logonsessionid_"):
        return bare[len("logonsessionid_") :]
    return None


def _logon_session_matches(identifier: str, current_logon_sid: str | None) -> bool:
    """True iff *identifier* is the *current* process's logon-session ACE."""
    if not current_logon_sid:
        return False
    this_key = _logon_session_key(identifier)
    cur_key = _logon_session_key(current_logon_sid)
    return this_key is not None and cur_key is not None and this_key == cur_key


# Well-known SIDs are locale-independent.  The English display names
# "Everyone"/"Users"/"BUILTIN\\Administrators"/"CREATOR OWNER" are localized on
# non-English Windows ("Usuarios"/"Administradores"/…) and do NOT resolve there,
# so passing them to ``icacls /remove`` makes the whole command exit 1332
# ("No mapping between account names and SIDs") — destroying secrets via the
# fail-closed path even though the owner ``/grant`` actually succeeded.  Removing
# by SID never depends on the OS display language.
_STRIP_SIDS: tuple[str, ...] = (
    "*S-1-1-0",  # Everyone
    "*S-1-5-32-545",  # BUILTIN\Users
    "*S-1-5-18",  # NT AUTHORITY\SYSTEM
    "*S-1-5-32-544",  # BUILTIN\Administrators
    "*S-1-3-0",  # CREATOR OWNER
)


def _owner_grant_spec(path: Path, principal: str) -> str:
    """Return the ``icacls /grant:r`` spec for *principal*, inheritable on dirs.

    A bare ``principal:(F)`` grant on a DIRECTORY applies to that object only,
    so artifacts created inside it afterwards do NOT inherit the owner-only ACL
    — they inherit whatever the parent still propagates (e.g. a group's read
    ACE).  That is exactly why ``~/.sky_claw/dlq/dlq.db`` could not be created
    after ``restrict_to_owner(~/.sky_claw)`` (the salt dir) ran: the ``dlq``
    child inherited only a non-writable group ACE → ``aiosqlite.connect`` →
    ``OperationalError: unable to open database file``.

    Adding ``(OI)(CI)`` makes the owner grant propagate to children, keeping the
    whole subtree owner-only *and* writable by the owner.  On a FILE the
    inheritance flags are meaningless, so a plain ``(F)`` is used.
    """
    try:
        is_dir = _ruta_fs(path).is_dir()
    except OSError:
        is_dir = False
    return f"{principal}:(OI)(CI)(F)" if is_dir else f"{principal}:(F)"


def _build_harden_command(path: Path, principal: str) -> list[str]:
    """Build the owner-only ``icacls`` hardening command for *principal*.

    *principal* is an account name (``alice`` / ``DOMAIN\\alice``) or a SID
    grant token (``*S-1-5-…``).  Inheritance is reset and the owner is granted
    full control; the well-known principals are stripped **by SID** so the
    command is locale-independent.
    """
    cmd = ["icacls", _ruta_icacls(path), "/inheritance:r", "/grant:r", _owner_grant_spec(path, principal)]
    for sid in _STRIP_SIDS:
        cmd += ["/remove", sid]
    return cmd


def _is_transient_session_principal(ident: str) -> bool:
    """True for a transient *logon-session* pseudo-principal.

    Windows tags artifacts created under a restricted/derived token with a
    logon-session SID — ``S-1-5-5-X-Y`` — rendered by icacls as
    ``NT AUTHORITY\\LogonSessionId_0_<n>``.  It is session-local and transient
    (it dies with the logon session) and never grants access to another user or
    to the world, so an owner-only check must not treat it as a leak and destroy
    the artifact over it.  Seen in restricted-token environments (Windows
    Sandbox, app containers, some CI agents).

    *ident* is the already-normalised (``*`` stripped, lower-cased) identifier.
    The synthetic ``LogonSessionId_`` name is locale-independent, and the
    ``S-1-5-5-`` SID prefix is locale-independent by construction.
    """
    return ident.startswith("s-1-5-5-") or "logonsessionid_" in ident


#: Política de una ACE de etiqueta obligatoria (``SYSTEM_MANDATORY_LABEL_ACE``):
#: NO_WRITE_UP, NO_READ_UP y NO_EXECUTE_UP. icacls la imprime con estos tokens fijos
#: (no se traducen) y NUNCA los usa para una ACE de la DACL, cuyos derechos son
#: ``F``/``M``/``RX``/``R``/``W``/``D``/``N`` o la lista de derechos específicos. El
#: NOMBRE del principal sí se traduce (``Mandatory Label\\Low Mandatory Level`` en
#: inglés), por eso la línea de etiqueta se reconoce por sus permisos y no por su texto.
_TOKENS_POLITICA_MIC: frozenset[str] = frozenset({"NW", "NR", "NX"})
#: Banderas de herencia que icacls antepone a cualquier ACE, de la DACL o de etiqueta.
_TOKENS_HERENCIA: frozenset[str] = frozenset({"I", "OI", "CI", "IO", "NP"})
#: Grupos ``(XX)`` consecutivos tras ``:(``; admite la forma con coma ``(GR,GE)``.
_RE_GRUPOS_DE_PERMISOS = re.compile(r"((?:\([A-Za-z,]+\))+)")


@dataclass(frozen=True)
class _AceIcacls:
    """Una entrada ``IDENTIFICADOR:(PERMISOS)`` de la salida de ``icacls <ruta>``."""

    identificador: str  # sin el ``*`` de la sintaxis de SID y en minúsculas
    permisos: str  # grupos ``(XX)`` en mayúsculas, p. ej. ``"(OI)(CI)(F)"``

    @property
    def es_etiqueta_integridad(self) -> bool:
        """True si es la etiqueta de integridad (SACL), no una ACE de la DACL.

        Exige al menos un token de política MIC y que TODO el resto sean banderas de
        herencia: un derecho de DACL mezclado (``(NW)(F)``) no es una etiqueta, y un
        principal que se llame como la etiqueta pero tenga ``(F)`` tampoco.
        """
        tokens = {token for grupo in re.findall(r"\(([A-Z,]+)\)", self.permisos) for token in grupo.split(",") if token}
        return bool(tokens & _TOKENS_POLITICA_MIC) and tokens <= (_TOKENS_POLITICA_MIC | _TOKENS_HERENCIA)


def _iterar_aces_icacls(icacls_output: str) -> Iterator[_AceIcacls]:
    """Tokenización ÚNICA de la salida de ``icacls <ruta>`` (DACL y etiqueta).

    Todos los parsers del módulo pasan por acá, así que la separación de la línea de
    etiqueta de integridad no puede quedar en uno y faltar en su gemelo (el defecto
    del rig 2026-12-07 estaba en los dos). Se parte cada línea en ``:(`` para que
    los principales con espacios o paréntesis (``NT AUTHORITY\\SYSTEM``,
    ``PC\\Ana (trabajo)``) se extraigan enteros:

    * Caso 1 — tras una ACE previa en la misma línea: el identificador es lo que
      sigue a los grupos de permisos (``"F) NT AUTHORITY\\SYSTEM"`` →
      ``NT AUTHORITY\\SYSTEM``).
    * Caso 2 — primer segmento de una línea indentada: el segmento entero.
    * Caso 3 — primer segmento de la línea de la ruta (``C:\\ruta IDENTIFICADOR``):
      sin conocer la ruta no se sabe dónde termina, así que queda el último token
      separado por espacios. Los dos verificadores la sacan antes
      (:func:`_sin_la_ruta`) y nunca dependen de esta aproximación, salvo que icacls
      haya mostrado una ruta que no se puede ubicar.
    """
    for line in icacls_output.splitlines():
        if ":(" not in line:
            continue
        # La línea de la ruta (la primera de icacls) no empieza con espacios.
        is_path_line = bool(line) and not line[0].isspace()
        parts = line.split(":(")
        for i, segment in enumerate(parts[:-1]):
            if i > 0:
                previos = _RE_GRUPOS_DE_PERMISOS.match("(" + segment)
                candidate = segment[previos.end() - 1 if previos else 0 :].strip()  # Caso 1
            elif not is_path_line:
                candidate = segment.strip()  # Caso 2
            else:
                candidate = segment.strip().split()[-1] if segment.strip() else ""  # Caso 3
            if not candidate:
                continue
            match = _RE_GRUPOS_DE_PERMISOS.match("(" + parts[i + 1])
            perms = match.group(1).upper() if match else ""
            yield _AceIcacls(identificador=candidate.lstrip("*").lower(), permisos=perms)


def _salida_declara_etiqueta_integridad(icacls_output: str) -> bool:
    """True si ``icacls <ruta>`` muestra una etiqueta de integridad (en cualquier idioma)."""
    return any(ace.es_etiqueta_integridad for ace in _iterar_aces_icacls(icacls_output))


def _dacl_is_owner_only(
    icacls_output: str,
    allowed_identifiers: list[str],
    *,
    current_logon_sid: str | None = None,
) -> bool:
    """Parse ``icacls <path>`` stdout and assert every ACE belongs to an allowed identifier.

    Tokeniza con :func:`_iterar_aces_icacls` (principales con espacios completos).
    La línea de etiqueta de integridad se salta: no es un principal con acceso,
    se evalúa aparte (:func:`_exigir_etiqueta_integridad_segura`).

    Args:
        icacls_output: stdout from ``icacls <path>`` (no flags).
        allowed_identifiers: list of acceptable identifiers — typically
            ``[username]``, ``[username, sid]``, or ``[sid]``. Comparison is
            case-insensitive; ``DOMAIN\\`` prefixes and the leading ``*`` used
            by icacls SID grant syntax are normalised away before comparison.

    Returns:
        ``True`` iff at least one ACE was found and *every* ACE's identifier
        matches one of ``allowed_identifiers``.  Returns ``False`` on empty
        output, an empty allowed list, or any non-allowed ACE (e.g.
        ``Everyone``, ``BUILTIN\\Users``, ``NT AUTHORITY\\SYSTEM``,
        ``BUILTIN\\Administrators``).
    """
    if not allowed_identifiers:
        return False

    allowed_full: set[str] = set()
    allowed_bare: set[str] = set()
    for ident in allowed_identifiers:
        if not ident:
            continue
        normalized = ident.lstrip("*").lower()
        allowed_full.add(normalized)
        # Bare form (strip DOMAIN\ prefix) so `username:(F)` matches
        # when icacls resolves the SID and drops the domain prefix.
        allowed_bare.add(normalized.split("\\")[-1])

    found_any = False

    # Maps bare names → the first full qualified form seen via bare-name match.
    # When the caller supplies only a bare username (e.g. "alice" from
    # getpass.getuser()), icacls renders the ACE as "DOMAIN\alice:(F)".
    # We accept that via the bare fallback, but record the domain so that a
    # second ACE with the same bare name under a *different* domain
    # (e.g. "EVIL\alice:(F)" on a domain-joined host) is detected and rejected.
    bare_domain_map: dict[str, str] = {}

    for ace in _iterar_aces_icacls(icacls_output):
        if ace.es_etiqueta_integridad:
            # Etiqueta de integridad (SACL), no un principal con acceso: se evalúa
            # aparte por Win32. Tomarla por una ACE ajena destruía el artefacto.
            continue

        ident = ace.identificador
        bare = ident.split("\\")[-1]

        if _is_transient_session_principal(ident):
            # A logon-session ACE is session-local, but only the *current*
            # session is safe — a different/unknown session is not the owner
            # and must be rejected, not tolerated (Codex P1).
            if _logon_session_matches(ident, current_logon_sid):
                continue
            return False

        if ident in allowed_full:
            # Exact (possibly domain-qualified) match.
            found_any = True
        elif bare in allowed_bare:
            # Bare-name fallback: icacls rendered our grant as DOMAIN\alice.
            # Guard against domain collisions on domain-joined hosts:
            # if the same bare name already appeared under a *different*
            # domain-qualified form, treat it as a non-owner ACE.
            prev = bare_domain_map.get(bare)
            if prev is not None and prev != ident:
                return False  # CORP\alice already seen, now EVIL\alice
            bare_domain_map[bare] = ident
            found_any = True
        else:
            return False

    return found_any


def _fail_closed(path: Path, reason: str) -> None:
    """Destroy a leaky artifact and raise PermissionError.

    Files are unlinked (``missing_ok=True``); directories are *not*
    removed recursively — wiping ``~/.sky_claw/`` would destroy the
    credential vault DB and salt backups. The PermissionError signal
    lets higher-level callers decide whether to recover, regenerate,
    or abort startup.

    The raised message reflects the *actual* deletion outcome so callers
    and audit logs can distinguish a clean destroy from a best-effort
    attempt that was blocked (e.g. a locked file on Windows).

    Solo para fugas de la DACL. La etiqueta de integridad nunca llega acá: los
    parsers la separan y :func:`_exigir_etiqueta_integridad_segura` lanza sin
    destruir (rig 2026-12-07: esto borraba la sal del vault y la clave HMAC).

    Always raises; never returns.
    """
    destroyed = False
    ruta_fs = _ruta_fs(path)
    try:
        if ruta_fs.is_file():
            ruta_fs.unlink(missing_ok=True)
            destroyed = True
    except OSError as exc:
        # Best-effort destruction; the security error must still propagate.
        logger.warning("fail_closed: unlink(%s) failed: %s", path, exc)

    outcome = "artifact destroyed" if destroyed else "artifact destruction attempted"
    raise PermissionError(f"Owner-only ACL enforcement failed for {path}; {outcome} to prevent leak. Reason: {reason}")


#: Clasificación de ``MicEvaluationStatus`` (``frozen_runtime.clones``) para un
#: artefacto owner-only, como strings (la enum es ``StrEnum``) para no importar
#: ``clones`` al cargar este módulo. Se acepta sin etiqueta, Medium o High (estos dos solo
#: con NO_WRITE_UP, ver ``_ESTADOS_MIC_EXPLICITOS``); aunque
#: High con NO_READ_UP/NO_EXECUTE_UP sea "incompatible" para ejecutar MO2, para un
#: secreto es MÁS estricto que Medium, no una fuga. Se rechaza Low (habilita
#: escrituras de procesos Low del mismo usuario) y todo lo que no se pudo verificar.
#: ``tests/test_file_permissions_post_validation.py`` congela que la partición cubra
#: la enum entera: un estado nuevo rompe el test hasta clasificarlo.
_ESTADOS_MIC_ACEPTADOS: frozenset[str] = frozenset(
    {"UNLABELED_DEFAULT_MEDIUM", "VERIFIED_COMPATIBLE", "INCOMPATIBLE_POLICY"}
)
#: Aceptados que vienen de una etiqueta EXPLÍCITA: además exigen NO_WRITE_UP en su máscara.
#: ``UNLABELED_DEFAULT_MEDIUM`` no la necesita: el Medium implícito ya trae NO_WRITE_UP.
_ESTADOS_MIC_EXPLICITOS: frozenset[str] = frozenset({"VERIFIED_COMPATIBLE", "INCOMPATIBLE_POLICY"})
_ESTADOS_MIC_RECHAZADOS: frozenset[str] = frozenset(
    {"INCOMPATIBLE_LOW", "INDETERMINATE", "MISSING", "NOT_APPLICABLE_NON_WINDOWS"}
)


def _raiz_del_arbol_low(path: Path, evaluar: Callable[[Path], MicEvaluationResult]) -> Path:
    """Sube por los ancestros mientras sigan con etiqueta Low; devuelve el más alto.

    Es la carpeta concreta a la que apuntar ``/setintegritylevel`` (o de la que
    sacar HOME/MO2): aplicarlo sobre el hijo dejaría la herencia Low intacta.
    """
    raiz = path
    for padre in path.absolute().parents:
        try:
            estado = evaluar(padre).status
        except Exception:  # best-effort: solo mejora el mensaje de un error que ya se lanza
            break
        if estado != "INCOMPATIBLE_LOW":
            break
        raiz = padre
    return raiz


def _exigir_etiqueta_integridad_segura(path: Path) -> None:
    """Evalúa por Win32 la etiqueta de integridad de *path*; lanza sin destruir si no es segura.

    Reutiliza ``evaluar_etiqueta_mic_archivo`` (lee la SACL, no depende del idioma de
    icacls). En una carpeta también ``evaluar_herencia_mic_hijos_directos``: una
    etiqueta Low heredable (incluso con ``NP``/``IO``) haría Low a lo que se cree adentro. El import es perezoso:
    ``clones`` arrastra el paquete ``frozen_runtime`` entero y solo hace falta cuando
    icacls mostró una etiqueta. Si no carga, se falla cerrado (sin destruir).

    Raises:
        EtiquetaIntegridadInseguraError: etiqueta Low o no verificable.
    """
    try:
        from sky_claw.local.frozen_runtime.clones import (
            SYSTEM_MANDATORY_LABEL_NO_WRITE_UP,
            evaluar_etiqueta_mic_archivo,
            evaluar_herencia_mic_hijos_directos,
        )
    except Exception as exc:
        logger.error("No se pudo cargar el lector de etiquetas MIC para %s: %s", path, exc)
        raise EtiquetaIntegridadInseguraError(
            path,
            estado="INDETERMINATE",
            detalle=f"no se pudo cargar el lector de etiquetas MIC ({exc})",
        ) from exc

    try:
        es_carpeta = _ruta_fs(path).is_dir()
    except OSError as exc:
        # Sin saber si es carpeta no se puede evaluar la etiqueta heredable: asumir
        # archivo la saltearía. Fail-closed, sin destruir.
        raise EtiquetaIntegridadInseguraError(
            path,
            estado="INDETERMINATE",
            detalle=f"no se pudo determinar si es una carpeta ({exc})",
        ) from exc
    evaluaciones = [evaluar_etiqueta_mic_archivo(path)]
    if es_carpeta:
        evaluaciones.append(evaluar_herencia_mic_hijos_directos(path))

    for resultado in evaluaciones:
        estado = str(resultado.status)
        if estado in _ESTADOS_MIC_EXPLICITOS and not (resultado.mask or 0) & SYSTEM_MANDATORY_LABEL_NO_WRITE_UP:
            # Con la DACL owner-only, NO_WRITE_UP es lo único que frena a un proceso Low del
            # mismo usuario. Una etiqueta explícita sin él (o de máscara desconocida) deja el
            # secreto más expuesto que sin etiqueta, cuyo Medium implícito sí lo trae.
            logger.error(
                "SECURITY: %s quedó owner-only pero su etiqueta de integridad no trae NO_WRITE_UP (%s, mask=%s)",
                path,
                estado,
                resultado.mask,
            )
            raise EtiquetaIntegridadInseguraError(
                path,
                estado=estado,
                detalle=(
                    f"etiqueta {estado} sin la política NO_WRITE_UP (mask={resultado.mask}): un proceso de "
                    "integridad menor del mismo usuario podría escribirlo"
                ),
            )
        if estado in _ESTADOS_MIC_ACEPTADOS:
            continue
        raiz = _raiz_del_arbol_low(path, evaluar_etiqueta_mic_archivo) if estado == "INCOMPATIBLE_LOW" else None
        logger.error(
            "SECURITY: %s quedó owner-only pero su etiqueta de integridad no es segura (%s): %s",
            path,
            estado,
            resultado.detail,
        )
        raise EtiquetaIntegridadInseguraError(path, estado=estado, detalle=resultado.detail, raiz_etiquetada=raiz)


def _principal_de_la_linea_de_ruta(path: Path, icacls_output: str) -> str | None:
    """Principal COMPLETO de la línea de la ruta: el texto entre la ruta y el primer ``:(``.

    Sin la ruta, :func:`_iterar_aces_icacls` sólo puede quedarse con el último token
    (``PC\\JOSÉ Smith`` → ``Smith``). Con una página de un byte la
    ruta leída tiene el mismo largo que la real aunque traiga mojibake o U+FFFD, así
    que se recorta por largo. Si no se puede ubicar la ruta, devuelve el segmento
    entero: la guarda queda del lado conservador (lanza sin destruir).
    """
    for line in icacls_output.splitlines():
        if ":(" not in line or not line or line[0].isspace():
            continue
        segmento = line.split(":(", 1)[0]
        candidatos = sorted({_ruta_icacls(path), str(path)}, key=len, reverse=True)
        for ruta in candidatos:
            if segmento.startswith(ruta + " "):
                return segmento[len(ruta) + 1 :]
        for ruta in candidatos:
            if len(segmento) > len(ruta) and segmento[len(ruta)] == " ":
                return segmento[len(ruta) + 1 :]
        return segmento
    return None


def _sin_la_ruta(path: Path, icacls_output: str) -> str:
    """La misma salida con la línea de la ruta reducida a su ACE, indentada como las demás.

    icacls imprime ``<ruta> <cuenta>:(F)`` sin separador. Cortar por espacios convertía
    ``PC\\Juan Perez`` en ``perez``: destruía el secreto de su propio dueño y aceptaba el
    de una cuenta ajena que terminara igual que la propia. Los DOS verificadores pasan la
    salida por acá antes de comparar. Si la ruta no se puede ubicar, la línea queda igual.
    """
    lineas = icacls_output.splitlines(keepends=True)
    for i, linea in enumerate(lineas):
        if ":(" not in linea or linea[0].isspace():
            continue
        segmento = linea.split(":(", 1)[0]
        principal = _principal_de_la_linea_de_ruta(path, linea)
        if principal is not None and principal != segmento:
            lineas[i] = " " + principal + linea[len(segmento) :]
        break
    return "".join(lineas)


def _exigir_aces_legibles(path: Path, icacls_output: str, *, solo_ascii: bool = False) -> None:
    """Lanza :class:`SalidaIcaclsIlegibleError` si algún principal no se puede comparar.

    La corren los DOS verificadores de DACL (:func:`_verify_dacl` y
    :func:`_effective_dacl_grants_inherited_owner_only`) antes de comparar. Solo
    mira principales (incluido el de la línea de la ruta COMPLETO): un resumen
    localizado o una ruta ilegibles no afectan el veredicto.

    ``solo_ascii``: el verificador estricto compara un nombre leído de la consola
    contra otro leído de la consola. Si la página real es OEM y se lee como ANSI,
    dos cuentas distintas pueden quedar iguales SIN U+FFFD (cp850 ``JÜ``/``Jè`` →
    ``Jš``/``JŠ`` → ``jš`` en minúsculas). Ahí un principal no ASCII no es
    comparable y también lanza sin destruir.
    """

    def _ilegible(identificador: str) -> bool:
        return _CARACTER_REEMPLAZADO in identificador or (solo_ascii and not identificador.isascii())

    ilegibles = [
        ace.identificador
        for ace in _iterar_aces_icacls(icacls_output)
        if not ace.es_etiqueta_integridad and _ilegible(ace.identificador)
    ]
    principal_ruta = _principal_de_la_linea_de_ruta(path, icacls_output)
    if principal_ruta is not None and _ilegible(principal_ruta) and principal_ruta not in ilegibles:
        ilegibles.append(principal_ruta)
    if ilegibles:
        logger.error("icacls mostró principales ilegibles en %s: %r", path, ilegibles)
        raise SalidaIcaclsIlegibleError(path, ilegibles)


def _verify_dacl(path: Path, allowed_identifiers: list[str]) -> None:
    """Run ``icacls <path>`` and assert the effective DACL is owner-only.

    Calls ``_fail_closed`` (which raises) if the verification call itself
    fails or the parsed DACL contains any non-allowed ACE.

    Decoding uses the system code page (``_DECODIFICACION_CONSOLA``:
    ``locale.getencoding()``, independiente de ``PYTHONUTF8``) so that
    non-ASCII account names — e.g. CJK or Cyrillic usernames — are read as
    before.  Hard-coding UTF-8 would corrupt such names and cause false-fail /
    spurious file deletion for valid owner-only ACLs; ``errors="replace"`` only
    guarantees ``stdout`` is never ``None``. A principal with a replaced char
    raises :class:`SalidaIcaclsIlegibleError` without destroying the artifact.
    The ``LANGUAGE=en_US`` override is best-effort for the summary line;
    the structured ``IDENTIFIER:(PERMS)`` tokens are locale-independent.
    """
    try:
        result = subprocess.run(
            ["icacls", _ruta_icacls(path)],
            capture_output=True,
            check=True,
            timeout=10,
            **_DECODIFICACION_CONSOLA,  # página del sistema, también con PYTHONUTF8=1
            env={**os.environ, "LANGUAGE": "en_US"},
            creationflags=creationflags_sin_consola(),
        )
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
        _fail_closed(path, f"icacls verification failed: {exc}")

    _exigir_aces_legibles(path, result.stdout)
    aces = _sin_la_ruta(path, result.stdout)
    if not _dacl_is_owner_only(aces, allowed_identifiers, current_logon_sid=_get_current_logon_sid()):
        _fail_closed(
            path,
            f"DACL contains non-owner ACEs after hardening: {result.stdout!r}",
        )
    # DACL owner-only confirmada. La etiqueta de integridad, si icacls la mostró, se
    # evalúa aparte y nunca destruye (no es una fuga a otro principal).
    if _salida_declara_etiqueta_integridad(aces):
        _exigir_etiqueta_integridad_segura(path)


def _parse_aces_with_perms(icacls_output: str) -> list[tuple[str, str]]:
    """Parse icacls stdout into ``(normalized_identifier, perms)`` DACL ACE tuples.

    ``perms`` is the raw, upper-cased flag blob immediately following the
    identifier, e.g. ``"(OI)(CI)(F)"``.  Comparte la tokenización con
    :func:`_dacl_is_owner_only` (:func:`_iterar_aces_icacls`) y, como él, excluye
    la línea de etiqueta de integridad: no es una ACE de la DACL.
    """
    return [
        (ace.identificador, ace.permisos)
        for ace in _iterar_aces_icacls(icacls_output)
        if not ace.es_etiqueta_integridad
    ]


def _dacl_owner_has_inherited_full_control(
    icacls_output: str,
    allowed_identifiers: list[str],
    *,
    require_inheritance: bool,
    current_logon_sid: str | None = None,
) -> bool:
    """Comprobación estricta del propietario cuando la concesión se hace por SID.

    Unlike :func:`_dacl_is_owner_only`, this requires the owner ACE to *prove the
    grant actually took effect* before a non-zero icacls exit is accepted:

    * every ACE must be an **exact** allowed owner identifier (no bare-name
      fallback — ``OTHERDOMAIN\\alice`` must not satisfy ``DESKTOP\\alice``;
      Codex P1) or the current logon session;
    * the owner ACE must carry Full Control ``(F)`` and, on a directory, the
      ``(OI)(CI)`` inheritance flags (a read-only or non-inheritable grant does
      not make children writable — the DLQ failure this change fixes; Codex P1).
    """
    if not allowed_identifiers:
        return False
    allowed = {i.lstrip("*").lower() for i in allowed_identifiers if i}
    owner_ok = False
    for ident, perms in _parse_aces_with_perms(icacls_output):
        if ident in allowed:
            if "(F)" not in perms:
                return False  # owner present but not Full Control
            if require_inheritance and not ("(OI)" in perms and "(CI)" in perms):
                return False  # directory grant won't propagate to children
            owner_ok = True
        elif _is_transient_session_principal(ident) and _logon_session_matches(ident, current_logon_sid):
            continue  # current session — session-local, not a leak
        else:
            return False  # foreign principal / wrong session / bare-name collision
    return owner_ok


def _effective_dacl_grants_inherited_owner_only(
    path: Path,
    allowed_identifiers: list[str],
    *,
    require_inheritance: bool,
    current_logon_sid: str | None = None,
) -> bool:
    """Non-raising strict verifier for the degrade path.

    Runs ``icacls <path>`` and returns whether the effective DACL grants the
    current owner Full Control (with inheritance on directories) and nothing
    else — returning ``False`` on any subprocess error instead of destroying the
    artifact.  Used to decide whether a non-zero icacls *exit code* reflects a
    genuine failure or a benign one (e.g. an unresolvable ``/remove`` that ran
    AFTER the owner ``/grant`` already applied).

    Hermano de :func:`_verify_dacl`: si la DACL pasa y icacls mostró una etiqueta
    de integridad, la evalúa igual que él. Una etiqueta insegura LANZA
    :class:`EtiquetaIntegridadInseguraError` en vez de devolver ``False``, porque
    ``False`` lleva a ``_fail_closed`` y destruiría el artefacto.
    """
    try:
        result = subprocess.run(
            ["icacls", _ruta_icacls(path)],
            capture_output=True,
            check=True,
            timeout=10,
            **_DECODIFICACION_CONSOLA,  # página del sistema, también con PYTHONUTF8=1
            env={**os.environ, "LANGUAGE": "en_US"},
            creationflags=creationflags_sin_consola(),
        )
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return False
    _exigir_aces_legibles(path, result.stdout, solo_ascii=True)
    aces = _sin_la_ruta(path, result.stdout)
    if not _dacl_owner_has_inherited_full_control(
        aces,
        allowed_identifiers,
        require_inheritance=require_inheritance,
        current_logon_sid=current_logon_sid,
    ):
        return False
    if _salida_declara_etiqueta_integridad(aces):
        _exigir_etiqueta_integridad_segura(path)
    return True


def _verificar_concesion_por_sid(path: Path, sid: str) -> bool:
    """Exige la identidad exacta del propietario y el control total efectivo.

    Sin nombre de entorno, icacls puede presentar el SID como DOMINIO\\usuario.
    Sólo Windows puede aportar esa segunda representación. Nunca aceptar el
    nombre corto por coincidencia de sufijo en esta ruta.
    """
    try:
        es_directorio = _ruta_fs(path).is_dir()
    except OSError:
        return False
    identificadores = [sid]
    nombre = _get_current_user_name()
    if nombre and nombre.isascii() and nombre.isprintable():
        dominio, separador, usuario = nombre.partition("\\")
        if separador and dominio.strip() and usuario.strip() and "\\" not in usuario:
            identificadores.append(nombre)
    return _effective_dacl_grants_inherited_owner_only(
        path,
        identificadores,
        require_inheritance=es_directorio,
        current_logon_sid=_get_current_logon_sid(),
    )


def _restrict_windows(path: Path) -> None:
    """Use icacls to set owner-only ACL on Windows, then post-validate.

    Strategy:
    1. Try username-based ``icacls /grant:r username:(F)`` — works on local accounts.
    2. On failure (e.g., exit 1332 on domain/service accounts), resolve the SID
       via PowerShell and retry ``icacls /grant:r *SID:(F)`` — bypasses the
       username→SID mapping that fails in those environments.
    3. After each successful icacls invocation, run ``icacls <path>`` and
       parse the effective DACL — if any ACE references a principal other
       than the current user (Everyone, BUILTIN\\Users, SYSTEM,
       BUILTIN\\Administrators, etc.), destroy the artifact and raise.
    4. If both icacls invocations fail OR neither verification passes,
       log CRITICAL and fail closed — there is no meaningful fallback on
       Windows because os.chmod only sets the read-only attribute and
       does NOT enforce owner-only access via DACL.
    """
    # --- Resolve username (best-effort; SID path is the safety net) ---
    try:
        username = getpass.getuser()
    except Exception:
        logger.warning("Cannot determine username for ACL on %s — skipping to SID-based grant", path)
        username = None

    # --- Attempt 1: username-based grant + verify ---
    if username is not None:
        try:
            subprocess.run(
                _build_harden_command(path, username),
                capture_output=True,
                check=True,
                timeout=10,
                creationflags=creationflags_sin_consola(),
            )
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
            logger.warning("icacls (username) failed for %s: %s — retrying with SID", path, exc)
        else:
            # Hardening returned 0; verify effective DACL before declaring success.
            # _verify_dacl raises (with cleanup) on mismatch — do NOT swallow.
            _verify_dacl(path, [username])
            return

    # --- Attempt 2: SID-based grant + verify ---
    sid = _get_current_user_sid()
    if sid is not None:
        try:
            subprocess.run(
                _build_harden_command(path, f"*{sid}"),
                capture_output=True,
                check=True,
                timeout=10,
                creationflags=creationflags_sin_consola(),
            )
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
            # Degrade safely: a non-zero icacls exit is NOT proof the owner grant
            # failed.  icacls applies operations left-to-right and does not roll
            # back, so an unresolvable /remove can fail AFTER the owner /grant
            # already took effect.  Accept ONLY if the effective DACL strictly
            # proves the *current* owner holds Full Control with the right
            # inheritance — exact qualified-name/SID match, no bare-name
            # fallback, owner rights + (OI)(CI) on dirs verified (Codex P1).
            if _verificar_concesion_por_sid(path, sid):
                logger.warning(
                    "icacls (SID) exited non-zero for %s but the effective DACL "
                    "already grants owner-only Full Control — accepting (icacls "
                    "error: %s)",
                    path,
                    exc,
                )
                return
            attempted = "both icacls attempts" if username else "the SID-based icacls attempt"
            logger.critical(
                "SECURITY: %s failed for %s — file may be world-readable: %s",
                attempted,
                path,
                exc,
            )
            _fail_closed(path, f"{attempted} failed: {exc}")
        else:
            if username:
                _verify_dacl(path, [username, sid])
            elif not _verificar_concesion_por_sid(path, sid):
                _fail_closed(path, "No se pudo verificar la concesión exclusiva al propietario por SID")
            return

    # SID resolution itself failed — no icacls possible
    logger.critical(
        "SECURITY: Could not set owner-only ACL on %s — SID resolution failed and "
        "no icacls fallback is available. File may be world-readable.",
        path,
    )
    _fail_closed(path, "SID resolution failed and no icacls fallback available")


async def restrict_to_owner_async(path: Path) -> None:
    """Async variant of restrict_to_owner for use inside coroutines.

    Delegates to a thread executor so the event loop is never blocked
    by the ``subprocess.run`` (icacls) or ``os.chmod`` calls.

    Args:
        path: The file or directory to restrict.

    Raises:
        PermissionError: propagated from the threaded ``restrict_to_owner``
            call — same fail-closed contract as the sync variant.
    """
    await asyncio.to_thread(restrict_to_owner, path)
