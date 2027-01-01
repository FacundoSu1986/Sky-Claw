# Pandora en MO2 y USVFS · 31 de diciembre de 2026

**Resultado local de T-27.** Los casos [M0–M5](../../operations/pandora_smoke_rig.md#pandora-dentro-de-mo2-t-27-m0m5) cumplieron los criterios en Windows. El caso M5-A exigió conservar el estado pendiente. No hubo promoción al perfil de uso diario. La habilitación de Pandora requiere revisión del propietario y un cambio por separado. T-27 y T-25 siguen parciales.

## Identificación

- Se ensayó el commit `9d0d46615f2555f6ea87e781f0257ecea9dfeb4b`, con la corrección de cierres y la incorporación de `main` en `ddefca629`.
- MO2 portable 2.5.2, perfil descartable `Val3012`, Pandora 5.0.0-beta y tres instancias con diarios independientes. El perfil contenía `Val3012 Behavior` únicamente en el árbol de mods. La comprobación del puente utilizó otro archivo virtual, `meshes/r0canary/canary_r0.txt`.
- SHA-256 del ejecutable controlado que trabajó como proceso auxiliar del puente `067b532254518be268218242d4c67742c1977de3fc882303ae4dbde9d5fe06a9`. Pasaron las 15 integraciones de Windows de ese ejecutable.
- Se usaron el controlador de la GUI y el registro del agente en sesiones reales de Sky-Claw con un hogar aislado. M4 incluyó el panel de NiceGUI y la pérdida de la última conexión del navegador. M5 usó una petición normal de cierre de la ventana de MO2 durante la ejecución.
- El cliente de M0 usó el código intacto con `pandora_backend = "brokered"`. Para M1–M5 se compararon 685 archivos del cliente y sólo se cambió el literal de contención en una copia de ensayo. Se reinició el cliente entre casos. El proceso auxiliar fue el mismo.

## Resultados

Cada número de transacción pertenece a la instancia indicada. Los controles A y B establecieron salidas válidas con una carga de animación más larga. Antes de cada corte se incluyó una marca para diferenciar la versión original de la regenerada.

| Instancia | Caso | Transacción | Observación |
|---|---|---|---|
| Inicial | M0 GUI y agente | Ninguna | Ambas rutas rechazaron el pedido y explicaron cómo volver a `standalone`. Sin motor y con salida y ajustes idénticos. |
| Inicial | M1 | 1 · `committed` | El registro del motor incluyó el mod virtual y Pandora Base. Se generaron nueve archivos, tres de ellos HKX, en la salida administrada. Sin altas en Data, mods ni overwrite. |
| Inicial | M2 | 2 · `rolled_back` | El motor devolvió 0 ante un XML truncado. Sky-Claw leyó el error de carga en Engine.log, devolvió fallo y restituyó archivos y ajustes. |
| Inicial | M3 | 3 · `rolled_back` | Una segunda copia de Settings.json en overwrite ocultaba la preparada. Se informó el conflicto antes de iniciar Pandora. |
| A y B | Controles | 1 · `committed` en cada una | Se confirmó la generación normal con el mod virtual. |
| A y B | M4 | 2 · `rolled_back` en cada una | Se cerró la última conexión del panel con Pandora viva. Se confirmó la salida del proceso auxiliar y se recuperaron los diez archivos previos y Settings.json en ambas corridas. |
| A | M5 | 3 · `pending` | MO2 cerró sin que el cliente recibiera confirmación del fin. Sky-Claw devolvió fallo, preservó la salida parcial, los ajustes preparados y los dos respaldos. Se comprobó la ausencia de procesos, se copiaron ambas versiones y se verificaron sus huellas. La instancia sigue en cuarentena. |
| B | M5 | 3 · `rolled_back` | El aviso de salida llegó después de la petición de cierre. El proceso devolvió 0. Sky-Claw rechazó el éxito y restauró los diez archivos y los ajustes exactos. No quedaron respaldos pendientes en B. |

El inventario de Data, mods y overwrite compara nombre, tamaño y hora de modificación. La escritura y restauración de Settings.json puede cambiar su hora aun cuando vuelve a tener los mismos bytes. Para verificar los ajustes y la salida se compararon las huellas del contenido.

En M4 se cotejaron la desconexión, la salida de los procesos y el diario. No se atribuye una respuesta de interfaz al navegador ya cerrado. En los cuatro cortes se comprobó que Pandora había arrancado y que ya no estaba activa al terminar.

## Qué cambió y cómo comprobarlo

En `7e9a09679`, al cerrar el panel o pedir el cierre de MO2 se confirmaba la transacción y se perdía la marca del ensayo. El cliente corregido registra el inicio del apagado antes de esperar que terminen los trabajos. El puente comunica si MO2 recibió la orden de cierre. Sólo se puede aceptar el resultado de Pandora con final confirmado y sin interrupción. Si el final es incierto se mantiene la prohibición de revertir mientras haya riesgo de escritura.

[Registro y huellas de las once corridas](evidencia.json). En `casos`, `antes.salida` y `despues.salida` apuntan a los inventarios de `archivos`. Cada clave es el SHA-256 de su diccionario de rutas relativas y huellas, serializado como JSON UTF-8 con claves ordenadas, sin espacios ni escapes ASCII opcionales. Los valores `ajustes` son huellas del archivo completo. Los fragmentos del registro sustituyen la carpeta de juego por `<juego>`. Para M2 se usó la captura en ejecución porque la restauración también repone el registro anterior.

La [fila T-27 del inventario](../../pending_ooda_status.md) conserva pendientes la integración de la habilitación, las pruebas de Wrye Bash asistido y DynDOLOD y la comprobación de aislamiento por herramienta. Este ensayo tampoco cubre la matriz de juego de T-25.
