"""Hook PreToolUse (Bash|PowerShell): frena los comandos git que AGENTS.md prohíbe.

Reglas (ver AGENTS.md, «Integración» y «Rama protegida — EXP-M6»):

* nunca ``rebase`` (tampoco ``pull --rebase``): se sincroniza con ``git merge origin/main --no-ff``;
* nunca ``push`` forzado ni a ``main``;
* nunca resolver un conflicto eligiendo un lado entero (``--ours``/``--theirs``, ``-X``, ``-s ours``);
* ``stash`` compartido entre worktrees: siempre con ``-m <tag>``, nunca ``pop``;
* nunca commitear en ``main``;
* la rama y el tag de EXP-M6 no se mutan.

Contrato del hook: lee el JSON de Claude Code por stdin; si el comando viola una regla,
escribe el motivo en stderr y sale con 2 (Claude Code bloquea la llamada y le muestra el
motivo al modelo). Una entrada que no es JSON deja pasar con un aviso: no viene de un
comando y bloquearla frenaría toda la sesión por un fallo del harness.

El string que recibe un shell lanzado (``bash -c``, ``pwsh -Command``, ``cmd /c``) se vuelve a
analizar como comando, con profundidad acotada.

Límite: mira el texto del comando; no ve config de git (``pull.rebase``), alias, scripts que
llamen a git por dentro ni comandos codificados (``-EncodedCommand``).
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import PurePath, PureWindowsPath

RamaDe = Callable[[str | None], str | None]

_PROTEGIDOS = (
    "research/native-parallax-exp-m6-pair-mismatch-decomposition",
    "archive/exp-m6-pr675",
)
_SUBCOMANDOS_QUE_MUTAN_REFS = {
    "branch",
    "tag",
    "push",
    "update-ref",
    "symbolic-ref",
    "rebase",
    "reset",
    "replace",
    "filter-branch",
    "filter-repo",
}
_GLOBALES_CON_VALOR = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}
_LADOS = {"ours", "theirs"}
# Opciones con las que un shell recibe un comando como string (bash/sh/zsh, pwsh/powershell, cmd).
_OPCIONES_DE_COMANDO = {"-c", "-lc", "-ic", "-command", "/c", "/k"}
_PROFUNDIDAD_MAXIMA = 3
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "pwsh", "powershell", "cmd"}


def _tokens(comando: str) -> list[str]:
    try:
        lexer = shlex.shlex(comando, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        return list(lexer)
    except ValueError:
        # Comillas sin cerrar: se analiza igual, palabra por palabra, en vez de dejar pasar.
        return comando.split()


def _es_puntuacion(token: str) -> bool:
    return bool(token) and all(c in "();<>|&" for c in token)


def _ejecutable(token: str) -> str:
    nombre = PureWindowsPath(token).name if "\\" in token else PurePath(token).name
    return nombre.lower().removesuffix(".exe")


def _es_git(token: str) -> bool:
    return _ejecutable(token) == "git"


def _es_comando_de_shell(tokens: list[str], posicion: int) -> bool:
    """True si ``tokens[posicion]`` es el string de ``<shell> [opciones] -c|-Command|/c``."""
    if posicion == 0 or tokens[posicion - 1].lower() not in _OPCIONES_DE_COMANDO:
        return False
    # El ejecutable es la primera palabra que no es opción, yendo hacia atrás (`grep -c` no abre un shell).
    for anterior in reversed(tokens[: posicion - 1]):
        if _es_puntuacion(anterior):
            return False
        if not anterior.startswith("-"):
            return _ejecutable(anterior) in _SHELLS
    return False


def _invocaciones_git(comando: str, profundidad: int = 0) -> list[tuple[str | None, str, list[str]]]:
    """Devuelve (ruta de ``-C``, subcomando, argumentos) por cada ``git`` del comando."""
    tokens = _tokens(comando)
    invocaciones: list[tuple[str | None, str, list[str]]] = []
    for inicio, token in enumerate(tokens):
        if profundidad < _PROFUNDIDAD_MAXIMA and _es_comando_de_shell(tokens, inicio):
            invocaciones.extend(_invocaciones_git(token, profundidad + 1))
        if not _es_git(token):
            continue
        resto: list[str] = []
        for siguiente in tokens[inicio + 1 :]:
            if _es_puntuacion(siguiente):
                break
            resto.append(siguiente)
        ruta: str | None = None
        i = 0
        while i < len(resto) and resto[i].startswith("-"):
            opcion = resto[i]
            if opcion in _GLOBALES_CON_VALOR:
                if opcion == "-C" and i + 1 < len(resto):
                    ruta = resto[i + 1]
                i += 2
            else:
                i += 1
        if i < len(resto):
            invocaciones.append((ruta, resto[i], resto[i + 1 :]))
    return invocaciones


def _opciones_cortas(args: list[str]) -> set[str]:
    letras: set[str] = set()
    for arg in args:
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 1:
            letras.update(arg[1:])
    return letras


def _destino_es_main(refspec: str) -> bool:
    destino = refspec.rsplit(":", 1)[-1].lstrip("+")
    return destino in {"main", "refs/heads/main"}


def _motivo_push(args: list[str], rama: Callable[[], str | None]) -> str | None:
    forzado = {"--force", "--mirror", "--force-if-includes"}
    if any(a in forzado or a.startswith("--force-with-lease") for a in args) or "f" in _opciones_cortas(args):
        return "push forzado: reescribe la historia que ya revisaron los bots. Empujá commits nuevos."
    if any(a in {"--all", "--branches"} for a in args):
        return "push de todas las ramas: incluye `main`. Empujá solo tu rama."
    posicionales = [a for a in args if not a.startswith("-")]
    refspecs = posicionales[1:]
    if any(r.startswith("+") for r in refspecs):
        return "push con refspec `+` (forzado): empujá commits nuevos."
    if any(_destino_es_main(r) for r in refspecs):
        return "push a `main`: main recibe solo squash de PRs. Empujá tu rama y abrí un PR."
    # Sin refspec, o con HEAD/@, el destino es la rama actual.
    if (not refspecs or any(r in {"HEAD", "@"} for r in refspecs)) and rama() == "main":
        return "push estando en `main`: main recibe solo squash de PRs. Trabajá en una rama."
    return None


def _motivo_lado(sub: str, args: list[str]) -> str | None:
    motivo = (
        "resolver un conflicto eligiendo un lado entero está prohibido (AGENTS.md, «Integración»): "
        "resolvé nombrando el invariante de cada lado."
    )
    if sub in {"checkout", "restore"} and ({"--ours", "--theirs"} & set(args)):
        return motivo
    if sub in {"merge", "pull", "cherry-pick", "revert"}:
        for i, arg in enumerate(args):
            siguiente = args[i + 1] if i + 1 < len(args) else ""
            if arg in {"-X", "--strategy-option"} and siguiente in _LADOS:
                return motivo
            if arg.removeprefix("-X").removeprefix("--strategy-option=") in _LADOS and arg not in _LADOS:
                return motivo
            if arg in {"-s", "--strategy"} and siguiente == "ours":
                return motivo
            if arg == "--strategy=ours":
                return motivo
    return None


def _motivo_stash(args: list[str]) -> str | None:
    if args and args[0] == "pop":
        return (
            "`git stash pop` puede sacar el stash de OTRA sesión (el stack es compartido entre worktrees). "
            "Usá `git stash apply <sha>` y después `drop` del tuyo."
        )
    es_push = not args or args[0].startswith("-") or args[0] in {"push", "save"}
    con_tag = any(a in {"-m", "--message"} or a.startswith(("--message=", "-m")) for a in args)
    if es_push and not con_tag:
        return (
            "stash sin tag: el stack es compartido entre worktrees. "
            'Usá `git stash push -u -m "<tag-unico>"` y anotá su SHA, o mejor un commit WIP.'
        )
    return None


def _motivo_protegido(sub: str, args: list[str]) -> str | None:
    if not any(p in arg for arg in args for p in _PROTEGIDOS):
        return None
    muta = sub in _SUBCOMANDOS_QUE_MUTAN_REFS or (
        sub in {"checkout", "switch"} and ({"-B", "-C", "--force-create"} & set(args))
    )
    if muta:
        return (
            "RAMA PROTEGIDA — EXP-M6 / PR #675: la rama y su tag no se borran, fuerzan, rebasan ni reciclan. "
            "Solo el propietario puede autorizarlo. Para leerla usá `git log` o `git show`."
        )
    return None


def motivo_de_bloqueo(comando: str, rama_de: RamaDe) -> str | None:
    """Devuelve el motivo por el que ``comando`` viola una regla, o ``None`` si puede correr."""
    for ruta, sub, args in _invocaciones_git(comando):

        def rama(ruta: str | None = ruta) -> str | None:
            return rama_de(ruta)

        motivo = _motivo_protegido(sub, args)
        if motivo:
            return motivo
        if sub == "rebase" and "--abort" not in args and "--quit" not in args:
            return (
                "`git rebase` está prohibido: reescribe los SHAs que ya revisaron los bots. "
                "Sincronizá con `git merge origin/main --no-ff`."
            )
        if sub == "pull" and (
            "r" in _opciones_cortas(args) or any(a == "--rebase" or a.startswith("--rebase=") for a in args)
        ):
            return "`git pull --rebase` está prohibido. Usá `git fetch` + `git merge origin/main --no-ff`."
        if sub == "push":
            motivo = _motivo_push(args, rama)
            if motivo:
                return motivo
        motivo = _motivo_lado(sub, args)
        if motivo:
            return motivo
        if sub == "stash":
            motivo = _motivo_stash(args)
            if motivo:
                return motivo
        if sub == "commit" and rama() == "main":
            return "commit en `main`: no se commitea directo a main. Creá una rama (`git switch -c <rama>`)."
    return None


def _rama_real(cwd: str | None) -> RamaDe:
    def rama_de(ruta: str | None) -> str | None:
        base = PurePath(cwd) if cwd else None
        destino = str(base / ruta) if base is not None and ruta else (ruta or cwd)
        try:
            resultado = subprocess.run(
                # symbolic-ref también responde en una rama sin commits; en HEAD suelto falla (None).
                ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
                cwd=destino,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return resultado.stdout.strip() if resultado.returncode == 0 else None

    return rama_de


def main() -> int:
    # Claude Code lee stderr como UTF-8; la consola de Windows usaría cp1252 y rompería las tildes.
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    try:
        entrada = json.loads(sys.stdin.read())
        comando = entrada.get("tool_input", {}).get("command", "")
        cwd = entrada.get("cwd")
    except (ValueError, AttributeError) as error:
        print(f"guard_git: entrada ilegible, se deja pasar ({error})", file=sys.stderr)
        return 0
    if not isinstance(comando, str) or not comando:
        return 0
    motivo = motivo_de_bloqueo(comando, _rama_real(cwd if isinstance(cwd, str) else None))
    if motivo:
        print(f"guard_git (AGENTS.md): {motivo}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
