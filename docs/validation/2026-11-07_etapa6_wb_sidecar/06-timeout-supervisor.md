# Sidecar WB 315 — timeout, cancelación y rollback del proceso

**Audiencia:** ingeniería / QA adversarial.
**Estado:** **prototipo verificado parcialmente**. Paridad GUI y bridge no verificados.
**Fecha:** 2026-11-07.
**Base:** sidecar GPL-3 `C:\SkyClaw_WB_Sidecar\wb-v315-headless`, rama
`sidecar/wb315-headless`; Sky-Claw `research/etapa6-headless-wb` (docs, sin push).
**Sin tocar** `main`/producción.

## 1. Diseño implementado

El CLI dejó de ejecutar el build en su propio proceso:

1. valida el manifiesto;
2. toma snapshots del artefacto y (si hay activación) de `plugins.txt`;
3. lanza `python -m skyclaw_wb_sidecar.worker` en un proceso hijo;
4. espera con `--timeout` (default 300 s);
5. si vence: `taskkill /PID <pid> /T /F` (o killpg en POSIX), espera el cierre,
   **restaura snapshots**, limpia el lock y escribe result JSON con exit 124;
6. si termina: lee `result.json` del worker y mapea exit codes semánticos.

El worker valida y construye con la misma lógica y transacción ya probadas.

## 2. Resultados ejecutados

### Timeout real (0,2 s)

- `exit=124`, 0,4 s.
- Result JSON: `success=false`, `exit_code=124`, `error="timeout"`.
- **Artefacto y `plugins.txt` quedaron byte a byte iguales**.
- Lock del worker: **ausente** tras la limpieza.
- Evidencia: `evidence/sidecar-timeout/result.json`, `cli.log`, logs del worker.

### Camino normal con timeout amplio (30 s)

- `exit=0`, 2,5 s.
- Result JSON `success=true`, artefacto 1 863 B, masters/grupos, activación.
- Evidencia: `evidence/sidecar-timeout/result-normal.json`.

### Tests

```text
cd C:\SkyClaw_WB_Sidecar\wb-v315-headless
python -m pytest tests -q   -> 38 passed
```

Incluyen timeout no positivo, payload semántico, mapeo de exit codes, además de
contrato, parser TES4, transacción, rollback, target no-BP y activación.

## 3. Límites

- El worker asume `sys.executable` (Python). El **empaquetado congelado** usará
  el mismo ejecutable con un flag `worker`; falta definirlo y probarlo.
- No hay cancelación **cooperativa**: es kill tree; no hay señal de cancelación
  que permita al worker hacer rollback por sí mismo (el rollback lo hace el
  supervisor con snapshots).
- El supervisor restaura si el hijo es matado; si la restauración falla, reporta
  `timeout+rollback falló` y deja constancia (no hay cuarentena automática aún).
- No hay bridge/MO2/USVFS (F3/H-7); no hay paridad GUI 315.
- El timeout por defecto es 300 s; el valor debe venir de configuración cerrada
  en la integración, no de input libre.

## 4. Próxima acción

1. Empaquetar el sidecar congelado y adaptar el supervisor (`sys.frozen`) con
   worker subcommand, manteniendo timeout/kill tree.
2. Integrar verificación/activación con `ProfileSandbox`/journal y mutation
   targets del bridge (diseño).
3. Baseline GUI 315 manual + comparación semántica.
4. Implementar `wrye_bash` en el bridge solo con MO2 descartable abierta.
