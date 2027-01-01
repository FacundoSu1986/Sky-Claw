"""Ancla del contrato de argumentos CLI de los lanzadores de herramientas.

Por qué existe: cuatro runners salieron a producción pasando flags que las
herramientas **no declaran**, y ningún gate lo atajó. Verificado contra el código
fuente de cada herramienta:

- LOOT (`src/gui/qt/main.cpp`) declara ``--game``, ``--game-path``,
  ``--loot-data-path`` y ``--auto-sort``. El repo pasaba ``--sort``, que no
  existe: ``QCommandLineParser`` rechaza opciones desconocidas. Y lo pasaba desde
  **dos** lanzadores distintos (`local/loot/cli.py` y `app/core/windows_interop.py`),
  el patrón exacto de "dos superficies, un recurso" de `AGENTS.md`.
- Wrye Bash (`Mopy/bash/barg.py`) declara ``-b``/``--backup`` como
  ``action='store_true'`` (*"Backup all Wrye Bash settings to an archive file"*,
  con el destino aparte en ``-f``/``--filename``). El repo lo usaba creyendo que
  construía el parche, y le pasaba el nombre del .esp como valor: ``-b`` no toma
  valor y el parser no declara posicionales, así que ``parse_args()`` abortaba.
  **No existe ningún flag que construya el Bashed Patch.**
- BodySlide (`src/bodyslide/BodySlideApp.cpp::OnCmdLineParsed`, con el descriptor
  en `BodySlideApp.h::g_cmdLineDesc`, upstream v6.2.0 ``99103c3``) declara ``gbuild``,
  ``b``/build (outfits/conjunto), ``f``/filter, ``regex``, ``t``/targetdir,
  ``p``/preset (nombre o ``ruta.xml[?nombre]``), ``tri``, ``conformaddons``,
  ``q``/quiet y ``preview`` como nombres CORTOS de `wxCmdLineParser` — de ahí el
  guion simple en ``-gbuild``/``-t``. Sky-Claw pasa ``-gbuild``/``-t``/``-p``/``-tri``
  y ``-q`` (con capacidad VERIFICADA); NO emite ``-b``/``-f``/``-regex``/
  ``-conformaddons``/``-preview`` por defecto (flags declarados upstream pero fuera
  del contrato aprobado). El repo pasa ``-b``/``-o``: ambos se estimaban inválidos
  con la fuente vieja; v6.2.0 los declaró — Sky-Claw los excluye del contrato.
- Pandora (README oficial, "Startup Arguments") declara ``--output``/``-o``,
  ``--auto_run``, ``--auto_close``, ``--tesv``. El repo agregaba ``--game`` y
  ``--auto``, que no existen.
- DynDOLOD/TexGen (``dyndolod.info/Help/Command-Line-Argument``, doc del paquete
  ``Docs/DynDOLOD-Shortcut.txt`` y strings del binario — PE Subsystem 2, GUI): el
  repo pasaba ``-game SSE``, ``-p <preset>``, ``-t`` pelado y ``--expert``. El
  parser que ambos binarios heredan de xEdit (``xeInit.pas``) solo conoce el game
  mode como switch suelto (``-sse``/``-tes5vr``) y los ``-X:"ruta"`` con dos
  puntos; ``--expert`` no es un argumento (se activa con ``Expert=1`` en el INI)
  y el preset se elige en el asistente GUI — la etapa 9 es asistida. Verificado
  por efecto en rig 2026-08-05 (``Game Mode: SSE``, ``Using Temp Path:``). xEdit
  (``xeInit.pas``: ``-T:``/``-P:``) emitía el vector correcto
  (``-SSE``/``-autoload``/``-autoexit``, anclado en ``test_xedit_quick_clean.py``);
  solo faltaba la procedencia declarada, que se agrega acá.

Por qué los tests previos no lo vieron: **muestreaban**. `test_pandora_runner.py`
afirmaba ``argv.count("--output") == 1``, lo cual pasa igual con dos flags
inventados al lado. Ver "La regla que más se viola" en `AGENTS.md`: un caso
escrito a mano para el flag que te acordaste no ataja al que no.

Estos tests **enumeran**: congelan el inventario de módulos que lanzan
subprocesos y exigen que cada lanzador de herramienta de terceros tenga
procedencia declarada. Un lanzador nuevo —o uno existente que empiece a spawnear—
rompe el ancla hasta que se le documente contra qué fuente se verificaron sus
flags.

Segunda ronda (revisión automática de PR #426), el mismo defecto en el propio
ancla y en el propio fix:

- El detector NO contaba ``subprocess.run``/``.call``/``.check_call``/
  ``.check_output`` ni ``os.system``/``.popen`` — 9 spawns reales en
  `windows_interop.py`, `_process.py` y `file_permissions.py` quedaban fuera del
  inventario que este archivo dice congelar.
- `test_todo_lanzador_de_herramienta_declara_procedencia` solo validaba que las
  entradas YA EXISTENTES de `PROCEDENCIA_DE_FLAGS` no estuvieran vacías — un
  lanzador nuevo podía sumarse a `LANZADORES_ESPERADOS` sin declarar procedencia
  y el test seguía en verde.
- El propio fix de LOOT dejó un segundo flag inventado sin corregir:
  ``--update-masterlist`` tampoco es un flag real de LOOT (mismo
  `src/gui/qt/main.cpp`) — arreglar `--sort` sin verificar el flag de al lado
  fue, otra vez, el defecto de "arreglar un hermano y no al otro".
- Pandora quedó sin ningún flag de automatización tras quitar los inventados:
  peor que antes, porque el proceso queda esperando en GUI hasta el timeout.
"""

from __future__ import annotations

import ast
import pathlib
import subprocess
import sys
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from sky_claw.local.tools.bodyslide_runner import BodySlideConfig, BodySlideRunner

# Import a nivel de módulo (el resto del archivo importa dyndolod dentro de cada
# test) porque `@parametrize` se evalúa en tiempo de colección: es lo que hace que
# la enumeración de los switches administrados SALGA del código en vez de ser una
# tercera lista escrita a mano que puede desalinearse en silencio.
from sky_claw.local.tools.dyndolod_runner import _GAME_MODES_ADMINISTRADOS, _LETRAS_ADMINISTRADAS, ReadinessMode
from sky_claw.local.tools.output_targets import HerramientaDynDOLOD
from sky_claw.local.tools.pandora_runner import PandoraConfig, PandoraRunner
from sky_claw.local.tools.wrye_bash_runner import (
    WryeBashConfig,
    WryeBashHeadlessUnsupportedError,
    WryeBashRunner,
)

RAIZ = pathlib.Path(__file__).resolve().parents[1]
PAQUETE = RAIZ / "sky_claw"

#: Funciones que crean un proceso externo, sin necesitar resolver el alias del
#: módulo que las expone. `run_capture` es el helper propio (`local/tools/_process.py`);
#: el resto son las primitivas de asyncio/subprocess cuyo nombre de atributo no
#: coincide con ningún método de dominio del repo (a diferencia de `run`, ver abajo).
FUNCIONES_LANZADORAS = {
    "create_subprocess_exec",
    "create_subprocess_shell",
    "run_capture",
    "Popen",
}

#: `subprocess.run`/`.call`/`.check_call`/`.check_output` y `os.system`/`.popen`
#: SÍ necesitan resolver el alias del módulo importado: `.run(...)` a secas
#: matchea de más — el repo tiene decenas de `preflight.run()`, `daemon.run()`,
#: `flow.run()` que no lanzan ningún proceso. Sin este alias-tracking, agregar
#: "run" a `FUNCIONES_LANZADORAS` infla el inventario con falsos positivos y
#: rompe el propósito del ancla (señalado en revisión: PR #426).
ATRIBUTOS_DE_SUBPROCESS = {"run", "call", "check_call", "check_output"}
ATRIBUTOS_DE_OS = {"system", "popen"}


def _alias_de_modulo(arbol: ast.AST, modulo: str) -> set[str]:
    """Nombres bajo los que `arbol` importa `modulo` entero (`import X as Y` → `{Y}`).

    Solo cubre ``import X``/``import X as Y``. ``from X import atributo`` se
    resuelve aparte en :func:`_nombres_directos_de`, porque ahí el nombre local
    apunta a la FUNCIÓN, no al módulo — mezclarlos en un solo set produciría
    falsos negativos (`from subprocess import run` nunca matchea `base in alias`
    porque no hay `base`, es una llamada a secas) o falsos positivos si se
    tratara como alias de módulo.
    """
    alias: set[str] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            for nombre in nodo.names:
                if nombre.name == modulo:
                    alias.add(nombre.asname or modulo)
    return alias


def _nombres_directos_de(arbol: ast.AST, modulo: str, atributos: set[str]) -> set[str]:
    """Nombres locales para ``from modulo import atributo [as alias]``.

    Sin esto, ``from subprocess import run`` seguido de ``run(['a'])`` evade el
    detector por completo: `_alias_de_modulo` solo mira `ast.Import`, nunca
    `ast.ImportFrom` (hallazgo de revisión automática, PR #426) — el spawn más
    fácil de introducir por accidente quedaba fuera del inventario que este
    archivo dice congelar.
    """
    nombres: set[str] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.ImportFrom) and nodo.module == modulo:
            for alias in nodo.names:
                if alias.name in atributos:
                    nombres.add(alias.asname or alias.name)
    return nombres


#: Inventario congelado de módulos que lanzan procesos, con la cantidad exacta de
#: llamadas. Se congela el conteo y no solo el nombre: agregar un segundo spawn
#: dentro de un módulo ya listado es el punto de extensión más probable, y con un
#: set de nombres pasaría sin romper nada — que es exactamente cómo el segundo
#: lanzador de LOOT vivió en `windows_interop.py` sin que nadie lo notara.
LANZADORES_ESPERADOS = {
    # Infraestructura: lanzan procesos pero no cargan flags de herramientas de
    # terceros (helpers, brokers USVFS, wslpath, workers de prueba, utilidades
    # de sistema como taskkill/icacls/whoami).
    "sky_claw/app/agent/executor.py": 1,
    "sky_claw/app/core/vfs_orchestrator.py": 1,
    "sky_claw/app/security/file_permissions.py": 5,
    # PR-586A: `run_grandchild_probe` (probe nieto de la attestation) + la
    # primitive de sesión `run_brokered_process`, que spawnea el proceso que un
    # handler ALLOWLISTED declara en el payload firmado (no flags propios de
    # ninguna herramienta acá: el argv lo construye el daemon y este módulo solo
    # lo ejecuta). Synthesis, BodySlide y xEdit Fase A comparten el tercer
    # lanzador: ejecutan el argv validado y heredan el Job del worker. El cuarto
    # (NGIO) abre el cargador de SKSE del juego verificado, sin argumentos.
    "sky_claw/local/mo2/vfs_worker.py": 4,
    # Stage 6 arranca la copia admitida de MO2 con sólo ModOrganizer.exe como argv.
    "sky_claw/local/mo2/wb315_candidate_lab.py": 1,
    # G54 abre el ejecutable original sin argumentos. El motor de copia tiene su propio contrato.
    "sky_claw/local/mo2/wb315_stock.py": 1,
    # G58 relanza la GUI congelada propia (--mode gui ... --wait-pid) en la copia verificada.
    "sky_claw/local/mo2/wb315_sesion.py": 1,
    # Corre dentro de un Job lo que le pasan otros dos módulos, el compilador del auxiliar y el instalador del
    # puente (--mode install-vfs-bridge de este mismo ejecutable). No arma ningún argumento.
    "sky_claw/local/mo2/wb315_taller.py": 1,
    "sky_claw/local/tools/_process.py": 3,
    # T5-v2.1: el ejecutor del gate UIA lanza el HELPER de observación (mismo
    # intérprete, módulo propio) para poder matar y reapear una llamada COM
    # colgada. Es infraestructura, no un CLI de terceros: su argv es
    # [python, -m, sky_claw.local.tools.dyndolod_uia_helper, <dir>], sin flags
    # de ninguna herramienta de modding que verificar.
    "sky_claw/local/tools/dyndolod_uia_ejecutor.py": 1,
    # #661 P3: hermano del de arriba para el driver MUTANTE de la etapa 9
    # desatendida. Lanza SU worker descartable con el mismo patrón (mismo
    # intérprete, módulo propio, deadline duro): argv
    # [python, -m, sky_claw.local.tools.dyndolod_uia_driver_helper, <dir>], sin
    # flags de herramientas de terceros. Infra, no CLI de modding.
    "sky_claw/local/tools/dyndolod_uia_driver_ejecutor.py": 1,
    # `subprocess.run(["7z", ...])` para listar/extraer archives descargados
    # (xEdit/Pandora) con sandbox de zip-slip — utilidad de archivado, no el
    # CLI propio de ninguna herramienta de modding. Aterrizó en `main` (#418)
    # mientras este PR estaba abierto; detectado por el ancla al mergear, que
    # es exactamente el trabajo para el que existe.
    "sky_claw/local/tools_installer.py": 2,
    # GP2-P1: operator_verifier_bridge contiene un único subprocess.Popen dentro de
    # _TestOnlyVerifierLauncher. Ese spawn crea un child Python descartable
    # utilizado exclusivamente por los oráculos Win32 del verifier bridge para
    # probar IPC/lifecycle/peer auth. No construye argv para una herramienta de
    # modding de terceros y la composición productiva permanece fail-closed
    # mediante resolve_production_verifier_executable().
    "sky_claw/local/runtime_vault/operator_verifier_bridge.py": 1,
    # Infra: `wslpath` (create_subprocess_exec) y `subprocess.run(["taskkill", ...])`.
    # M3: el `create_subprocess_exec` legacy que lanzaba LOOT (`ModdingToolsAgent.run_loot`,
    # rutas hardcodeadas, sin lock/journal/testigo) se retiró; el único lanzador de LOOT
    # es `local/loot/cli.py` (ancla: tests/test_loot_lanzador_unico.py).
    "sky_claw/app/core/windows_interop.py": 2,
    # EXP-M4 (research-only): un único `subprocess.run(["git", "rev-parse", "HEAD"])`
    # para el bloque de reproducibilidad del reporte (SHA del head del worktree).
    # Infra de metadatos del propio repo: argv fijo sin flags de ninguna
    # herramienta de modding — no va en LANZADORES_DE_HERRAMIENTA ni en
    # PROCEDENCIA_DE_FLAGS.
    "sky_claw/local/native_parallax/research/run_exp_m4.py": 1,
    # EXP-M5 (research-only): un único `subprocess.run(["git", "rev-parse", "HEAD"])`
    # para atar el checkout del FULL al execution freeze declarado por `--frozen-ack`
    # (fail-closed antes de leer Cohort A). Mismo comando y misma naturaleza que la
    # entrada de run_exp_m4.py: infra de metadatos del propio repo, argv fijo sin
    # flags de ninguna herramienta de modding — no va en LANZADORES_DE_HERRAMIENTA
    # ni en PROCEDENCIA_DE_FLAGS.
    "sky_claw/local/native_parallax/research/run_exp_m5.py": 1,
    # Lanzadores de herramienta: cada uno debe tener entrada en PROCEDENCIA_DE_FLAGS.
    # Edge o Chrome en modo aplicación: la ventana donde se ve la GUI.
    "sky_claw/app/gui/ventana.py": 1,
    "sky_claw/app/gui/controllers/voz.py": 1,
    "sky_claw/local/loot/cli.py": 1,
    # M1: `local/loot/version.py` ya no lanza `LOOT.exe --version` (tomaba el mutex
    # global de LOOT); lee el VERSIONINFO del PE (`binary_version`).
    "sky_claw/local/mo2/vfs.py": 1,
    "sky_claw/local/tools/bodyslide_runner.py": 1,
    "sky_claw/local/tools/dyndolod_runner.py": 1,
    "sky_claw/local/tools/pandora_runner.py": 1,
    "sky_claw/local/tools/synthesis_runner.py": 1,
    # PR-3d (ADR 0019): un único `run_capture` lanza `dotnet` (restore / build / msbuild
    # -getProperty) para compilar patchers en la Fase 1.
    "sky_claw/local/tools/synthesis_compilacion.py": 1,
    # PR-3e (ADR 0019): un único `run_capture` lanza `git` (init / fetch / checkout / rev-parse) para
    # bajar un patcher de GitHub fijado por commit.
    "sky_claw/local/tools/synthesis_fuentes_git.py": 1,
    "sky_claw/local/tools/texconv_runner.py": 1,
    "sky_claw/local/tools/vramr_service.py": 1,
    # Le pregunta a cada Python instalado qué es. También arma el pedido al compilador GPL, que corre `wb315_taller`.
    "sky_claw/local/mo2/wb315_compilacion.py": 1,
    # ADR 0018: un único `run_capture` lanza el xEdit Bridge (run_mcp.py / run_admit.py).
    "sky_claw/local/tools/xedit_bridge_client.py": 1,
    "sky_claw/local/xedit/runner.py": 1,
}

#: Subconjunto de `LANZADORES_ESPERADOS` que lanza una herramienta de terceros
#: (no infraestructura pura) y por lo tanto DEBE tener entrada en
#: `PROCEDENCIA_DE_FLAGS`. Separado del dict de arriba porque la pertenencia a
#: este set es una decisión de clasificación, no algo derivable del conteo de
#: llamadas — un módulo puede spawnear una sola vez y aun así ser infra
#: (`vfs_worker.py`) o spawnear para un tercero (`pandora_runner.py`).
LANZADORES_DE_HERRAMIENTA = frozenset(
    {
        "sky_claw/app/gui/ventana.py",
        "sky_claw/app/gui/controllers/voz.py",
        "sky_claw/local/loot/cli.py",
        "sky_claw/local/mo2/vfs.py",
        "sky_claw/local/mo2/wb315_compilacion.py",
        "sky_claw/local/tools/bodyslide_runner.py",
        "sky_claw/local/tools/dyndolod_runner.py",
        "sky_claw/local/tools/pandora_runner.py",
        "sky_claw/local/tools/synthesis_runner.py",
        "sky_claw/local/tools/synthesis_compilacion.py",
        "sky_claw/local/tools/synthesis_fuentes_git.py",
        "sky_claw/local/tools/texconv_runner.py",
        "sky_claw/local/tools/vramr_service.py",
        "sky_claw/local/xedit/runner.py",
        "sky_claw/local/tools/wrye_bash_runner.py",
        "sky_claw/local/tools/xedit_bridge_client.py",
    }
)

#: Módulos que construyen un vector de argumentos para una herramienta de
#: terceros. Cada uno declara **contra qué fuente** se verificaron sus flags.
#:
#: La procedencia no es decorativa: los tres informes externos que motivaron esta
#: auditoría afirmaban flags distintos entre sí, todos con confianza y ninguno con
#: cita verificable. Lo único que resolvió las disputas fue leer el parser de cada
#: herramienta. Un runner sin procedencia es un runner que nadie verificó.
PROCEDENCIA_DE_FLAGS = {
    "sky_claw/app/gui/controllers/voz.py": (
        "ggml-org/whisper.cpp b5907 — examples/cli/cli.cpp, whisper_params_parse y salida a stdout. "
        "Verificados -m, -l, -np, -nt, -ng, -sns, --prompt, -otxt, -of - y el WAV por stdin (-). "
        "Ejecutado en Linux y con el binario oficial de Windows x64 bajo Wine."
    ),
    "sky_claw/app/gui/ventana.py": (
        "Chromium — cada interruptor buscado en los binarios oficiales de Edge 159.0.4402.72 y Chrome for Testing "
        "159.0.8154.112 (Linux, 2026-12-22). Están en los dos salvo --no-default-browser-check (sólo Chrome) y la "
        "feature msForceBrowserSignIn (sólo Edge): cada uno recibe la suya. EJECUTADO con ese Edge: abre sin "
        "bienvenida y recuerda tamaño y posición. Pendiente en Windows"
    ),
    "sky_claw/local/loot/cli.py": "loot/loot — src/gui/qt/main.cpp (opciones Qt declaradas)",
    "sky_claw/local/tools/bodyslide_runner.py": (
        "ousnius/BodySlide-and-Outfit-Studio — src/bodyslide/BodySlideApp.cpp::OnCmdLineParsed "
        "(tag v6.2.0 99103c3), descriptor g_cmdLineDesc"
    ),
    "sky_claw/local/tools/pandora_runner.py": (
        "Monitor221hz/Pandora-Behaviour-Engine-Plus — README, sección 'Startup Arguments' "
        "(el vector lo arma `pandora_lanzador.argv_de_pandora`, el mismo que usa el worker bajo MO2)"
    ),
    "sky_claw/local/tools/wrye_bash_runner.py": (
        "wrye-bash/wrye-bash — Mopy/bash/barg.py: no existe flag de build headless"
    ),
    # SIN VERIFICAR — pendientes de contrastar contra fuente. Se declaran
    # explícitamente para que la deuda sea visible en vez de silenciosa.
    "sky_claw/local/mo2/vfs.py": "SIN VERIFICAR — MO2 `-p` / `moshortcut://`",
    "sky_claw/local/mo2/wb315_compilacion.py": (
        "CPython 3.11 — docs.python.org/3.11/using/cmdline.html (-I, -B, -X utf8, -c), EJECUTADOS en Linux por "
        "tests/test_wb315_compilacion.py. auxiliares/wb315/compilar.py del commit que fija wb315_receta (--lectura, "
        "--descargar, --pypi, --destino), leídos por su propio parser en esa misma prueba. Pendiente en Windows"
    ),
    "sky_claw/local/tools/dyndolod_runner.py": (
        "DynDOLOD — dyndolod.info/Help/Command-Line-Argument + Docs/DynDOLOD-Shortcut.txt "
        "del paquete + strings del binario (Subsystem=2, GUI); verificado por efecto en los "
        "rigs commiteados docs/validation/2026-09-13_pr580_real_rig/ (T5: el backslash final "
        "duplicado por list2cmdline se tolera y normaliza en -o:/-d:/-m:/-t:) y "
        "docs/validation/2026-09-10_t5v2_dyndolod_stage9.md"
    ),
    "sky_claw/local/tools/synthesis_runner.py": (
        "Mutagen-Modding/Synthesis, tag 0.36.6 (d8150fb) — Synthesis.Bethesda.CLI/Program.cs "
        "(verbo run-pipeline), Synthesis.Bethesda.Execution/Commands/RunPatcherPipelineCommand.cs "
        "(-o/-s/-p/-d/-l/-e/-r/-m/-t/--BlockBuildingWithinMo2/--Shortcircuit), "
        "RunPipelineCliModule.cs (bug --ExtraDataFolder no inyectado ⇒ requiere cwd), "
        "RunPatcherPipeline.cs y RunPersistencePreparer.cs (-m Text exige -r directorio), "
        "DotNetCommandPathProvider.cs (DotNetPathOverride); pendiente rig Windows con .NET 10 SDK (ADR 0019)"
    ),
    "sky_claw/local/tools/texconv_runner.py": (
        "microsoft/DirectXTex, tag may2026 — Texconv/texconv.cpp (tabla de opciones: -f, -m, -y, -o; "
        "no existe --mipmap-mode) y EJECUTADO con el binario oficial en Windows "
        "(tests/test_texconv_real.py, ADR 0014 «Actualización de NP-E0b»)"
    ),
    "sky_claw/local/tools/vramr_service.py": "SIN VERIFICAR — VRAMr se distribuye como scripts PowerShell en Nexus",
    "sky_claw/local/xedit/runner.py": (
        "TES5Edit/TES5Edit — xEdit/xeInit.pas (-T:/-P:, game mode); tes5edit.github.io/docs "
        "2-overview (-D: Data dir, -R: log filename) y 18-whatsnew 4.0.2 (-autoexit en modo Script)"
    ),
    "sky_claw/local/tools/synthesis_compilacion.py": (
        "dotnet/sdk 10.0 — learn.microsoft.com dotnet-restore (--configfile: solo ese archivo, sin la "
        "jerarquía de NuGet.Config; --disable-build-servers), dotnet-build (--no-restore, --no-incremental, "
        "-c, -o) y MSBuild -getProperty; CETCompat=false por Synthesis Directory.Build.props 0.36.6. "
        "EJECUTADO con el SDK 10.0.404 en el rig (s5/evidence/PR3D_BUILD_FASE1_2026-11-23.md: build real, "
        "AssemblyName evaluado y control NU1301 que prueba el aislamiento de --configfile)"
    ),
    "sky_claw/local/tools/synthesis_fuentes_git.py": (
        "git-scm.com/docs 2.51 — git-config (core.symlinks, core.longpaths, protocol.allow / "
        "protocol.<name>.allow, submodule.recurse, credential.helper vacío, core.fsmonitor), git (-c, -C; "
        "GIT_CONFIG_NOSYSTEM, GIT_CONFIG_GLOBAL, GIT_TERMINAL_PROMPT), git-fetch (--depth, --no-tags, "
        "--no-recurse-submodules; fetch por SHA completo), git-checkout (--detach FETCH_HEAD) y git-rev-parse. "
        "EJECUTADO contra GitHub real con git 2.51.1 en el rig (solo descarga, autorizada por el propietario: "
        "Synthesis-Collective/FaceFixer por SHA; s5/evidence/PR3E_FUENTES_GIT_2026-11-23.md)"
    ),
    "sky_claw/local/tools/xedit_bridge_client.py": (
        "xEdit Bridge 1.6.0 (23cafcf) — consola del operador bridge.py y xedit_bridge/cli.py, "
        "run_admit.py --snapshot --language, xedit_job sobre la misma sesión MCP. "
        "Compatible con xEdit Bridge 1.1.0 — run_admit.py (argparse: config posicional, --mo2 'MO2 instance folder (the "
        "one with ModOrganizer.ini)', --profile, --plugin), xedit_bridge/mcp_server.py (initialize, "
        "tools/call xedit_check, _text_result: isError = not ok) y el arranque -I -S -B de su "
        "codex-mcp.example.toml; EJECUTADO contra la instalación (tests/test_xedit_bridge_smoke_real.py)"
    ),
}


def _es_llamada_lanzadora(
    func: ast.expr,
    alias_subprocess: set[str],
    alias_os: set[str],
    nombres_directos: set[str],
) -> bool:
    """``asyncio.create_subprocess_exec(...)``, ``subprocess.run(...)``,
    ``from subprocess import run; run(...)``, etc."""
    if isinstance(func, ast.Attribute):
        if func.attr in FUNCIONES_LANZADORAS:
            return True
        base = func.value.id if isinstance(func.value, ast.Name) else None
        if func.attr in ATRIBUTOS_DE_SUBPROCESS and base in alias_subprocess:
            return True
        return func.attr in ATRIBUTOS_DE_OS and base in alias_os
    return isinstance(func, ast.Name) and (func.id in FUNCIONES_LANZADORAS or func.id in nombres_directos)


def _contar_lanzamientos(arbol: ast.AST) -> int:
    alias_subprocess = _alias_de_modulo(arbol, "subprocess")
    alias_os = _alias_de_modulo(arbol, "os")
    nombres_directos = _nombres_directos_de(arbol, "subprocess", ATRIBUTOS_DE_SUBPROCESS) | _nombres_directos_de(
        arbol, "os", ATRIBUTOS_DE_OS
    )
    return sum(
        1
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call) and _es_llamada_lanzadora(nodo.func, alias_subprocess, alias_os, nombres_directos)
    )


def _lanzadores_por_modulo() -> dict[str, int]:
    encontrados: dict[str, int] = {}
    for archivo in PAQUETE.rglob("*.py"):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=str(archivo))
        cantidad = _contar_lanzamientos(arbol)
        if cantidad:
            encontrados[archivo.relative_to(RAIZ).as_posix()] = cantidad
    return encontrados


def _contar(fuente: str) -> int:
    return _contar_lanzamientos(ast.parse(fuente))


# --------------------------------------------------------------------------- #
# El detector
# --------------------------------------------------------------------------- #


def test_detector_reconoce_las_formas_de_lanzar_un_proceso() -> None:
    """El ancla no sirve si se la esquiva cambiando la forma de invocar."""
    assert _contar("import asyncio\nasyncio.create_subprocess_exec('a')\n") == 1
    assert _contar("import asyncio\nasyncio.create_subprocess_shell('a')\n") == 1
    assert _contar("from x import run_capture\nrun_capture(['a'])\n") == 1
    assert _contar("import subprocess\nsubprocess.Popen(['a'])\n") == 1
    assert _contar("import subprocess\nsubprocess.run(['a'])\n") == 1
    assert _contar("import subprocess\nsubprocess.call(['a'])\n") == 1
    assert _contar("import subprocess\nsubprocess.check_call(['a'])\n") == 1
    assert _contar("import subprocess\nsubprocess.check_output(['a'])\n") == 1
    assert _contar("import os\nos.system('a')\n") == 1
    assert _contar("import os\nos.popen('a')\n") == 1
    # Alias de import: `subprocess.run` sigue siendo `subprocess.run` con otro nombre.
    assert _contar("import subprocess as sp\nsp.run(['a'])\n") == 1


def test_detector_reconoce_from_import_de_subprocess_y_os() -> None:
    """``from subprocess import run`` seguido de ``run(...)`` a secas es un spawn.

    `_alias_de_modulo` solo caza ``import subprocess``; sin resolver también
    ``ast.ImportFrom`` (hallazgo de revisión automática, PR #426), este es el
    spawn más fácil de introducir por accidente — y el que efectivamente vive
    en `tools_installer.py` en su forma `import subprocess` LOCAL dentro de una
    función, que sigue cubierta porque `ast.walk` no distingue scope; el caso
    que faltaba era la forma `from`.
    """
    assert _contar("from subprocess import run\nrun(['a'])\n") == 1
    assert _contar("from subprocess import call\ncall(['a'])\n") == 1
    assert _contar("from subprocess import check_call\ncheck_call(['a'])\n") == 1
    assert _contar("from subprocess import check_output\ncheck_output(['a'])\n") == 1
    assert _contar("from os import system\nsystem('a')\n") == 1
    assert _contar("from os import popen\npopen('a')\n") == 1
    # Alias: `from subprocess import run as ejecutar` sigue siendo un spawn.
    assert _contar("from subprocess import run as ejecutar\nejecutar(['a'])\n") == 1
    # Un `from` de un módulo ajeno con un atributo homónimo no cuenta.
    assert _contar("from otro_modulo import run\nrun(['a'])\n") == 0


def test_detector_no_confunde_metodo_run_de_dominio_con_spawn() -> None:
    """`.run()` a secas NO es una señal de spawn: el repo tiene decenas de
    `preflight.run()` / `daemon.run()` / `flow.run()` que no lanzan ningún
    proceso. Agregar "run" a `FUNCIONES_LANZADORAS` sin resolver el alias del
    módulo (el error que motivó este test, señalado en revisión) infla el
    inventario con falsos positivos.
    """
    assert _contar("preflight = _Preflight()\npreflight.run()\n") == 0
    assert _contar("await self._maintenance_daemon.run()\n") == 0
    # Ni siquiera si el objeto se llama literalmente `subprocess` sin haberlo
    # importado como tal — el alias se resuelve por el `import`, no por el nombre.
    assert _contar("subprocess = MiWrapper()\nsubprocess.run(['a'])\n") == 0


def test_detector_ignora_menciones_que_no_son_llamadas() -> None:
    """Docstrings y referencias sin llamar no cuentan."""
    assert _contar('"""No usar create_subprocess_exec() directo."""\n') == 0
    assert _contar("# run_capture(args) queda prohibido\nx = 1\n") == 0
    assert _contar("from x import run_capture\nfn = run_capture\n") == 0


def test_detector_cuenta_cada_llamada_no_cada_modulo() -> None:
    """Congelar solo el nombre del módulo dejaba libre agregar un segundo spawn."""
    fuente = "from x import run_capture\nrun_capture(['a'])\nrun_capture(['b'])\n"
    assert _contar(fuente) == 2


# --------------------------------------------------------------------------- #
# El inventario congelado
# --------------------------------------------------------------------------- #


def test_lanzadores_de_subproceso_estan_congelados() -> None:
    """Igualdad literal del dict: módulo nuevo *o* spawn nuevo rompe acá."""
    assert _lanzadores_por_modulo() == LANZADORES_ESPERADOS, (
        "Cambió el inventario de módulos que lanzan procesos externos. Si es un "
        "lanzador de herramienta nuevo, agregalo también a PROCEDENCIA_DE_FLAGS "
        "declarando contra qué fuente verificaste sus argumentos — no contra un "
        "informe ni contra lo que hacía el runner de al lado."
    )


def test_el_worker_abre_el_cargador_de_skse_sin_argumentos() -> None:
    """Un flag acá pasaría sin fuente que lo respalde: el módulo no está en PROCEDENCIA_DE_FLAGS."""
    arbol = ast.parse((PAQUETE / "local/mo2/vfs_worker.py").read_text(encoding="utf-8"))
    (cargador,) = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call)
        and ast.unparse(n.func) == "asyncio.create_subprocess_exec"
        and n.args
        and ast.unparse(n.args[0]) == "str(loader)"
    ]
    assert len(cargador.args) == 1
    assert {kw.arg for kw in cargador.keywords} == {"cwd", "creationflags"}


def test_mo2_original_se_abre_sin_flags_y_el_auxiliar_recibe_solo_la_copia() -> None:
    """Contratos de G54 con MO2 portable y el parser portable315/bridge_entry.py del auxiliar."""
    arbol = ast.parse((PAQUETE / "local/mo2/wb315_stock.py").read_text(encoding="utf-8"))
    llamadas = [n for n in ast.walk(arbol) if isinstance(n, ast.Call)]
    (mo2,) = [n for n in llamadas if ast.unparse(n.func) == "subprocess.Popen"]
    assert len(mo2.args) == 1 and ast.unparse(mo2.args[0]) == "[str(mo / 'ModOrganizer.exe')]"
    assert all(kw.arg not in (None, "shell", "executable") for kw in mo2.keywords)
    (motor,) = [
        n
        for n in llamadas
        if ast.unparse(n.func) == "tx.fenced_io" and n.args and ast.unparse(n.args[0]) == "motor.ejecutar"
    ]
    assert ast.unparse(motor.args[1]) == "[str(exe), '--run-root', str(sitio)]"


def test_todo_lanzador_de_herramienta_declara_procedencia() -> None:
    """Un runner sin procedencia es un runner que nadie verificó."""
    faltantes = sorted(m for m in PROCEDENCIA_DE_FLAGS if not PROCEDENCIA_DE_FLAGS[m].strip())
    assert not faltantes, f"Procedencia vacía en {faltantes}"


def test_todo_lanzador_de_herramienta_tiene_entrada_en_procedencia() -> None:
    """Un lanzador de herramienta nuevo debe romper este test hasta declarar procedencia.

    El test anterior solo valida que las entradas EXISTENTES de
    `PROCEDENCIA_DE_FLAGS` no estén vacías — un módulo agregado a
    `LANZADORES_DE_HERRAMIENTA` sin agregar también su entrada en
    `PROCEDENCIA_DE_FLAGS` pasaría sin romper nada, exactamente el hueco que el
    ancla dice cerrar (señalado en revisión: PR #426).
    """
    faltantes = sorted(LANZADORES_DE_HERRAMIENTA - set(PROCEDENCIA_DE_FLAGS))
    assert not faltantes, f"Lanzadores de herramienta sin PROCEDENCIA_DE_FLAGS: {faltantes}"


def test_la_procedencia_apunta_a_modulos_que_existen() -> None:
    """Evita que la tabla envejezca apuntando a archivos renombrados o borrados."""
    inexistentes = sorted(m for m in PROCEDENCIA_DE_FLAGS if not (RAIZ / m).is_file())
    assert not inexistentes, f"PROCEDENCIA_DE_FLAGS apunta a módulos inexistentes: {inexistentes}"


# --------------------------------------------------------------------------- #
# Los vectores de argumentos, contra fuente
# --------------------------------------------------------------------------- #


def test_ningun_lanzador_de_loot_usa_el_flag_inexistente() -> None:
    """``--sort`` no está declarado en el parser de LOOT; el flag real es ``--auto-sort``.

    Se chequea sobre el árbol entero y no sobre un runner puntual: el defecto
    original vivía en DOS módulos, y arreglar uno solo es el modo de fallo
    dominante de este repo.
    """
    ofensores = sorted(
        archivo.relative_to(RAIZ).as_posix()
        for archivo in PAQUETE.rglob("*.py")
        if '"--sort"' in archivo.read_text(encoding="utf-8") or "'--sort'" in archivo.read_text(encoding="utf-8")
    )
    assert not ofensores, (
        f"`--sort` reaparece en {ofensores}. LOOT declara `--auto-sort` "
        "(src/gui/qt/main.cpp); `--sort` hace que QCommandLineParser rechace la invocación."
    )


def test_ningun_lanzador_de_loot_usa_el_flag_de_masterlist_inexistente() -> None:
    """``--update-masterlist`` tampoco está declarado en el parser de LOOT.

    El hermano del defecto de arriba, encontrado por revisión automática dentro
    del propio fix: corregir `--sort` sin verificar el flag de al lado dejó
    `--update-masterlist` pasando el filtro entero — que rompe la invocación
    exactamente igual que `--sort` la rompía.
    """
    ofensores = sorted(
        archivo.relative_to(RAIZ).as_posix()
        for archivo in PAQUETE.rglob("*.py")
        if '"--update-masterlist"' in archivo.read_text(encoding="utf-8")
        or "'--update-masterlist'" in archivo.read_text(encoding="utf-8")
    )
    assert not ofensores, (
        f"`--update-masterlist` reaparece en {ofensores}. No es un flag declarado por LOOT "
        "(src/gui/qt/main.cpp); refrescar el masterlist requiere MasterlistDownloader, no un flag CLI."
    )


def test_ningun_lanzador_usa_el_flag_inexistente_de_dyndolod() -> None:
    """``-game`` no existe en el parser de xEdit/DynDOLOD: el game mode es el
    switch suelto ``-sse``/``-tes5vr`` (xeInit.pas).

    Token EXACTO (``"-game"`` con comilla final): ``--game`` de LOOT contiene
    ``-game`` como substring, así que buscar el substring daría un falso positivo
    en el módulo de LOOT — el mismo flag, dos superficies, una legítima.
    """
    ofensores = sorted(
        archivo.relative_to(RAIZ).as_posix()
        for archivo in PAQUETE.rglob("*.py")
        if '"-game"' in (texto := archivo.read_text(encoding="utf-8")) or "'-game'" in texto
    )
    assert not ofensores, (
        f"`-game` reaparece en {ofensores}. El game mode de xEdit/DynDOLOD es el switch "
        "suelto `-sse`/`-tes5vr` (xeInit.pas); `-game` se ignora en silencio y SSE queda "
        "como posicional suelto."
    )


def test_ningun_lanzador_usa_el_expert_inexistente() -> None:
    """``--expert`` no es un argumento de DynDOLOD: se activa con ``Expert=1`` en
    el INI. El vector viejo lo pasaba "para prevenir bloqueos UI" — inventado."""
    ofensores = sorted(
        archivo.relative_to(RAIZ).as_posix()
        for archivo in PAQUETE.rglob("*.py")
        if '"--expert"' in (texto := archivo.read_text(encoding="utf-8")) or "'--expert'" in texto
    )
    assert not ofensores, (
        f"`--expert` reaparece en {ofensores}. No es un argumento declarado por DynDOLOD: "
        "se activa con Expert=1 en DynDOLOD_SSE.ini."
    )


def test_switches_de_ruta_de_dyndolod_siempre_llevan_dos_puntos() -> None:
    """``-t``/``-p`` pelados (sin ``:``) se ignoran en silencio en el parser de
    xEdit (``xeInit.pas``) — así vivió el defecto sin dar señal.

    El alcance lo da el GLOB (``*dyndolod*.py``), no una tupla manual de nombres:
    un módulo futuro ``dyndolod_*.py`` (un split del runner, un CLI nuevo) entra
    al ancla automáticamente — regla "enumerar, no muestrear". BodySlide declara
    ``-t``/``-p`` como nombres cortos de ``wxCmdLineParser`` y MO2 usa ``-p``
    (perfil): tokens legítimos que el glob nunca matchea, por eso la exclusión
    no necesita enumerarlos.
    """
    ofensores = sorted(
        archivo.relative_to(RAIZ).as_posix()
        for archivo in PAQUETE.rglob("*dyndolod*.py")
        if (
            '"-t"' in (texto := archivo.read_text(encoding="utf-8"))
            or "'-t'" in texto
            or '"-p"' in texto
            or "'-p'" in texto
        )
    )
    assert not ofensores, (
        f"`-t`/`-p` pelados reaparecen en {ofensores}. El contrato exige `-t:<ruta>`/`-p:<ruta>` "
        "con dos puntos: sin `:` el switch se ignora en silencio. (Sin comillas: las pone "
        "`list2cmdline` al serializar — ver `_switch_de_ruta`.)"
    )


async def test_loot_construye_el_vector_verificado(tmp_path: pathlib.Path) -> None:
    """Vector completo contra el parser de LOOT, no un flag muestreado."""
    from sky_claw.local.loot.cli import LOOTConfig, LOOTRunner

    loot_exe = tmp_path / "loot.exe"
    loot_exe.touch()
    juego = tmp_path / "Skyrim Special Edition"
    juego.mkdir()
    runner = LOOTRunner(LOOTConfig(loot_exe=loot_exe, game_path=juego, game="SkyrimSE"))

    capturado: dict[str, list[str]] = {}

    async def fake_exec(*args: str, **_kwargs: object) -> AsyncMock:
        capturado["args"] = list(args)
        proc = AsyncMock()
        proc.communicate = AsyncMock(return_value=(b"", b""))
        proc.returncode = 0
        return proc

    with (
        patch("sky_claw.local.loot.cli.asyncio.create_subprocess_exec", fake_exec),
        patch("sky_claw.local.loot.cli.translate_path_if_wsl", return_value=str(juego)),
    ):
        await runner.sort()

    argv = capturado["args"]
    assert "--auto-sort" in argv, "LOOT ordena con --auto-sort"
    assert "--sort" not in argv
    assert argv[argv.index("--game") + 1] == "Skyrim Special Edition"
    assert "--game-path" in argv


async def test_loot_con_update_masterlist_no_agrega_el_flag_inexistente(tmp_path: pathlib.Path) -> None:
    """``update_masterlist=True`` (default de producción) no debe romper la invocación.

    Antes de este fix, `sort(update_masterlist=True)` —el camino que usa
    `loot_service.py` por defecto en producción— agregaba `--update-masterlist`,
    que `QCommandLineParser` rechaza junto con TODO el resto de argumentos
    válidos. Ejercitar solo la rama `False` (como hacía la versión anterior de
    este test) dejaba pasar exactamente el caso que más importa: el real.
    """
    from sky_claw.local.loot.cli import LOOTConfig, LOOTRunner

    loot_exe = tmp_path / "loot.exe"
    loot_exe.touch()
    juego = tmp_path / "Skyrim Special Edition"
    juego.mkdir()
    runner = LOOTRunner(LOOTConfig(loot_exe=loot_exe, game_path=juego, game="SkyrimSE"))

    capturado: dict[str, list[str]] = {}

    async def fake_exec(*args: str, **_kwargs: object) -> AsyncMock:
        capturado["args"] = list(args)
        proc = AsyncMock()
        proc.communicate = AsyncMock(return_value=(b"", b""))
        proc.returncode = 0
        return proc

    with (
        patch("sky_claw.local.loot.cli.asyncio.create_subprocess_exec", fake_exec),
        patch("sky_claw.local.loot.cli.translate_path_if_wsl", return_value=str(juego)),
    ):
        await runner.sort(update_masterlist=True)

    assert capturado["args"] == [
        str(loot_exe),
        "--game",
        "Skyrim Special Edition",
        "--game-path",
        str(juego),
        "--auto-sort",
    ], "--update-masterlist no es un flag real de LOOT; se afirma el vector completo, no un membership"


async def test_bodyslide_construye_el_vector_verificado(tmp_path: pathlib.Path) -> None:
    """BodySlide (v6.2.0) declara ``gbuild``, ``t``, ``p``, ``tri`` y ``q``.

    ``-tri`` va por defecto: sin él, ``GroupBuild`` pasa ``cmdTri=false`` a
    ``BuildListBodies`` y no se emiten los ``.tri``, que son los que OBody NG /
    RaceMenu cargan en memoria para los morfos dinámicos. Compilar sin morfos es
    un build silenciosamente incompleto, no una variante válida por defecto.

    ``-q`` va **sólo** con capacidad verificada (``quiet_verified=True``) y
    ``-p`` sólo con preset verificado (``preset_verified=True``). El runner del
    contrato PR 1 aborta ANTES del spawn si ninguna de las dos condiciones se cumple.
    """
    exe = tmp_path / "BodySlide" / "BodySlide.exe"
    exe.parent.mkdir(parents=True)
    # Config con TargetGame válido: la siembra es precondición fail-closed.
    (exe.parent / "Config.xml").write_text(
        "<Config>\n  <TargetGame>4</TargetGame>\n</Config>\n",
        encoding="utf-8",
    )
    runner = BodySlideRunner(BodySlideConfig(bodyslide_exe=exe, game_path=tmp_path, quiet_verified=True))
    run_capture = AsyncMock(return_value=(b"ok", b"", 0))
    # El target debe ser el destino canónico DEL GRUPO (P0-C + P1-A, revisión #1003).
    salida = tmp_path / "BodySlide_Output" / "CBBE Body"
    salida.mkdir(parents=True)

    with (
        patch("sky_claw.local.tools.bodyslide_journal.identidad_de_maquina", return_value="maquina-de-prueba"),
        patch("sky_claw.local.tools.bodyslide_runner.run_capture", run_capture),
    ):
        await runner.run_batch(
            "CBBE Body",
            str(salida),
            preset="Zeroed Sliders",
            preset_verified=True,
        )

    argv = run_capture.await_args.args[0]
    assert argv[1:] == [
        "-gbuild",
        "CBBE Body",
        "-t",
        str(salida),
        "-p",
        "Zeroed Sliders",
        "-tri",
        "-q",
    ]
    # Sky-Claw no emite flags declarados upstream pero fuera del contrato aprobado.
    for flag in ("-b", "-o", "-f", "-regex", "-conformaddons", "-preview"):
        assert flag not in argv, f"`{flag}` no está autorizado en el contrato headless de Sky-Claw"


async def test_bodyslide_omite_preset_y_tri_cuando_no_se_piden(tmp_path: pathlib.Path) -> None:
    """``-p`` se omite sin preset (no se emite vacío) y ``-tri`` es opt-out real.

    Emitir ``-p ""`` haría que BodySlide sobrescriba ``SelectedPreset`` con vacío;
    omitirlo conserva el comportamiento declarado ("defaults to last used preset").
    """
    exe = tmp_path / "BodySlide" / "BodySlide.exe"
    exe.parent.mkdir(parents=True)
    (exe.parent / "Config.xml").write_text(
        "<Config>\n  <TargetGame>4</TargetGame>\n</Config>\n",
        encoding="utf-8",
    )
    runner = BodySlideRunner(BodySlideConfig(bodyslide_exe=exe, game_path=tmp_path, quiet_verified=True))
    run_capture = AsyncMock(return_value=(b"ok", b"", 0))
    # El target debe ser el destino canónico DEL GRUPO (P0-C + P1-A, revisión #1003).
    salida = tmp_path / "BodySlide_Output" / "CBBE Body"
    salida.mkdir(parents=True)

    with (
        patch("sky_claw.local.tools.bodyslide_journal.identidad_de_maquina", return_value="maquina-de-prueba"),
        patch("sky_claw.local.tools.bodyslide_runner.run_capture", run_capture),
    ):
        await runner.run_batch("CBBE Body", str(salida), build_morphs=False)

    argv = run_capture.await_args.args[0]
    assert argv[1:] == ["-gbuild", "CBBE Body", "-t", str(salida), "-q"]


async def test_bodyslide_rechaza_preset_sin_verificacion(tmp_path: pathlib.Path) -> None:
    """``-p`` CON preset sin ``preset_verified=True`` se RECHAZA y no se spawnea.

    Upstream cae silencioso a valores default cuando el preset no existe
    (``GetBigPresetValue``, ``SliderManager.cpp``) — una corrida con el preset
    equivocado sale como "éxito". El contrato PR 1 nunca emite ``-p`` sin
    verificación: el caller debe declararla (plan/rig) o omitir el preset.
    """
    exe = tmp_path / "BodySlide" / "BodySlide.exe"
    exe.parent.mkdir(parents=True)
    (exe.parent / "Config.xml").write_text(
        "<Config>\n  <TargetGame>4</TargetGame>\n</Config>\n",
        encoding="utf-8",
    )
    runner = BodySlideRunner(BodySlideConfig(bodyslide_exe=exe, game_path=tmp_path, quiet_verified=True))
    run_capture = AsyncMock(return_value=(b"ok", b"", 0))
    # El target debe ser el destino canónico DEL GRUPO (P0-C + P1-A, revisión #1003).
    salida = tmp_path / "BodySlide_Output" / "CBBE Body"
    salida.mkdir(parents=True)

    with patch("sky_claw.local.tools.bodyslide_runner.run_capture", run_capture):
        result = await runner.run_batch("CBBE Body", str(salida), preset="Zeroed Sliders")

    assert run_capture.await_count == 0, "un preset sin verificación no debe spawnear"
    assert result.success is False
    assert result.estado == "ARGS_INVALID"


async def test_bodyslide_rechaza_spawn_sin_quiet_verificado(tmp_path: pathlib.Path) -> None:
    """Sin ``quiet_verified=True`` el build autónomo NO se lanza.

    ``-q`` quita el diálogo, no la capacidad: el rig (PR 2) debe certificar ese
    flag contra el binario verificado ANTES de que el agent path lo use.
    """
    exe = tmp_path / "BodySlide" / "BodySlide.exe"
    exe.parent.mkdir(parents=True)
    (exe.parent / "Config.xml").write_text(
        "<Config>\n  <TargetGame>4</TargetGame>\n</Config>\n",
        encoding="utf-8",
    )
    runner = BodySlideRunner(BodySlideConfig(bodyslide_exe=exe, game_path=tmp_path))
    run_capture = AsyncMock(return_value=(b"ok", b"", 0))
    # El target debe ser el destino canónico DEL GRUPO (P0-C + P1-A, revisión #1003).
    salida = tmp_path / "BodySlide_Output" / "CBBE Body"
    salida.mkdir(parents=True)

    with patch("sky_claw.local.tools.bodyslide_runner.run_capture", run_capture):
        result = await runner.run_batch("CBBE Body", str(salida))

    assert run_capture.await_count == 0, "sin -q verificado no se spawnea"
    assert result.success is False
    assert result.estado == "CAPABILITY_UNKNOWN"


async def test_dyndolod_construye_el_vector_verificado(tmp_path: pathlib.Path) -> None:
    """Vector completo contra la doc oficial de DynDOLOD, no flags muestreados.

    El vector viejo (``-game SSE``, ``-p <preset>``, ``-t`` pelado, ``--expert``)
    no existe en la herramienta: el parser de xEdit (``xeInit.pas``) solo conoce
    el game mode como switch suelto (``-sse``) y los ``-X:<ruta>`` con dos puntos.
    ``--expert`` no es un argumento (se activa con ``Expert=1`` en el INI) y el
    preset lo elige el humano en el asistente — por eso NO puede aparecer en el
    argv bajo ninguna config. TexGen y DynDOLOD comparten el parser: mismo vector.

    Los elementos van **sin comillas**: las comillas de la doc son de la línea de
    comandos y las agrega ``list2cmdline`` al serializar. Este test afirma el
    string que Sky-Claw produce; que ese string llegue intacto al proceso lo
    afirma ``test_dyndolod_argv_sobrevive_la_serializacion_de_windows`` — la
    distinción es el defecto que el rig encontró el 2026-08-10.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODConfig, DynDOLODRunner

    game = tmp_path / "Skyrim Special Edition"
    game.mkdir()
    exe_dir = tmp_path / "DynDOLOD"
    exe_dir.mkdir()
    dyndolod_exe = exe_dir / "DynDOLODx64.exe"
    dyndolod_exe.touch()
    texgen_exe = exe_dir / "TexGenx64.exe"
    texgen_exe.touch()
    ini_dir = tmp_path / "My Games" / "Skyrim Special Edition"
    ini_dir.mkdir(parents=True)
    # #601: una carpeta declarada para -m: sin la INI del game mode ya no es una
    # config válida (el binario buscaría ESA INI y moriría con "Fatal: Could not
    # find ini"); el fixture la crea para que este test siga midiendo el argv.
    (ini_dir / "Skyrim.ini").write_text("[General]\n", encoding="utf-8")
    plugins_file = tmp_path / "Plugins.txt"
    plugins_file.touch()
    output_root = tmp_path / "salida"
    temp_dir = tmp_path / "temp"
    from sky_claw.local.tools.output_targets import derivar_layout_de_dyndolod

    layout = derivar_layout_de_dyndolod(external_work_root=output_root)

    config = DynDOLODConfig(
        game_path=game,
        mo2_path=tmp_path / "MO2",
        mo2_mods_path=tmp_path / "MO2" / "mods",
        dyndolod_exe=dyndolod_exe,
        texgen_exe=texgen_exe,
        data_dir=game / "Data",
        ini_dir=ini_dir,
        plugins_file=plugins_file,
        external_work_root=output_root,
        temp_dir=temp_dir,
    )
    runner = DynDOLODRunner(config, readiness=ReadinessMode.DISABLED_FOR_TEST)

    esperado_comun = [
        "-sse",
        f"-d:{game / 'Data'}\\",
        f"-m:{ini_dir}\\",
        f"-p:{plugins_file}",
        f"-t:{temp_dir}\\",
    ]
    esperado_texgen = [esperado_comun[0], f"-o:{layout.texgen_root}\\", *esperado_comun[1:]]
    esperado_dyndolod = [esperado_comun[0], f"-o:{layout.dyndolod_root}\\", *esperado_comun[1:]]

    with patch.object(runner, "_execute_process", AsyncMock(return_value=("", "", 0, 1.0))) as ejecutar:
        await runner.run_texgen()
        await runner.run_dyndolod(preset="Medium")
        assert ejecutar.call_count == 2
        texgen_argv = ejecutar.call_args_list[0].kwargs["args"]
        dyndolod_argv = ejecutar.call_args_list[1].kwargs["args"]

    assert texgen_argv == esperado_texgen, "TexGen debe emitir exactamente el vector verificado"
    assert dyndolod_argv == esperado_dyndolod, "DynDOLOD comparte el parser de xEdit: mismo vector con SU -o:"
    assert texgen_argv[1] != dyndolod_argv[1], "cada herramienta recibe su subroot exclusivo, no uno compartido"
    assert "Medium" not in dyndolod_argv, "el preset lo elige el humano en el asistente; no viaja en el argv"
    assert "-game" not in texgen_argv and "-game" not in dyndolod_argv
    assert "--expert" not in dyndolod_argv
    assert "-t" not in texgen_argv and "-p" not in dyndolod_argv, "switches pelados: sin ':' se ignoran en silencio"
    assert not [a for a in dyndolod_argv if '"' in a], (
        "ningún elemento del argv lleva comillas: las pone list2cmdline, y embebirlas "
        "las mete en el VALOR de la ruta (rig 2026-08-10: 'Can not create path C:\\C:\\...')"
    )


async def test_dyndolod_config_default_omite_m_y_p(tmp_path: pathlib.Path) -> None:
    """Sin ``-m:``/``-p:`` explícitos el argv lleva solo ``-sse`` + ``-o:``/``-d:``/``-t:``.

    Derivar la carpeta Documentos a ciegas es frágil (OneDrive del rig), así que
    se omiten y la herramienta resuelve sus defaults por registro. ``-o:``/``-d:``/
    ``-t:`` siempre se emiten porque tienen default derivado de la config.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODConfig, DynDOLODRunner

    game = tmp_path / "Skyrim Special Edition"
    game.mkdir()
    exe_dir = tmp_path / "DynDOLOD"
    exe_dir.mkdir()
    dyndolod_exe = exe_dir / "DynDOLODx64.exe"
    dyndolod_exe.touch()

    runner = DynDOLODRunner(
        DynDOLODConfig(
            game_path=game,
            mo2_path=tmp_path / "MO2",
            mo2_mods_path=tmp_path / "MO2" / "mods",
            dyndolod_exe=dyndolod_exe,
            external_work_root=tmp_path / "salida",
        ),
        readiness=ReadinessMode.DISABLED_FOR_TEST,
    )

    argv = runner._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)
    assert argv[0] == "-sse"
    assert len(argv) == 4, f"-sse + -o: + -d: + -t:, sin -m:/-p:; obtenido: {argv}"
    assert argv[1].startswith("-o:")
    assert argv[2].startswith("-d:")
    assert argv[3].startswith("-t:")
    assert all("-m:" not in a and "-p:" not in a for a in argv)
    assert not [a for a in argv if '"' in a], "los switches de ruta no llevan comillas embebidas"


def test_dyndolod_switch_de_ruta_formato_de_doc() -> None:
    """El formato ``-X:<ruta>`` con ``\\`` final en directorios es contrato, no estilo.

    Sin los dos puntos el parser de xEdit ignora el switch en silencio — así es
    como el defecto vivió sin dar señal. ``-p:`` es un archivo: sin ``\\`` final.

    Y **sin comillas**: este test las exigía, congelando el defecto que el rig
    encontró el 2026-08-10 (`INFORME_RIG_DYNDOLOD_ALPHA209.md` §P3). Las comillas
    de la doc son de la línea de comandos; en un elemento de argv pasan a ser
    parte del valor de la ruta y DynDOLOD muere con
    ``Can not create path C:\\C:\\...``. Quitar el ``\\`` final NO era el fix
    —``-p:`` no lo lleva y fallaba igual— y contradice al binario, que pide
    *"All path parameters must be specified with trailing backslash"*.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODRunner

    assert DynDOLODRunner._switch_de_ruta("t", pathlib.Path("TempTest"), directorio=True) == "-t:TempTest\\"
    assert DynDOLODRunner._switch_de_ruta("o", pathlib.Path("Salida"), directorio=True) == "-o:Salida\\"
    assert DynDOLODRunner._switch_de_ruta("p", pathlib.Path("plugins.txt"), directorio=False) == "-p:plugins.txt"


def _argv_segun_crt(cmdline: str) -> list[str]:
    """``cmdline`` parseada por ``shell32!CommandLineToArgvW`` — reglas de la CRT.

    Es el oráculo correcto para "¿mi serialización es válida como línea de comandos
    de Windows?" y **NO** para "¿qué recibe DynDOLOD?". DynDOLOD/TexGen son binarios
    Delphi y la RTL de Delphi no implementa el escape con backslash de la CRT: ver
    :func:`_argv_segun_delphi` y la divergencia anclada más abajo (hallazgo del
    revisor adversarial en el PR #462).
    """
    import ctypes
    from ctypes import wintypes

    fn = ctypes.windll.shell32.CommandLineToArgvW
    fn.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    fn.restype = ctypes.POINTER(wintypes.LPWSTR)
    n = ctypes.c_int()
    puntero = fn(cmdline, ctypes.byref(n))
    assert puntero, f"CommandLineToArgvW falló sobre {cmdline!r}"
    try:
        return [puntero[i] for i in range(n.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(puntero)


def _argv_segun_delphi(cmdline: str) -> list[str]:
    """``cmdline`` parseada con la semántica de ``System.pas::GetParamStr`` (Delphi).

    Dos diferencias con la CRT, y la segunda es la que importa:

    1. la comilla es un **delimitador** que se descarta, y puede abrir/cerrar en
       cualquier posición del token (de ahí que ``-o:"C:\\ruta\\"`` funcione);
    2. el backslash **nunca** es un carácter de escape. ``\\\\"`` no es "un
       backslash literal más comilla de cierre": son dos backslashes y una comilla.

    Reimplementación de referencia, no del binario real: se apoya en que
    ``DynDOLODx64.exe`` trae la RTL de Delphi (``ParamCount`` presente en sus
    strings) y en que xEdit lee sus parámetros con ``ParamStr``/``ParamCount``
    (``xeInit.pas``). Eso hace a esta función un oráculo **mucho** más cercano que
    ``CommandLineToArgvW``, pero sigue siendo INFERENCIA: el cierre autoritativo es
    la corrida real commiteada en ``docs/validation/2026-09-13_pr580_real_rig/``,
    que leyó el ``Using Output Path:`` que el binario imprime en su log y confirmó
    que el backslash duplicado se tolera y normaliza (T5, opción A).
    """
    argv: list[str] = []
    i, n = 0, len(cmdline)
    while True:
        while i < n and cmdline[i] <= " ":
            i += 1
        while i + 1 < n and cmdline[i] == '"' and cmdline[i + 1] == '"':
            i += 2
        if i >= n:
            return argv
        token: list[str] = []
        while i < n and cmdline[i] > " ":
            if cmdline[i] == '"':
                i += 1
                while i < n and cmdline[i] != '"':
                    token.append(cmdline[i])
                    i += 1
                if i < n:
                    i += 1
            else:
                token.append(cmdline[i])
                i += 1
        argv.append("".join(token))


def _runner_con_raiz(tmp_path: pathlib.Path, carpeta: str, *, sin_espacios: bool = False) -> Any:
    """Runner con los cinco switches de ruta poblados bajo ``tmp_path/carpeta``.

    ``sin_espacios`` fuerza nombres sintéticos sin espacios en TODOS los tramos. Hace
    falta un flag porque los nombres reales (``Skyrim Special Edition`` del juego,
    ``My Games`` de Windows) traen espacios por sí mismos: en un rig de verdad no
    existe la variante sin espacios de ``-d:``/``-m:``, y esa es justamente la razón
    por la que la divergencia CRT↔Delphi no es un borde. Ver
    ``test_dyndolod_argv_con_espacios_diverge_entre_crt_y_delphi``.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODConfig, DynDOLODRunner

    nombre_juego = "SkyrimSE" if sin_espacios else "Skyrim Special Edition"
    nombre_inis = "MyGames" if sin_espacios else "My Games"

    raiz = tmp_path / carpeta
    game = raiz / nombre_juego
    (game / "Data").mkdir(parents=True)
    exe_dir = raiz / "DynDOLOD"
    exe_dir.mkdir()
    dyndolod_exe = exe_dir / "DynDOLODx64.exe"
    dyndolod_exe.touch()
    ini_dir = raiz / nombre_inis / nombre_juego
    ini_dir.mkdir(parents=True)
    # #601: la carpeta de -m: declara la INI que el binario abre; sin ella la
    # config ni se construye (la propiedad la ancla
    # `tests/test_dyndolod_ini_primaria_por_modo.py`). Acá sólo hace falta que el
    # fixture sea una declaración válida para poder medir el argv.
    (ini_dir / "Skyrim.ini").write_text("[General]\n", encoding="utf-8")
    plugins_file = raiz / "plugins.txt"
    plugins_file.touch()

    runner = DynDOLODRunner(
        DynDOLODConfig(
            game_path=game,
            mo2_path=raiz / "MO2",
            mo2_mods_path=raiz / "MO2" / "mods",
            dyndolod_exe=dyndolod_exe,
            texgen_exe=exe_dir / "TexGenx64.exe",
            data_dir=game / "Data",
            ini_dir=ini_dir,
            plugins_file=plugins_file,
            external_work_root=raiz / "salida",
            temp_dir=raiz / "temp",
        ),
        readiness=ReadinessMode.DISABLED_FOR_TEST,
    )

    return runner, dyndolod_exe


@pytest.mark.skipif(sys.platform != "win32", reason="serialización de línea de comandos de Windows")
@pytest.mark.parametrize(
    ("etiqueta", "base", "duplica"),
    [
        ("sin espacios", "C:\\SkyClaw\\salida", False),
        ("con espacios", "C:\\Program Files\\Sky Claw\\salida", True),
        ("con paréntesis y espacios (Steam real)", "C:\\Program Files (x86)\\Steam\\Skyrim Special Edition", True),
    ],
)
def test_switch_de_ruta_round_trip_sintetico(etiqueta: str, base: str, duplica: bool) -> None:
    """Round-trip del helper sobre rutas SINTÉTICAS: sin filesystem, corre siempre.

    Existe porque los dos tests de abajo construyen su árbol bajo ``tmp_path``, que en
    Windows cuelga del perfil del usuario: en una máquina cuyo usuario tenga un espacio
    (``C:\\Users\\John Doe\\AppData\\Local\\Temp\\...``) la variante "sin espacios" es
    infabricable y el test se saltea. Este no depende del entorno —las rutas son
    literales y no necesitan existir— así que la propiedad queda cubierta en toda
    máquina Windows, incluida esa (hallazgo del revisor adversarial en el PR #462).

    Afirma las dos mitades del contrato medido:

    * la serialización es válida como línea de comandos de Windows (CRT round-trip);
    * Delphi ve un backslash final de más **sí y solo si** ``list2cmdline`` citó, o
      sea solo cuando la ruta trae espacios. ``duplica`` codifica esa expectativa por
      caso, así que un cambio de serialización que altere el patrón rompe el test en
      vez de pasar en silencio.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODRunner

    arg = DynDOLODRunner._switch_de_ruta("o", pathlib.Path(base), directorio=True)
    assert arg == f"-o:{base}\\"
    assert '"' not in arg

    exe = "C:\\t\\DynDOLODx64.exe"
    cmdline = subprocess.list2cmdline([exe, arg])
    crt = _argv_segun_crt(cmdline)[1]
    delphi = _argv_segun_delphi(cmdline)[1]

    assert crt == arg, f"[{etiqueta}] la serialización CRT debería cerrar: {cmdline}"
    esperado_delphi = arg + "\\" if duplica else arg
    assert delphi == esperado_delphi, (
        f"[{etiqueta}] Delphi no ve lo esperado.\n"
        f"  argv   : {arg!r}\n  cmdline: {cmdline}\n"
        f"  delphi : {delphi!r}\n  esperado: {esperado_delphi!r}\n"
        "Si la divergencia con espacios desapareció, releé la decisión de T5 ya tomada "
        "(opción A: dejar el duplicado; rig 2026-09-13_pr580_real_rig) en vez de borrar el test."
    )


@pytest.mark.skipif(sys.platform != "win32", reason="round-trip contra el parser de línea de comandos de Windows")
def test_dyndolod_argv_sin_espacios_sobrevive_los_dos_parsers(tmp_path: pathlib.Path) -> None:
    """Ruta SIN espacios: ``list2cmdline`` no cita, y CRT y Delphi coinciden.

    Se saltea si la raíz de ``tmp_path`` trae espacios: en Windows el temp dir cuelga
    del perfil del usuario, así que con un usuario como ``John Doe`` la variante sin
    espacios es infabricable y el ``assert`` fallaría **por el entorno**, no por el
    código — un falso rojo en cualquier máquina de desarrollo con espacio en el nombre
    de usuario (CI no lo veía porque el runner usa ``runneradmin``). La propiedad no
    queda descubierta ahí: ``test_switch_de_ruta_round_trip_sintetico`` la cubre sin
    tocar el filesystem. Lo que este test aporta y ése no es la **enumeración de los
    cinco switches tal como los arma** ``_build_xedit_args``.

    Es el único caso de este archivo donde "el proceso recibe lo que Sky-Claw
    construyó" está afirmado de verdad: sin comillas externas no hay reglas de
    escape en juego, así que los dos parsers ven lo mismo y coincide con el argv.
    Además es exactamente el valor que el rig midió funcionando el 2026-08-10
    (``-o:C:\\...\\output\\`` vía línea verbatim).

    Con las comillas embebidas de la implementación anterior, el rig midió que
    **ninguna** corrida podía arrancar (2/2 binarios,
    ``Can not create path C:\\C:\\...``) y los tres tests de argv que ya había
    estaban en verde: los tres miraban el string que Sky-Claw produce, ninguno lo
    que el proceso recibe. Este enumera los cinco switches de ruta a la vez.
    """
    if " " in str(tmp_path):
        pytest.skip(
            f"la raíz temporal trae espacios ({tmp_path}): la variante sin espacios es "
            "infabricable acá. La cubre test_switch_de_ruta_round_trip_sintetico."
        )

    runner, dyndolod_exe = _runner_con_raiz(tmp_path, "Sky-Claw", sin_espacios=True)

    argv = runner._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)
    assert len(argv) == 6, f"-sse + los cinco switches de ruta; obtenido: {argv}"
    assert not [a for a in argv if " " in a], "este caso exige rutas sin espacios"

    cmdline = subprocess.list2cmdline([str(dyndolod_exe), *argv])
    assert '"' not in cmdline[len(str(dyndolod_exe)) + 2 :], (
        f"sin espacios `list2cmdline` no debería citar nada: {cmdline}"
    )

    for nombre, parser in (("CRT", _argv_segun_crt), ("Delphi", _argv_segun_delphi)):
        recibido = parser(cmdline)[1:]
        assert recibido == argv, (
            f"[{nombre}] el proceso no recibe el argv que Sky-Claw construyó.\n"
            f"  construido: {argv}\n  cmdline   : {cmdline}\n  recibido  : {recibido}"
        )
    assert not [a for a in argv if '"' in a]


@pytest.mark.skipif(sys.platform != "win32", reason="serialización de línea de comandos de Windows")
def test_dyndolod_argv_con_espacios_diverge_entre_crt_y_delphi(tmp_path: pathlib.Path) -> None:
    """Ruta CON espacios: los dos parsers **no** ven lo mismo. T5 respondido por el rig.

    Hallazgo del revisor adversarial en el PR #462, confirmado por medición:
    ``list2cmdline`` cita solo si el argumento tiene espacios, y al citar **duplica
    el backslash final** para que no escape su propia comilla de cierre. Eso es
    correcto bajo las reglas de la CRT y **no** bajo las de Delphi, que no trata el
    backslash como escape:

    ======================  ==========================================
    intención                ``-o:C:\\Program Files\\...\\salida\\``
    ``list2cmdline``         ``"-o:C:\\Program Files\\...\\salida\\\\"``
    CRT ve                   ``-o:C:\\Program Files\\...\\salida\\``
    **Delphi ve**            ``-o:C:\\Program Files\\...\\salida\\\\``
    ======================  ==========================================

    **Y este es el caso NORMAL, no un borde. En un rig real es inevitable**: el juego
    se instala en una carpeta llamada ``Skyrim Special Edition`` y los INI viven bajo
    ``My Games``, así que ``-d:`` y ``-m:`` traen espacios sí o sí, sin importar dónde
    el operador ponga la salida (y el path típico agrega
    ``C:\\Program Files (x86)\\Steam\\steamapps\\common\\`` encima). La variante sin
    espacios de este argv solo existe con nombres sintéticos — de hecho el fixture
    necesita un flag para fabricarla, y ese detalle es la evidencia: la rama que este
    test ancla es la que corre siempre.

    Este test **no afirma que el vector sea correcto** —esa pregunta la contestó el
    rig, no este oráculo— sino que ancla la divergencia exacta de la serialización,
    para que:

    * nadie la lea como verificada por el oráculo (el test anterior la daba por buena);
    * si alguien cambia la serialización y los dos parsers pasan a coincidir, este
      test se ponga ROJO y obligue a releer la decisión en vez de dejarla pasar.

    **T5 quedó respondido por una corrida real y commiteada**
    (``docs/validation/2026-09-13_pr580_real_rig/``; también el rig previo
    ``docs/validation/2026-09-10_t5v2_dyndolod_stage9.md``, criterio 4). La línea
    realmente enviada lleva el duplicado —``"-o:E:\\Sky-Claw T5 Rig\\PR2
    Work\\DynDOLOD\\DynDOLOD\\\\"``, ``dyndolod-command.txt``— y el eco del binario
    (``dyndolod-log.txt:12``) devuelve el backslash **normalizado**:
    ``Using Output Path: E:\\Sky-Claw T5 Rig\\PR2 Work\\DynDOLOD\\DynDOLOD\\``.
    Las tres formas candidatas quedaron decididas por la opción A: **dejar el
    duplicado**, que es lo que ``_switch_de_ruta`` hace, porque el binario lo
    tolera y lo normaliza (verificado en ``-o:``, ``-d:``, ``-m:`` y ``-t:``, con
    espacios). Este test conserva su valor como ancla de la serialización; ya no
    declara una pregunta abierta.
    """
    runner, dyndolod_exe = _runner_con_raiz(tmp_path, "Program Files Sky Claw")

    argv = runner._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)
    con_espacios = [a for a in argv if " " in a]
    assert con_espacios, "este caso exige rutas con espacios"

    cmdline = subprocess.list2cmdline([str(dyndolod_exe), *argv])
    crt = _argv_segun_crt(cmdline)[1:]
    delphi = _argv_segun_delphi(cmdline)[1:]

    # La serialización SÍ es válida como línea de comandos de Windows.
    assert crt == argv, f"la serialización CRT debería cerrar: {cmdline}"

    # Y Delphi ve un backslash final de más en cada switch de directorio citado.
    assert delphi != argv, (
        "si Delphi y el argv coinciden, la divergencia medida en el PR #462 dejó de "
        "existir: releé la decisión A/B/C y actualizá T5 en vez de borrar este test"
    )
    esperado_delphi = [a + "\\" if (" " in a and a.endswith("\\")) else a for a in argv]
    assert delphi == esperado_delphi, (
        "la divergencia cambió de forma; se esperaba solo el backslash final duplicado "
        f"en los switches citados.\n  argv  : {argv}\n  delphi: {delphi}"
    )


@pytest.mark.parametrize("lanzador", ["run_texgen", "run_dyndolod"])
async def test_dyndolod_extra_args_con_comillas_es_rechazado(tmp_path: pathlib.Path, lanzador: str) -> None:
    """``extra_args`` no puede evadir ``_switch_de_ruta``: fail-closed.

    Es la puerta hermana del defecto de este PR. ``_build_xedit_args`` extendía
    ``extra_args`` **verbatim**, así que un ``-o:"C:\\...\\"`` que entrara por ahí
    reproducía el ``Can not create path C:\\C:\\...`` sin pasar por el helper que
    acabamos de arreglar (hallazgo de CodeRabbit en el PR #462).

    Y es alcanzable desde payload: ``GenerateLodsStrategy._VALID_LOD_KEYS`` incluye
    ``texgen_args`` y ``dyndolod_args``, y ese allowlist filtra la CLAVE sin mirar
    el VALOR.

    Enumera **los dos** lanzadores: validar en uno y no en el otro es exactamente
    el defecto que `AGENTS.md` llama dominante (#373). La validación vive en la
    pieza compartida, así que ambos la heredan por construcción — y este test lo
    verifica en vez de asumirlo.
    """
    from sky_claw.local.tools.dyndolod_runner import (
        DynDOLODConfig,
        DynDOLODRunner,
        DynDOLODValidationError,
    )

    game = tmp_path / "Skyrim Special Edition"
    (game / "Data").mkdir(parents=True)
    exe_dir = tmp_path / "DynDOLOD"
    exe_dir.mkdir()
    dyndolod_exe = exe_dir / "DynDOLODx64.exe"
    dyndolod_exe.touch()
    texgen_exe = exe_dir / "TexGenx64.exe"
    texgen_exe.touch()

    runner = DynDOLODRunner(
        DynDOLODConfig(
            game_path=game,
            mo2_path=tmp_path / "MO2",
            mo2_mods_path=tmp_path / "MO2" / "mods",
            dyndolod_exe=dyndolod_exe,
            texgen_exe=texgen_exe,
            external_work_root=tmp_path / "salida",
        ),
        readiness=ReadinessMode.DISABLED_FOR_TEST,
    )

    with patch.object(runner, "_execute_process", AsyncMock(return_value=("", "", 0, 1.0))) as ejecutar:
        with pytest.raises(DynDOLODValidationError, match="comillas"):
            await getattr(runner, lanzador)(extra_args=['-o:"C:\\otra\\ruta\\"'])
        assert not ejecutar.called, "el proceso no debe lanzarse con un argv inválido"

    # Un extra_args limpio sigue pasando: la validación rechaza comillas, no el
    # mecanismo de argumentos extra.
    argv = runner._build_xedit_args(["-B:C:\\backups\\"], herramienta=HerramientaDynDOLOD.DYNDOLOD)
    assert argv[-1] == "-B:C:\\backups\\"


@pytest.mark.parametrize("letra", list(_LETRAS_ADMINISTRADAS))
@pytest.mark.parametrize("lanzador", ["run_texgen", "run_dyndolod"])
async def test_dyndolod_extra_args_no_puede_redefinir_un_switch_administrado(
    tmp_path: pathlib.Path,
    lanzador: str,
    letra: str,
) -> None:
    """Los switches de ruta tienen dueño: ``DynDOLODConfig``.

    Rechazar solo las comillas no alcanzaba: un ``-o:C:\\otra\\ruta\\`` sin comillas
    pasaba y **pisaba la raíz administrada**, creando dos fuentes de verdad. El
    staging, el post-check (``_candidatos_de_salida`` mira bajo ``output_root``) y el
    rollback asumen que la salida está donde la config dice; y el parser de xEdit no
    documenta cuál gana si el switch aparece dos veces, así que el resultado sería
    indeterminado además de ambiguo (review del PR #462).

    Enumera **todos** los switches × **los dos** lanzadores: un caso escrito a mano
    para el que uno se acordó no ataja al de al lado. La lista de letras sale de
    ``_LETRAS_ADMINISTRADAS``, no de un literal en este archivo — un literal acá
    sería una tercera copia que puede desalinearse del código sin dar señal. Que
    esa constante siga cubriendo lo que el runner emite lo verifica
    ``test_letras_administradas_cubre_los_switches_que_emite_el_runner``.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODValidationError

    runner, _ = _runner_con_raiz(tmp_path, "Sky-Claw")

    with patch.object(runner, "_execute_process", AsyncMock(return_value=("", "", 0, 1.0))) as ejecutar:
        for variante in (f"-{letra}:C:\\otra\\ruta\\", f"-{letra.upper()}:C:\\otra\\ruta\\"):
            with pytest.raises(DynDOLODValidationError, match="administra DynDOLODConfig"):
                await getattr(runner, lanzador)(extra_args=[variante])
        assert not ejecutar.called


#: Formas del switch administrado SIN valor (``-o``, ``/O``…) que un caller
#: podría intentar para re-suministrar una ruta administrada. Se derivan de
#: ``_LETRAS_ADMINISTRADAS`` en tiempo de colección: un literal acá sería una
#: tercera copia que puede desalinearse del código sin dar señal. La forma con
#: espacio (``-o C:\otra``) entra porque es la manera alcanzable de darle un
#: valor al switch pelado dentro de UN solo elemento de argv.
_FORMAS_DE_SWITCH_ADMINISTRADO_PELADO: tuple[str, ...] = tuple(
    f"{prefijo}{letra}{sufijo}"
    for letra in _LETRAS_ADMINISTRADAS
    for prefijo in ("-", "/", " -", "\t/")
    for sufijo in ("", " C:\\otra\\ruta\\")
)


@pytest.mark.parametrize("ofensivo", _FORMAS_DE_SWITCH_ADMINISTRADO_PELADO)
@pytest.mark.parametrize("lanzador", ["run_texgen", "run_dyndolod"])
async def test_dyndolod_extra_args_rechaza_el_switch_administrado_pelado(
    tmp_path: pathlib.Path,
    lanzador: str,
    ofensivo: str,
) -> None:
    """El switch administrado SIN ``:`` también tiene dueño: ``DynDOLODConfig``.

    La regla de ``_SWITCH_ADMINISTRADO`` exigía los dos puntos, así que un
    ``-o`` pelado (o ``/O``, o ``-o C:\\otra`` en un solo elemento) pasaba
    derecho al argv. Aunque xEdit no documenta la forma pelada como correcta,
    el fail-closed mira la asimetría: rechazarla no le cuesta nada a ningún
    caller legítimo —la doc usa ``-X:valor`` y nadie emite la otra forma—,
    mientras que un parser que sí la honre crea una SEGUNDA fuente para la
    misma ruta y pisa las premisas del staging, el post-check y el rollback.

    Enumera las cinco letras × los cuatro prefijos × con/sin valor × **los dos**
    lanzadores. Un caso escrito a mano para ``-o`` no ataja a ``/T``.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODValidationError

    runner, _ = _runner_con_raiz(tmp_path, "Sky-Claw")

    with patch.object(runner, "_execute_process", AsyncMock(return_value=("", "", 0, 1.0))) as ejecutar:
        with pytest.raises(DynDOLODValidationError, match="administra DynDOLODConfig"):
            await getattr(runner, lanzador)(extra_args=[ofensivo])
        assert not ejecutar.called, "el proceso no debe lanzarse con un switch administrado pelado"


#: Switches AJENOS al inventario administrado. Los dos últimos existen
#: justamente para probar el falso positivo: empiezan con una letra administrada
#: (``-d``e.../``-o``t...) y NO son el switch. La regla no es una allowlist
#: completa de xEdit: todo lo que no redefina ``-o:/-d:/-m:/-p:/-t:`` ni el game
#: mode sigue pasando.
_SWITCHES_AJENOS_LEGITIMOS = ("-B:C:\\backups\\", "-C:C:\\cache\\", "-debug", "-other", "-autoload")


@pytest.mark.parametrize("legitimo", _SWITCHES_AJENOS_LEGITIMOS)
@pytest.mark.parametrize("lanzador", ["run_texgen", "run_dyndolod"])
async def test_dyndolod_extra_args_permite_switches_ajenos(
    tmp_path: pathlib.Path,
    lanzador: str,
    legitimo: str,
) -> None:
    """La otra mitad del contrato: lo que no redefine nada administrado pasa.

    Sin este test, endurecer la regla podría bloquear de más —``-debug`` y
    ``-other`` comparten prefijo con letras administradas— y romper extensiones
    legítimas del parser de xEdit. Se verifica sobre el argv real de los dos
    lanzadores, no sobre la regex.
    """
    runner, _ = _runner_con_raiz(tmp_path, "Sky-Claw")

    with patch.object(runner, "_execute_process", AsyncMock(return_value=("", "", 0, 1.0))) as ejecutar:
        await getattr(runner, lanzador)(extra_args=[legitimo])
        assert ejecutar.called
        argv = ejecutar.call_args.kwargs["args"]
        assert argv[-1] == legitimo


@pytest.mark.parametrize("letra", list(_LETRAS_ADMINISTRADAS))
@pytest.mark.parametrize("prefijo", ["-", "/", " -", "\t-", "  /"])
async def test_dyndolod_extra_args_rechaza_las_formas_alternativas_del_prefijo(
    tmp_path: pathlib.Path,
    prefijo: str,
    letra: str,
) -> None:
    """El rechazo no se evade cambiando ``-`` por ``/`` ni metiendo un espacio.

    La RTL de Delphi reconoce ``/switch`` en ``FindCmdLineSwitch`` y NO está
    verificado cuál de las dos formas mira el parser de xEdit — así que la regla
    resuelve la duda fail-closed, igual que el resto de ``_extra_args_admisibles``.
    La asimetría es lo que decide: rechazar un ``/o:`` que el binario tal vez ignore
    no le cuesta nada a ningún caller legítimo (la doc usa ``-`` y nadie emite la
    otra forma), mientras que dejar pasar uno que sí honre pisa la raíz administrada.

    Con la regex anclada en ``^-`` que tenía la primera versión, las cinco variantes
    de prefijo de este test pasaban derecho al argv (review del PR #462).
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODValidationError

    runner, _ = _runner_con_raiz(tmp_path, "Sky-Claw")

    with patch.object(runner, "_execute_process", AsyncMock(return_value=("", "", 0, 1.0))) as ejecutar:
        with pytest.raises(DynDOLODValidationError, match="administra DynDOLODConfig"):
            await runner.run_dyndolod(extra_args=[f"{prefijo}{letra}:C:\\otra\\ruta\\"])
        assert not ejecutar.called


@pytest.mark.parametrize("modo", sorted(_GAME_MODES_ADMINISTRADOS))
@pytest.mark.parametrize("lanzador", ["run_texgen", "run_dyndolod"])
async def test_dyndolod_extra_args_no_puede_introducir_un_segundo_game_mode(
    tmp_path: pathlib.Path,
    lanzador: str,
    modo: str,
) -> None:
    """El game mode también tiene dueño: ``DynDOLODConfig.game_mode``.

    Hallazgo de la revisión Qodo sobre el PR #462. Es un switch **suelto**, sin
    ``:``, así que la regla de ``_SWITCH_ADMINISTRADO`` no lo veía: un ``-tes5``
    en ``extra_args`` pasaba derecho al argv al lado del ``-sse`` que emite
    ``_build_xedit_args``.

    Y el daño es MAYOR que el de una ruta desviada. Una ruta de más manda la
    salida a otro lado; un game mode de más cambia el juego: ``-tes5`` hace que
    DynDOLOD busque la clave de registro de Skyrim LE y muera con
    ``Could not determine ... installation path`` —el error que el rig midió el
    2026-08-05— y ``-tes5vr`` contra un rig SSE corre con las definiciones
    equivocadas. El parser de xEdit no documenta cuál gana si aparecen dos, así
    que el resultado además sería indeterminado.

    Enumera **todos** los modos conocidos × **los dos** lanzadores × mayúsculas y
    minúsculas. La lista sale de ``_GAME_MODES_ADMINISTRADOS``, no de un literal
    acá: un literal sería una segunda copia que puede desalinearse sola.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODValidationError

    runner, _ = _runner_con_raiz(tmp_path, "Sky-Claw")

    variantes = (f"-{modo}", f"-{modo.upper()}", f"-{modo.capitalize()}", f"/{modo}", f" -{modo}")
    with patch.object(runner, "_execute_process", AsyncMock(return_value=("", "", 0, 1.0))) as ejecutar:
        for variante in variantes:
            with pytest.raises(DynDOLODValidationError, match="segundo game mode"):
                await getattr(runner, lanzador)(extra_args=[variante])
        assert not ejecutar.called, "el proceso no debe lanzarse con dos game modes"


def test_game_modes_administrados_cubre_los_que_emite_el_runner() -> None:
    """Los game modes que Sky-Claw emite tienen que estar en el conjunto rechazado.

    Misma técnica que el ancla de las letras, y misma razón: el conjunto es un
    literal y lo que el runner emite es otro. Este lee por AST los strings del
    ``game_mode = "-tes5vr" if ... else "-sse"`` de ``_build_xedit_args`` y exige
    que estén contenidos en ``_GAME_MODES_ADMINISTRADOS``.

    Es contención, no igualdad: el conjunto incluye a propósito game modes que
    Sky-Claw nunca emite (``-tes4``, ``-fo4``…) porque el rechazo es sobre lo que
    el CALLER puede meter, no sobre lo que el runner produce. Lo que este ancla
    impide es lo inverso: que alguien agregue un game mode emitible —un
    ``-enderalse`` para Enderal, digamos— y quede fuera del rechazo, que es
    exactamente el hueco que la review encontró.

    NO afirma que la lista sea exhaustiva respecto de xEdit: si xEdit agrega un
    game mode nuevo, este test sigue verde y la regla sigue siendo fail-closed
    sobre los conocidos. Eso está declarado en el docstring de la constante.
    """
    import inspect
    import textwrap

    from sky_claw.local.tools import dyndolod_runner

    fuente = textwrap.dedent(inspect.getsource(dyndolod_runner.DynDOLODRunner._build_xedit_args))
    asignaciones = [
        nodo
        for nodo in ast.walk(ast.parse(fuente))
        if isinstance(nodo, ast.Assign) and any(getattr(t, "id", None) == "game_mode" for t in nodo.targets)
    ]
    assert len(asignaciones) == 1, (
        f"se esperaba exactamente una asignación de `game_mode` en `_build_xedit_args`; hay {len(asignaciones)}. "
        "Si el runner cambió de forma, este ancla necesita actualizarse — no borrarse."
    )

    emitidos = {
        nodo.value.lstrip("-/").lower()
        for nodo in ast.walk(asignaciones[0].value)
        if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str)
    }
    assert emitidos, "no se extrajo ningún game mode del AST: el ancla dejó de leer lo que cree leer"
    assert emitidos <= _GAME_MODES_ADMINISTRADOS, (
        f"`_build_xedit_args` puede emitir {sorted(emitidos)} y el rechazo cubre "
        f"{sorted(_GAME_MODES_ADMINISTRADOS)}. Un game mode emitible quedó fuera de "
        "`_extra_args_admisibles`: `extra_args` puede introducir un segundo game mode y "
        "cambiar el juego de la corrida, no solo una ruta."
    )


def test_letras_administradas_cubre_los_switches_que_emite_el_runner() -> None:
    """``_LETRAS_ADMINISTRADAS`` y la tupla ``switches`` son la misma lista, dos veces.

    Nada en el lenguaje las acopla: son dos literales en el mismo módulo. Este ancla
    lee la tupla **por AST** y exige igualdad literal, que es la diferencia entre
    enumerar y muestrear (`AGENTS.md`).

    Sin él, agregar un sexto switch administrado a ``_build_xedit_args`` lo dejaba
    fuera de ``_extra_args_admisibles`` y ``extra_args`` podía pisarlo. Medido por
    mutación en la review del PR #462: los tests de vector solo se quejaban del
    ``len`` del argv, y actualizar ese ``len`` —lo que haría cualquiera al agregar un
    switch— devolvía la suite entera a verde con el hueco abierto. El comentario del
    módulo llegó a afirmar que las letras "se derivan" de la tupla; no se derivaban,
    y esa afirmación es peor que ninguna porque suprime la auditoría del próximo.
    """
    import inspect
    import textwrap

    from sky_claw.local.tools import dyndolod_runner

    fuente = textwrap.dedent(inspect.getsource(dyndolod_runner.DynDOLODRunner._build_xedit_args))
    asignaciones = [
        nodo
        for nodo in ast.walk(ast.parse(fuente))
        if isinstance(nodo, ast.Assign) and any(getattr(t, "id", None) == "switches" for t in nodo.targets)
    ]
    assert len(asignaciones) == 1, (
        f"se esperaba exactamente una asignación de `switches` en `_build_xedit_args`; hay {len(asignaciones)}. "
        "Si el runner cambió de forma, este ancla necesita actualizarse — no borrarse."
    )

    emitidas = {elemento.elts[0].value for elemento in asignaciones[0].value.elts}
    assert emitidas == set(_LETRAS_ADMINISTRADAS), (
        f"`_build_xedit_args` emite {sorted(emitidas)} y el rechazo cubre "
        f"{sorted(set(_LETRAS_ADMINISTRADAS))}. Un switch administrado quedó fuera de "
        "`_extra_args_admisibles`: `extra_args` puede pisarlo y crear dos fuentes de verdad "
        "sobre una ruta que el staging, el post-check y el rollback dan por fija."
    )


@pytest.mark.parametrize("lanzador", ["run_texgen", "run_dyndolod"])
async def test_dyndolod_extra_args_rechaza_tipos_invalidos(tmp_path: pathlib.Path, lanzador: str) -> None:
    """``extra_args`` viene de payload: el type hint no valida en runtime.

    ``GenerateLodsStrategy._filter_payload`` deja pasar ``texgen_args``/
    ``dyndolod_args`` filtrando la CLAVE, sin mirar tipo ni valor. Un ``str`` suelto
    se extendería **carácter por carácter** sobre el argv, que es el modo más
    silencioso de corromperlo.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODValidationError

    runner, _ = _runner_con_raiz(tmp_path, "Sky-Claw")

    for invalido in ("-B:C:\\backups\\", {"-B": "x"}, [1, 2], ["-B:ok", None]):
        with patch.object(runner, "_execute_process", AsyncMock(return_value=("", "", 0, 1.0))) as ejecutar:
            with pytest.raises(DynDOLODValidationError, match=r"list\[str\]"):
                await getattr(runner, lanzador)(extra_args=invalido)  # type: ignore[arg-type]
            assert not ejecutar.called


#: Valores falsy que NO son `None` ni `[]`. Cada uno es un tipo equivocado que un
#: payload puede traer, y ninguno significa "sin argumentos extra".
_FALSY_QUE_NO_SON_AUSENCIA = ["", {}, 0, False, (), 0.0, set(), frozenset()]


@pytest.mark.parametrize("falsy", _FALSY_QUE_NO_SON_AUSENCIA, ids=repr)
@pytest.mark.parametrize("lanzador", ["run_texgen", "run_dyndolod"])
async def test_dyndolod_extra_args_falsy_no_se_lee_como_ausencia(
    tmp_path: pathlib.Path,
    lanzador: str,
    falsy: object,
) -> None:
    """Un valor falsy del tipo equivocado es un bug del caller, no una lista vacía.

    Hallazgo de CodeRabbit en el PR #462. ``_build_xedit_args`` llamaba a la
    validación **dentro** de un ``if extra_args:``, así que todo lo falsy la
    esquivaba: ``""``, ``{}``, ``0``, ``False`` y ``()`` no llegaban a la regla (1)
    y se leían como "el operador no pidió extras". El agujero es de la MISMA clase
    que despojar comillas en silencio —esconde el bug del caller en vez de
    reportarlo— y llega desde payload, donde el tipo no está garantizado:
    ``_filter_payload`` filtra la clave, nunca el valor.

    ``""`` es el caso que más duele: es el valor natural de un campo de texto vacío
    en un formulario, y de los tipos equivocados es el único que, si el guard
    cambiara para dejarlo pasar a `extend`, se expandiría **carácter por carácter**.

    Enumera el conjunto falsy × los dos lanzadores. Si alguien reintroduce el guard
    de truthiness, estos casos se ponen rojos.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODValidationError

    runner, _ = _runner_con_raiz(tmp_path, "Sky-Claw")

    with patch.object(runner, "_execute_process", AsyncMock(return_value=("", "", 0, 1.0))) as ejecutar:
        with pytest.raises(DynDOLODValidationError, match=r"list\[str\]"):
            await getattr(runner, lanzador)(extra_args=falsy)  # type: ignore[arg-type]
        assert not ejecutar.called, "el proceso no debe lanzarse con un extra_args de tipo inválido"


@pytest.mark.parametrize("ausencia", [None, []], ids=repr)
def test_dyndolod_extra_args_none_y_lista_vacia_son_ausencia_legitima(
    tmp_path: pathlib.Path,
    ausencia: list[str] | None,
) -> None:
    """La otra mitad del contrato: ``None`` y ``[]`` SÍ pasan, y no agregan nada.

    Sin este test, "rechazar todo lo falsy" podría implementarse de más y romper
    el caso normal —que es el único que ocurre en producción, porque ningún caller
    pasa ``extra_args`` hoy—. El vector queda idéntico al de la config sola.
    """
    runner, _ = _runner_con_raiz(tmp_path, "Sky-Claw")

    base = runner._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)
    assert runner._build_xedit_args(ausencia, herramienta=HerramientaDynDOLOD.DYNDOLOD) == base
    assert len(base) == 6, f"-sse + los cinco switches de ruta; obtenido: {base}"


async def test_generate_lods_no_puede_inyectar_switches_por_payload(tmp_path: pathlib.Path) -> None:
    """El boundary real: ``payload → GenerateLodsStrategy → service → runner``.

    Es la ruta que hace relevante el problema y la que ningún test cruzaba. Los tests
    de arriba entran por el runner; este entra por donde entra un payload de verdad,
    porque ``_VALID_LOD_KEYS`` incluye ``texgen_args``/``dyndolod_args`` y el
    allowlist filtra la clave sin mirar el valor.

    Verifica las dos mitades del contrato: la clave sigue siendo aceptada (no se
    rompió la API) y el valor ofensivo es rechazado antes de lanzar nada.
    """
    from sky_claw.app.orchestrator.tool_strategies.generate_lods import (
        _VALID_LOD_KEYS,
        GenerateLodsStrategy,
    )
    from sky_claw.local.tools.dyndolod_runner import DynDOLODValidationError

    assert {"texgen_args", "dyndolod_args"} <= _VALID_LOD_KEYS, (
        "si estas claves dejan de estar permitidas, este boundary cambió: revisá el test"
    )

    runner, _ = _runner_con_raiz(tmp_path, "Sky-Claw")

    class _ServicioFalso:
        """Stub del servicio: reenvía al runner como hace `DynDOLODPipelineService`."""

        def verificar_etapas_previas(self) -> Any:
            """Etapas previas completas: este test es del boundary de ``dyndolod_args``, no del guard (D-3)."""
            from sky_claw.local.validators.etapas_previas_lods import EvidenciaDeEtapasPrevias  # noqa: PLC0415

            return EvidenciaDeEtapasPrevias(faltantes=())

        async def execute(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "argv": runner._build_xedit_args(kwargs.get("dyndolod_args"), herramienta=HerramientaDynDOLOD.DYNDOLOD)
            }

    estrategia = GenerateLodsStrategy(_ServicioFalso())  # type: ignore[arg-type]

    # Las dos últimas son falsy: cruzan el allowlist igual que las otras (filtra la
    # CLAVE) y antes esquivaban la validación entera por el guard de truthiness.
    for ofensivo in (['-o:"C:\\evil\\"'], ["-o:C:\\evil\\"], "-o:C:\\evil\\", "", {}):
        with pytest.raises(DynDOLODValidationError):
            await estrategia.execute({"preset": "Medium", "dyndolod_args": ofensivo})

    # Un extra legítimo sigue cruzando el boundary intacto.
    resultado = await estrategia.execute({"dyndolod_args": ["-B:C:\\backups\\"]})
    assert resultado["argv"][-1] == "-B:C:\\backups\\"


def test_el_servicio_real_reenvia_los_extra_args_al_runner() -> None:
    """El eslabón que el stub no puede probar: ``service.execute`` → ``run_full_pipeline``.

    ``test_generate_lods_no_puede_inyectar_switches_por_payload`` usa un
    ``_ServicioFalso``, así que demuestra que la *strategy* reenvía
    ``dyndolod_args`` a cualquier servicio que tenga — no que
    ``DynDOLODPipelineService.execute`` lo reenvíe al runner. Si el servicio real
    renombrara o dejara caer el parámetro, ese test seguiría verde (nitpick de
    CodeRabbit en el PR #462).

    La protección de fondo no depende de esto: ``_build_xedit_args`` valida
    incondicionalmente en el borde del runner, así que un valor sin validar no
    puede llegar al argv por ninguna ruta. Lo que se cierra acá es la
    **completitud del test**, y se cierra por introspección en vez de con un
    test de integración: barato, y cumple la regla del repo de enumerar las
    superficies relacionadas en vez de muestrear una.

    Enumera los DOS parámetros y los DOS destinos: que el servicio acepte
    ``texgen_args`` y lo pierda en el camino es exactamente el defecto hermano.
    """
    import ast
    import inspect
    import textwrap

    from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService

    # 1) La firma del servicio real acepta las dos claves que el allowlist permite.
    parametros = inspect.signature(DynDOLODPipelineService.execute).parameters
    for nombre in ("texgen_args", "dyndolod_args"):
        assert nombre in parametros, (
            f"`DynDOLODPipelineService.execute` dejó de aceptar `{nombre}`: el allowlist de "
            "`GenerateLodsStrategy` lo sigue permitiendo, así que el valor se perdería en "
            "silencio entre la strategy y el runner."
        )

    # 2) Y los reenvía a `run_full_pipeline` como keyword, con el MISMO nombre.
    #    Por AST y no por texto: `"texgen_args" in fuente` pasaría igual con el
    #    parámetro solo mencionado en el docstring.
    fuente = textwrap.dedent(inspect.getsource(DynDOLODPipelineService.execute))
    reenviados: set[str] = {
        kw.arg
        for nodo in ast.walk(ast.parse(fuente))
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "run_full_pipeline"
        for kw in nodo.keywords
        if kw.arg is not None
    }
    assert {"texgen_args", "dyndolod_args"} <= reenviados, (
        "`DynDOLODPipelineService.execute` no reenvía los extra_args a "
        f"`run_full_pipeline`. Reenviados hoy: {sorted(reenviados)}. Sin esto, el "
        "payload cruza la strategy y muere en el servicio sin llegar a la validación "
        "del runner ni al argv."
    )


@pytest.mark.skipif(sys.platform != "win32", reason="normalización de rutas de Windows")
def test_dyndolod_switch_de_ruta_no_duplica_el_backslash_de_una_raiz() -> None:
    """``C:\\`` ya termina en backslash: agregarle otro es una ruta distinta.

    Es la única forma en que ``str(pathlib.Path(...))`` llega con separador final
    (pathlib normaliza el resto), así que es la rama real del ``endswith`` — y la
    que un fix apresurado que hiciera ``texto + "\\\\"`` sin condición rompería.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODRunner

    assert DynDOLODRunner._switch_de_ruta("o", pathlib.Path("C:\\"), directorio=True) == "-o:C:\\"


async def test_dyndolod_modo_vr_se_fija_por_config_no_por_ruta(tmp_path: pathlib.Path) -> None:
    """El game mode es un campo tipado de la config, no una heurística de ruta.

    La heurística ("VR" en el string del path) vivía duplicada en el runner y un
    path con "VR" (CVR, VRam) volcaba un SSE a ``-tes5vr`` en silencio. El campo
    se resuelve UNA vez en ``__post_init__`` (default retrocompatible para
    instalaciones VR reales) y los consumidores —argv y nombre del log— lo leen.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODConfig, DynDOLODRunner

    exe_dir = tmp_path / "DynDOLOD"
    exe_dir.mkdir()
    exe = exe_dir / "DynDOLODx64.exe"
    exe.touch()

    def _runner(game: pathlib.Path, game_mode: str | None) -> DynDOLODRunner:
        game.mkdir(parents=True)
        return DynDOLODRunner(
            DynDOLODConfig(
                game_path=game,
                mo2_path=tmp_path / "MO2",
                mo2_mods_path=tmp_path / "MO2" / "mods",
                dyndolod_exe=exe,
                game_mode=game_mode,
            ),
            readiness=ReadinessMode.DISABLED_FOR_TEST,
        )

    # SSE explícito aunque el path contenga "VR": la ruta NO decide.
    sse = _runner(tmp_path / "a" / "CVR" / "Skyrim Special Edition", "sse")
    assert sse._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)[0] == "-sse"
    assert sse._modo() == "SSE"

    # VR explícito: switch suelto y nombre de log TES5VR.
    vr = _runner(tmp_path / "b" / "Skyrim VR", "tes5vr")
    assert vr._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)[0] == "-tes5vr"
    assert vr._modo() == "TES5VR"

    # Default inferido: instalaciones reales de VR se detectan solas, por el
    # NOMBRE de la carpeta del juego (con o sin espacio).
    for nombre in ("Skyrim VR", "SkyrimVR"):
        inferido_vr = _runner(tmp_path / f"vr-{nombre.replace(' ', '')}" / nombre, None)
        assert inferido_vr._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)[0] == "-tes5vr"
        assert inferido_vr._modo() == "TES5VR"

    # Y el caso que el docstring del runner nombra como el bug: una instalación
    # SSE colgada de un directorio con "VR" en el string, SIN override. El
    # substring sobre la ruta entera la volcaba a -tes5vr en silencio, y de paso
    # mandaba a `_modo()` a buscar un log *_TES5VR_log.txt que nunca existe:
    # el post-check se quedaba sin evidencia y degradaba a artefacto-solo.
    # Instalaciones VR reales con nombre NO canónico: exigir exactamente
    # "SkyrimVR" cambiaba el falso positivo de abajo por un falso NEGATIVO —caían
    # a -sse en silencio, generando LODs del mundo equivocado sobre datos VR
    # (review adversarial #441). Se piden las dos marcas en el nombre.
    for vr_no_canonico in ("Skyrim-VR", "VR Skyrim", "Skyrim VR - portable", "SkyrimVR Modded"):
        inferido = _runner(tmp_path / f"nc-{vr_no_canonico.replace(' ', '_')}" / vr_no_canonico, None)
        assert inferido._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)[0] == "-tes5vr", (
            f"{vr_no_canonico} es una instalación VR"
        )
        assert inferido._modo() == "TES5VR"

    # Y los ambiguos DENTRO del nombre de la carpeta del juego: comparar por
    # substring sobre el nombre casaba `Skyrim CVR` y `Skyrim VRamDisk Edition`
    # — el mismo error del substring sobre la ruta, más chico (review #441).
    for sse_ambiguo in ("Skyrim CVR", "Skyrim VRamDisk Edition", "Skyrim SE - CVR build"):
        inferido = _runner(tmp_path / f"amb-{sse_ambiguo.replace(' ', '_')}" / sse_ambiguo, None)
        assert inferido._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)[0] == "-sse", (
            f"{sse_ambiguo} no tiene `vr` como token"
        )
        assert inferido._modo() == "SSE"

    for ambiguo in ("CVR", "VRamDisk", "SteamVR"):
        inferido_sse = _runner(tmp_path / ambiguo / "Skyrim Special Edition", None)
        assert inferido_sse._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)[0] == "-sse", (
            f"{ambiguo} no es un marcador de VR"
        )
        assert inferido_sse._modo() == "SSE"


#: Valores que el contrato runtime de ``game_mode`` NO admite. El ``Literal``
#: no protege runtime: ``game_mode="banana"`` degradaba a ``-sse`` en
#: ``_build_xedit_args`` y a ``SSE`` en ``_modo()``, en silencio. ``"SSE"`` está
#: acá a propósito: el contrato público es ``None | "sse" | "tes5vr"`` y NO se
#: normaliza — aceptar una grafía "parecida" es la puerta por la que mañana entra
#: ``"tes5vr "`` o ``"SSE-R"`` y el modo del argv deja de estar demostrado.
_GAME_MODES_INVALIDOS = ("banana", "", "sse ", " SSE", "SSE", "Tes5Vr", "tes5", "fo4", 0, 1, True, object())


@pytest.mark.parametrize("invalido", _GAME_MODES_INVALIDOS, ids=repr)
def test_dyndolod_game_mode_invalido_falla_en_la_config(
    tmp_path: pathlib.Path,
    invalido: object,
) -> None:
    """``DynDOLODConfig`` nunca existe con un ``game_mode`` inválido. Fail-closed.

    El valor entra como dato (no como literal tipado): ``DynDOLODConfig`` se
    construye desde payload/config y los type hints no validan en runtime. Antes
    de este ancla, un valor arbitrario se leía en dos sitios con la MISMA
    heurística de fallback —``-tes5vr`` si es exactamente ese string, si no
    ``-sse``— así que ``banana`` producía una corrida SSE perfectamente
    plausible: ni excepción, ni log, ni pista en el argv.

    La validación vive en ``__post_init__`` —la única frontera de construcción—
    porque ``_modo()`` también consume el campo para elegir el log: validar solo
    dentro de ``_build_xedit_args`` dejaba que la resolución del log siguiera
    creyendo un modo que el argv ya no emitía.

    Se enumera el conjunto de valores inválidos (strings parecidos, otros game
    modes de xEdit, no-strings y un no-string truthy): cualquier valor fuera de
    ``None | "sse" | "tes5vr"`` tiene que lanzar ANTES de que exista un runner,
    muy antes de cualquier spawn.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODConfig, DynDOLODValidationError

    game = tmp_path / "Skyrim Special Edition"
    game.mkdir()
    exe_dir = tmp_path / "DynDOLOD"
    exe_dir.mkdir()
    exe = exe_dir / "DynDOLODx64.exe"
    exe.touch()

    with pytest.raises(DynDOLODValidationError, match="game_mode"):
        DynDOLODConfig(
            game_path=game,
            mo2_path=tmp_path / "MO2",
            mo2_mods_path=tmp_path / "MO2" / "mods",
            dyndolod_exe=exe,
            game_mode=invalido,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    ("modo", "switch", "modo_del_log"),
    [("sse", "-sse", "SSE"), ("tes5vr", "-tes5vr", "TES5VR")],
)
def test_dyndolod_game_mode_explicito_valido(
    tmp_path: pathlib.Path,
    modo: str,
    switch: str,
    modo_del_log: str,
) -> None:
    """Los dos valores del contrato explícito se emiten tal cual, sin adivinar.

    ``game_mode="sse"`` sobre un path que PARECE VR sigue produciendo ``-sse``
    (y viceversa): el campo manda sobre la heurística del nombre, que es la
    decisión única de ``__post_init__``. Además el log que el post-check busca
    (``_modo()``) sale del mismo valor — argv y log comparten autoridad.
    """
    from sky_claw.local.tools.dyndolod_runner import DynDOLODConfig, DynDOLODRunner

    game = tmp_path / ("Skyrim VR" if modo == "sse" else "Skyrim Special Edition")
    game.mkdir()
    exe_dir = tmp_path / "DynDOLOD"
    exe_dir.mkdir()
    exe = exe_dir / "DynDOLODx64.exe"
    exe.touch()

    config = DynDOLODConfig(
        game_path=game,
        mo2_path=tmp_path / "MO2",
        mo2_mods_path=tmp_path / "MO2" / "mods",
        dyndolod_exe=exe,
        game_mode=modo,
    )
    runner = DynDOLODRunner(config, readiness=ReadinessMode.DISABLED_FOR_TEST)

    assert config.game_mode == modo
    assert runner._build_xedit_args(None, herramienta=HerramientaDynDOLOD.DYNDOLOD)[0] == switch
    assert runner._modo() == modo_del_log


async def test_pandora_construye_el_vector_verificado(tmp_path: pathlib.Path) -> None:
    """Vector completo contra el README de Pandora, no flags muestreados.

    ``count("--output") == 1`` pasaba igual con ``--game``/``--auto`` inventados
    al lado (señalado en revisión: PR #426) — exactamente la clase de test que
    este ancla existe para reemplazar. Se afirma igualdad de lista completa.
    """
    juego = tmp_path / "Skyrim"
    # El runner crea ``Pandora_Output`` dentro del juego: como en una instalación real,
    # la carpeta del juego existe.
    juego.mkdir()
    runner = PandoraRunner(PandoraConfig(pandora_exe=tmp_path / "Pandora.exe", game_path=juego))
    run_capture = AsyncMock(return_value=(b"ok", b"", 0))

    with patch("sky_claw.local.tools.pandora_runner.run_capture", run_capture):
        await runner.run_pandora()

    argv = run_capture.await_args.args[0]
    assert argv[1:] == [
        "--auto_run",
        "--auto_close",
        "--tesv",
        str(juego.resolve()),
        "--output",
        str(juego.resolve() / "Pandora_Output"),
    ], "Pandora no declara `--game` ni `--auto` (README: `--tesv`, `--auto_run`/`--auto_close`)"


async def test_wrye_bash_falla_cerrado_en_vez_de_lanzar_un_comando_invalido(tmp_path: pathlib.Path) -> None:
    """Wrye Bash no expone build headless: antes corría ``-b`` (=``--backup``, sin valor).

    El comando anterior ni siquiera parseaba —``argparse`` cortaba por el .esp
    posicional y por el ``-f`` faltante—, así que la etapa 6 fallaba con un exit
    code sin causa legible. Elevar la excepción nombrada es lo que le dice al
    operador que la etapa requiere GUI; y cierra el riesgo simétrico de que una
    variante que SÍ parsee haga un backup de settings, salga con código 0 y
    reporte ``success`` sobre un parche que las etapas 7 y 9 del DAG consumen sin
    haberse regenerado.
    """
    runner = WryeBashRunner(
        WryeBashConfig(
            wrye_bash_path=tmp_path / "bash.py",
            game_path=tmp_path,
            mo2_path=tmp_path,
        )
    )
    # Guardia estática (inventario AST) + guardia en runtime (el punto de
    # entrada real de creación de procesos, interceptado): la primera protege
    # contra un import nuevo de `run_capture`/`subprocess`; la segunda contra
    # que algún camino oculto —p. ej. un wrapper que no pasa por esos nombres—
    # spawnee sin que el AST lo vea (señalado en revisión: PR #426).
    with (
        patch("asyncio.create_subprocess_exec") as spawn_mock,
        pytest.raises(WryeBashHeadlessUnsupportedError, match="headless"),
    ):
        await runner.generate_bashed_patch()

    spawn_mock.assert_not_called()
    assert "sky_claw/local/tools/wrye_bash_runner.py" not in _lanzadores_por_modulo()


#: Sitios que construyen ``DynDOLODConfig`` en producción/rig. Igualdad literal,
#: como el censo del runner (`test_dyndolod_t5v21_wiring.py`): un constructor
#: nuevo rompe el ancla hasta que decida si cablea las fuentes de ``-m:``/``-p:``.
CONSTRUCTORES_DE_DYNDOLOD_CONFIG: frozenset[str] = frozenset(
    {
        "sky_claw/local/tools/dyndolod_service.py",
        "docs/validation/2026-09-13_pr580_real_rig/run_phase.py",
    }
)

#: Carpetas censadas: el paquete completo MÁS los harness de rig comprometidos
#: (callers ejecutables reales, no docs: ``run_phase.py`` se corre en el rig).
_CARPETAS_DEL_CENSO_DE_CONFIG: tuple[str, ...] = ("sky_claw", "docs/validation")


def test_todo_constructor_de_dyndolod_config_cablea_m_y_p() -> None:
    """Censo: todo ``DynDOLODConfig(...)`` de producción/rig declara las fuentes.

    El hueco de #593 era exactamente este: ``_ensure_runner`` construía la config
    sin ``plugins_file`` ni ``ini_dir`` —el runner podía emitirlos, pero nadie se
    los daba— y ningún test lo veía porque todos construían la config a mano.
    Este ancla enumera los constructores reales (mismo instrumento que el censo
    del runner en ``test_dyndolod_t5v21_wiring.py``) y exige que cada uno pase
    ``ini_dir=`` y ``plugins_file=``: un constructor nuevo que las omita deja de
    ser un descuido invisible y pasa a ser un rojo.

    Exige la PRESENCIA del kwarg, no que el valor sea no-``None``: ``None`` es la
    respuesta honesta en modo standalone/direct (sin instancia MO2 resoluble),
    y lo que el ancla impide es que la decisión se tome por OMISIÓN.
    """
    encontrados: dict[str, list[bool]] = {}
    for carpeta in _CARPETAS_DEL_CENSO_DE_CONFIG:
        for archivo in sorted((RAIZ / carpeta).rglob("*.py")):
            arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=str(archivo))
            llamadas = [
                nodo
                for nodo in ast.walk(arbol)
                if isinstance(nodo, ast.Call)
                and (
                    (isinstance(nodo.func, ast.Name) and nodo.func.id == "DynDOLODConfig")
                    or (isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "DynDOLODConfig")
                )
            ]
            if not llamadas:
                continue
            clave = archivo.relative_to(RAIZ).as_posix()
            encontrados[clave] = [
                {"ini_dir", "plugins_file"} <= {kw.arg for kw in llamada.keywords} for llamada in llamadas
            ]

    assert set(encontrados) == CONSTRUCTORES_DE_DYNDOLOD_CONFIG, (
        f"constructores de DynDOLODConfig inesperados: {sorted(set(encontrados) ^ CONSTRUCTORES_DE_DYNDOLOD_CONFIG)}"
    )
    sin_fuentes = sorted(
        f"{clave}#call-{indice}"
        for clave, llamadas in encontrados.items()
        for indice, cablea in enumerate(llamadas, start=1)
        if not cablea
    )
    assert not sin_fuentes, (
        f"construyen DynDOLODConfig sin declarar ini_dir/plugins_file: {sin_fuentes}. "
        "El argv productivo quedaría sin -m:/-p: por omisión, que es el hueco de #593."
    )
