# RC5 — censo nativo de la base RC4 y política de recursos

Este censo ejecutó el **binario RC4** `f4a42bd0…ee883b8` en una instalación
nueva dentro de la copia VM. No valida código ni binarios RC5. Su exportación
`native-census-export.zip` tiene SHA-256
`6d4e1bde1914dcd639864edd59db67252eafe0828d0a8ed3764e7c9c40d0993c`.
Incluye JSON de eventos, reportes, exit proofs y hashes/textos de perfil/INI.
No contiene assets del juego ni credenciales.

| Caso | Eventos nativos | Errores/overflow | Reporte RC4 | Terminación | Recuperación RC4 |
|---|---:|---:|---|---|---|
| merge/build | 15.635 | 0 | PASS | confirmada | no requerida |
| cancel | 18.955 | 0 | PASS | confirmada | tres targets originales |
| timeout | 18.894 | 0 | PASS | confirmada | tres targets originales |
| drift | 18.916 | 0 | PASS | confirmada | tres targets originales |
| disconnect | 15.433 | 0 | PASS | desconocida | veto y cuarentena |

El censo final encontró cero procesos de campaña activos. Se exportaron las
evidencias antes de apagar limpiamente la copia y tomar el snapshot
`codex-rc5-census-preserved-20261111`. RC4 final también conserva su snapshot.

## Observación y límites

Observador C#/.NET `FileSystemWatcher`, raíz `C:/`, recursivo, buffer 64 KiB,
cola en memoria, errores explícitos y límite de 200.000 eventos. Evita instalar
drivers o elevar privilegios. No usa hooks Python. Se observaron preparación,
arranque MO2, health, worker, sidecar, cierre y fallos.

Los eventos indican actividad, no contenido escrito, PID ni autoría. Un evento
no equivale a una llamada de escritura; puede repetirse. No hay garantía de
confinamiento del SO ni de ausencia absoluta de eventos perdidos. Un overflow
invalida el censo; se complementará con hashes consistentes por fase.
Referencia: [buffer y pérdida de eventos documentados por Microsoft](https://learn.microsoft.com/en-us/dotnet/api/system.io.filesystemwatcher.internalbuffersize?view=netframework-4.8).

## Matriz y política pendiente de implementación/validación RC5

| Recurso | Clasificación | Hecho observado / protección requerida |
|---|---|---|
| `mods/SyntheticLists`, master físico, copias Mopy/adapter, catálogo | input inmutable | hashes/pins; cualquier cambio invalida el build |
| `profiles/WB315RC` | estado mutable en arranque | MO2 normaliza plugins/loadorder/modlist, crea lockedorder, initweaks, skyrimcustom y modifica Skyrim.ini; snapshot específico, nunca perfil hermano |
| `ModOrganizer.ini` | estado mutable en arranque/launch | MO2 serializa rutas y customExecutables; snapshot específico, no toda instancia |
| temporales INI `.lock` y sufijos aleatorios | estado mutable transitorio | observar hasta cierre, no borrar locks por nombre |
| `overwrite` | artefacto producido | parche inactivo; snapshot y recuperación sólo con terminalidad y ownership |
| `run` (bash-data, local, personal, home, temp, installers) | estado privado de corrida | destinos propios del sidecar; snapshots y auditoría de contenido/paths |
| `Table.dat`, `BashSettings.dat`, readmes/backups | estado WB o artefactos | incluir donde aparezcan bajo destinos privados; ausencia no prueba imposibilidad general |
| logs MO2/USVFS, logs worker, reports, snapshots, marcadores | supervisión | conservar para diagnóstico, no restaurar/destruir indiscriminadamente |
| webcache, downloads/crashDumps, plugin_loadcheck.tmp | caché/estado MO2 | actividad nativa observada; excluir explícitamente de rollback, censar identidades y contenido ajeno |
| `plugins/**/__pycache__` | caché de plugins MO2 | actividad observada; no confundir caches con código mutable permitido |
| `ProgramData/USVFS/__shm_sink_usvfs` | estado compartido de dependencia | actividad observada fuera del root privado; no restaurar un recurso global de otros procesos |
| prefetch, registry hives/logs, Defender | estado Windows no gestionado | actividad simultánea sin atribución por PID; no modificar ni restaurar |
| carpetas personales del host, producción | fuera del ámbito | VM sin red/HGFS/clipboard; no admitidas como destinos |

No se promete restauración completa de MO2. Después de su estabilización, se
exigirá invariancia de inputs y estado del perfil/INI durante el build. Un cambio
inesperado debe preservar evidencia y bloquear recuperación automática para no
pisar a terceros. El rollback de destinos privados sólo puede ocurrir bajo el
mismo ownership, con snapshot verificado y postimagen todavía coincidente.

La activación independiente, las pruebas de crash/reinicio y el censo del paquete
RC5 siguen pendientes. Hasta entonces Gate B y RC5 permanecen abiertos.

## Incremento de código y revisión

El contrato WB exige ahora exactamente cinco recursos. La receta mantiene el
scope de ownership después de cerrar transporte/MO2 y durante la recuperación.
La captura compara preimagen, copias y lectura posterior; la restauración valida
snapshot y postimagen antes de mover destinos. Sólo run/overwrite se restauran;
mods/perfil/INI deben conservar invariancia. Los destinos desplazados, snapshots
y progreso permanecen disponibles ante fallo parcial. Un cierre incompleto,
proceso residual o rollback requerido sin verificar genera cuarentena antes de
liberar ownership. La reinstanciación en el mismo proceso está etiquetada como
tal; no cuenta como reinicio cross-process.

La revisión separada encontró directorios vacíos invisibles y cleanup sin
cuarentena. Ambos tuvieron RED reproducibles y corrección. También se cerraron
aliases hardlink en metadata y restauración ciega del drift inyectado: se exige
la postimagen exacta del candidato. Los recibos transaccionales se publican
atómicamente y rechazan enlaces. El inventario transaccional incluye directorios
y tipos; los inventarios de distribución siguen conteniendo sólo archivos.

`b-final.xml`: **294 PASS** en Windows host, warnings de hilos como errores,
incluye broker, ownership, teardown, terminalidad, contratos WB, receta y
transacciones. Contiene junction NTFS y hardlinks reales; también dobles para
fallos de disco/cleanup. Mypy del incremento pasó. No es evidencia de binario
RC5 congelado ni sustituye Gate F.
