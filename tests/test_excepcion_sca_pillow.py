"""Ancla de la excepción SCA temporal de Pillow en el job «Security Scan» de CI.

``pillow`` 13.0.0 (sólo en el extra ``native-parallax``) tiene CVE-2026-137940 y no hay versión corregida. CI
ignora ese aviso, y sólo ese, en la auditoría del lock del extra.

La propiedad: *la excepción vale sólo mientras el aviso exista, no tenga arreglo, no haya vencido y el código
vulnerable siga sin usarse*. Las tres primeras las decide ``scripts/vigencia_excepcion_sca.py``, que CI corre
después de la auditoría; la última, el censo de este archivo. Qué pasos y qué avisos admite cada workflow lo
congela por igualdad ``tests/test_estado_ooda.py``.

Al retirar la excepción se borran juntos el paso de CI, el script y este archivo.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import vigencia_excepcion_sca as vigencia

RAIZ = Path(__file__).resolve().parents[1]
ANTES_DE_VENCER = vigencia.VENCE - timedelta(days=1)


def _informe(
    *, paquete: str = "pillow", aviso: str = vigencia.AVISO, alias: str = "GHSA-x", corregidas: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Un informe con la forma real de ``pip-audit --format json`` (2.10.1)."""
    vuln = {"id": aviso, "fix_versions": list(corregidas), "aliases": [alias], "description": "…"}
    return {
        "dependencies": [
            {"name": "numpy", "version": "2.4.6", "vulns": []},
            {"name": paquete, "version": "13.0.0", "vulns": [vuln]},
        ],
        "fixes": [],
    }


@pytest.mark.parametrize(
    "informe",
    [_informe(), _informe(paquete="Pillow"), _informe(aviso="GHSA-y", alias=vigencia.AVISO)],
    ids=["por_id", "nombre_en_mayuscula", "por_alias"],
)
@pytest.mark.parametrize("hoy", [ANTES_DE_VENCER, vigencia.VENCE])
def test_la_excepcion_sigue_vigente_sin_arreglo_y_dentro_del_plazo(informe: dict[str, Any], hoy: date) -> None:
    assert vigencia.motivo_de_retiro(informe, hoy) is None


@pytest.mark.parametrize(
    ("informe", "hoy", "fragmento"),
    [
        (_informe(corregidas=("13.0.1",)), ANTES_DE_VENCER, "13.0.1"),
        (_informe(), vigencia.VENCE + timedelta(days=1), "venció"),
        (_informe(aviso="CVE-2099-1"), ANTES_DE_VENCER, "ya no reporta"),
        (_informe(paquete="otro"), ANTES_DE_VENCER, "ya no reporta"),
        ({"dependencies": [], "fixes": []}, ANTES_DE_VENCER, "ya no reporta"),
    ],
    ids=["salio_el_arreglo", "vencida", "otro_aviso", "otro_paquete", "informe_vacio"],
)
def test_la_excepcion_se_retira_en_cuanto_deja_de_corresponder(
    informe: dict[str, Any], hoy: date, fragmento: str
) -> None:
    motivo = vigencia.motivo_de_retiro(informe, hoy)
    assert motivo is not None and fragmento in motivo


@pytest.mark.parametrize(("corregidas", "codigo"), [((), 0), (("13.0.1",), 1)])
def test_el_script_traduce_la_decision_a_codigo_de_salida(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, corregidas: tuple[str, ...], codigo: int
) -> None:
    monkeypatch.setattr(vigencia, "VENCE", date.max)
    ruta = tmp_path / "informe.json"
    ruta.write_text(json.dumps(_informe(corregidas=corregidas)), encoding="utf-8")
    assert vigencia.main([str(ruta)]) == codigo


def test_sin_informe_el_script_falla_y_no_da_por_vigente_la_excepcion(tmp_path: Path) -> None:
    """Si ``pip-audit`` no llegó a escribir el informe, el paso queda en rojo."""
    with pytest.raises(FileNotFoundError):
        vigencia.main([str(tmp_path / "no_existe.json")])


def test_ci_controla_la_vigencia_justo_despues_de_auditar_y_sin_tolerar_fallos() -> None:
    ci = yaml.safe_load((RAIZ / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    pasos = ci["jobs"]["security"]["steps"]
    corridas = [str(paso.get("run", "")) for paso in pasos]

    auditoria = next(i for i, run in enumerate(corridas) if f"--ignore-vuln {vigencia.AVISO}" in run)
    control = pasos[auditoria + 1]
    # El script va último: en PowerShell el código de salida del paso es el del último comando.
    assert str(control["run"]).strip().splitlines()[-1].startswith("python scripts/vigencia_excepcion_sca.py ")
    assert "continue-on-error" not in control and "if" not in control


def test_ningun_codigo_propio_usa_el_modulo_vulnerable() -> None:
    """La excepción se justifica porque ``ImageMath`` no se usa: el primer uso la invalida."""
    usos = [
        ruta.relative_to(RAIZ).as_posix()
        for carpeta in ("sky_claw", "scripts")
        for ruta in sorted((RAIZ / carpeta).rglob("*.py"))
        if "ImageMath" in ruta.read_text(encoding="utf-8")
    ]
    assert usos == []
