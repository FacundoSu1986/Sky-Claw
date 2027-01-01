# Smoke de Pandora en el rig Windows (U-04, P0–P6b)

> **Audiencia:** operador del rig (Windows + MO2 + Pandora Behaviour Engine) y revisor del cierre de U-04.
>
> **Estado:** **ejecutada 2026-12-17.** Resultados y veredicto en
> [`docs/validation/2026-12-17_pandora_smoke_rig/RESULTADOS.md`](../validation/2026-12-17_pandora_smoke_rig/RESULTADOS.md):
> U-04 cerrado con salvedades (Pandora 5.0.0-beta, H1 adaptada, contrato #1215; P5/P6b NO EJECUTADAS;
> P6a con `SKY_CLAW_GUI_EXIT_GRACE_SECONDS=0.3`). La ejecución bajo MO2/USVFS pertenece a T-27.
> El preregistro H1–H6 y los escenarios se conservan tal como fueron fijados; la evidencia y el
> informe reconciliaron los resultados.
>
> **Antes de correr, leer esto (rig parcial del 15–16/12/2026, fuera de este protocolo y sin MO2):** el
> binario instalado es **Pandora 5.0.0-beta**, no 4.3.1-beta. Ignora `--tesv`/`--output` y escribe donde
> diga el `Settings.json` junto a su `.exe`; si ese archivo falta, copia el de
> `%LOCALAPPDATA%\Pandora Behaviour Engine\`, que puede apuntar a **otra** instalación. En ese rig, una
> corrida a mano escribió en el sandbox de otro proyecto y borró lo listado en su `PreviousOutput.txt`.
> Desde #1215, Sky-Claw fija ese archivo antes de cada corrida y lo restaura después. Para P0 (a mano):
> escribir antes el `Settings.json` de la copia B apuntando a carpetas descartables. Pandora 5 además
> necesita un `SkyrimSE.exe` junto a `Data`, o espera en su ventana hasta el timeout. Escritura esperada
> adicional: el `Settings.json` junto al `.exe` cambia durante la corrida y vuelve byte a byte al
> terminar, salvo que la corrida pierda la lease, falle la restauración o se la mate a la fuerza (P6b).
> En los dos primeros casos el original queda en `Settings.json.antes-de-sky-claw[.N]` y la TX queda
> pendiente. Antes de otra corrida a mano, revisar el backup y la TX; no restaurar a ciegas sobre el
> `Settings.json` de otra corrida. Resultados de ese rig en la sección de Pandora de
> [`pending_ooda_status.md`](../pending_ooda_status.md).
>
> **Fuentes canónicas:**
> - `sky_claw/local/tools/pandora_runner.py`: vector de argumentos, timeout y veredicto por `Engine.log`.
> - `sky_claw/local/tools/pandora_service.py`: lock, journal y move-aside de la salida administrada.
> - `sky_claw/local/tools/_dir_rollback.py`: `DirectoryRollback` (move-aside y restauración).
> - `sky_claw/local/tools/output_targets.py`: `pandora_output_target` (`<juego>/Pandora_Output`).
> - [`deployment_standalone_usvfs.md`](deployment_standalone_usvfs.md): Sky-Claw no hereda la VFS de MO2.
> - [`recovery.md`](recovery.md): recuperación manual.
>
> **Última verificación (por lectura):** 2026-12-15 sobre `main` `f3681e6`.

## Qué valida y qué no

U-04 sigue **Parcial** sólo por esta prueba: el rollback de la salida de Pandora está implementado y
cubierto por tests (`test_rollback_salida.py`, `test_pandora_service.py`), pero nunca se corrió contra el
binario real. El smoke responde seis preguntas que ningún test puede contestar, porque dependen del
binario:

| Hipótesis | Pregunta |
|---|---|
| H1 | ¿El binario fijado (Pandora 4.3.1-beta) acepta el vector que arma Sky-Claw? |
| H2 | ¿Qué hace `--auto_run` en una instalación sin una corrida previa exitosa? |
| H3 | ¿Dónde escribe Pandora su `Engine.log`? |
| H4 | ¿Con qué severidad registra la reversión de un nodo inválido? |
| H5 | ¿Respeta `--output` en éxito, error, timeout y cancelación? |
| H6 | ¿Se restaura de verdad la salida administrada cuando la corrida falla? |

**No** valida el aislamiento USVFS de Pandora (T-27, que tiene su propio preregistro abajo: M0–M5) ni la
matriz E2E de T-25. Tampoco certifica el resultado en el juego (animaciones sin T-pose): eso es una
prueba humana aparte.

## Preparación (una vez)

1. Skyrim SE/AE + MO2 portable de prueba, en un rig **descartable**, con un perfil que tenga XPMSSE y al
   menos dos mods de animación que Pandora deba procesar.
2. **Pandora Behaviour Engine 4.3.1-beta** (la versión que el repo asume) en **dos copias** separadas,
   ambas **fuera** de la carpeta del juego (así su `Engine.log` y su estado no entran en el listado de H5):
   - la **copia A**, que nunca se ejecutó, es la que se configura en Sky-Claw como ejecutable de Pandora y
     la que corre P1 en adelante;
   - la **copia B** sólo se usa en P0, a mano.

   Antes de P0, listar con tamaño y fecha la carpeta de cada copia y las carpetas de usuario donde
   Pandora podría dejar estado (`%LOCALAPPDATA%`, `%APPDATA%`, `Documents`); repetir el listado tras P0.
   La diferencia ubica la caché de «la última corrida exitosa» y confirma que la copia A no la comparte.
   Si la caché resultara compartida entre copias (por ejemplo, en `%APPDATA%`), borrarla antes de P1 y
   anotarlo: sin eso, P1 no prueba H2. Anotar la ruta y el SHA-256 de los dos `.exe`.
3. **Entradas físicas.** Sky-Claw lanza Pandora directo, **fuera** de la VFS de MO2 (backend standalone,
   ver [`deployment_standalone_usvfs.md`](deployment_standalone_usvfs.md)): Pandora lee el `Data` físico,
   no el árbol virtual que muestra MO2. Además, el preflight de Pandora rechaza la corrida si los plugins
   del perfil no se ven en el `Data` físico (sensor de visibilidad U-01). Por eso:
   - copiar al `Data` físico los archivos de los mods de animación del perfil (y sus plugins, si tienen),
     manteniéndolos también habilitados en el perfil;
   - antes de **cada** corrida, verificar por SHA-256 que el `Data` físico tiene exactamente las entradas
     que el escenario declara (ni más ni menos);
   - la línea de base de `Data/meshes` para H5 se toma **después** de materializar las entradas.
4. Respaldos, antes de cada escenario:
   - si existe, copiar `<juego>/Pandora_Output` completo y anotar el SHA-256 de cada archivo
     (lista ordenada por ruta relativa);
   - anotar el SHA-256 de cada archivo del árbol `Data/meshes` completo (lista ordenada por ruta relativa);
   - listar recursivamente toda la carpeta del juego **salvo** `Pandora_Output` (incluye el resto de
     `Data`), con ruta relativa, tamaño y fecha de modificación. Tras la corrida se repite el listado y se
     comparan los dos: todo archivo nuevo, borrado o modificado fuera de `Pandora_Output` se anota con su
     SHA-256 (no se hashea el árbol entero: los BSA lo vuelven impráctico). Es la línea de base de H5.
     **Escrituras esperadas:** dentro de la carpeta del juego, ninguna fuera de `Pandora_Output`; fuera
     de ella, sólo el `Engine.log` junto al `.exe` y la caché de Pandora que ubicó P0. Cualquier otra
     escritura que aparezca en la diferencia (incluido un `Engine.log` en `Data`) cuenta para H5;
   - anotar si existen `Engine.log` junto al `.exe` de Pandora, en `Pandora_Output` y en `Data`, con su
     tamaño y su fecha de modificación;
   - en el journal **activo**, anotar el mayor `transaction_id` de la tabla `transactions`. Desde D-01 el
     journal vive en la base durable de coordinación, `SystemPaths.lock_state_dir()`:
     `~/.sky_claw/state/locks/journal.db` del usuario (o del `HOME` del perfil aislado) que corre
     Sky-Claw. **No** usar `.skyclaw_backups/journal.db`: es la base legada anterior a D-01, puede seguir
     en disco y guardar transacciones viejas (ver
     [`d01_cutover_base_de_coordinacion.md`](d01_cutover_base_de_coordinacion.md)).
5. Mod de prueba para H4: una copia de uno de los mods de animación con **un** archivo de comportamiento
   deliberadamente inválido (por ejemplo, un patch truncado). Guardarlo aparte: entra al `Data` físico
   sólo en P4.

### Superficies

Cada escenario se corre por **una** superficie y se anota cuál:

- **GUI:** el ritual de animaciones (`generate_animations` en el `tool_dispatcher`).
- **Agente:** `run_pandora` por Telegram o `/api/chat`. Pide la aprobación del operador antes de tomar el
  lock (salvo «Modo local» en el chat de la GUI).

Por cada corrida, registrar:

- la respuesta completa (`success`, `message`, `warnings`, errores y cualquier campo de rollback);
- la duración real de la corrida;
- los SHA-256 posteriores de `Pandora_Output` y de `Data/meshes`;
- la diferencia del listado de la carpeta del juego fuera de `Pandora_Output` (paso 4 de la preparación);
- qué `Engine.log` cambió (ruta, tamaño antes y después) y las líneas `WARN`/`ERROR`/`FATAL` nuevas;
- la transacción de **esta** corrida: la única fila de `transactions` con `transaction_id` mayor que el
  anotado antes de correr, con su id y su `status`. Si no aparece ninguna, o aparece más de una, es un
  hallazgo y la fila de H6 no puede confirmarse con ese journal.

## Preregistro de hipótesis

Lo esperado se deriva del código. Una fila se marca **confirmada** o **refutada** sólo con la evidencia
de la columna correspondiente; cualquier otra observación es un hallazgo y se registra tal cual.

| Hipótesis | Lo que asume el código | Confirma | Refuta | Si se refuta |
|---|---|---|---|---|
| H1 — vector CLI | `Pandora.exe --auto_run --auto_close --tesv <juego> --output <juego>/Pandora_Output` corre sin interacción y cierra solo | La GUI de Pandora no espera input, el proceso termina antes de los 300 s y deja salida nueva en `Pandora_Output` | La GUI queda abierta esperando hasta el timeout de 300 s, o Pandora rechaza/ignora los argumentos (sintaxis de STEP `-autorun`, `-autoclose`, `-tesv:<ruta>`, o «arguments not supported») | Detener el smoke: sin H1 ningún otro escenario es interpretable. Registrar qué sintaxis acepta el binario probándolo **a mano, fuera de Sky-Claw** |
| H2 — `--auto_run` sin caché | No está definido: el README dice que corre «con los mismos mods activos que la última corrida exitosa» | Sin caché previa, Pandora procesa los mods activos o falla de forma visible; en ningún caso Sky-Claw informa `success = true` con `Pandora_Output` vacío | Sky-Claw informa `success = true` y `Pandora_Output` queda vacío o sin los mods del perfil | Hallazgo P1 de veredicto: falso verde |
| H3 — ubicación de `Engine.log` | Se sondea junto al `.exe` y en `Pandora_Output`; si ninguna crece, el veredicto cae al exit code sin aviso | Tras P1 se registran por separado dos cosas: (a) **dónde** apareció o creció `Engine.log`, y (b) si Sky-Claw **pudo atribuir** su contenido a la corrida. H3 se confirma sólo con las dos: (a) en al menos una de las dos rutas candidatas y (b) sin ningún aviso «su contenido no se usa para decidir» del runner para esa ruta en el log de Sky-Claw (el runner descarta un log recreado, truncado o con el contenido previo reescrito aunque haya quedado más grande) | Sólo cambió un `Engine.log` en otra ruta (`Data`, `%TEMP%`, `AppData`), no apareció ninguno, o creció en una ruta candidata pero el runner lo descartó con ese aviso | Hallazgo: el veredicto por log está apagado en producción. Registrar la ruta real y, si lo hubo, el aviso del runner |
| H4 — severidad de la reversión | La reversión de un nodo inválido se registra como `ERROR` (o `FATAL`) y hace fallar la corrida; `WARN` sólo se informa | Con el mod de prueba inválido, `Engine.log` tiene una línea `ERROR`/`FATAL` por el nodo revertido y Sky-Claw informa `success = false` | La reversión aparece como `WARN` (o sin severidad) y Sky-Claw informa `success = true` con el mod descartado | Hallazgo P1: el veredicto no cierra el escenario que lo motivó (mods descartados en silencio) |
| H5 — `--output` en los cuatro desenlaces | Al terminar la corrida, la carpeta del juego fuera de `Pandora_Output` queda como estaba: `Data` no se toca. Se compara el estado **final**, que es lo que el rollback tiene que dejar bien; no se observan escrituras transitorias durante la corrida (un archivo creado y borrado antes de terminar queda fuera del alcance) | En P1, en P4 y en al menos uno de P5 o P6a (el que se haya ejecutado; si corren los dos, en ambos): los SHA-256 de `Data/meshes` (línea de base tomada tras materializar las entradas) no cambian y la diferencia del listado de la carpeta del juego fuera de `Pandora_Output` está vacía. P6b se registra con la misma evidencia, pero no decide H5 | Aparece o cambia algún archivo de comportamiento bajo `Data/meshes`, o la diferencia del listado fuera de `Pandora_Output` muestra algún archivo nuevo, borrado o modificado | Hallazgo P0 de contención: la salida no administrada escapa del rollback |
| H6 — restauración de la salida | En un fallo, el move-aside devuelve `Pandora_Output` al estado previo y el journal queda `ROLLED_BACK` | Tras P4 y tras al menos uno de P5 o P6a (el que se haya ejecutado; si corren los dos, ambos), los SHA-256 de `Pandora_Output` son idénticos a los respaldados y la transacción de **esa** corrida (identificada por su id, ver «Por cada corrida») está `ROLLED_BACK`. P6b no decide H6: evalúa que no se pierda nada (ver «Cierre») | Archivos de la corrida fallida siguen en `Pandora_Output`, falta algún archivo previo o el journal queda `PENDING` sin cuarentena | Hallazgo P1 de integridad: U-04 no puede cerrarse |

## Escenarios

| # | Preparación | Resultado esperado | Verificación física |
|---|---|---|---|
| P0 | Correr la **copia B** de Pandora **a mano**, fuera de Sky-Claw, con el mismo vector de H1 | Pandora corre sin interacción y cierra solo | Anotar qué argumentos aceptó; es la evidencia directa de H1. Repetir el listado de carpetas del paso 2 y borrar la salida que haya dejado P0 |
| P1 | **Copia A**, sin ninguna corrida previa (H2); perfil sano con sus entradas materializadas | `success` coherente con la salida (H2); `Engine.log` localizado (H3) | `Pandora_Output` con salida nueva; `Data/meshes` sin cambios (H5); transacción de la corrida `COMMITTED` |
| P2 | Repetir P1 de inmediato (ya hay caché) | `success = true` | Igual que P1. Comparar la duración con P1 |
| P3 | `Pandora_Output` con el contenido de P2 respaldado; desactivar un mod de animación en el perfil **y** sacar sus archivos del `Data` físico; verificar por SHA-256 y correr | `success = true` | `Pandora_Output` refleja el cambio; `Data/meshes` sin cambios; transacción de la corrida `COMMITTED` |
| P4 | Copiar el archivo inválido del mod de prueba al `Data` físico (y habilitar el mod en el perfil); verificar por SHA-256 que está antes de correr (H4) | `success = false` por `ERROR`/`FATAL` en `Engine.log` (H4) | `Pandora_Output` idéntico al respaldo previo (H6); `Data/meshes` sin cambios (H5); transacción de la corrida `ROLLED_BACK` |
| P5 | Timeout: el `timeout_seconds` de 300 s no es configurable desde la GUI ni el agente. Sólo se ejecuta con un perfil que lleve a Pandora más de 300 s (si H1 se refuta, el smoke ya se detuvo y P5 no se corre) | Error de timeout de Pandora; corrida revertida | Igual que P4 (H5 y H6). Si no se pudo provocar, la fila queda «no ejecutada» |
| P6a | Cierre **normal** de Sky-Claw (cerrar la ventana) durante una corrida en curso | Lo que deriva del código, sin verificar en real: la cancelación llega al servicio y `DirectoryRollback` restaura en el momento (`__aexit__`); el proceso de Pandora termina con su Job Object (U-02) | `Pandora_Output` idéntico al respaldo, `Data/meshes` sin cambios, transacción de la corrida `ROLLED_BACK`, ningún proceso de Pandora vivo. Si al reabrir aparece un backup `Pandora_Output.rollback-*`, la cancelación no llegó a tiempo: es un hallazgo |
| P6b | Terminación **forzada** de Sky-Claw (Administrador de tareas) durante una corrida en curso | No se pierde nada. Al reabrir, el reconciliador de arranque (U-08) decide por el destino: si `Pandora_Output` **no** existe, restaura el backup; si existe (salida parcial), **preserva los dos** (`Pandora_Output` y `Pandora_Output.rollback-*`), avisa y deja la resolución manual | Tras reabrir: o bien `Pandora_Output` idéntico al respaldo, o bien las dos copias presentes, con el backup idéntico al respaldo y el aviso en el log; `Data/meshes` sin cambios; ningún proceso de Pandora vivo. Resolver con [`recovery.md`](recovery.md) y anotar el estado de la transacción de la corrida |

## Pandora dentro de MO2 (T-27, M0–M5)

[Resultados del 31 de diciembre de 2026](../validation/2026-12-31_pandora_smoke_rig/RESULTADOS.md).

El protocolo original para validar `pandora_backend = "brokered"` usa un perfil de
prueba de MO2 con al menos un mod de animación que sólo exista en `mods` (no en el `Data` físico) y una copia
de Pandora aparte. La opción se habilitó tras aprobar M0–M5. El valor predeterminado sigue
siendo `standalone`. Para reproducir el control negativo M0, usá una copia de prueba con
`_CONTENCION_PANDORA_VERIFICADA = False`. Para M1–M5 usá la versión con el valor `True`.

Sky-Claw elige el lanzador **al arrancar**. Después de cambiar `pandora_backend` o la barrera,
cerrá Sky-Claw y volvé a abrirlo.

| Caso | Qué se hace | Qué tiene que pasar |
|---|---|---|
| M0 | En la copia de control con la barrera en `False`, poner `pandora_backend = "brokered"`, reiniciar Sky-Claw y correr Pandora desde la GUI y desde el agente | No se lanza nada y el mensaje dice cómo volver a `standalone`. `Pandora_Output` y `Settings.json` sin cambios |
| M1 | Con la barrera en `True` y `pandora_backend = "brokered"`, reiniciar Sky-Claw y correr Pandora | `Engine.log` nombra el mod que sólo está en `mods`, y no sólo «Pandora Base». La salida queda en `<juego>/Pandora_Output`; `Data`, `mods` y `overwrite` sin archivos nuevos |
| M2 | Archivo de animación inválido en un mod del perfil | `success = false` por `Engine.log`; `Pandora_Output` idéntica a la anterior y `Settings.json` como estaba |
| M3 | Poner otra copia de `Settings.json` en `overwrite`, tapando la de Pandora (sólo si Pandora está dentro de `Data`) | No se lanza y el mensaje nombra el archivo. Si Pandora está fuera de `Data`, anotar «no aplica» |
| M4 | Cerrar Sky-Claw con Pandora corriendo | No queda ningún proceso de Pandora. **Final confirmado:** salida y `Settings.json` como antes, transacción `ROLLED_BACK`. **Final sin confirmar:** no se restaura nada; siguen en su lugar la salida parcial y el `Settings.json` preparado, quedan las copias `Pandora_Output.rollback-*` y `Settings.json.antes-de-sky-claw`, y la transacción queda `PENDING`. Se recupera a mano recién cuando no haya ningún proceso de Pandora vivo. Anotar cuál de los dos se dio |
| M5 | Cerrar MO2 con Pandora corriendo | Igual que M4, con sus dos finales posibles. Nunca `success = true` |

## Cierre

- Toda fila sin evidencia queda como «no ejecutada». No se infiere de otra fila ni de los tests.
- Una discrepancia con lo esperado es un hallazgo: se registra con su evidencia y **no** se corrige el
  contrato a ojo. Los hallazgos van a un PR propio, no al de la evidencia.
- U-04 sólo pasa a **Cerrado** si H5 y H6 se confirman en **P4 y en al menos uno de P5 o P6a** (y H5
  también en P1), con la misma regla que las filas de H5 y H6 del preregistro. P6b se
  registra igual, pero evalúa que no se pierda nada (restauración o preservación de las dos copias), no
  la igualdad de hashes de `Pandora_Output`: tras una terminación forzada con salida parcial, el contrato
  del reconciliador es preservar, no restaurar. H1 a H4 se registran aunque no decidan U-04, porque cada una cierra una deuda de la sección de Pandora del
  inventario ([`pending_ooda_status.md`](../pending_ooda_status.md)).
- La evidencia de la corrida real (respuestas, hashes, extractos de `Engine.log` y el id y estado de la transacción de cada corrida) se
  archiva en un PR posterior bajo `docs/validation/<fecha>_pandora_smoke_rig/`, que también actualiza la
  fila U-04 del inventario.
