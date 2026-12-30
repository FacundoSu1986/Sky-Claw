# Synthesis en la etapa 7

Con el supervisor de Sky-Claw en marcha, el agente puede generar el parche en segundo plano. La
primera activación en Mod Organizer 2 (MO2) y los cambios en el número de salidas requieren
intervención. Un perfil ya preparado puede reutilizar su activación si los archivos siguen siendo
válidos y la corrida no requiere una aprobación.

## Preparar el perfil

1. Estabilizá el orden con LOOT y completá la etapa 6 de Wrye Bash para el perfil activo.
2. Guardá las rutas absolutas del SDK de .NET y Git en `synthesis_dotnet_path` y
   `synthesis_git_path`. En `brokered`, hacelo **antes de iniciar Sky-Claw**. El preparador de
   la fase 1 se construye al arrancar. Si agregás o corregís alguna de esas rutas durante la
   sesión, reiniciá Sky-Claw antes de generar el parche, incluso si `setup_tools` tuvo éxito.
   Usá un `install_dir` fuera de MO2. Pedile al agente `setup_tools` con `{"tools":["synthesis"]}`
   y consultá `synthesis_status` hasta que termine. La instalación, el preset y la generación
   comparten una sola ranura de trabajo.
3. Si se guardó `synthesis_exe`, el arranque comprueba que sea el ejecutable de consola
   `Synthesis.Bethesda.CLI.exe` dentro de `<install_dir>/SynthesisCLI`, sin enlaces y bajo las
   raíces autorizadas. Un `SYNTHESIS_EXE` explícito tiene prioridad. Corregilo o retiralo si
   quedó apuntando a una instalación anterior.
4. Para que DynDOLOD pueda verificar la etapa 7 también después de reiniciar Sky-Claw, configurá
   `SYNTHESIS_PIPELINE_SETTINGS` con la ruta absoluta del `PipelineSettings.json` que vas a usar.
   Configurá `SYNTHESIS_PROFILE_IDENTIFIER` si el identificador de Synthesis difiere del perfil de
   MO2. En `brokered`, usá `fijar_preset_synthesis` para fijar las revisiones de los patchers de
   Git. En `standalone`, Synthesis resuelve las etiquetas y ramas por su cuenta e ignora el
   preset guardado. Puede hacer falta autorización para descargar dependencias.
5. Elegí `synthesis_backend` antes de arrancar Sky-Claw. En `standalone`, la opción predeterminada,
   los plugins deben estar en el directorio físico `Data`. La aplicación pide aprobación para
   aplicar los cambios del entorno aislado. Con `brokered` el proceso corre a través de MO2 y
   publica en `<mods>/Sky-Claw Synthesis Output`.

## Interpretar la corrida

Pedile al agente `run_synthesis`. El primer `success` confirma que recibió el pedido. Consultá
`synthesis_status` y comprobá el identificador del trabajo antes de interpretar `trabajo.estado`.

| Estado de la corrida | Qué hacer |
| --- | --- |
| `en_curso` | Esperá el resultado y atendé las solicitudes de aprobación. |
| `pendiente_activacion` | El parche quedó publicado. Revisá `trabajo.resultado.activacion` y el mensaje antes de continuar. |
| `fallido` o `cancelado` | Revisá la causa y el historial de la transacción. Puede seguir vigente el parche anterior. |
| `exitoso` | Verificá que `trabajo.resultado.perfil_listo` sea verdadero. El control previo de DynDOLOD revisa de nuevo los archivos y el perfil actual. |

Con `build_success=true` y `perfil_listo=false`, la generación terminó y la etapa sigue pendiente.
Abrí **el mismo perfil** en MO2. Habilitá el mod de salida si corresponde y comprobá que otra copia
del mismo ESP en `overwrite` o en un mod de mayor prioridad no lo tape. Activá los archivos de
`orden_esperado` según la configuración de Synthesis. Dejá juntos y en orden los archivos de cada
grupo, por ejemplo `Zonas.esp`, `Zonas_2.esp` y después `Alturas.esp`. Deben cargar después de sus
masters y antes de DynDOLOD y Occlusion. Desactivá los fragmentos obsoletos. Si falta un grupo,
generalo antes de activarlo.

Para revisar todos los cambios, consultá `trabajo.resultado.activacion`. El campo
`cambios_requeridos_total` cuenta todas las instrucciones. Si `siguiente_cambio` tiene un número
(incluso cero), pedí otra página de `synthesis_status` con el mismo `trabajo_id` y ese número en
`desde_cambio`. Para una instrucción muy larga, uní los textos de `fragmento_cambio` en orden y
pasá también `desde_caracter` cuando recibas `siguiente_caracter`. La lista termina cuando
`siguiente_cambio` vale `null`. Consultala antes de iniciar otro trabajo.

Guardá el perfil desde MO2. El estado del trabajo conserva el resultado al terminar. El control
previo de DynDOLOD comprueba la activación actual sin tener que volver a generar un parche válido.
Si cambian los archivos, los datos de entrada del perfil o la configuración, revisá los motivos
que informa ese control.

## Recibos y actualización

Cada grupo publicado lleva un archivo `.skyclaw-synthesis-….json.mohidden` junto a los ESP. Conservá
esos archivos al respaldar la salida y su perfil. El servicio recuerda en la sesión los ajustes de
la última publicación. Los recibos nuevos guardan huellas de la ruta y del contenido. Si falta la
ruta tras reiniciar, declará el archivo original con `SYNTHESIS_PIPELINE_SETTINGS` y repetí el
control. Si moviste o modificaste ese archivo, volvé a generar el parche con los ajustes correctos.

Si tenés una salida administrada antigua sin recibo, volvé a generarla. Para las salidas históricas
externas sin recibo se puede comprobar el orden, la cabecera TES4 y la presencia de los masters.
En ese caso no se puede acreditar qué corrida generó los archivos.

## Comprobación pendiente en Windows

Probado con perfiles temporales, archivos TES4 sintéticos y sustitutos del CLI y MO2. Para validar
una instalación real usá un perfil de prueba y guardá la evidencia de cada paso.

- Reiniciá sin `SYNTHESIS_EXE` después de instalar. Confirmá que el CLI arranca y ve un master
  disponible únicamente en USVFS al usar `brokered`.
- Con el mod de salida inactivo, verificá que el trabajo queda pendiente y que sus archivos
  `modlist.txt` y `plugins.txt` permanecen intactos.
- Activá el resultado en MO2, comprobá los ganadores y ejecutá tres pedidos independientes.
  Confirmá el éxito de cada uno, la ausencia de aprobaciones inesperadas y la vigencia de la etapa 7.
- Probá un grupo que deje de necesitar un fragmento. Verificá que se pide desactivarlo y que la
  etapa 7 queda pendiente hasta corregir el perfil. Con una salida inválida comprobá la restauración
  del lote anterior y sus recibos.

Sky-Claw mantiene la activación en modo de solo lectura hasta certificar que MO2 no está escribiendo
el perfil y que actualiza su vista después de una modificación externa. Ver
[ADR 0019, sección 2.3](../adr/0019-synthesis-two-phase-usvfs.md) y
[validación en un equipo real](real_rig_validation.md).
