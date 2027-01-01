# QuickAutoClean en Windows con SSEEdit 4.1.5f

**31 de diciembre de 2026 · DONE_WITH_LIMITATIONS · T-25 parcial**

El ritual automático completó cinco pasadas sobre copias independientes de los masters de Skyrim SE 1.6.1170. **Queda trabajo manual**. La coincidencia del CRC con la última entrada de SSEEdit verifica el archivo producido en esa pasada. La comprobación de integridad no certifica que el master esté libre de defectos.

## Alcance y preparación

Se probó el código de `42a00598ac96cd12a873313513c07cd8512c2dd7` desde Python en Windows, con el perfil aislado y SSEEdit en integridad baja. Se invocó el controlador del ritual de la GUI y el supervisor. El arnés respondió a las solicitudes de aprobación, pidió inicio en segundo plano y registró argumentos, procesos y resultados. Se usaron el ejecutable real, el servicio de Sky-Claw y el registro de transacciones.

- Se contrastaron los CRC de entrada con las reglas de limpieza de la lista local de LOOT. Los cuatro masters marcados para QuickAutoClean se copiaron con sus dependencias. Se guardó un segundo juego de doce archivos fuera del directorio modificable. Se verificaron las huellas de los originales y de las copias, además de la independencia de los archivos.
- Los ajustes iniciales de SSEEdit y sus rutas de documentos, partidas, INI y lista de plugins se prepararon en la copia. Se dejó intacta la configuración del operador. La primera apertura interactiva sigue fuera del alcance.
- Se denegó la primera solicitud. El supervisor respondió `HITLApprovalDenied`. No se lanzaron procesos ni se crearon transacciones o cambios de perfil.
- Se aprobó el ensayo sobre esa misma copia y se conservó el log propio de cada pasada antes de que el runner lo retirara.

## Resultado observado

| Pasada | Master | Segundos | CRC de entrada | CRC de salida | NavMeshes pendientes |
|---|---|---:|---|---|---:|
| 1 | `Update.esm` | 186,44 | `E6BA88BB` | `A14EED01` | 3 |
| 2 | `Dawnguard.esm` | 42,19 | `D399544A` | `A5AB2927` | 59 |
| 3 | `Dawnguard.esm` | 24,53 | `A5AB2927` | `A5AB2927` | 59 |
| 4 | `HearthFires.esm` | 20,80 | `A1EC149B` | `2913D707` | 5 |
| 5 | `Dragonborn.esm` | 18,22 | `1120165C` | `077954E6` | 1 |

Los cinco procesos salieron con código cero. Cada log contiene el nombre esperado, el informe de LOOT y el marcador final. En cada caso el CRC de la última entrada coincide con el archivo. La segunda pasada de Dawnguard mantuvo exactamente los bytes de la anterior. La primera pasada había dejado un respaldo intermedio con CRC `A62C1C10`, además del original.

Se confirmó una única transacción `xedit_quickclean` en estado `committed`. Se modificaron únicamente los cuatro masters previstos y aparecieron cinco respaldos propios de SSEEdit. Los doce originales y los doce archivos del respaldo exterior conservaron sus huellas. Se comprobaron seis archivos del perfil y las entradas de `overwrite` en 572 muestras, además del contraste inicial y final. No quedaron procesos de SSEEdit de esta prueba abiertos.

La misma secuencia con `736fd4fa289e1ef726c462723412cfd79e4fc47b` produjo los mismos cinco SHA-256 de salida. Update superó los 120 segundos en ambos ensayos. El nuevo plazo predeterminado de 900 segundos solo se aplica a QuickAutoClean cuando el llamador no aporta un límite.

## Pendientes y límites

- El servicio informó `manual_pending` para las celdas `00016BCF`, `0001FA4C` y `0006C3B6` de Dawnguard. No se editaron.
- Se informaron 68 mallas de navegación eliminadas entre los cuatro masters y ocho referencias eliminadas de Dawnguard que SSEEdit no pudo restaurar. Los totales se tomaron por master, sin duplicarlos por filtro ni por pasada.
- Falta la aceptación humana del recorrido integrado después de T-27. La persistencia del aviso manual y un bloqueo hasta confirmar las celdas siguen pendientes. Este ensayo no acredita otras versiones de SSEEdit, un arranque del juego ni el cierre de T-25.

[Resumen de verificación y huellas por pasada](2026-12-31_quickautoclean.json). El registro bruto, los respaldos y los archivos del juego se conservan fuera del repositorio.
