# Sidecar Wrye Bash 315 — viabilidad headless (resultado parcial)

**Audiencia:** ingeniería / revisión arquitectónica.
**Estado:** **viabilidad técnica parcial**. No hay sidecar empaquetado, paridad GUI,
integración con bridge ni activación transaccional. No es `APTO`.
**Fecha:** 2026-11-07.
**Base Sky-Claw:** `research/etapa6-headless-wb`, HEAD `3cc5ad80` + esta evidencia
(worktree `.worktrees/etapa6-headless-spike`; sin push).
**Sidecar (GPL-3, fuera del repo MIT):** `C:\SkyClaw_WB_Sidecar\wb-v315-headless`,
rama `sidecar/wb315-headless`, merge commit `d6590f895b`
(`origin/ut-750-patcher-config-hierarchy` + `v315`, merge limpio).
**Fuentes:** upstream `wrye-bash/wrye-bash` (`v315` `9b3e1c57`; `e9439a34`; ramas
`ut-750-*`), ADR 0016/0018, `final-report.md` del spike, evidencia del sandbox.

## 1. Qué se probó

Se creó un worktree **GPL-3 separado** con:
- Base `origin/ut-750-patcher-config-hierarchy` (contiene `PatchBuilder`,
  `config_patchers.py`, `HeadlessProgress` y `_run_bashed_patch_cli`).
- Merge `v315` sobre esa base (`git merge v315 --no-ff`, **sin conflictos**).
- `Mopy/bash.ini` apuntando solo al sandbox.
- Un wrapper externo (`run_wb_v315_*.py`) que llama `bash.main(barg.parse())` con
  `--build-bashed-patch`, `-o/-l/-p` del sandbox, y escribe el exit code.

Ejecución con Python 3.11.9 + wxPython 4.2.5 del venv del spike, **sin abrir ventana**.

### 1.1 Build default (control)

- `exit=0`; 9–12 s; artefacto **16 760–16 839 B**; log de progreso 100%; sin ventana.
- Se probó con un import hook que **falla si se importa `wx`**:
  - `SIDECAR_BLOCK_WX=1` + `--build-bashed-patch` ⇒ `exit=0`, build completo.
  - **Conclusión: el camino headless probado no importa `wx`.**

### 1.2 Build con configuración explícita Leveled Lists ONLY

Se agregó un JSON de sidecar (no `Table.dat`) y una subclase de `PatchBuilder` que
**ignora la config guardada** y aplica solo la explícita; los demás patchers se
deshabilitan:

```json
{
  "schema": 1,
  "patchers": {
    "ListsMerger": {
      "isEnabled": true,
      "configItems": ["Update.esm", "Dawnguard.esm"],
      "configChecks": {"Update.esm": true, "Dawnguard.esm": true},
      "configChoices": {"Update.esm": ["Auto", "Delev"],
                        "Dawnguard.esm": ["Auto", "Relev", "Delev"]},
      "autoIsChecked": false,
      "remove_empty_sublists": false
    }
  }
}
```

Resultado:
- `exit=0`, 2,5 s, **1 827 B**, sha `C4A42EF7…`, sin `wx`, sin ventana.
- Log: **solo `Leveled Lists`** (no Tweak/Contents/Timescale/Alias/Import).
- Estructura: `LVLI: 4`, `LVLN: 2`, masters `Skyrim.esm` + `Dawnguard.esm`,
  `dataSize=240`, flags ESL.
- Evidencia: `evidence/sidecar-v315-leveled-only/` (artifact, log, JSON, wrapper,
  exit code).

Esto valida **mecánicamente** “Leveled Lists ONLY” desde un contrato JSON, sin
`Table.dat` como API pública.

## 2. No determinismo observado

Dos corridas default con el mismo artefacto y `Table.dat` restaurados produjeron
**16 839 B** y **16 760 B** (`SNAM` cambia: “Updated: … 20:27:30” vs “20:27:39”).
La comparación estructural coincide en `HEDR.numRecords=86`, masters, grupos y
subrecords, pero difiere el `fileSize` en 79 B (mismo patrón ya visto en el spike).
**La igualdad byte a byte no es el criterio**: hace falta comparación semántica por
registros y decidir si el timestamp/`CELL` se normaliza o se tolera.

## 3. Límites de esta evidencia

- **No hay paridad GUI/sidecar**: falta un baseline GUI 315 con la *misma* config,
  load order, Bash Tags y fixtures con conflictos reales de leveled lists. El GUI
  requiere operación humana; no se usó RPA por coordenadas.
- **No hay fixtures de conflicto**: los sources usados son masters oficiales; el
  sidecar compila LVLI/LVLN, pero no se demostró contra mods que se pisen.
- **No es un sidecar empaquetado**: el wrapper y la subclase son un prototipo de
  laboratorio; falta contrato versionado, validación de configuración, salida JSON,
  manejo de errores/timeout/cancelación, y tests TDD nativos.
- **No hay activación/rollback**: no se toca `plugins.txt` ni se activa el parche.
- **Bridge MO2/USVFS sigue bloqueado** (F3/H-7): no se integró nada; se dejó de
  intentar cuando la instancia sandbox no quedó inyectable y solo había una MO2 de
  producción abierta, que no se tocó.
- **Licencia:** todo el trabajo del sidecar está **fuera** del repo MIT y es GPL-3;
  no se agregó código GPL a Sky-Claw.

## 4. Próximos pasos (en orden)

1. **Fixture de conflictos**: crear dos plugins LVLI/LVLN que modifiquen el mismo
   registro y un perfil descartable; baseline GUI 315 **manual** del operador con la
   misma config; comparación semántica GUI vs sidecar.
2. **Sidecar productizable (GPL aparte)**: CLI/JSON versionado, validación de
   config (solo `ListsMerger`, sources, tags), errores estructurados, exit codes,
   timeout/cancelación, import-sin-wx como test, tests TDD nativos Windows.
3. **Bridge (cuando haya MO2 descartable)**: registrar `wrye_bash` como tool GUI
   allowlisted, no argv arbitrario; atestación USVFS, mutation targets, tests.
4. **Activación transaccional**: snapshot/lock/restore de `plugins.txt`, activar el
   BP, rollback y `verificar_etapa_asistida`.
5. **Dictamen final** con matriz de fallos y paridad; no reemplazar ADR 0016 hasta
   cumplir todo.

## 5. Dictamen de esta ronda

- **Sidecar v315 headless:** **viable técnicamente** (compila, Leveled Lists ONLY
  por JSON, sin wx, exit 0, artefacto LVLI/LVLN).
- **Paridad GUI/sidecar:** **NO VERIFICADA**.
- **Integración bridge/activación:** **BLOQUEADA / NO VERIFICADA**.
- **Global:** **NO VERIFICADO**; sin `APTO`.

## 6. Evidencia

- Sidecar: `C:\SkyClaw_WB_Sidecar\wb-v315-headless` (rama local, GPL-3).
- Config/wrapper: `C:\SkyClaw_WB_Sidecar\config\leveled-only.json`,
  `C:\SkyClaw_WB_Sidecar\run_wb_v315_sidecar.py`.
- Corridas: `C:\SkyClaw_Spike_Sandbox\spike-headless-wb\evidence\sidecar-v315-test\`
  (default) y `...\evidence\sidecar-v315-leveled-only\` (Leveled Lists).
- Diagnóstico previo/bridge: `docs/validation/2026-11-07_etapa6_wb_sidecar/00-diagnostico-inicial.md`.
