# WB315 por el bridge: diseño, plan y registro de ejecución

> Implementación por tareas con TDD (test-driven-development / executing-plans).
> Autorización: continuación del operador del 2026-11-10, sólo sandbox y VM.

**Objetivo:** build LL ONLY auténtico v315 por `wrye_bash`, bajo MO2/USVFS,
verificado semánticamente contra los fixtures ya aprobados. No activar patches.
**Spec:** solicitud del operador y contrato de `05-bridge-wrye-bash-design.md`,
actualizado por las decisiones experimentales siguientes. ADR 0018 sigue propuesta.
**Base MIT de implementación:** `86c895ba`, rama nueva `codex/wb315-native-bridge`.
La continuación histórica `57437884` se conserva. **Base GPL:** `ac714ec444`.
No merge/push. Resultado ejecutado: [15-native-usvfs-report.md](15-native-usvfs-report.md).

## Diseño de esta fase

- Se conserva el broker y su Job Object/fence/atestación. Se agrega un handler
  de sesión específico; no se pasa WB por el validador de TexGen/DynDOLOD.
- La alternativa `MO2 run` no ofrece el resultado autenticado ni la terminalidad
  del broker. El supervisor GPL histórico tiene defectos confirmados y no se usa.
- Un catálogo local explícito, ausente por defecto, fija versión v315, ejecutable,
  hashes de su bundle, raíces del experimento y perfil. El payload no elige
  ejecutables, scripts, shell, entorno ni argv; sólo identifica una corrida
  preparada y su manifiesto sellado. Catálogo y manifest se validan de nuevo.
- Sidecar GPL independiente, nombre `SkyClawWB315LL.exe`, inicialmente onedir.
  El worker de Sky-Claw se prueba primero con Python embebido y después congelado
  por separado. No se deduce equivalencia del bootloader onefile.
- CLI del sidecar cerrada: `--run-root <raíz>`. Reusa el adaptador LL315 y su
  motor intacto. Entradas virtuales con hashes explícitos; configuración efectiva
  y carga observables. Prohibidos GUI, autodetección y activación.
- Se admiten sólo raíces nuevas de corrida y output descartable; no se aplica
  esta capacidad a una instalación normal. El catálogo no existe en producción
  y no se conecta el handler a GUI/LLM/pipeline.
- El controlador del experimento posee el broker exclusivo antes de preparar
  snapshots, hasta terminar verificación/rollback. Ningún snapshot bajo lock
  ajeno ni `unlink` de una lease que no se adquirió.
- Se declaran el workspace completo de WB, el overwrite físico y los proveedores
  físicos `MO2/mods` (una escritura virtual puede terminar allí). Los
  side effects del control plane (descriptor/logs/perfil serializado por MO2)
  se registran aparte. El patch no se habilita ni se restaura sobre drift ajeno.
- Timeout/cancelación usan la supervisión existente, sin `taskkill` nuevo.
  Sólo se restaura output propio tras terminalidad confirmada. Terminación
  desconocida: conservar output/snapshot/lock y cuarentena durable.
- Auditoría Python de mutaciones + hashes de inputs/outputs y logs USVFS.
  No se presenta la auditoría Python como confinamiento del filesystem del SO;
  cualquier limitación de observación nativa queda explícita en el dictamen.

## Invariantes y regresiones

`mergers.py` permanece `9867946a48a96010d2b4cbbe3266cd7194297e9535ecd62f24fb3d96dc511b4a`.
Los dos checkouts históricos no se modifican. No hay cambios a main, perfiles
reales, Golden Master ni FrozenRuntime. No Computer Use ni RPA. La VM mantiene
red/shares/USB/clipboard deshabilitados. Tests y comentarios en español.
Todo ID nuevo entra en las anclas que enumeran handlers/fence/leases; no se
muestrea sólo el camino WB. TexGen/DynDOLOD conservan sus validadores.

## Tareas y evidencia requerida

- [x] **0. Supervisión compartida.** Terminalidad explícita, cuarentena durable,
  lease propia y rechazo post-spawn; taskkill seguro en ambos adaptadores.
- [x] **1. Health y preflight.** Ramas preservadas, health nativo y builds reales
  en VM documentados en el informe final.
- [x] **2. Sidecar GPL.** `ll315/bridge_entry.py` y tests: entrada cerrada,
  hashes de fuentes, resultados falsos, escrituras inesperadas, sin GUI.
  Rojo → verde; congelar onedir con fuentes/licencia y pin del bundle.
- [x] **3. Contrato/handler MIT.** `local/mo2/wrye_bash_contract.py`, contrato
  VFS y handler específico. Tests de claves extra, rutas/reparse, drift del
  ejecutable/bundle, perfil, targets completos y falso éxito. Añadir censos.
- [x] **4. Transacción experimental.** Controlador de broker exclusivo,
  snapshot después de adquirir; rollback sólo propio y tras terminalidad.
  Tests de lock ajeno, timeout/cancelación y cuarentena persistente.
- [x] **5. Nativo.** MO2 con fixtures existentes; probar visibilidad virtual,
  build real, comparación independiente y ausencia de workers/locks huérfanos.
  Guardar inputs, audit, logs, resultados y hashes, también los fallos.
- [x] **6. Worker congelado.** Repetir nativo con el artefacto congelado real;
  incluir identidad del Job y árbol. Un skip/error no se convierte en PASS.
- [x] **7. Regresión/dictamen.** Suites VFS/LL315 relevantes, ruff check/format,
  mypy de módulos MIT cubiertos, diff completo y reporte central actualizado.

## Registro

- 2026-11-10: VMAuthdService detenido; inicio sin privilegios rechazado. Operador
  confirmó iniciarlo; estado Running verificado. Snapshot apagado
  `codex-etapa6-before-wb-usvfs-20261110`, arranque nogui y Tools observados.
- Rama GPL nueva `codex/wb315-usvfs-native`, worktree registrado bajo el repo GPL.
- `origin/main` avanzó externamente a `86c895ba`; no se mergea por restricción
  del operador. El experimento queda fijado a su rama; no acredita otro árbol.
- 2026-11-11: builds real y congelado PASS; cancelación, timeout, drift y pérdida
  del bridge ejercitados nativamente. Evidencia exportada y VM apagada con `soft`.
- Alcance: demostración de laboratorio. No equivale a habilitación productiva;
  las limitaciones y defectos pendientes están enumerados en el informe final.
