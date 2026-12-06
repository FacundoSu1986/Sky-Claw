# Cutover en frío de B4 y NGIO P1 en laboratorio

El cambio de versión y el control de los puntos de lanzamiento comparten la
misma ventana de mantenimiento. La exclusión requiere que **todos** los
procesos capaces de mutar el orden de carga o iniciar NGIO estén detenidos o
sean cooperantes. El archivo `cutover-v1` controla la admisión de la versión
cooperante. Los puntos de lanzamiento externos excluyen las versiones
anteriores y las rutas manuales que podrían modificar los mismos destinos.

El ensayo se ejecuta en Windows con perfiles descartables. Usa SQLite, los
servicios de LOOT y Grass, el runner de Grass P1, los snapshots, el journal, el
gestor de perfiles y el reconciliador de Sky-Claw. Un proceso Python simula la
escritura y el testigo de LOOT. Un controlador simula la aparición, salida y
escrituras de MO2/NGIO ante el runner de Grass. La parada, el reinicio y la
interrupción abrupta de los procesos Python de Sky-Claw se ejecutan sobre
procesos reales. El resultado cubre el contrato de los servicios en laboratorio.

## Preparación

1. Usar el intérprete del repositorio con sus dependencias instaladas. Preparar
   un checkout registrado de la rama integrada y verificar las referencias.
   El ensayo exporta únicamente el código de dos commits para fijar los imports.
   La instalación anterior del ensayo es `ec8e994eec9125cdaa25c540401a05e9f8614096`
   y el candidato de referencia es `1d7ecf349fa81909a2db7d4cdb40adf93d47def0`
   (árbol `7b2260c752df6ef6a52cc709233023fdd8ac7ec4`). Pasar el SHA integrado de
   la entrega en `--candidate` al acreditar el corte sobre la revisión final.
2. Ubicar `ensayo_cutover.py` en el directorio dedicado de evidencia
   `cutover`. El arnés crea una raíz `lab-*` nueva con dos perfiles
   independientes. Cada arranque verifica el módulo que importó y que la
   autoridad resuelve dentro de su HOME aislado. El proceso exportado usa
   `SKYCLAW_ISOLATED=1` y variables de perfil, datos locales y temporales
   propias. Las raíces de juego, MO2, journal y snapshots se crean desde cero.
3. Inventariar quién puede arrancar cada versión. En el ensayo, el lanzador
   externo posee las entradas `interactivo`, `servicio` y `portable`, y las
   operaciones específicas de mantenimiento. Para reproducir la retirada
   sobre un laboratorio con ejecutables instalados, levantar el inventario de
   accesos directos, servicios, tareas programadas, procesos auxiliares,
   herramientas iniciadas desde MO2 y copias portátiles. Revocar su capacidad
   de arranque y comprobar el resultado en el controlador correspondiente.
   Revisar el acceso directo a orden de carga y caché por otras herramientas.

```powershell
$Ensayo = Join-Path $EvidenciaCutover 'ensayo_cutover.py'
& $Python -IBu $Ensayo --repo $CheckoutIntegrado --salida $EvidenciaCutover --candidate $ShaIntegrado
```

`$EvidenciaCutover` es el directorio del arnés, `$Python` el ejecutable del
venv, `$CheckoutIntegrado` el checkout del candidato y `$ShaIntegrado` su SHA
verificado. Guardar la salida estándar y el código de salida del comando. El
cierre esperado es código 0 y el evento `completo`; cualquier fallo conserva
el material ya escrito en el directorio impreso al inicio.

## Secuencia de aceptación

| Paso | Acción y señal esperada |
| --- | --- |
| 1. Instalación anterior | Arrancar el servicio de main previo. Ordenar un perfil sintético con LOOT, constatar el orden nuevo y el informe de vuelo en el journal. Mantener una lease real bajo el gestor anterior y registrar la identidad del proceso principal y de su hijo auxiliar. |
| 2. Parada coordinada | Cerrar los puntos de lanzamiento antes de pedir drenaje. El titular anterior deja salir al hijo, libera su lease por el token `acquired_at`, cierra SQLite y sale. |
| 3. Ausencia | Esperar los procesos iniciados, comparar PID y tiempo de creación y censar procesos asociados al perfil descartable por línea de comandos. En un inventario con otros controladores, exigir confirmación de ausencia de cada servicio, tarea, trabajador y ejecución portátil. Una observación incompleta detiene el corte. |
| 4. Inventario y respaldo | Registrar rutas físicas, bases legacy, journal, WAL/SHM presentes, reservas, leases, fences, flags, perfiles y artefactos. Guardar una copia fría con hashes. Una reserva, lease activa, fence pendiente, ruta ambigua o error de lectura mantiene el arranque cerrado. |
| 5. Provisión | Crear la autoridad nueva en `SystemPaths.runtime_state_dir()/load_order/locks.db` con la marca ausente. `DistributedLockManager.initialize()` usa el lifecycle y `convertir_a_wal()` del repositorio. Aplicar el DDL `_RESERVAS_SQL` del mismo commit en una transacción del lifecycle con `recover_orphaned_wal=False`. Cerrar las conexiones y comprobar `quick_check=ok`, `journal_mode=wal`, esquema de leases y reservas y tablas vacías. Verificar que la base legacy conserva su hash y que un arranque diagnóstico cooperante aún rechaza LOOT antes del lanzamiento externo. |
| 6. Activación | Crear exclusivamente `cutover-v1` junto a `locks.db` con los bytes `load-order-v1\n`, hacer flush y verificar el contenido. Abrir sólo los puntos de arranque de la versión integrada. Demostrar que cada punto inventariado niega la versión legacy. |
| 7. LOOT y Grass | Ejecutar LOOT por el servicio con un testigo atribuible, comprobar la mutación del orden y su journal real. Ejecutar Grass a través del guard Stage 5→8 con ese journal. Exigir `completed_verified`, terminalidad integral, artefacto nuevo y retiro del clon, flags, fences, reserva y lease. Los insumos y el artefacto externos son simulados. |
| 8. Reinicio | Esperar la salida del primer proceso y arrancar otro proceso de la misma versión desde otro CWD. Verificar que ambos resuelven la misma raíz durable y repetir la admisión LOOT. |
| 9. Recuperación | En la rama limpia, comprobar que el reconciliador retira un flag descartable sin titular bajo admisión durable y vuelve a dejar el dominio libre. En la otra raíz, interrumpir el proceso Sky-Claw de Grass mientras el controlador simulado está dentro de `launch_game`, esperar su salida y preservar los archivos y los sidecars antes de reabrir SQLite. Forzar sólo en la copia de laboratorio la expiración de las dos leases para comprobar el caso vencido. Verificar al reiniciar que el reconciliador y ambos servicios conservan token, fences, flag, caché parcial y journal pendiente. |
| 10. Retorno de versión | Con reserva o fence pendiente, el lanzador externo conserva el cierre para legacy y la marca permanece disponible para diagnóstico del candidato. En la rama limpia, respaldar en frío de nuevo, retirar la marca, probar que el candidato queda bloqueado y habilitar legacy mediante su punto de lanzamiento. Un sort legacy demuestra el regreso y conserva el hash de la autoridad durable. |

## Decisiones ante estado pendiente

El runbook reserva la provisión para una autoridad nueva. Una DB existente se
inspecciona junto con sus sidecars en frío, preservando el conjunto y sus
identidades. Un error de lectura, DDL inesperado o una marca parcial
mantiene cerrado el arranque. El operador suspende la inicialización y
  conserva la evidencia. El inventario de fences residuales, flags de precache
  y reservas precede a la decisión de retorno.

Una reserva pendiente congela la vuelta a una versión que desconoce B4.
Mantener la contención externa, preservar artefactos y journals, verificar el
titular por token y reconciliar el estado de los recursos con evidencia de
terminalidad externa. El vencimiento de una lease y el fin de un PID son
datos de la investigación. El ensayo deja el estado interrumpido retenido
para recuperación supervisada. Ambas ramas conservan la autoridad durable.

## Evidencia

Cada raíz contiene `control-externo.json` con decisiones y pasos 01–10,
registros `.jsonl` por proceso, diagnósticos stderr y respaldos con SHA-256.
La raíz interrumpida conserva además los archivos SQLite y sidecars observados
inmediatamente después del corte. `referencias.json` fija los dos commits,
sus árboles y las huellas de las exportaciones. Conservar el arnés que produjo
el informe junto al directorio `lab-*` correspondiente.

La autorización vigente cubre el laboratorio descartable. La activación
productiva y el rig físico requieren sus validaciones y autorización propias.
