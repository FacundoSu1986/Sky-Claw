# Sidecar WB 315 — paquete CLI, E1/E2 y correcciones C1/C2

**Audiencia:** ingeniería / revisión adversarial.
**Estado:** **prototipo verificado parcialmente**. Paridad GUI y bridge no verificados.
**Fecha:** 2026-11-07.
**Base Sky-Claw:** `research/etapa6-headless-wb`, worktree
`E:\Skyclaw_Main_Sync\.worktrees\etapa6-headless-spike`; docs locales; sin push.
**Sidecar GPL-3:** `C:\SkyClaw_WB_Sidecar\wb-v315-headless`, rama
`sidecar/wb315-headless`, commit `e9a81e34b0` (merge v315 `d6590f895b`).
**Sin tocar** `main`, producción, Golden Master ni FrozenRuntime.

## 1. Correcciones C1/C2

### C1 — El commit `e9439a34` existe y fue inspeccionado

- URL: https://github.com/wrye-bash/wrye-bash/commit/e9439a34e30dfe11f49b78709d4a83e42541f201
- Local: `git show --stat e9439a34` ⇒ 3 archivos, +258 líneas:
  `Mopy/bash/barg.py`, `Mopy/bash/bash.py`, `Mopy/bash/patcher/patch_cli.py`.
- **No está mergeado en `v315`** (reverificado el 2026-11-09:
  `git merge-base --is-ancestor e9439a34 v315` devuelve 1).
- El commit fue recuperado y su diff analizado; el resultado de esta continuación
  **no depende** de un “commit no localizado”. La base usada para el sidecar es
  `ut-750-patcher-config-hierarchy` + `v315`, no un cherry-pick del commit.

### C2 — El bridge existente es más avanzado y requiere validador propio

- `vfs_contracts.py` tiene `ALLOWED_VFS_TOOL_IDS`/`ALLOWED_VFS_SESSION_TOOL_IDS`
  y `VFS_TOOL_EXECUTABLE_NAMES` (`texgen`, `dyndolod`).
- `vfs_worker._validate_session_launch` no es genérico: exige un game mode
  (`-sse`/`-tes5vr`), switches `-d:`, `-p:` (plugins.txt del perfil), `-m:`
  (carpeta con `Skyrim.ini`) y `-o:` igual al output declarado. Es específico de
  TexGen/DynDOLOD.
- **Agregar `wrye_bash` a la allowlist no alcanza.** Hace falta:
  - un `tool_id` propio y una familia de ejecutable (p. ej. el sidecar congelado);
  - un `_validate_wrye_bash_session_launch` cerrado: manifiesto/result como rutas
    absolutas dentro del job, sin switches arbitrarios, sin shell, con
    `--manifest`/`--result` únicos;
  - handler de sesión que espere el proceso y valide exit code + artefacto;
  - mutation targets, attestation USVFS y tests adversariales.
- **No se modificó el bridge** en esta ronda; solo análisis estático.

## 2. `patch_cli.py` vs `config_patchers.py`

- `e9439a34:Mopy/bash/patcher/patch_cli.py` importa
  `basher.constants`, `basher.gui_patchers` y `basher.patcher_dialog`
  (`_init_settings`, `_load_gui_patchers`, `_finish_headless_*`). Es un CLI
  experimental que **todavía arrastra GUI**; no es aplicable tal cual sobre v315.
- `ut-750-patcher-config-hierarchy:Mopy/bash/patcher/config_patchers.py` separa
  `PatcherConfig`/`ListPatcherConfig` del panel GUI e incorpora
  `PatchBuilder.build_patch()` y `_run_bashed_patch_cli`. Sus imports no incluyen
  `basher`/`wx`.
- **Prototipo heredado:** merge de `ut-750-patcher-config-hierarchy` y `v315`
  (`d6590f895b`) + sidecar que subclasea `PatchBuilder`. La auditoría del
  2026-11-09 corrigió la calificación anterior de «mínimo»: cambia 91 archivos,
  incluido el merger. No constituye el port estrecho solicitado.
  Ver [continuación y evidencias](11-continuacion-verificada.md).

## 3. E1 — configuración sin GUI (ejecutado)

Paquete GPL `skyclaw_wb_sidecar`:
- Manifiesto JSON cerrado: solo `Leveled Lists`, fuentes explícitas, tags
  `Relev`/`Delev`; rutas absolutas y `Data/`; sin `Table.dat` como API.
- Traducción interna a `ListsMerger` (`configItems`, `configChecks`,
  `configChoices`, `isAutoChecked=False`).
- Tests: **19 passed** (`pytest tests -q`), cubren schema, paths, patch name,
  sources, tags, duplicados, parser TES4 independiente y exit codes del CLI.
- Corrida del **paquete nuevo** con `run_cli_no_wx.py` (import hook que prohíbe wx): exit 0, 2,4 s, artefacto 1 863 B sha `2401093F…`, masters Skyrim+Dawnguard, grupos LVLN/LVLI. Evidencia: `sidecar-cli-test/result-no-wx.json` y `cli-no-wx.log`.
  ventana. La única dependencia GUI que queda en el código de WB es el camino de
  error de boot/GUI (`_show_boot_popup`), no el build exitoso; falta cubrir ese
  camino con un test de fallo forzado.

## 4. E2 — construcción aislada con fixtures de conflicto (ejecutado)

Fixtures `SkyClawFixtureA/B.esp`, mismos `LVLI 0x15c6e`, entradas extra
distintas, tags `Relev`/`Delev`, load order **antes** del Bashed Patch.

Resultado del CLI sidecar:
- `exit=0`, 2,4 s, sin ventana, sin `wx`.
- Artefacto **1 863 B**, sha `D9E064BD…`, masters `Skyrim.esm` + `Dawnguard.esm`,
  grupos `LVLN` + `LVLI`.
- Result JSON: `success=true`, engine (v315 + merge), config efectiva, pre/post,
  exit code, masters/grupos.
- `LVLI 0x15c6e`: `LLCT=10` (8 originales + A + B); incluye `0x6c1db`/`0x6c1dc`.
- Evidencia: `evidence/sidecar-cli-test/` y `evidence/fixtures-leveled-conflict/`.

## 5. E3/E4 — estado

- **E3 paridad GUI 315: NO VERIFICADA.** No hay baseline GUI 315 con los mismos
  fixtures/config/load order. Requiere operación humana (sin RPA). No se declara
  paridad por SHA ni por “el ESP existe”.
- **E4 MO2/USVFS: BLOQUEADA.** F3/H-7 sigue vigente: MO2 lanzado desde shell no
  inyecta; además había una instancia de producción abierta que no se tocó. No se
  enviaron comandos al bridge ni se ejecutó el build bajo USVFS.
- El launcher `run` de MO2 queda como diagnóstico futuro, pero no se confunde
  “lanzó” con “el proceso hijo y el artefacto son correctos”.

## 6. Dependencias gráficas pendientes

- `bash._show_boot_popup` (fallback tkinter antes de wx) en errores de boot.
- `basher.constants/gui_patchers/patcher_dialog` en el prototipo `patch_cli`
  (no usados por el sidecar).
- El camino de error del build headless no está cubierto por el import hook de
  éxito; hay que forzar un fallo (perfil inválido, plugin ausente) y verificar
  que no abre ventana.

## 7. Tests y comandos ejecutados

```text
cd C:\SkyClaw_WB_Sidecar\wb-v315-headless
python -m pytest tests -q          -> 19 passed
python -m skyclaw_wb_sidecar --manifest ... --result ...  -> exit 0
```

Evidencia del CLI: `result2.json`, `artifact-cli-fixtures.esp`, `cli2.log`.
Sandbox restaurado (`Bashed Patch, 0.esp` 15 197 B sha `040D468E…`; plugins
sandbox y `Table.dat` restaurados; real `plugins.txt` 75 B sha `967DB8C8…`).

## 8. Diff mínimo del prototipo

- Sidecar GPL (commit externo `e9a81e34b0`):
  `skyclaw_wb_sidecar/{config,artifact,builder,cli,__init__,__main__}.py`,
  `tests/test_sidecar_contract.py`, `tests/test_sidecar_cli.py`, README.
- Sin cambios al motor de WB salvo el merge upstream; sin código GPL en Sky-Claw.
- Sky-Claw: solo docs de esta investigación (rama local).

## 9. Riesgos residuales

1. **Paridad GUI/sidecar no medida**; es el criterio pendiente más importante.
2. **No determinismo**: `SNAM`/CELL (79 B) exige comparación semántica.
3. **Bridge sin `wrye_bash`**: validador/handler/attestation/tests no implementados.
4. **Sin activación ni rollback** de `plugins.txt`; sin locks ni cuarentena.
5. **Sin timeout/cancelación** desde Sky-Claw; el sidecar puede colgarse.
6. **Error de boot/GUI** no cubierto por test de fallo; riesgo de popup.
7. **Empaquetado/licencia**: sidecar GPL-3 separado; falta definir distribución.
8. **Feature flag** y fallback asistido aún no cableados.

## 10. Dictamen

| Alcance | Dictamen |
|---|---|
| **Prototipo sidecar GPL** | **APTO PARA CONTINUAR** — build headless real, Leveled Lists ONLY, conflictos LVLI, sin wx, tests 19/19 |
| **Paridad GUI 315** | **NO VERIFICADA** |
| **Integración bridge/activación** | **BLOQUEADA** (F3/H-7 + validador/handler pendientes) |
| **Producción** | **NO VERIFICADO** — no reemplaza ADR 0016 |

## 11. Próxima acción concreta

1. **Baseline GUI 315 manual** con los fixtures y misma config; comparación
   semántica GUI/sidecar con oráculo independiente (idealmente xEdit).
2. **Test de fallo headless**: perfil inválido/plugin ausente; verificar exit code,
   sin diálogo, sin escritura fuera del sandbox.
3. **Diseñar el validador `wrye_bash`** (sin implementar el bridge hasta tener
   entorno MO2 descartable) y el handler de sesión con mutation targets.
4. **Timeout/cancelación/rollback** en Sky-Claw antes de cualquier feature flag.
