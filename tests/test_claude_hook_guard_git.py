"""Ancla del hook PreToolUse que frena los comandos git que AGENTS.md prohíbe.

Las reglas de integración de AGENTS.md (nunca ``rebase``, nunca ``push --force``, nada de
``--ours``/``--theirs``, no commitear a ``main``, ``stash`` con tag y la rama protegida EXP-M6)
eran texto sin gate. El hook ``scripts/claude_hooks/guard_git.py`` las convierte en un
bloqueo real para las sesiones de Claude Code.

La tabla de casos **enumera** cada regla con su caso bloqueado y su vecino permitido: un
caso escrito a mano para la regla que faltaba no ataja la siguiente, y un guard que bloquea
de más termina apagado por el operador.

**Límite:** el hook mira el texto del comando. No ve ``pull.rebase=true`` de la config de
git, alias de git ni scripts que llamen a git por dentro, y no reemplaza la protección de
rama del remoto.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from scripts.claude_hooks.guard_git import motivo_de_bloqueo

_HOOK = Path(__file__).resolve().parent.parent / "scripts" / "claude_hooks" / "guard_git.py"
_EXP_M6 = "research/native-parallax-exp-m6-pair-mismatch-decomposition"
_TAG_EXP_M6 = "archive/exp-m6-pr675"


def _en_rama(nombre: str):
    return lambda _ruta: nombre


# (comando, rama actual, ¿se bloquea?)
_CASOS: list[tuple[str, str, bool]] = [
    # rebase: prohibido; solo se permite abortar uno en curso.
    ("git rebase main", "feat/x", True),
    ("git rebase -i HEAD~3", "feat/x", True),
    ("git rebase --continue", "feat/x", True),
    ("git rebase --abort", "feat/x", False),
    ("git pull --rebase origin main", "feat/x", True),
    ("git pull -r", "feat/x", True),
    ("git pull --rebase=merges", "feat/x", True),
    ("git pull --no-rebase origin main", "feat/x", False),
    ("git merge origin/main --no-ff", "feat/x", False),
    # push forzado o a main.
    ("git push --force origin feat/x", "feat/x", True),
    ("git push -f", "feat/x", True),
    ("git push -uf origin feat/x", "feat/x", True),
    ("git push --force-with-lease", "feat/x", True),
    ("git push origin +feat/x", "feat/x", True),
    ("git push --mirror", "feat/x", True),
    ("git push origin main", "feat/x", True),
    ("git push origin HEAD:main", "feat/x", True),
    ("git push origin feat/x:refs/heads/main", "feat/x", True),
    ("git push", "main", True),
    ("git push origin HEAD", "main", True),
    ("git push origin @", "main", True),
    ("git push origin HEAD", "feat/x", False),
    ("git push --all", "feat/x", True),
    ("git push origin --branches", "feat/x", True),
    ("git push -u origin feat/x", "feat/x", False),
    ("git push", "feat/x", False),
    # elegir un lado entero en un conflicto.
    ("git checkout --ours sky_claw/config.py", "feat/x", True),
    ("git checkout --theirs .", "feat/x", True),
    ("git restore --theirs tests/test_x.py", "feat/x", True),
    ("git merge -X ours origin/main", "feat/x", True),
    ("git merge -Xtheirs origin/main", "feat/x", True),
    ("git merge --strategy-option=theirs origin/main", "feat/x", True),
    ("git merge -s ours origin/main", "feat/x", True),
    ("git checkout feat/y", "feat/x", False),
    ("git restore --staged sky_claw/config.py", "feat/x", False),
    # stash compartido entre worktrees: siempre con tag, nunca pop.
    ("git stash", "feat/x", True),
    ("git stash -u", "feat/x", True),
    ("git stash push", "feat/x", True),
    ("git stash pop", "feat/x", True),
    ("git stash push -u -m wip-sesion-123", "feat/x", False),
    ("git stash push --message=wip-sesion-123", "feat/x", False),
    ("git stash apply 0123abcd", "feat/x", False),
    ("git stash list", "feat/x", False),
    # commit directo a main.
    ("git commit -m 'arreglo'", "main", True),
    ("git commit --amend --no-edit", "main", True),
    ("git commit -m 'arreglo'", "feat/x", False),
    # rama y tag protegidos de EXP-M6.
    (f"git branch -D {_EXP_M6}", "feat/x", True),
    (f"git push origin --delete {_EXP_M6}", "feat/x", True),
    (f"git push origin :{_EXP_M6}", "feat/x", True),
    (f"git tag -d {_TAG_EXP_M6}", "feat/x", True),
    (f"git update-ref -d refs/heads/{_EXP_M6}", "feat/x", True),
    (f"git checkout -B {_EXP_M6}", "feat/x", True),
    (f"git log --oneline {_EXP_M6}", "feat/x", False),
    (f"git show {_TAG_EXP_M6}", "feat/x", False),
    # forma del comando: globales de git, compuestos, sub-shells, PowerShell.
    ("git -C ../otro --no-pager rebase main", "feat/x", True),
    ("git -c core.editor=true rebase --continue", "feat/x", True),
    ("git fetch origin && git rebase origin/main", "feat/x", True),
    ("git status; git push --force", "feat/x", True),
    ("git status\ngit stash pop", "feat/x", True),
    ("echo $(git rebase main)", "feat/x", True),
    ("git.exe push -f", "feat/x", True),
    ("C:/Program Files/Git/cmd/git.exe stash pop", "feat/x", True),
    ("git status; if ($?) { git log -1 }", "feat/x", False),
    # el string que recibe un shell lanzado también es un comando.
    ('bash -c "git rebase main"', "feat/x", True),
    ("sh -lc 'git push --force'", "feat/x", True),
    ('pwsh -Command "git stash pop"', "feat/x", True),
    ('powershell.exe -NoProfile -Command "git fetch; git rebase origin/main"', "feat/x", True),
    ('cmd /c "git stash pop"', "feat/x", True),
    ("bash -c \"bash -c 'git rebase main'\"", "feat/x", True),
    ('bash -c "git status && git log -1"', "feat/x", False),
    # -c / -Command solo abren un comando si el ejecutable es un shell.
    ("grep -c 'git stash pop' AGENTS.md", "feat/x", False),
    ("rg -c 'git rebase' docs/", "feat/x", False),
    ("/usr/bin/bash -c 'git rebase main'", "feat/x", True),
    # el texto citado no es un comando.
    ("git commit -m 'nunca usar git rebase ni git push --force'", "feat/x", False),
    ('gh pr create --body "no se hizo git stash pop"', "feat/x", False),
    ("grep -n 'git rebase' AGENTS.md", "feat/x", False),
    ("echo listo", "main", False),
]


@pytest.mark.parametrize(("comando", "rama", "bloquea"), _CASOS, ids=[c[0][:60] for c in _CASOS])
def test_cada_regla_bloquea_su_caso_y_deja_pasar_su_vecino(comando: str, rama: str, bloquea: bool) -> None:
    motivo = motivo_de_bloqueo(comando, _en_rama(rama))
    if bloquea:
        assert motivo, f"debió bloquearse: {comando!r}"
    else:
        assert motivo is None, f"no debió bloquearse: {comando!r} → {motivo}"


def test_el_rebase_explica_la_alternativa_del_repo() -> None:
    motivo = motivo_de_bloqueo("git rebase main", _en_rama("feat/x"))
    assert motivo is not None
    assert "git merge origin/main --no-ff" in motivo


def test_la_rama_se_consulta_en_la_ruta_de_dash_c() -> None:
    consultadas: list[str | None] = []

    def rama_de(ruta: str | None) -> str:
        consultadas.append(ruta)
        return "main"

    assert motivo_de_bloqueo("git -C ../integracion commit -m x", rama_de)
    assert consultadas == ["../integracion"]


def _correr_hook(entrada: str | dict, cwd: Path) -> subprocess.CompletedProcess[str]:
    datos = entrada if isinstance(entrada, str) else json.dumps(entrada)
    return subprocess.run(
        [sys.executable, str(_HOOK)],
        input=datos,
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=60,
    )


def _repo_en_rama(raiz: Path, rama: str) -> Path:
    subprocess.run(["git", "init", "-q", "-b", rama, str(raiz)], check=True)
    return raiz


def test_el_hook_bloquea_con_exit_2_y_motivo_en_stderr(tmp_path: Path) -> None:
    repo = _repo_en_rama(tmp_path / "repo", "feat/x")
    entrada = {"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "git rebase main"}}
    resultado = _correr_hook(entrada, repo)
    assert resultado.returncode == 2
    assert "rebase" in resultado.stderr


def test_el_hook_lee_la_rama_real_del_cwd(tmp_path: Path) -> None:
    en_main = _repo_en_rama(tmp_path / "en_main", "main")
    en_feature = _repo_en_rama(tmp_path / "en_feature", "feat/x")
    comando = {"command": "git commit --allow-empty -m x"}

    bloqueado = _correr_hook({"tool_name": "Bash", "cwd": str(en_main), "tool_input": comando}, en_main)
    permitido = _correr_hook({"tool_name": "PowerShell", "cwd": str(en_feature), "tool_input": comando}, en_feature)

    assert bloqueado.returncode == 2
    assert "main" in bloqueado.stderr
    assert permitido.returncode == 0, permitido.stderr


def test_el_hook_deja_pasar_entrada_ilegible(tmp_path: Path) -> None:
    # Una entrada que no es JSON no viene de un comando: bloquearla frenaría TODO Bash
    # de la sesión por un fallo del harness, no por una regla del repo.
    resultado = _correr_hook("esto no es json", tmp_path)
    assert resultado.returncode == 0
    assert "guard_git" in resultado.stderr
