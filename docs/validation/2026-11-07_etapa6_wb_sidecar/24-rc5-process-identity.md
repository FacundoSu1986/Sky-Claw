# RC5 P0 — procedencia de procesos, 2026-11-13

**BLOCKED / NO-GO.** N1 y N2 siguen abiertos. N3 queda corregido y revisado en
el alcance de ownership y diagnóstico comprobado de `c1dfee01`. No se reconstruyó el candidato integral ni se
repitió health/build WB sobre una cadena de identidad todavía insegura.

## Ciclo real actual

```mermaid
sequenceDiagram
    participant B as Bridge Python en MO2
    participant J as Job propio de Windows
    participant M as MO2 startApplication
    participant U as USVFS
    participant W as Worker / bootloader
    B->>J: Crear nombre aleatorio, KILL_ON_CLOSE, sin breakaway
    B->>M: Ejecutable y argumentos fijos, perfil seleccionado
    M->>U: CreateProcessHooked, CREATE_BREAKAWAY_FROM_JOB
    U->>W: Crear suspendido e inyectar
    U->>W: Reanudar porque MO2 no pidió suspensión
    Note over W: Código de inyección, DLLs forzadas y worker pueden correr
    Note over W: Onefile puede crear el hijo Python antes del retorno
    U-->>M: PROCESS_INFORMATION original
    M->>M: Cerrar hThread
    M-->>B: Transferir hProcess
    B->>J: AssignProcessToJobObject(hProcess original)
    B->>B: Adopción actual por snapshot/PPID — N1/N2 ABIERTOS
    B-->>B: Launcher transfiere hProcess al monitor sólo al arrancarlo
    Note over B,J: Monitor exige raíz señalizada, Job vacío y cierre válido
```

El Job existe antes del spawn, pero **la asociación no existe desde el
nacimiento**. Retener el handle del padre no liga el PID de un hijo observado
en un snapshot con la encarnación que una apertura posterior devuelve. El
worker conserva además otro camino de consulta y terminación por PID; reducir
derechos o comparar solamente creación no corrige ese origen.

Fuente primaria fijada: [MO2 2.5.2, spawn.cpp](https://github.com/ModOrganizer2/modorganizer/blob/9c130cbf2fc7225fb2916e46419af50671772aa0/src/spawn.cpp#L385).
La investigación independiente conserva commits, rutas y hashes de MO2/uibase,
USVFS y PyInstaller en `architecture-sources/manifest.json`. No se afirma
equivalencia binaria de toda esa fuente con las DLLs instaladas.

## Comparación A/B/C

| Opción | Resultado comprobado | Límite MO2 actual |
|---|---|---|
| A: crear suspendido, asociar, reanudar con hThread original | Windows nativo: proceso sin ejecutar, asociación por hProcess original, hijos contenidos | `startApplication` no entrega hThread ni permite pedir suspensión; MO2 lo cierra y USVFS reanuda antes del retorno |
| B: `STARTUPINFOEX` + `PROC_THREAD_ATTRIBUTE_JOB_LIST` | Windows nativo: pertenencia ya cierta al nacer, antes de reanudar; también con onefile | El API público no acepta STARTUPINFOEX/atributos ni flags de creación |
| C: bootstrap cooperativo, sin hijos hasta probar Job propio | Hipótesis para TCB cerrado, **no implementada ni aprobada en producto** | USVFS puede ejecutar DLLs forzadas antes del entry point; no se acredita esa ventana con un gate en main |

Windows documenta la [herencia del Job](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
y la [lista de atributos de creación](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute).
Las pruebas directas comprueban esas primitivas, no que un plugin MO2 pueda
insertarlas en su `startApplication` existente.

Para C, un INI sin entradas de forced libraries no demuestra deshabilitación:
hay defaults del game plugin y estado del perfil actual en memoria. El override
de perfil no sustituye necesariamente la selección previa de esas librerías.
Tanto ejecutable como cwd bajo mods pueden activar `adjustForVirtualized` y
cambiar el root efectivo. La API pública no expone todos esos datos cargados.
No se compensa ese límite con procesos encontrados en el listado global.

Se escribió un spike C externo, sin incorporarlo al repo de producto. No llegó
a generar un EXE: tres headers UCRT locales tenían su tamaño normal pero todos
sus bytes eran cero. Se conservaron source/log/huellas y no se reparó ni alteró
el SDK del host. Ese intento no constituye una prueba de C ni una imposibilidad
general del bootstrap; la precondición de código anterior al gate sigue abierta.

## Corrección N3 y ownership

Commits de código MIT:

- `18a5b5a8f9a4a1d6a707aff289ec20d5f62a95e7`: fallos de cierre observables en
  bridge y worker, snapshots y Job preexistente incluidos; ledger permanente de
  cierres y conservación de causas.
- `eb14960178b78ef4391b7923fa81f550bbc1f8b2`: conserva la identidad raw del Job
  fallido para diagnóstico, con todos sus operadores bloqueados. El test hermano
  previo de terminalidad quedó intacto; no se eliminó su requisito.
- `7d5b62e28b0a18effcb7e11911fb8d9d5ca14e0e`: el fallo simultáneo de identidad y
  cierre viaja en una excepción compuesta, aun sin handlers ni stderr.
- `1a9a5c37d2f0030f92540c91ee7e7dc626474560` y
  `c1dfee01c6e86366d2bd27355eeb665dc1592524`: retiran el nuevo import
  `contextlib` que rompía el censo de arranque liviano. El `finally` garantiza
  propagar el compuesto aunque el logger auxiliar falle, sin debilitar el
  censo ni suprimir Ruff SIM105.

El handle original de proceso pertenece al launcher hasta el inicio del monitor;
después lo cierra sólo el monitor. La adopción recibe ese root prestado y no lo
cierra. Cada handle abierto por la consulta/adopción se intenta cerrar una vez,
incluido el snapshot. Un fallo no impide intentar cerrar los hermanos y no se
descarta si un PID muere, cambia el error de otra ronda o falla la enumeración.

`CloseHandle=False` del Job consume el intento, conserva el error y su identidad
raw para diagnóstico. `assign`, `adopt_descendants`, `terminate`,
`active_processes` y `close` rechazan ese estado; no reutilizan el valor ni
vuelven a cerrarlo. Los cinco sitios de CloseHandle de ambos módulos se enumeran
por AST. Las causas primarias y de cierre aparecen juntas en la salida del
caller, no sólo en `__context__` ni en un logger temprano sin destino.

Esto no vuelve segura la selección por PID que aún contiene el código legado.
La política de ownership/terminalidad no se relajó para hacer pasar los tests.

## Evidencia ejecutada y alcance

| Ejecución | Resultado |
|---|---|
| Contrato original N3 | 10 RED; después caller/contexto/sticky/residuo produjeron RED adicionales antes de corregir |
| Regresión de hermanos sobre eb1496 | 553 PASS, 6 SKIP; health/LOOT/TexGen/DynDOLOD/WB incluidos por sus contratos de bridge |
| Revisión independiente N3 acotada | 32 PASS en una revisión; 23 PASS de ownership en la auditoría final sobre eb1496; no sumar suites |
| Auditoría final sobre eb1496 | Encontró 1 RED real de diagnóstico sin consola, preservado y luego corregido en 7d5b62 |
| Suite focal tras ese fix | 257 PASS, 1 SKIP |
| Regresión seleccionada posterior, fuente 7d5b62 | 554 PASS, 6 SKIP; Ruff check/format y mypy PASS |
| Gate de imports del arranque liviano sobre 7d5b62 | 1 RED independiente y reproducido; se conservan test y umbral |
| Gate Ruff sobre 1a9a5c37 | SIM105 RED; corregido sin excepción de lint |
| Regresión final estable, fuente c1dfee01 | **577 PASS, 6 SKIP**, incluido `test_vfs_arranque.py`; 1.155 archivos de fuente/tests/scripts iguales antes y después |
| Gates globales finales, fuente c1dfee01 | Ruff check, Ruff format check (1.087 archivos) y mypy (445 fuentes, con las exclusiones configuradas) PASS |
| Recheck independiente final, fuente c1dfee01 | **10 PASS**, repro original, helpers e imports; Ruff focal PASS; residual N3 cerrado en ese alcance |
| VM, fuentes eb1496 selladas | 18 PASS de contratos N3 con APIs simuladas dentro de Windows |
| VM, fuentes 7d5b62 selladas | 19 PASS; log durable del aborto contiene causa primaria y CloseHandle(801) aun con stderr=None |
| VM, fuentes c1dfee01 selladas, paquete v5 | **19 PASS** con API falsa; 443 hashes exactos y log durable compuesto verificados nuevamente |
| VM, Win32 directo | 13 casos propios A/B: suspensión, asociación atómica, hijos, breakaway, onefile, cancelación, timeout, asignación a proceso ya terminado y kill-on-close |
| VM, retornos reales de CloseHandle inválido | 2 errores 6 observados; no se cerraron recursos prestados ni de procesos protegidos |

El paquete v1 y las corridas v2 no se atribuyen a bytes posteriores. El paquete
v3 selló también `pytest.ini` y el `__init__.py` vacío del arnés: **443 entradas**
completas verificadas contra blobs Git. Se exportaron ocho recibos de hijos con
pertenencia, grandchild contenido e intento de breakaway rechazado. Cada raíz
de los trece casos se esperó por su handle original. Los Jobs que permanecían
consultables acreditaron `ActiveProcesses=0`; los casos kill-on-close acreditaron
la raíz señalizada tras el cierre y la política de herencia del Job propio.

No hubo un censo global de procesos ni intentos nuevos de abrir procesos de
Windows protegidos. El campo de autoridad del arnés describe sus llamadas por
handles propios; no es una traza ETW de todas las syscalls del intérprete.
Los nietos del probe usan el handle que conserva su creador CPython, no una
reapertura de PID: [fuente CPython 3.11.9](https://github.com/python/cpython/blob/v3.11.9/Lib/subprocess.py#L1403).

Los seis SKIP de la regresión corresponden a cinco symlinks que requieren
privilegios y un caso que exige plataforma distinta de Windows. No se elevaron
permisos. Las suites se informan por ejecución, sin sumas solapadas; los tests
de procesos/Jobs no equivalen a un build real mediante MO2.

La revisión independiente final inicialmente se interrumpió por límite de uso,
y luego se reanudó. Los addenda de 7d5b62 y 1a9a5c37 conservan sus cortes y gates
fallidos. El dictamen definitivo `identity-n3-addendum-c1dfee01.md/json` acredita
el cierre puntual del diagnóstico N3 con diez tests propios/existentes; el
auditor no ejecutó la VM. La corrida guest v5 posterior tiene identidad y
verificación separadas en `final-n3-native-verification.json`.

Una regresión lanzada mientras se ajustaba el mismo helper se conserva como
`regression-import-final.*`, marcada **no admisible como evidencia final** por
cambio de fuente durante la corrida. Fue sustituida por `regression-c1-final.*`,
que verifica estabilidad de los 1.155 archivos antes/después. No se suman ambas
corridas ni se atribuyen bytes mixtos a un commit.

## Identidad de fuentes y ejecutables

| Artefacto | Identidad |
|---|---|
| Fuente A/B + ownership N3 v3 | `eb14960178b78ef4391b7923fa81f550bbc1f8b2` |
| ZIP canónico de esa fuente | `d77484bec10c3667c8f9510e2c325a48cc5c66a198db91c392c3951d6ae4283d` |
| Fuente histórica N3, sin consola | `7d5b62e28b0a18effcb7e11911fb8d9d5ca14e0e` |
| ZIP canónico posterior a auditoría | `bf980d668f971b7635bdfaedd59a07e866be6a6a4e1d0d6caa3a09f056c66d8c` |
| **Fuente MIT final revisada** | `c1dfee01c6e86366d2bd27355eeb665dc1592524` |
| ZIP canónico final `MIT-source-c1dfee01.zip` | `15cf606995ce9c81d3787c20e33a9597cc9621c04b765f8e240014621575e94d` |
| Paquete nativo v5, 443 entradas | `481d92823069c4ed37612d34c0304f94e15f1c22d131571a3c46cf1711bfd04c` |
| Probe onefile inocuo, no SkyClawApp | `c5d52dd6c2824c7b14f64bbf188e4929f9627eae3794cbf5b472ddc4fca3cec5` |
| Fuente del probe | `e44102853d823ecef7b2d9fd8b4676df772bac19f678ce3f24557d20ae5ce94a` |
| Último candidato integral, preservado | db52 / EXE `cdfb7071dd6db48007a32c0f017dd6d5d2fc4a6be1b26dc3ea0e7019e15298b8` |
| GPL conservado | `0b180a7c8d08da0bed4aad64d0b248ff1e618b9a` |

Se comparó el code object propio embebido del probe con su fuente bajo Python
3.11.9/PyInstaller 6.10.0; no se ejecutó en host. Esto no demuestra equivalencia
de todo el runtime nativo ni del sidecar GPL. No existe un EXE integral nuevo
que pueda presentarse como candidato corregido.

## Estado y siguiente paso seguro

**N1: abierto. N2: abierto. N3: corregido y revisado en el alcance comprobado.
Dictamen global: BLOCKED.** Los seis RED de autoridad
por PPID/snapshot/reapertura se conservan fuera de la suite verde; no se borran
ni se presentan como GREEN. Los catorce escenarios de la consigna no están
aprobados como una cadena MO2 integral: varios tienen sólo prueba de componente
o siguen rojos por la procedencia del proceso.

La alternativa preferida es extender el punto nativo de spawn de MO2 para
recibir JobList durante CreateProcess, o devolver hProcess/hThread originales
todavía suspendidos y reanudar sólo después de asociar/verificar. Debe preservar
beforeRun/mappings/perfil, controlar bitness/proxy de inyección y cerrar el TCB
anterior al entry point. Esa integración debe mantenerse con su fuente/licencia
MO2 correspondiente, separada del MIT; no se implementó un bypass en Python.

La cuarentena de db52 se verificó por SHA contra sus bytes históricos y quedó
intacta. No hubo rollback, activación, push, PR, merge ni promoción. `main`,
Golden Master, FrozenRuntime y perfiles reales no se modificaron. ADR 0016
continúa asistida en producción y ADR 0018 propuesta. Sólo después de cerrar
N1/N2/N3 procede reconstruir, sellar y repetir health, terminalidad, cinco
fixtures y recuperación con el candidato integral nuevo.

La VM descartable quedó suspendida mediante `vmrun suspend ... soft`, exit 0;
`vmrun list` confirmó cero VMs ejecutándose. Se conservaron disco, cuarentena
y evidencias, sin revertir snapshots. Recibo: `vm-final-state-after-v5.json`.

La entrega `RC5-IDENTITY-BLOCKED-2026-11-13.zip` contiene fuentes MIT selladas,
diffs, scripts de componente, informes y evidencia seleccionada por lista
explícita. No contiene un instalador ni un nuevo binario integral, credenciales
VMware, activos del juego o fuente del motor GPL. Los binarios históricos GPL/MIT
permanecen separados; sus identidades se informan, sin promoverlos.

Evidencia externa: `C:\SkyClaw_Spike_Sandbox\spike-headless-wb\evidence\wb315-identity-20261113-01`.
Los reportes/versiones de auditoría conservan su commit de corte; un documento
posterior no reetiqueta sus PASS ni sustituye el binario que efectivamente corrió.
