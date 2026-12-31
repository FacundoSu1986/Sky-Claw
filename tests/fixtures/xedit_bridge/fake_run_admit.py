"""``run_admit.py`` falso del xEdit Bridge para tests (solo stdlib).

El escenario sale del ``config.json`` (``argv[1]``). Registra los argumentos recibidos en
``admit_args.json`` para que el test verifique que Sky-Claw pasó su propio MO2 y perfil.
"""

import json
import os
import sys
import time
from pathlib import Path

CONFIG = Path(sys.argv[1])
_CONFIG_DATA = json.loads(CONFIG.read_text(encoding="utf-8"))
ESCENARIO = _CONFIG_DATA["escenario"]
CONFIG.with_name("admit_args.json").write_text(json.dumps(sys.argv[2:]), encoding="utf-8")
CONFIG.with_name("entorno_admit.json").write_text(
    json.dumps(
        {
            "TEMP": os.environ.get("TEMP"),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT"),
            "heredados_prohibidos": sorted(
                k for k in ("SKYCLAW_SECRET_CANARY", "OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY") if k in os.environ
            ),
            "cwd": os.getcwd(),
        }
    ),
    encoding="utf-8",
)
if ESCENARIO in {"v20_recibo_roto", "fallo_7", "diagnostico"}:
    sys.stderr.buffer.write("Diagnóstico local Ñ".encode("cp1252"))
if ESCENARIO == "v20_recibo_roto":
    with CONFIG.with_name("testigo").open("ab") as testigo:
        testigo.write(b"copia")
if ESCENARIO in {"cp1252", "v20_recibo_roto", "fallo_7"}:
    # JSON válido salvo por los bytes de la salida, incluso si Python arrancó en modo UTF-8.
    sys.stdout.buffer.write(json.dumps({"ok": True, "perfil": "Ñandú"}, ensure_ascii=False).encode("cp1252"))
    sys.exit(7 if ESCENARIO == "fallo_7" else 0)
if ESCENARIO == "texto_sin_escapar":
    # Verificar la opción explícita incluso en sistemas donde UTF-8 ya es el valor por defecto.
    assert sys.flags.utf8_mode and "utf8" in sys._xoptions
    print(json.dumps({"ok": True, "mo2_profile": "Perfil Ñandú"}, ensure_ascii=False))
    sys.exit(0)
if "--snapshot" in sys.argv:
    print(json.dumps({"ok": True, "snapshot_id": "a" * 16, "count": 1, "load_order": ["Skyrim.esm"]}))
    sys.exit(0)
PLUGIN = sys.argv[sys.argv.index("--plugin") + 1]

if ESCENARIO == "colgado":
    time.sleep(600)
if ESCENARIO == "descontrolado":
    flood_bytes = int(_CONFIG_DATA.get("flood_bytes", 65536))
    sys.stderr.write("A" * flood_bytes)
    sys.stderr.flush()
    time.sleep(60)
if ESCENARIO == "no_json":
    print("Traceback (most recent call last): boom")
    sys.exit(1)
if ESCENARIO == "master_faltante":
    print(
        json.dumps(
            {
                "ok": False,
                "error": "ValueError: missing masters (not in overwrite, enabled mods or game Data): Absent.esm",
            }
        )
    )
    sys.exit(1)
resultado = {
    "ok": True,
    "admission_id": "20261111-000000-abcdef",
    "target": PLUGIN,
    "closure": ["Skyrim.esm", "Update.esm", PLUGIN],
    "copied": [PLUGIN],
    "reused": ["Skyrim.esm", "Update.esm"],
    "replaced": [],
    "data": "C:/bridge/Admitidos/Data",
    "mo2_profile": "Perfil Ñandú",
}
print(json.dumps(resultado))
