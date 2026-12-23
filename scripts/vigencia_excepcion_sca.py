"""Falla cuando la excepción SCA temporal de Pillow deja de corresponder.

El job «Security Scan» ignora un único aviso en la auditoría del extra ``native-parallax`` porque no tiene
versión corregida. Este script recibe el informe de ``pip-audit --format json`` hecho SIN esa excepción y corta
el CI en cuanto la excepción sobra: salió el arreglo, el aviso ya no se reporta o se venció el plazo.

No reemplaza a la auditoría: sólo puede agregar un rojo, nunca tapar un aviso.

Uso: python scripts/vigencia_excepcion_sca.py INFORME.json
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

PAQUETE = "pillow"
AVISO = "CVE-2026-137940"
#: Último día (UTC) en que vale la excepción. Renovarla es una decisión del propietario.
VENCE = date(2027, 1, 31)


def motivo_de_retiro(informe: dict[str, Any], hoy: date) -> str | None:
    """Por qué hay que retirar la excepción, o ``None`` si sigue vigente."""
    if hoy > VENCE:
        return f"venció el {VENCE.isoformat()}"
    vulnerabilidades = [
        vuln
        for dependencia in informe["dependencies"]
        if dependencia["name"].lower() == PAQUETE
        for vuln in dependencia.get("vulns", [])
        if AVISO in {vuln["id"], *vuln["aliases"]}
    ]
    if not vulnerabilidades:
        return "pip-audit ya no reporta el aviso"
    corregidas = sorted({version for vuln in vulnerabilidades for version in vuln["fix_versions"]})
    if corregidas:
        return f"ya hay versión corregida: {', '.join(corregidas)}"
    return None


def main(argv: list[str]) -> int:
    informe = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    motivo = motivo_de_retiro(informe, datetime.now(UTC).date())
    if motivo is None:
        print(f"Excepción de {PAQUETE} ({AVISO}) vigente: sin versión corregida, vence el {VENCE.isoformat()}.")
        return 0
    print(
        f"::error::La excepción de {PAQUETE} ({AVISO}) ya no corresponde: {motivo}. "
        "Actualizar los locks si hay arreglo y retirar la excepción de ci.yml, este script y "
        "tests/test_excepcion_sca_pillow.py."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
