# Generar la caché de pasto de un perfil

La sección **Caché de pasto** está en el Panel de la Forja, junto a los rituales. Trabaja con el
perfil de MO2 elegido al iniciar Sky-Claw. La generación puede tardar horas. Una vez aprobada,
Sky-Claw vigila a Skyrim y puede volver a abrirlo si se cae. La activación requiere otra decisión
y se hace con MO2 cerrado.

## Antes de empezar

- Elegí un perfil con ajustes locales de Skyrim y verificá que las rutas de Skyrim, MO2 y SSEEdit
  correspondan al perfil. Verificá que exista `Skyrim.ini` en su carpeta de MO2 y mantené Skyrim cerrado.
- Comprobá que el perfil tenga SKSE, Address Library y No Grass In Objects compatibles con tu
  versión del juego. El [ensayo F0](../validation/2026-12-06_grass_cache_f0.md) documenta la
  combinación de Skyrim AE 1.6.1170, SKSE 2.2.6, NGIO-NG 2.3.1 y Grass Cache Helper NG 1.0.3.
- Para activar vas a necesitar un único mod instalado de Grass Cache Helper NG (GCH).
  Dejalo deshabilitado si todavía no tenés una caché. Si el perfil ya lo tiene habilitado,
  revisá el diagnóstico de consumo antes de jugar.
- Iniciá sesión en Steam. Abrí la instancia de MO2 con el puente de Sky-Claw y ejecutá
  **LOOT desde Sky-Claw** para el mismo perfil. Si cambiaste los plugins o el orden de carga,
  repetí ese paso. La generación comprueba que el orden vigente coincida con la última corrida.
- Si Seasons of Skyrim requiere varias pasadas, la herramienta detiene la preparación. Esta
  versión procesa la pasada normal. No puede certificar una caché estacional completa.

## Generar y publicar

1. Pulsá **Revisar perfil**. Vas a ver qué perfil se leyó, si consume caché, cuántos archivos
   hay en `overwrite` y qué acciones admite ese estado. Si sólo está habilitado GCH o el mod de
   caché, el panel indica cuál. Completá la activación o desactivá el componente antes de jugar.
2. Usá **Analizar** para revisar impedimentos y mundos con pasto. SSEEdit lee la vista de
   archivos que MO2 le presenta al perfil de prueba. La selección contempla mundos sin pasto,
   las excepciones de GCH cuando participa y los mundos excluidos en `GrassControl.ini`.
3. Volvé a **Revisar perfil** y elegí el modo disponible en la tabla. La herramienta prepara
   de nuevo el análisis antes de pedir aprobación. Si detecta cambios en el perfil o en los
   ajustes mientras esperás, volvé a revisar y solicitá una nueva corrida.
4. Verificá el perfil, la operación y los mundos en el pedido de aprobación. Si hay un
   `GrassControl.ini` en `overwrite` que tapa a los mods, Sky-Claw te avisa antes de pasarlo
   al mod correspondiente. Conserva sus bytes y guarda el INI anterior del mod si es distinto.
   Con la caché activa no lo mueve, porque el juego pasaría a usar los ajustes anteriores.
   Elegí **Desactivar** y volvé a intentarlo.
5. Dejá Sky-Claw y MO2 abiertos. Podés recargar el panel. Se muestran archivos, tamaño,
   tiempo y caídas observados. Evitá cambiar el perfil, mover mods o lanzar Skyrim a mano
   durante la generación.
6. Esperá el resultado. Si quedó una caché publicable, cerrá MO2 y Skyrim, pulsá **Revisar
   perfil** y después **Publicar y activar**. Aprobá el cambio. La publicación verifica la
   copia contra el manifiesto y habilita el mod `SkyClaw - Grass Cache [perfil]` con
   prioridad máxima junto con GCH. Al confirmar la operación, retira de `overwrite` los archivos
   `.cgid` que coinciden con el manifiesto.
7. Revisá el perfil otra vez. Comprobá que la caché esté fresca y el consumo habilitado.
   Para volver al pasto generado en vivo, cerrá MO2 y Skyrim y elegí **Desactivar**. Se
   conservan los archivos publicados. El procedimiento presupone que controlás GCH mediante
   la lista de mods. Si instalaste su DLL a mano en `Data` o `overwrite`, deshabilitar un mod
   no la apaga: **Revisar perfil** dice en qué carpeta está, y Sky-Claw no activa ni desactiva
   el consumo mientras siga ahí. Sacala de esa carpeta e instalá GCH como mod de MO2.

| Acción | Cuándo usarla |
| --- | --- |
| **Generar** | Inicio nuevo cuando el inventario lo permite. |
| **Reanudar** | Hay progreso recuperable para esa caché. La certificación cubre únicamente el trabajo de la nueva corrida. |
| **Reconstruir desde cero** | Querés reemplazar la caché de `overwrite`. Escribí `REBUILD` y confirmá el pedido. NGIO puede borrar la caché anterior. Sky-Claw requiere un respaldo verificado antes de comenzar. |

## Desde el agente

El chat y el panel comparten un solo trabajo. Las operaciones largas devuelven un
`trabajo_id` de inmediato. **La recepción del pedido todavía no confirma la operación.**
Consultá `grass_status` y cotejá el identificador con `trabajo.id`.

| Herramienta | Parámetros públicos | Información útil |
| --- | --- | --- |
| `grass_status` | Ninguno | Con un trabajo en curso informa el avance en memoria. Al terminar también vuelve a leer el perfil. |
| `analyze_grass_prerequisites` | Ninguno | `trabajo.resultado.ready`, mundos y motivos de bloqueo. El diagnóstico puede terminar correctamente y encontrar impedimentos. |
| `generate_grass_cache` | `mode` admite `new`, `resume` y `rebuild`. El último exige `rebuild_approval` con el texto literal `REBUILD`. | Esperá `trabajo.estado` igual a `exitoso` y `trabajo.resultado.publicable` igual a `true`. Revisá `alcance_certificado`. |
| `activate_grass_cache` | Ninguno | Con MO2 y Skyrim cerrados, publica y activa tras la aprobación. |
| `deactivate_grass_cache` | Ninguno | Con MO2 y Skyrim cerrados, deja de consumir la caché y conserva el mod. |

La aprobación sigue siendo manual en **Modo local**. Hace falta el supervisor de la interfaz.
Una sesión que sólo inició Telegram carece de ese supervisor. Al cerrar Sky-Claw se cancela y
drena el trabajo. El último identificador y el avance en memoria duran hasta el cierre de la
aplicación. Al reabrir, el diagnóstico usa los archivos y el progreso recuperable.

## Si algo impide continuar

- **MO2 no se conectó**. Revisá la instancia, el perfil y el puente. El diagnóstico del VFS
  se describe en la [guía de validación](real_rig_validation.md).
- **SSEEdit no encuentra el INI**. Revisá los ajustes locales del perfil y el archivo
  `Skyrim.ini`. Ambos scripts usan la carpeta y el INI de la copia. Si aparece otro diálogo,
  conservá el mensaje. Sky-Claw detiene el análisis ante un aviso que no reconoce.
- **El cargador de SKSE terminó sin abrir Skyrim**. Revisá Steam y los registros de SKSE de esa
  corrida. Una salida del cargador sin un proceso del juego identificado impide certificar.
- **Sin certificado o con una limpieza pendiente**. Consultá el motivo del último trabajo y
  revisá de nuevo el perfil. Tener archivos `.cgid` por sí solo no acredita que se puedan publicar.
- **Problema con el historial**. El aviso indica que el cambio pudo aplicarse aunque no haya
  quedado registrado. Comprobá el estado del perfil antes de repetirlo.
- **Una publicación o activación quedó a medias**. Si Sky-Claw se cerró en el medio, revisá el perfil
  y elegí **Publicar y activar**. El pedido de aprobación explica qué se va a recuperar antes y, si hay
  una carpeta sin confirmar en `mods`, adónde se mueve entera. Sin tu aprobación no se toca nada. El botón
  no aparece si la operación sigue en curso, si el registro está dañado o si es de otra PC. En esos casos
  seguí lo que dice el detalle.
- **Una generación anterior quedó sin cierre demostrado**. Pasa si Sky-Claw se cortó mientras generaba.
  Cerrá Skyrim y MO2, y comprobá en el Administrador de tareas que no quede ningún `SkyrimSE.exe` ni un
  lanzamiento de esa corrida. Recién entonces mové a otra carpeta los archivos `fence_….json` que nombra
  el aviso, todos juntos, y guardalos como evidencia. Sky-Claw no los retira solo: que el proceso
  anotado ya no exista no prueba que la corrida haya terminado.
- **Reserva, journal o incidente de integridad**. Conservá la evidencia y revisá el diagnóstico.
  Si aparece `load-order-cutover`, verificá primero qué operación retuvo la reserva. No borres el
  indicador de progreso, los respaldos ni otros archivos de bloqueo para forzar otra corrida.

[Resultados de la validación en R0](../validation/2026-12-31_grass_cache_desatendida.md).
