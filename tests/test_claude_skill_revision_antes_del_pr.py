"""Ancla de la skill de Claude Code ``.claude/skills/revision-antes-del-pr/``.

La skill lista las familias de defectos que CodeRabbit repitió más en este repo y, para cada
una, la primitiva que ya la resuelve. Se pudre en silencio de dos maneras: se renombra una
primitiva y la skill manda a usar algo que no existe, o ``.gitignore`` vuelve a tapar la
carpeta y la skill deja de viajar con el repo.

Codex y Antigravity buscan las skills del proyecto en ``.agents/skills/``. Ahí vive un puntero, no
una copia: dos textos de la misma skill se separan. Solo se repite la cabecera, que es lo que cada
herramienta usa para decidir cuándo activarla, y acá se exige que sea idéntica.

**Límite:** verifica que lo citado exista, no que la lista de familias siga siendo la más
frecuente. Para eso hay que repetir la medición (``evidencia.md``, «Cómo actualizarla»).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

_RAIZ = Path(__file__).resolve().parent.parent
_CARPETA = _RAIZ / ".claude" / "skills" / "revision-antes-del-pr"
_SKILL = _CARPETA / "SKILL.md"
_EVIDENCIA = _CARPETA / "evidencia.md"
_PUNTERO = _RAIZ / ".agents" / "skills" / "revision-antes-del-pr" / "SKILL.md"

_FAMILIAS = (
    "Afirmar más de lo que se comprobó",
    "Cancelación y limpieza a medias",
    "Tomar lo desconocido por bueno",
    "Decidir con un dato que ya cambió",
    "Mirar otra fuente que la herramienta real",
    "Mensajes que no le sirven al usuario",
    "Texto y formatos leídos a medias",
    "Tests que pasan por el motivo equivocado",
    "Rutas, enlaces y nombres en Windows",
    "Plazos y topes",
    "Registros de fallo sin etapa",
    "Secretos y datos de la cuenta",
)


def _cabecera_y_cuerpo(archivo: Path = _SKILL) -> tuple[dict[str, str], str]:
    texto = archivo.read_text(encoding="utf-8")
    assert texto.startswith("---\n"), "falta el frontmatter"
    cabecera, cuerpo = texto[4:].split("\n---\n", 1)
    return yaml.safe_load(cabecera), cuerpo


def test_frontmatter_de_la_skill_coincide_con_su_carpeta() -> None:
    campos, _ = _cabecera_y_cuerpo()
    assert set(campos) == {"name", "description"}
    assert campos["name"] == _CARPETA.name
    assert 0 < len(campos["description"]) <= 1024


def test_puntero_para_codex_y_antigravity_lleva_a_la_misma_skill() -> None:
    original, _ = _cabecera_y_cuerpo()
    campos, cuerpo = _cabecera_y_cuerpo(_PUNTERO)
    assert campos == original
    assert f"`{_SKILL.relative_to(_RAIZ).as_posix()}`" in cuerpo
    assert not re.search(r"^### ", cuerpo, re.MULTILINE), "el puntero copió las familias en vez de señalarlas"


def test_agents_md_nombra_la_skill_para_los_demas_agentes() -> None:
    assert f"`{_SKILL.relative_to(_RAIZ).as_posix()}`" in (_RAIZ / "AGENTS.md").read_text(encoding="utf-8")


def test_familias_de_la_skill_y_de_la_evidencia_son_las_mismas() -> None:
    _, cuerpo = _cabecera_y_cuerpo()
    en_la_skill = tuple(re.findall(r"^### \d+\. (.+)$", cuerpo, re.MULTILINE))
    en_la_evidencia = tuple(re.findall(r"^\| \d+ \| ([^|]+?) \|", _EVIDENCIA.read_text(encoding="utf-8"), re.MULTILINE))
    assert en_la_skill == _FAMILIAS
    assert en_la_evidencia == _FAMILIAS


def test_simbolos_citados_por_la_skill_existen_en_su_archivo() -> None:
    _, cuerpo = _cabecera_y_cuerpo()
    referencias = re.findall(r"`([\w./-]+\.py):(\w+)`", cuerpo)
    assert len(referencias) >= 10, "la skill dejó de señalar las primitivas del repo"
    faltantes = []
    for ruta, simbolo in referencias:
        archivo = _RAIZ / ruta
        patron = re.compile(rf"^\s*(?:class|def|async def)\s+{simbolo}\b|^{simbolo}\s*[:=]", re.MULTILINE)
        if not archivo.is_file() or not patron.search(archivo.read_text(encoding="utf-8")):
            faltantes.append(f"{ruta}:{simbolo}")
    assert not faltantes, f"la skill cita símbolos que ya no existen: {faltantes}"


@pytest.mark.parametrize("archivo", [_SKILL, _PUNTERO], ids=["skill", "puntero"])
def test_rutas_citadas_por_la_skill_existen(archivo: Path) -> None:
    _, cuerpo = _cabecera_y_cuerpo(archivo)
    rutas = set(
        re.findall(r"`((?:sky_claw|tests|docs|scripts|\.github|\.claude)/[\w./-]+?\.(?:py|md))(?::\w+)?`", cuerpo)
    )
    assert rutas
    faltantes = sorted(ruta for ruta in rutas if not (_RAIZ / ruta).is_file())
    assert not faltantes, f"la skill cita rutas que ya no existen: {faltantes}"


@pytest.mark.skipif(shutil.which("git") is None or not (_RAIZ / ".git").exists(), reason="distribución sin git")
@pytest.mark.parametrize("archivo", [_SKILL, _EVIDENCIA, _PUNTERO], ids=["skill", "evidencia", "puntero"])
def test_gitignore_versiona_la_skill(archivo: Path) -> None:
    # Sin los GIT_* heredados (un hook los exporta): si no, git podría mirar otro repositorio.
    entorno = {clave: valor for clave, valor in os.environ.items() if not clave.startswith("GIT_")}
    resultado = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", archivo.relative_to(_RAIZ).as_posix()],
        cwd=_RAIZ,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=entorno,
    )
    assert resultado.returncode in (0, 1), f"git no pudo decidir: {resultado.returncode} {resultado.stderr}"
    assert resultado.returncode == 1, "quedó ignorado: la skill no entraría al repo"
