# Dictamen final — Wrye Bash desatendido (sidecar GPL-3) para Sky-Claw

> **Actualización 2026-11-09:** este dictamen es el snapshot del handoff.
> Ver [continuación verificada](11-continuacion-verificada.md): el merge heredado
> afecta 91 archivos y no es un port mínimo de v315; E1/E2 se ampliaron con
> pruebas reales, detección cerrada y conflictos LVLI/LVLN. El frozen heredado
> no contiene esos fixes. Bridge, paridad y producción siguen sin verificar.

**Audiencia:** ingeniería / dirección técnica.
**Estado:** **prototipo APTO PARA CONTINUAR; producción NO VERIFICADA; bridge BLOQUEADO.**
**Fecha:** 2026-11-07.
**Rama:** `research/etapa6-headless-wb`, worktree local, sin push; `main` intacto.
**Sidecar GPL-3:** `C:\SkyClaw_WB_Sidecar\wb-v315-headless`, rama
`sidecar/wb315-headless`, commit `e769515311` (+ fixes posteriores).
**Sin tocar** `main`, producción, Golden Master ni FrozenRuntime.

## 1. Objetivo

Construcción **desatendida** del Bashed Patch de Wrye Bash, **Leveled Lists ONLY**,
sin RPA por coordenadas ni `Shift+F10`, sin modificar la instalación real de Skyrim
ni perfiles de producción, con paridad GUI/sidecar y activación transaccional.

## 2. Lo logrado (prototipo)

| Pieza | Evidencia |
|---|---|
| Motor WB **315 + ut-750** headless, sin GUI | merge `d6590f895b`; build real sin ventana |
| **Leveled Lists ONLY** por manifiesto JSON, sin `Table.dat` como API | `01-sidecar-v315-viabilidad.md` |
| **Fixtures reales LVLI** (mismo FormID, entradas extra) y merge | `02-fixtures-conflicto.md`; artifact 1 863 B, LLCT=10, `0x6c1db`/`0x6c1dc` |
| **Sin `wx`** en el build | import hook que prohíbe wx; exit 0 |
| Contrato JSON cerrado, parser TES4 independiente, exit codes | `03-paquete-cli-e1-e2.md` |
| **Transacción/activación/rollback** de artefacto+plugins | `04-transaccion-rollback.md`; 32 tests |
| **Fallo real** WB por target bloqueado (`FileShare.Read`) ⇒ exit 4 sin cambios | `evidence/sidecar-locked-target/` |
| **Timeout** con kill tree y snapshots ⇒ exit 124 sin cambios | `06-timeout-supervisor.md`; real 0,2 s |
| **Frozen onedir** con worker y `Mopy` bundled; normal exit 0, timeout 124 | `07-frozen-sidecar.md`; `dist\SkyClawWBSidecar\SkyClawWBSidecar.exe` |
| **Verificador independiente** Sky-Claw del result JSON | `08-verificador-independiente.md`; 7 tests + result real |
| **Comparador semántico TES4** (ignora SNAM) | `09-comparador-semantico.md`; artefactos reales distintos sha ⇒ equivalentes |
| **Diseño del handler `wrye_bash`** en el bridge | `05-bridge-wrye-bash-design.md`; no implementado |

Tests ejecutados:
- Sidecar GPL: **38 passed**.
- Verificador Sky-Claw: **7 passed**.
- Comparador semántico: **4 passed**.
- Relacionados WB: **69 passed, 1 skipped**.
- `ruff`/`mypy` limpios en los módulos nuevos.

## 3. Lo NO logrado

1. **Paridad GUI 315 (E3): NO VERIFICADA.** El comparador está listo, pero falta
   el artefacto GUI 315 construido por el operador con los mismos fixtures,
   config y load order. Sin baseline no hay paridad, y no se declara por sha.
2. **Bridge MO2/USVFS (E4): BLOQUEADO.** F3/H-7 sigue vigente: MO2 lanzado por
   un proceso no interactivo no inyecta USVFS; no hay instancia descartable
   abierta por el operador. El handler `wrye_bash` solo está **diseñado**, no
   implementado; no se enviaron comandos al bridge de producción.
3. **Cableado a etapa 6 / feature flag:** no implementado. ADR 0016 sigue siendo
   la decisión operativa; no se reemplaza el fallback asistido.
4. **Producción:** no hay activación en servicio, ni journal/locks de Sky-Claw,
   ni feature flag, ni promoción. El frozen es onedir y no se probó en una VM
   limpia.
5. **Fallo real de WB con activación:** se probó target bloqueado; el rollback
   de activación se probó con ejecutor inyectado y activación real; falta una
   matriz completa de fallos con perfil MO2 real.

## 4. Condiciones concretas de bloqueo

- **Bridge:** el operador debe abrir **desde el Explorador** una instancia MO2
  descartable (no producción) y dejarla abierta; luego validar `vfs-health` y
  recién implementar el validador/handler `wrye_bash` con tests adversariales.
- **Paridad:** el operador debe construir el Baseline GUI 315 con los fixtures
  `SkyClawFixtureA/B.esp`, la misma config Leveled Lists y load order; sin RPA.
- **Producción:** no autorizada; requiere feature flag, journal/locks de
  Sky-Claw, activación transaccional y verificación independiente cableadas.

## 5. Riesgos residuales

- No determinismo de `SNAM`/CELL: por eso se agregó el comparador semántico.
- El frozen es onedir, sin firma, no probado en Windows limpio.
- El sidecar tiene lock local; falta integrarlo con el lock/journal de Sky-Claw
  y los mutation targets del bridge.
- El verificador no valida semántica de registros leveled list más allá del
  payload crudo; el comparador cubre estructura, no intención de merge.
- Licencia: sidecar GPL-3 separado; no se agregó código GPL al repo MIT.
- Aún no hay evidencia de paridad GUI real ni de ejecución bajo USVFS.

## 6. Dictamen

| Alcance | Dictamen |
|---|---|
| **Prototipo sidecar GPL (fuente + frozen)** | **APTO PARA CONTINUAR** |
| **Verificación independiente y comparador** | **APTO PARA CONTINUAR** |
| **Paridad GUI 315** | **NO VERIFICADA** |
| **Integración bridge/activación MO2** | **BLOQUEADA** (F3/H-7) |
| **Producción** | **NO VERIFICADO** — ADR 0016 vigente |

No se declara APTO de producción. El fallback asistido no se reemplaza.

## 7. Evidencia y commits

- Docs: `docs/validation/2026-11-07_etapa6_wb_sidecar/00…09`.
- Sky-Claw: `3353f4cc` (verificador), `945905a7` (comparador), docs asociados.
- Sidecar GPL: `e9a81e34b0` … `e769515311`; frozen en
  `C:\SkyClaw_WB_Sidecar\wb-v315-headless\dist\SkyClawWBSidecar\`.
- Sandbox restaurado (`Bashed Patch` 15 197 B sha `040D468E…`); `plugins.txt`
  real 75 B sha `967DB8C8…`; sin procesos residuales.
