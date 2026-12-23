# RC: estado explícito de terminalidad

El reporte histórico `v315-native-usvfs-20261110-01/executed/frozen-disconnect-proof/report.json`
registró `VfsJobTimeoutError`, `rollback_forbidden=true` y cuarentena, pero ambos
booleanos de la sesión quedaron en `false`. `result()` propagaba el error del
driver sin actualizar la sesión; las propiedades sólo leían ese estado local.

`VfsProcessSession.terminal_state` es ahora la única fuente del estado público:

| Estado | `confirmed_terminal` | `terminality_unknown` | Significado |
|---|---|---|---|
| `pending` | false | false | Todavía no existe una prueba terminal; no autoriza restaurar |
| `confirmed` | true | false | El broker completó el fence del árbol |
| `unknown` | false | true | Falló la prueba terminal; excepción con veto de rollback |

Las propiedades sincronizan el driver ya completado sin exigir consumir
`result()`, `wait()` ni `cancel()`. Un callback conserva el estado también si
el caller abandona el resultado. `tool_exit` y un `job_result` parcial no prueban
que haya terminado el árbol. Un error de protocolo conserva precedencia y recibe
el veto si el teardown también falló. `unknown` no se borra mediante una
cancelación posterior que ya no tenga tracking.

La cancelación del driver publica la prueba antes de que `Task.cancelled()`
pierda los atributos de `CancelledError`. Los errores inesperados de espera o
cierre también se transportan como `teardown_error`, preservando el timeout,
la cancelación o el error original en los dos caminos: `submit()` y sesión.

## Consumidores y matriz

El censo AST enumera todos los constructores y aperturas en `sky_claw/` y
`scripts/`. El broker construye la sesión; `BrokeredDynDOLODSpawnStrategy` abre
la sesión y construye `BrokeredDynDOLODProcess`. El adaptador expone el mismo
enum y booleanos; no reconstruye el estado.

`tests/test_vfs_session_terminality_state.py` cubre:

- Timeout con veto, bridge-loss y deadline por `result`, `wait`, `returncode`,
  `cancel` y propiedades directas.
- Adaptador por `wait`, `terminate`, `kill` + `wait`, `captured_output` y
  propiedades.
- Pendiente con `tool_exit` y resultado parcial; éxito y fallos con fence
  confirmado antes de consumirlos.
- Error directo de cierre y cancelación repetida; error de protocolo que no
  tapa el veto; cancelación del driver y fallos inesperados en sesión/`submit`.
- Restauración real con `DirectoryRollback`: sólo se restaura en el control
  con terminalidad confirmada; se preserva la mutación ante `unknown`.

El replay local y las salidas de verificación quedan en
`C:/SkyClaw_Spike_Sandbox/spike-headless-wb/evidence/wb315-rc-20261111-01/terminality/`.
Son pruebas de contrato y sockets falsos; no sustituyen el gate nativo del
candidato integral en VM. La evidencia histórica se conserva sin modificar.
