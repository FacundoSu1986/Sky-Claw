# RC5 — ejecución integral y bloqueo de seguridad, 2026-11-13

**Dictamen: `RC5_BLOCKED`. NO-GO para el piloto.** Se instaló y ejecutó el
candidato integral dentro de la VM aislada. Su primer health real mediante MO2
falló en la adopción de descendientes. No se acreditó ningún build WB315 de este
candidato ni una nueva comparación semántica. No se preparó un RC5 FINAL.

## Candidatos y preservación

| Componente | Commit / SHA-256 |
|---|---|
| MIT congelado y ejecutado | `db52a6cf3235426f018738b5aa4769d950c3029f` |
| `SkyClawApp.exe`, 20.377.508 bytes | `cdfb7071dd6db48007a32c0f017dd6d5d2fc4a6be1b26dc3ea0e7019e15298b8` |
| ZIP MIT integral | `7021510096f75be8ae8ea6b2162911735398f4aa6af6c8a73f741152c20ea07f` |
| ZIP de fuente MIT canónica | `6ab8384007d4a1fe1ae813fcb20de06aaf43e77d897bc0c8d2384bef580a44a5` |
| GPL conservado | `0b180a7c8d08da0bed4aad64d0b248ff1e618b9a` |
| ZIP GPL | `fa06480b1714d54db76176e2ba27b6f8d976ebae38fa6e57d398ac43e03074b1` |
| EXE GPL | `b88c04f22c8ec683a6f9e5d667eac0b8e147d9f1262dcf8cde4ba8c82e06ef65` |
| `mergers.py` WB315 | `9867946a48a96010d2b4cbbe3266cd7194297e9535ecd62f24fb3d96dc511b4a` |

La fuente del binario es el commit db52, anterior a este informe. Un commit
documental posterior no constituye otro candidato. `main` permaneció en
`2dab73ad4099feb122f6f0dcbcebcd8001c02f85`; no hubo push, PR, merge ni despliegue.
Los artefactos de RC4 y del checkpoint c593 permanecen intactos. MIT y GPL siguen
en paquetes separados. ADR 0016 conserva el camino asistido de producción y ADR
0018 continúa propuesta.

## Ejecución nativa observada

VM exclusiva: `C:\SkyClaw_Spike_Sandbox\vm-rc-20261111-03\MO2-Audit.vmx`.
Snapshot recuperado: `codex-rc5-installed-510e-20261112`. Sin adaptador de red,
HGFS, carpetas compartidas, portapapeles ni drag-and-drop. No se utilizó CUA,
UIA, RPA ni elevación dentro del guest. Defender no se modificó.

Instalación nueva bajo `wb315-rc-20261112-04`, con verificación de ZIPs, sello
de fuentes y 2.087 archivos del candidato. Los assets privados y el bootstrap
quedaron dentro de la VM; no forman parte de la evidencia redistribuible.

La entrada real `SkyClawApp.exe --mode stage6 preparar` abrió AppContext y el
servicio compartido por el dispatcher. Sin tabla de opt-in respondió
`ESPERANDO_OPERADOR`, con testigo durable y parche ausente. El exit code 2 de
esa respuesta pendiente es esperado; no representa un build.

Sobre el **mismo** perfil `WB315RC` y UUID
`88bc078a-bdbd-4dd1-aefa-4f7d429426d6`, se configuró opt-in de operador, con
opt-in del agente deshabilitado. MO2 cargó el bridge, que llegó a ready. El
primer health falló antes de alcanzar el sidecar:

```text
VfsBridgeTerminationError
OpenProcess(6580): GetLastError=5
OpenProcess(6632): GetLastError=5
terminal_state=unknown
confirmed_terminal=false
terminality_unknown=true
rollback_forbidden=true
```

Los PIDs 6580 y 6632 correspondían a `csrss.exe` y `winlogon.exe`, creados antes
del nuevo worker y con un PPID numéricamente reutilizado. El bridge intentó
abrirlos con derechos de mutación antes de poder comparar su creación. No se
obtuvieron esos handles ni se mutaron esos procesos. No se relajó la cuarentena
ni se interpretó el censo posterior vacío como un evento terminal del protocolo.

**Merge, Delev, control sin Delev, Relev y control sin Relev no están verificados
para este candidato integral.** No se reemplaza esa ausencia con la matriz
histórica que sí pasó. No se activó ningún parche.

## Tests realmente ejecutados

| Ejecución | Resultado y alcance |
|---|---|
| Regresión db52, 71 archivos | 2.030 PASS, 33 SKIP, 0 FAIL, con gate de worktrees activo |
| VM, tres suites de procesos/Job Objects | 35 PASS, 0 SKIP; worker de desarrollo y EXE congelado real, organizer sintético |
| VM, timeout tardío del arnés | 1 PASS, 0 SKIP |
| VM, inventario/transacción | 50 PASS, 0 SKIP; fallos de enumeración inyectados y controles físicos NTFS |
| Ruff check / format | PASS; 1.086 archivos formateados |
| mypy | PASS, 445 fuentes dentro del alcance configurado del repo |
| Auditoría independiente de trazabilidad | 75 comprobaciones, 0 hallazgos, exclusivamente estáticas |

Las suites se informan separadas y no se suman los casos solapados. En los gates
nativos se elevó `PytestUnhandledThreadExceptionWarning` a error; no apareció.
Las pruebas de Job Objects con organizer sintético no sustituyen al bridge MO2.
Los 33 SKIP de regresión no se presentan como ejecución del EXE congelado.

La primera regresión db52 registró 2.025 PASS, 33 SKIP y 5 FAIL. Sus temporales
generaban rutas de cuarentena de 262 caracteres; `icacls` devolvía error 3.
Se preservaron XML/logs y se repitió **la misma suite** con una base temporal
más corta, sin modificar código, ACLs globales ni tests. El clon de integración
tiene registro Git independiente y declara `SKYCLAW_WORKTREE_ROLE=integracion`;
el gate sigue activo. Los worktrees históricos ajenos no se movieron ni borraron.
Esto no demuestra soporte general de rutas largas en la aplicación.

El arnés nativo tuvo dos fallos de preparación conservados: faltaba
`typing_extensions` y el filtro `_pth` había omitido `site-packages`, por lo que
no encontraba `psutil`. Se añadió la dependencia de test separada y se corrigió
solo el `_pth` privado del intérprete de tests, excluyendo la fuente histórica
`source-final`. Las corridas v3 anteriores usan las fuentes db52 entregadas y
el mismo EXE instalado; no se alteró el candidato para hacerlas pasar.

## Defectos abiertos

| ID | Severidad | Evidencia y estado |
|---|---|---|
| N1 | P1 | Health nativo falla por PPID reutilizado y proceso protegido ajeno. Abierto. |
| N2 | P1 | Carrera snapshot → primera apertura: un PID hijo reutilizado puede referir a un ajeno que se adopta. Repro sintético independiente confirmado también en db52. Abierto. |
| N3 | P2 | El cierre fallido de un handle de consulta retenido se silencia al finalizar la adopción. Repro independiente. Abierto. |

Ubicaciones del candidato: `plugin_bundle/skyclaw_bridge/runtime.py`, adopción
líneas 220–241 y cierre líneas 270–275; apertura Win32 líneas 953–964. El informe
independiente conserva la distinción entre el candidato db52 y la propuesta
experimental posterior.

Se ensayó con TDD separar consulta y mutación: 5 RED y 113 PASS/1 SKIP en su
suite focal posterior. La prueba nativa independiente de derechos mínimos dio
ACCESS_DENIED también con `0x1000` y `0x101000` para ambos procesos protegidos.
Por tanto esa propuesta **no cierra N1 ni N2** y fue rechazada. Su patch, fuentes,
tests y revisión se conservaron como `rejected-access-*`; no forman parte del
binario ni quedaron aplicados en el código de producto. No se ignoraron procesos
por nombre, PID ni error 5; tampoco se usaron campos reservados de Windows para
inventar una identidad.

## Estado físico y recuperación

La exportación final verificó nuevamente los 2.087 archivos contra los paquetes.
Censo: cero procesos del candidato y de las demás rutas del laboratorio, cero
resource locks y cero archivos de lock de instancia activos. Permanece una
cuarentena durable del health. No hubo snapshot de build ni rollback, porque
el fallo ocurrió antes de esa frontera. La VM quedó suspendida con el estado
preservado; no se cambió la VM original de otra unidad.

Para retomar: conservar cuarentena y pre/postimágenes, corregir la identidad de
descendientes y los cierres con RED/GREEN y revisión independiente, construir
otro RC5 sellado y ejecutar nuevamente la campaña completa. No borrar el
marcador ni restaurar sobre una sesión de terminalidad incierta. La liberación
y recuperación necesitan evidencia explícita de ownership, identidad y fin del
árbol; el censo vacío por sí solo no acredita el evento que faltó.

Siguen pendientes los cinco builds y sus comparaciones semánticas, la matriz
adversarial integral de cancelación/timeout/bridge-loss/crash/árbol incompleto,
lock ajeno, drift, cambios concurrentes, snapshot/restauración fallidos y
reconciliación. La activación transaccional permanece un gate independiente;
no se implementó como atajo. No se acredita rollback completo de MO2 ni auditoría
de todas sus escrituras durante un build que no ocurrió.

## Evidencia

Raíz externa: `C:\SkyClaw_Spike_Sandbox\spike-headless-wb\evidence\wb315-rc5-closure-20261112-01`.

- `installation-db52.json`, recibos `db52-assisted-default-*` y
  `db52-opt-in-after-assisted-*`, `db52-first-native-report.json`.
- `db52-health-diagnostic.zip`, `db52-limited-query-probe.json`.
- `db52-native-{35,extra,inventory}-v3.{xml,log}` y `db52-native-v3-exits.json`.
- `regression-db52*`, `static-gates-db52.json` y comandos íntegros.
- `final-db52-trace-report.{md,json}`, verificador reproducible y
  `adoption-access-review.{md,json}`.
- `db52-native-evidence-final.zip`, `final-physical-verification.json`,
  `vm-final-state.json` y auditoría final de los siete vectores.

La trazabilidad compara bytes Git/ZIP/build y 299 code objects propios del PYZ
más `__main__`. El bundle GPL conserva sus hashes y 888 fuentes inventariadas;
esta revisión no prueba equivalencia de todo el binario GPL con sus fuentes ni
reproducibilidad del bootloader/dependencias nativas.

La continuación P0 y sus estados N1/N2/N3 se registran en
[24-rc5-process-identity.md](24-rc5-process-identity.md); no cambia el dictamen de
este candidato db52.
