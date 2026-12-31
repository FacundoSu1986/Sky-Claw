# Referencia de CLI

> **Audiencia:** usuarios técnicos y desarrolladores.
>
> **Estado:** Implementado.
>
> **Fuente canónica:** `sky_claw/__main__.py::_parse_args`.
>
> **Última verificación:** 2026-10-10 sobre `origin/main` `647d246` más este cambio.

## Sintaxis

```text
python -m sky_claw [opciones] [command]
```

`command` es opcional y posicional. El modo por defecto desde fuente es `cli`;
el ejecutable congelado cambia el default a `gui`. Los `(default: X)` que imprime
`--help` se derivan del default efectivo de cada contexto (`%(default)s`), así que
el congelado declara `gui` y `--provider` declara el proveedor configurado; lo
ancla `tests/test_cli_help_defaults.py`.

## Opciones

| Opción | Valores o default | Uso |
|---|---|---|
| `--mode` | `cli`, `telegram`, `oneshot`, `gui`, `security`, `install-vfs-bridge`, `vfs-health`, `vfs-quarantine`, `bodyslide-recovery`, `load-order-cutover`, `stage6`, `wb315-copia` | Selecciona el modo |
| `--provider` | `anthropic`, `deepseek`, `openai`, `ollama` (hoy no funciona: pendiente P6); default: config o `deepseek` | Proveedor LLM |
| `--mo2-root` | config o `C:\MO2Portable` | Instancia portable |
| `--skyrim-path` | config o vacío | Instalación; obligatoria para `vfs-health` |
| `--profile` | `MO2_PROFILE` o `Default` | Perfil MO2 de **toda** la sesión |
| `--vfs-profile` | `Default` | Perfil de la sonda `vfs-health` únicamente |
| `--vfs-timeout` | `30.0` segundos | Timeout del worker VFS |
| `--vfs-quarantine-action` | `status` (default) o `release` | Solo `vfs-quarantine`: informar o liberar la cuarentena |
| `--vfs-evidence` | vacío | Solo `vfs-quarantine release`: qué verificaste; es obligatoria y queda en el log como `CRITICAL` |
| `--bodyslide-recovery-action` | `status` (default), `release-quarantine`, `confirm-terminal` o `restore-original` | Solo `bodyslide-recovery`: ver el estado, liberar la cuarentena del recurso, confirmar que una corrida lanzada terminó o volver a la configuración de antes de construir |
| `--bodyslide-evidence` | vacío | Solo `bodyslide-recovery`, en toda acción menos `status`: qué verificaste; es obligatoria y queda en el log como `CRITICAL` |
| `--bodyslide-exe` | config (`bodyslide_exe`) o vacío | Solo `bodyslide-recovery`: el ejecutable de la instalación de BodySlide |
| `--cutover-action` | `status` (default), `provision`, `reservation-status` o `reservation-release` | Solo `load-order-cutover`: informar o habilitar el orden de carga de este usuario, o ver y recuperar una reserva pendiente |
| `--reservation-token` | vacío | Solo `load-order-cutover reservation-release`: el token que muestra `reservation-status` |
| `--cutover-evidence` | vacío | Solo `load-order-cutover provision`: qué verificaste; es obligatoria y queda en el log como `CRITICAL` |
| `--wb315-lectura` | dos carpetas: auxiliar y salida | Solo `gui` y `wb315-copia`: sesión aislada de WB315 |
| `--wb315-resultado` | archivo | Solo `wb315-copia`: dónde contesta al asistente |
| `--db-path` | `mod_registry.db` | Registry principal |
| `--loot-exe` | config o `loot.exe` | LOOT CLI |
| `--webhook-host` | `127.0.0.1` | Parámetro conservado para modo Telegram |
| `--webhook-port` | `8080` | Parámetro conservado para modo Telegram |
| `--operator-chat-id` | config o vacío | Operador HITL autorizado |
| `--staging-dir` | carpeta de descargas de la instancia MO2 (`download_directory` del `ModOrganizer.ini`, o `<base>\downloads`) | Destino de las descargas de Nexus |
| `--xedit-exe` | config o vacío | SSEEdit |
| `--install-dir` | `<base>\Modding` | Instalación automática de tools |
| `-v`, `--verbose` | desactivado | Logging DEBUG |

La descripción de un argumento no garantiza que todos los modos lo consuman.
Seguir la rama correspondiente de `_async_main()` para confirmar impacto.

`--profile` y `--vfs-profile` no son intercambiables: el primero fija el perfil MO2
con el que trabaja la sesión entera —tools del agente, rituales de la GUI, LOOT,
DynDOLOD, Pandora, Wrye Bash, Synthesis y la evaluación de `fileDependency` de
FOMOD—; el segundo solo elige el perfil que sondea `--mode vfs-health`.

El perfil queda **fijo durante la sesión**: no se puede cambiar desde el chat ni
desde la GUI, y el agente no lo acepta como argumento de sus herramientas. Cambiarlo
requiere reiniciar Sky-Claw con otro `--profile` (o con otro `MO2_PROFILE`). Un
nombre con separadores de ruta o metacaracteres aborta el arranque antes de tocar el
filesystem.

## GUI sin navegador (rigs y agentes)

Con `SKY_CLAW_GUI_NO_BROWSER=1` (sólo `1`, ignorando espacios alrededor), `--mode gui` no abre la ventana **ni** arma el watchdog
de cierre: el operador abre `http://localhost:8080` a mano y el proceso lo cierra quien lo lanzó. Van juntos a
propósito: sin ventana propia, el watchdog apagaba la app a los 90 s o tras una consulta HTTP de un agente, porque
sólo cuenta los sockets de NiceGUI (rig MVP 2026-12-07, P7 y P8).

Sin la variable, `--mode gui` abre su propia ventana: Edge o Chrome sin pestañas, con un perfil aparte en
`~/.sky_claw/ventana`. Si no encuentra ninguno de los dos, o si la ventana no pide la página en 30 s
(`SKY_CLAW_GUI_WINDOW_CONNECT_SECONDS`, a lo sumo la mitad de `SKY_CLAW_GUI_EXIT_FIRST_CONNECT_SECONDS`), abre el
navegador por defecto. Con `SKYCLAW_ISOLATED=1`, en Windows, no abre ventana propia: le pide la página al Explorador,
que usa el navegador por defecto con las carpetas reales del usuario. El `.exe` se cierra solo al cerrar la ventana
(`SKY_CLAW_GUI_EXIT_GRACE_SECONDS`) o si nadie se conecta (`SKY_CLAW_GUI_EXIT_FIRST_CONNECT_SECONDS`).

## Ordenar con las listas locales de LOOT

Con `SKY_CLAW_GUI_LOOT_LOCAL=1` en el proceso de la GUI, «Ordenar Mods» pide usar la
masterlist y el prelude ya descargados. Sky-Claw comprueba el contenido y el origen
para la versión de LOOT. Si la copia válida está vencida, la conserva con un aviso.
Si falta una lista o no es utilizable, la operación falla antes de lanzar LOOT.

Sólo el valor exacto `1` elige esta opción. Por defecto la tarjeta solicita actualizar
las listas. La elección figura en el pedido de aprobación y se limita a esta operación.
El agente ya pide usar las listas locales. Esta opción no cambia las demás conexiones
de Sky-Claw ni autoriza una operación.

## Precondiciones especiales

`install-vfs-bridge` falla fuera de Windows. En producción exige un ejecutable
congelado; `SKYCLAW_ALLOW_DEV_WORKER=1` sólo habilita la vía de desarrollo.

`vfs-health` exige `ModOrganizer.exe`, un `Data` válido, perfil explícito y un
bridge disponible. El éxito de la sonda debe incluir la atestación del canary.

`vfs-quarantine` no arranca el daemon (arrancarlo tomaría el lock de la instancia que este modo necesita ver
libre). La instancia sale de `--mo2-root`, igual que `install-vfs-bridge`; `status` además lista las
instancias en cuarentena que encuentre bajo `vfs_bridge`. `release` exige `--vfs-evidence`, se niega si hay un
broker vivo dueño del lock (hay que cerrar Sky-Claw antes) y limpia las tres formas persistidas de la
cuarentena —marcador, lock envenenado y lock huérfano—, porque borrar solo el marcador haría que el próximo
arranque reclame el lock huérfano y vuelva a aislar la instancia. Un rechazo (sin evidencia, dueño vivo o error de disco) no es un fallo del proceso: sale con código `1` y el motivo en el log, sin traceback, y la instancia sigue aislada. Ancla: `tests/test_vfs_quarantine.py`.

`load-order-cutover` tampoco arranca el daemon. Habilita la autoridad durable del orden de carga
(`locks.db` y la marca `cutover-v1` bajo el estado de runtime del usuario), sin la cual «Ordenar Mods» se niega
con `cutover_requerido`. Es la misma primitiva que el botón «Habilitar orden de carga» de la GUI
(`provisionar_cutover`):

- `status` informa `no_provisionado`, `provisionado` o `indeterminado` (con el motivo), sin escribir nada.
- `provision` exige `--cutover-evidence` y sólo habilita un usuario nuevo: sin rastros de una autoridad previa ni
  fences de Grass. Antes, cerrá cualquier otra versión de Sky-Claw. Sobre una autoridad ya habilitada no toca nada.

Un estado parcial o raro (`indeterminado`) no se habilita. Tanto `status` como `provision` salen con código `1`,
el motivo en el log y la remisión al runbook `docs/design/specs/load-order-cutover-laboratorio.md`. Un error de disco o de SQLite a mitad
de `provision` también sale con código `1` y el motivo, sin traceback; `status` dice si quedó algo a medias. Ancla: `tests/test_load_order_cutover.py`.

Una corrida que no terminó limpia puede dejar la **reserva** del orden de carga pendiente: la reserva no expira y
«Ordenar Mods» se niega con `reserva_pendiente`. La recuperación es supervisada, con la misma primitiva que el botón
«Recuperar orden de carga» de la GUI (`recuperar_reserva`):

- `reservation-status` muestra el token, el agente y si un lease sigue vigente, sin escribir.
- `reservation-release` exige `--reservation-token` y `--cutover-evidence`. Antes, cerrá Sky-Claw, confirmá que no
  queda LOOT ni `SkyClawApp.exe --vfs-worker` y revisá `plugins.txt`/`loadorder.txt` contra sus snapshots. Se niega,
  sin tocar nada, con otro token, con un lease vigente o con una operación de load-order en vuelo en el proceso.

Un rechazo sale con código `1` y el motivo. Ancla: `tests/test_recuperar_reserva_load_order.py`.

`bodyslide-recovery` tampoco arranca el daemon: arrancarlo tomaría el recurso `bodyslide-meshes` que el operador
está liberando. Cerrá Sky-Claw antes. Cuatro acciones:

- `status` muestra los journals de BodySlide, si el recurso está en cuarentena y qué hacer con el journal de esta
  instalación, sin escribir nada. También muestra las **publicaciones a medias** del mod de salida, con su carpeta de
  mods: no tienen acción propia, las resuelve el próximo arranque de Sky-Claw con ese MO2.
- `release-quarantine` retira la cuarentena del recurso (la escribe una siembra que se colgó).
- `confirm-terminal` lleva el journal `LANZADO` de la instalación de `--bodyslide-exe` a `TERMINAL`: es la
  salida cuando el broker no pudo probar que BodySlide terminó. Exige además la misma máquina, la misma
  carpeta física y que el dueño de la corrida esté confirmado muerto, y se niega si ve un BodySlide o un worker de
  Sky-Claw abiertos. Si no puede mirar los procesos, vale la evidencia y queda en el log como `WARNING`.
- `restore-original` es la salida cuando la configuración cambió después de la corrida: copia lo actual en
  `bodyslide_journal/copias/<fecha>-<id>/`, dentro del estado de Sky-Claw (el mensaje da la ruta completa), y autoriza
  volver a los originales. Exige las mismas pruebas que `confirm-terminal`, que la corrida haya terminado, que no haya
  cuarentena y que BodySlide y Outfit Studio estén cerrados. Si nadie cambió nada, lo dice y no escribe. Sky-Claw no
  borra las copias. En la ventana es el botón «Volver a la configuración anterior» de **Forjar Cuerpos**: exige lo
  mismo, pero con Sky-Claw abierto y restaurando en el acto. Ese botón también cierra un journal en `LANZADO`, sin pasar
  por `confirm-terminal`: con el dueño muerto, comprueba que no quede ningún worker de Sky-Claw y después ningún
  BodySlide. Si algo sigue abierto o no se puede mirar, no se ofrece.

Todas menos `status` exigen `--bodyslide-evidence`. Ninguna restaura la configuración de BodySlide: la restaura
el próximo arranque, si los archivos siguen siendo los que dejó la corrida o los que copió `restore-original`. Después
de `confirm-terminal`, `Config.xml` solo se restaura si sigue igual a lo que sembró Sky-Claw: si alguien lo editó, no
se toca ningún archivo y no se lanza otra construcción hasta usar `restore-original`. `BodySlide.xml` y
`BuildSelection.xml` se restauran desde lo que tengan al confirmar. Un rechazo sale con código `1` y el motivo en el
log, sin cambiar nada; si el journal no se pudo releer después de escribirlo, también sale con `1` pero dice que no
pudo confirmarlo. Los comandos que muestra `status` ya llevan `--bodyslide-exe`. Anclas: `tests/test_bodyslide_operador.py`, `tests/test_bodyslide_terminalidad_operador.py` y
`tests/test_bodyslide_restaurar_original.py`.

Una **publicación a medias** es un corte entre apartar el mod de salida y confirmar el nuevo. Al arrancar, con la misma
máquina, la misma carpeta física de mods y el dueño muerto, vuelve la versión anterior del mod y la salida sin confirmar
se mueve entera a `<padre de mods>/.skyclaw/bodyslide/rescate/<corrida>/`, con lo que el usuario haya cambiado a mano.
Nada se borra ni se pisa, y Sky-Claw no vuelve a leer esa carpeta. `status` y el rechazo de una construcción nueva dan la
ruta exacta antes de mover; el arranque la deja en el log como `WARNING`. Grass Cache hace lo mismo en
`.skyclaw/grass/rescate/`. Ancla: `tests/test_publicacion_rescate.py`.

## GUI con MO2 original y WB315 en lectura privada (experimental)

Para una copia nueva, usá el [asistente de preparación y arranque](../user/wb315.md). El módulo `scripts.wb315_panel` prepara el estado privado, comprueba las listas de LOOT y llama al instalador del EXE. Las acciones `panel` y `mo2` reutilizan esa configuración, también cuando la copia ya tiene [salidas de las etapas siguientes](../user/wb315.md#seguir-con-las-etapas-siguientes). Los argumentos de bajo nivel que siguen describen el contrato entre el asistente y la GUI.

`--mode gui --wb315-lectura AUXILIAR SALIDA` selecciona el auxiliar de listas niveladas para esta sesión aislada. La primera carpeta debe contener la edición completa **315.0.63.1** de lectura. La segunda debe existir y estar separada de MO2, el juego, LOOT y el auxiliar. Es una opción de ensayo en Windows. La entrega pública de fuentes de la edición 315.0.61.2 tiene otro contrato.

1. Prepará una instancia portable de MO2 2.5.2 con su propio juego y el puente instalado desde el mismo ejecutable de Sky-Claw. Usá un perfil de laboratorio con INI locales, recursos de idioma compatibles y Overwrite vacío. Antes de ordenar, comprobá que `Skyrim.ini` de la copia ya tenga `bEnableFileSelection=1` en `[Launcher]`. MO2 puede incorporar esa línea al abrir la primera herramienta. Si cambia el INI durante el ordenamiento, la verificación se detiene. Sky-Claw comprueba esta opción sin editar el archivo. El perfil, el juego y el destino deben quedar fuera de la instalación habitual.
2. Usá un entorno privado con `SKYCLAW_ISOLATED=1`, directorios de usuario y temporales propios, la configuración de LOOT local (`loot_local_only = true`) y las rutas explícitas de la GUI. Mantené coherentes `--mo2-root`, `--profile`, `--skyrim-path`, `--loot-exe`, `--install-dir`, la configuración y el INI. Reservá también `--staging-dir` y `--db-path` para el ensayo. En `[stage6]` elegí `mode = "headless_experimental"`, `operator_opt_in = true`, el perfil exacto en `profile` y `agent_opt_in = false` para una sesión del Panel.
3. Abrí la instancia elegida con el perfil guardado y conectala antes de ordenar desde el Panel. Usá la copia en exclusiva y dejá que LOOT termine sin editar el perfil. En este modo, si MO2 conserva el orden anterior, Sky-Claw pide a MO2 que vuelva a leer la lista desde el disco sin guardar la versión anterior. Al recibir el aviso de MO2, Sky-Claw espera al siguiente turno de la interfaz para leer la lista actualizada y contrastarla con el orden en disco dentro de la operación de LOOT. Si la sesión, los archivos o la selección cambiaron por otra causa, detené el ensayo y revisá las evidencias. «Disponible» identifica el motor verificado.
4. Elegí «Crear Parche» y revisá la confirmación de ese perfil. Dejá la instancia conectada. Si cambia la selección, se reconecta MO2 o vuelve a ordenarse el perfil, la aprobación anterior pierde vigencia.
5. Usá «Verificar parche inactivo» en esa misma sesión. El resultado está en `SALIDA/wb315-<id>/runs/<id>/snapshot/out/Bashed Patch, 0.esp`. La segunda comprobación no vuelve a calcular. Si falta un cierre confirmado, conservá la carpeta y los informes para revisión.

Esta opción no lanza el juego, no instala ni activa el ESP y no completa las etapas posteriores. El modo asistido sigue disponible con la configuración predeterminada sin esta opción.

## `--mode stage6` (experimental, solo VM de laboratorio)

`SkyClawApp.exe --mode stage6 [preparar|verificar]` ejecuta la etapa 6 (Wrye Bash 315 headless) por la misma receta que la GUI, sobre una instancia **preparada** de una raíz de laboratorio admitida (`wb315-rc-*`, sin variante instrumentada). Exige rutas explícitas (`--mo2-root`, `--profile WB315RC`, `--skyrim-path`, `--db-path`, `--staging-dir`, `--install-dir`), `cwd` y `HOME/APPDATA/LOCALAPPDATA/TEMP` dentro de `<raíz>/controller`, y el opt-in del operador en `[stage6]` del `config.toml` para el modo headless. `--stage6-audit-case` (`build` por defecto) inyecta un fallo controlado de la campaña. Sin opt-in responde `ESPERANDO_OPERADOR`. Nunca activa el Bashed Patch. Ver ADR 0020.

## `--mode wb315-copia` (interno, lo usa el asistente de WB315)

`SkyClawApp.exe --mode wb315-copia [panel|reconciliar]` lo lanza el [asistente](../user/wb315.md) de Sky-Claw para abrir una copia ya preparada. Lo atiende el mismo ejecutable que la preparó, guardado en la carpeta de trabajo, así que actualizar Sky-Claw no invalida las copias. No está pensado para escribirlo a mano: exige el entorno y la carpeta privados de esa copia, y sin ellos termina sin abrir nada.

- `panel` repone la configuración privada si cambió, comprueba la copia entera, contesta y sigue en el mismo proceso como `--mode gui --wb315-lectura …`. Espera a que termine el proceso de `--wait-pid` antes de usar sus puertos.
- `reconciliar` también la repone, completa el registro de una activación que MO2 ya había confirmado y termina. No activa, restaura ni construye.

La respuesta queda en el archivo de `--wb315-resultado`, que sólo puede estar en `WB315/control/temp` de la copia: `version`, `success`, `message` (vacío en éxito) y `reconciliable`. Ese archivo, los argumentos y el entorno son un contrato entre versiones, congelado en `tests/test_wb315_copia_mode.py`: cambiarlo deja sin abrir las copias preparadas antes.
