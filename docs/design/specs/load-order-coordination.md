# Coordinación transversal de load-order

## Autoridad y alcance

El recurso `load-order` conserva su alcance global por usuario en el host. LOOT puede resolver simultáneamente archivos del perfil MO2 y de LocalAppData. Particionar por perfil lo dejaría compartir uno de esos destinos. Por eso el dominio se serializa de forma conservadora aunque dos perfiles concretos tengan rutas disjuntas.

La autoridad vive en `SystemPaths.runtime_state_dir()/load_order/locks.db`, independiente del cwd, checkout y staging. Se reutilizan el lifecycle SQLite y `SnapshotTransactionLock`, siguiendo el precedente de ADR 0011. Los journals, snapshots, bases de otros rituales y bases de etapa 9 conservan sus ubicaciones.

## Admisión, lease y salida

1. El corte habilitado se verifica antes de abrir la autoridad. Requiere parada coordinada y revisión de reservas previas. Ejecutables sin este protocolo son incompatibles. La DB con el esquema de reserva se provisiona antes del marcador cutover-v1. La ausencia del archivo o esquema bloquea. El gate no infiere la ausencia de versiones viejas de la muerte de un PID ni de un único staging.
2. Una fila exclusiva por dominio se adquiere antes de snapshots y antes del lease con TTL. Lleva token de reserva distinto del token `acquired_at`. La expiración del lease jamás elimina la reserva. Una nueva admisión compite en el mismo almacenamiento incluso tras reinicio.
3. Toda mutación requiere reserva propia y lease vigente. La reserva permanece durante cualquier operación en vuelo, incluido rollback. La ventana acotada de retirada del fence de Grass requiere ambos al entrar. Mientras se drena el unlink, la reserva sigue vigente. Una pérdida de lease o un fallo del unlink impide eliminar la reserva.
4. La confirmación de cierre pertenece al llamador que puede probar terminalidad y cleanup. Se elimina la reserva por su token y sólo si el lease correspondiente sigue vigente en la transacción de cierre. El rollback del contexto corre antes de liberar la reserva. No se mantiene una transacción de escritura SQLite durante procesos externos o filesystem en vuelo.
5. Orden en Grass: `grass-cache` → reserva `load-order` → lease `load-order`. Orden en LOOT: candado de `mods/` → reserva → lease. Los demás participantes sólo toman reserva → lease. Nadie toma el candado de `mods/` con la reserva ya tomada, y una admisión rechazada falla sin esperar: los dos órdenes no se bloquean entre sí. La adquisición fallida o la cancelación no pueden borrar una reserva ajena. Si se pierde una prueba de propiedad, se conserva el bloqueo para recuperación fuera de una ejecución activa.

## Habilitación en un usuario nuevo

Un usuario sin `locks.db` ni `cutover-v1` no puede ordenar: el gate rechaza la admisión con
`CutoverNoProvisionadoError` (subclase de `LockAcquisitionError`), y LOOT lo devuelve como `precondition_failed`
con `cutover_requerido: true` y la salida escrita, no como contención (rig MVP 2026-12-07, P11).

`provisionar_cutover(evidencia)` (`sky_claw/app/db/load_order_coordination.py`) es la única pieza del producto que
crea la autoridad. Sigue los pasos 5 y 6 del runbook de laboratorio: `initialize()` del gestor de locks, el DDL de
reservas por el lifecycle, `quick_check`, `journal_mode=wal` y tablas vacías, y recién entonces la marca con
`O_CREAT|O_EXCL`, fsync y verificación de bytes. Dos superficies la llaman, y ninguna escribe la marca por fuera:

- GUI: el panel de resultado de LOOT muestra «Habilitar orden de carga». El modal pide cerrar cualquier otra versión
  de Sky-Claw y exige la evidencia.
- CLI: `--mode load-order-cutover --cutover-action provision --cutover-evidence "…"`.

`estado_cutover()` decide qué se puede habilitar. Sólo el usuario nuevo de verdad (`NO_PROVISIONADO`: el dominio
vacío y sin fences de Grass). Cualquier rastro previo, enlace o archivo suelto es `INDETERMINADO`: no se escribe
nada y se remite al runbook. Si dos habilitaciones compiten, la marca no se reemplaza y la segunda adopta la de la
primera tras pasar el gate. Un fallo entre la DB y la marca deja un estado `INDETERMINADO` que se inspecciona a
mano. Anclas en `tests/test_load_order_cutover.py`: los estados parciales, la carrera, el resultado de LOOT, el
único módulo que nombra la marca y los dos únicos llamadores de la primitiva.

## Censo de superficies

- LOOT GUI y agente convergen en `LootSortingService.sort_load_order`. El fallback directo de agente carece de autoridad y debe quedar cerrado. Los runners directo y broker se ejecutan por el mismo servicio. El worker recibe la ejecución del broker como descendiente de esa admisión. Un timeout sin reap se propaga como terminalidad desconocida y veta el rollback y el cierre.
- Quien cambia mods (activar, desactivar, instalar, quitar o restaurar uno, desde el agente o la GUI) no escribe el orden de carga, pero LOOT lee esos mods mientras ordena: un cambio a mitad de camino descarta la corrida y deja la reserva pendiente. Por eso LOOT toma también el candado de `mods/` (`sky_claw/local/mo2/candado_de_mods.py`), y quien cambia mods lo toma o ya tiene la reserva (Grass). Mientras LOOT ordena, el cambio se rechaza con el motivo; con una instalación a medio copiar, el que no arranca es LOOT. Sin gestor de candados, los dos lados fallan cerrados. Si no consta que LOOT terminó, queda retenida la reserva y no el candado: ese resultado ya se descartó, y así se puede volver a ordenar apenas se recupera la reserva. El censo por AST y los caminos reales están en `tests/test_candado_de_mods.py`. Lo que el operador cambie a mano en MO2 no se puede impedir: se sigue detectando a la salida.
- El preview de la cadena sólo lee el orden y participa para que nadie lo reescriba a mitad del escaneo. No restaura nada al salir: MO2 no toma la reserva, así que un cambio que el usuario guarde mientras tanto se conserva y el manifiesto lo avisa.
- La recuperación que restaura snapshots de `plugins.txt` o `loadorder.txt` participa aunque su entrada no se llame LOOT. El reconciliador de Grass tampoco puede barrer un flag mientras la autoridad esté ocupada.
- La [activación de WB315](../../adr/0020-etapa-6-desatendida-headless.md#activación-en-la-copia-portable) es escritora sólo en la copia portable. Adquiere el candado de mods, la exclusión del orden, la reserva durable y la sesión del puente, en ese orden. No mantiene ninguna de esas protecciones durante la decisión humana. Antes de ceder el control a MO2 puede deshacer exclusivamente su propia publicación comprobada. Si el cierre es incierto, conserva la reserva.
- Los modos asistidos de Wrye Bash leen el perfil; la construcción manual en MO2 queda fuera de los procesos que Sky-Claw controla. El normalizador de activación de Synthesis produce un diff; el runner lee o copia el listing a su entrada de CLI. El dry-run de xEdit es lector. Los outputs propios de Synthesis y los archivos ESP de xEdit no son los listings protegidos. El censo congela los dos lanzadores LOOT y los dos puntos que llaman a restore_snapshot.
- Grass P1 y la autoridad durable se activan como una sola unidad. El servicio P1 comparte la transacción con el runner y sigue contrastando ambas leases y los marcadores propios antes de mutar. El servicio acredita el cierre después de terminalidad integral P1, neutralización, teardown y retirada propia.

## Write-set y oráculos

Implementar la autoridad en `sky_claw/app/db/load_order_coordination.py`, cablear sólo los puntos reales de admisión/cierre y sus composition roots, y adaptar tests directamente relacionados. Los fixtures viven en temporales. Conservar un censo de los callers productivos antes de recomendar cierre. Probar con procesos independientes y SQLite real la exclusión por cwd, el reinicio tras expiración, la retirada con un contender concurrente, el rechazo de token ajeno, la cancelación y la salida positiva.

La habilitación real requiere la confirmación explícita del operador, con evidencia, por una de las dos superficies de arriba. Las pruebas crean su propia habilitación en temporales. El diseño no borra, mueve ni combina datos legacy. Ante reserva pendiente o estado corrupto, se conserva la exclusión y se escala.


## Retirada del protocolo y estado indeterminado

La vuelta a una versión anterior exige detener los procesos cooperantes, verificar sus hijos, preservar el directorio durable y comprobar que no hay una reserva ni fences pendientes. Retirar la marca de cutover deshabilita nuevas admisiones del binario nuevo. Una reserva pendiente exige recuperación supervisada con prueba externa de terminalidad y del estado de los recursos. Esa recuperación es `recuperar_reserva` (botón de la GUI y `--cutover-action reservation-release`): token del titular, evidencia del operador, sin lease vigente ni operación en vuelo en el proceso. La expiración, reinicio, cambio de cwd y DB inaccesible no autorizan borrar una reserva. Perfiles de laboratorio con HOME alternativo deben estar físicamente aislados de las herramientas y destinos de la cuenta productiva.

## E/S indeterminada y recuperación

La espera de una escritura tiene un presupuesto de observación de 120 s. Una preparación pesada tiene 900 s y una cancelación acota el drenaje a 15 s adicionales. El reloj del llamador no prueba que un hilo haya terminado. Al vencer, la tarea iniciada se conserva supervisada, la transacción de ritual pierde la aptitud para iniciar otra operación o acreditar cierre, y SQLite conserva su reserva. Ninguna transacción SQLite se mantiene durante la E/S. El resultado y el evento señalan la reserva pendiente y el journal permanece PENDING. La finalización tardía se registra y nunca recupera la aptitud para liberar.

El corte se habilita únicamente tras detener y retirar de los puntos de arranque todas las versiones anteriores, incluido cualquier servicio, worker o ejecución portátil que pueda tocar los mismos recursos. La marca durable sólo controla a binarios cooperantes con este protocolo. No contiene una versión previa que ignore la marca. El inventario de rutas y la retirada de versiones deben verificarse fuera de Sky-Claw antes de provisionar la autoridad. Revisar siempre fences y reservas anteriores con los procesos detenidos. La recuperación requiere reconocer al titular por token, demostrar que ningún proceso o hilo anterior puede seguir tocando esos recursos y reconciliar el filesystem antes de intervenir la reserva.
