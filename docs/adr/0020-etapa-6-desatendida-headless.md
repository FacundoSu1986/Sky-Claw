# ADR 0020 — Etapa 6 desatendida: evaluación de A (UIA) y B (headless); **no implementar todavía**

## Preparación guiada de la copia

**Decisión experimental del 30 de diciembre de 2026.** El Panel habitual ofrece un asistente que prepara la copia y la abre sin comandos. Comparte con `scripts.wb315_panel` la preparación, el comprobante y la apertura de `wb315_inicio.py`. Las autorizaciones no cambian. Construir y activar se siguen aprobando por separado en el Panel de la copia.

- **El auxiliar GPL se compila en la PC de la persona.** `wb315_receta.py` fija un commit de este repositorio y el SHA-256 de cada archivo de la receta. Sky-Claw los baja, exige el inventario exacto y los ejecuta con CPython 3.11.9 como un programa aparte. No incluye ni redistribuye el binario. Admite el resultado sólo si `comprobar_auxiliar` reconoce todos sus archivos y lo repite cada vez que lo reutiliza.
- **La copia queda ligada a un programa fijo.** El comprobante incluye el SHA-256 de Sky-Claw. El asistente guarda ese ejecutable en la carpeta de trabajo y después le pide a él que abra la copia con `--mode wb315-copia`. Así, actualizar Sky-Claw no la invalida. El comando, el entorno y la respuesta son un contrato entre versiones. El comprobante no elige qué se ejecuta. Se admite el programa en uso o uno guardado en la carpeta de trabajo que indicó la persona.
- **Una preparación cortada se repite.** Cada intento usa una carpeta nueva. En Windows un Job termina todo el árbol de programas. El comprobante se escribe al final. Los restos de un intento se mueven al lado de la copia, sin borrarlos, y sólo si el almacén de la etapa 6 no registra ninguna activación.
- **Completar una activación no se interrumpe.** Ese proceso tiene la reserva durable del orden de carga y cortarlo dejaría la copia sin poder abrir. Por eso no ofrece **Detener** y, si se cierra Sky-Claw, termina solo. Ante una reserva ajena no la retira: explica cómo seguir.
- **Los Ajustes de la copia usan otro archivo.** Su Panel los lee y los guarda en `config.sesion.toml`, que se rehace en cada apertura. El comprobante acredita `config.toml` y activar exige que no haya cambiado. Si otra función lo cambia, como instalar una herramienta, el asistente lo repone al abrir y deja el cambiado como `config.anterior.toml`. `scripts.wb315_panel` conserva el rechazo.
- **El Panel de la copia se abre en el navegador de siempre.** Su sesión redirige las carpetas del usuario y el navegador que las hereda arranca vacío. Medido en Windows, Edge y Firefox tapan el Panel con su bienvenida y Chrome ni pide la página. Por eso `ventana.py` se la pide al Explorador, que no las hereda. No cambia el entorno de la copia ni el contrato entre versiones. A cambio, el Panel queda como una pestaña más, junto a las extensiones de la persona. Los casos están en `tests/test_ventana_propia.py`.
- **Límites.** El asistente aparece sólo en el ejecutable de Windows y fuera de un perfil aislado. La CI de Windows compila el auxiliar con los mismos pasos y construye con él un parche de ejemplo, en `tests/test_wb315_compilacion_windows.py`. Ahí MO2 y LOOT son dobles. Las demás pruebas simulan la compilación, la red y el instalador del puente. El [recorrido completo](../validation/2026-12-30_asistente_wb315_windows.md) se hizo aparte, con MO2 y LOOT oficiales y un juego de prueba. Falta repetirlo con un Skyrim real. Los casos se cubren en `tests/test_wb315_receta.py`, `tests/test_wb315_compilacion.py`, `tests/test_wb315_asistente.py`, `tests/test_wb315_apertura.py`, `tests/test_wb315_copia_mode.py` y `tests/test_gui_asistente_wb315.py`.

## Activación en la copia portable

**Decisión experimental del 28 de diciembre de 2026.** Para la sesión preparada por [el Panel de WB315](../user/wb315.md) en #1318 se admite una primera activación de listas niveladas. El resto de este ADR documenta las opciones y restricciones históricas. [ADR 0016](0016-etapa-6-wrye-bash-asistida.md) conserva la vía predeterminada.

- Construir y verificar terminan en `Stage6ActivacionPendiente`. Sólo la ventana que verificó esa corrida puede confirmar su publicación. El permiso de tres minutos se consume una vez y exige el mismo cliente, pestaña, documento y conexión. Se sueltan los bloqueos antes de preguntar. El modo local, el agente, el supervisor y la API de herramientas no obtienen una autorización de activación.
- Tras revalidar la sesión, las fuentes, el sort y el cálculo, se abre otra transacción con respaldo y manifiesto. El almacén de `etapa6_testigos.py` reserva una generación libre antes de crear el mod. El puente usa la API de MO2 original sobre el hilo de Qt. MO2 persiste las listas. Sky-Claw compara el disco y la vista viva, los maestros, el orden, los límites y el SHA-256 del proveedor ganador.
- Se registra la validación posterior y se confirma la transacción antes de convertir la reserva en recibo. Sólo entonces puede acreditarse la etapa. El recibo vincula generación, corrida, captura posterior, entradas, informe, respaldo y las tres transacciones. Para contrastar LOOT se proyectan en memoria únicamente las filas de esa publicación y de las salidas posteriores acreditadas. Se conserva la evidencia del sort. Una carpeta homónima, un cambio de prioridad o un nuevo sort invalidan la comprobación.
- MO2 rehace `archives.txt`, su lista de BSA, cuando relee los mods. Si LOOT no cambió el orden, la completa recién al activar. Hasta el envío no se admite ninguna diferencia. Después sólo vale igual que en el respaldo o con lo que MO2 deriva de la vista confirmada, que son los BSA a la vista de cada plugin activo y los que declara `Skyrim.ini`. Cualquier otro contenido sigue siendo ajeno. Los casos se cubren en `tests/test_wb315_archivos_de_mo2.py` con la lista que escribió MO2 2.5.2.
- Antes del envío a MO2 se deshace sólo un alta atribuible y se verifica la restauración. Después de un envío incierto se conserva la reserva y se bloquea el avance. `reconciliar` sólo puede completar un recibo de un commit comprobado, con el orden libre y la misma evidencia. Ni la preparación ni otro cálculo admiten el parche como entrada. La reapertura y la consulta idempotente exigen el original y su copia efectiva.
- La consulta de Synthesis comparte la resolución de perfil, grupos, rutas, bloqueo y control de etapa 6 con `execute_pipeline`. Informa la disponibilidad del ejecutable por separado. No lanza el motor ni habilita pasos posteriores. Los casos se cubren en `tests/test_wb315_activacion_*.py`.
- Las salidas de las etapas 7 a 9 no vencen un parche activo. `wb315_posteriores.py` acredita una salida si al quitar exactamente sus filas queda el perfil del recibo, si Wrye Bash leería los mismos recursos que antes y si ninguna lista nivelada nueva carga antes del parche. Los nombres salen de `OUTPUTS_MODS_POSTERIORES`, con una tabla cerrada de plugins por carpeta. El recibo no se reescribe. Una salida en Overwrite, con otro nombre, con un recurso ajeno o ya activa al construir conserva el rechazo. Se demuestra que es inocua, no quién la escribió. Al sumar `DynDOLOD.esm`, MO2 2.5.2 a veces pasa el primer plugin común al tercer lugar. Ese orden es una fuente del parche, así que se conserva el rechazo y el aviso dice qué plugin volver a su lugar. Los casos se cubren en `tests/test_wb315_posteriores.py`. En un [recorrido](https://github.com/FacundoSu1986/Sky-Claw/actions/runs/52870916526) con MO2 2.5.2 en el Windows de GitHub se reconocieron las tres salidas, también al reabrir, y se rechazaron seis cambios ajenos. El juego y las salidas eran de prueba. Falta repetirlo con un Skyrim real.

> Checkpoint experimental RC5, 2026-11-12: la rama aislada incorpora selección
> opt-in y binding de Stage6 al perfil sintético previamente preparado, usando el
> servicio compartido por GUI/supervisor/LLM. Los controles del checkout no
> equivalen a la campaña del candidato congelado. El build queda inactivo y el
> ritual pendiente; activación independiente y reconciliación siguen abiertas.
> No se promueve este camino a producción. Este ADR sigue **Propuesta** y
> ADR 0016 conserva el camino asistido vigente.

**Fecha:** 2026-11-07
**Estado:** Propuesta (spike + sonda UIA + falsación + pattern-only ejecutados el 2026-11-07,
**sin cablear a producción**). **Decisión vigente: mantener la etapa 6 asistida de ADR 0016.**
A **completo** (configurar patchers por UIA) no es viable: `TogglePattern` ausente,
`LegacyIAccessible` no-op y `CHECKED` no expuesto. A **estrecho** (config preaprobada una vez +
build automatizado por patrones) **sí funciona**: build de 78 374 B en 56,1 s sin clics de
mouse, con `Shift+F10` como única entrada sintética para abrir el menú contextual.
**Evidencia posterior, 2026-11-09:** B tiene un port de laboratorio sobre v315
con merger intacto y paridad contra el diálogo instrumentado en cinco fixtures
LVLI/LVLN/LVSP. Ver [continuación verificada](../validation/2026-11-07_etapa6_wb_sidecar/11-continuacion-verificada.md#port-estrecho-v315--continuación-del-2026-11-09)
y su evidencia JSON. No acredita launcher stock, WB bajo USVFS, transacción ni promoción.
En una prueba separada de VM aislada, el bridge real completó `health` con worker
de desarrollo y nieto bajo USVFS; pasaron cuatro casos negativos de alcance
documentado. La VM se operó por CLI y quedó apagada limpiamente. Esto no certifica
el worker PyInstaller onefile ni levanta F3/H-7; ver la sección
[health nativo](../validation/2026-11-07_etapa6_wb_sidecar/11-continuacion-verificada.md#health-y-negativos-nativos).
Tanto A como B siguen requiriendo un contrato y validador específicos en el
worker VFS: añadir un ID a la allowlist de TexGen/DynDOLOD no alcanza.
El motor de Wrye Bash se mantiene separado de Sky-Claw. **El ADR sigue Propuesta y
no cambia el contrato vigente de la etapa 6.**
**Contexto de origen:** fila «Etapa 6 (Wrye Bash) sin build headless» de
[`docs/pending_ooda_status.md`](../pending_ooda_status.md); smoke de la etapa 6 en rig
Windows ([`docs/operations/etapa6_smoke_rig.md`](../operations/etapa6_smoke_rig.md), PR #878);
hallazgos H-1/H-3/H-4 de ese smoke (issues #879, #880 y la nota F3 sobre el bridge); y los
issues upstream [`wrye-bash/wrye-bash#600`](https://github.com/wrye-bash/wrye-bash/issues/600)
(«Headless mode») y [`#750`](https://github.com/wrye-bash/wrye-bash/issues/750) («Headless
Bashed Patch builds»). El informe del spike (`final-report.md`, 2026-11-07) quedó en la rama local
`research/etapa6-headless-wb` y **no está versionado en este repo**: lo que sigue lo resume, y no
se puede verificar desde acá. La evidencia versionada es la del trabajo posterior con el sidecar:
[`docs/validation/2026-11-07_etapa6_wb_sidecar/`](../validation/2026-11-07_etapa6_wb_sidecar/).
**Relacionados:** [ADR 0001](0001-leveled-lists.md) (niveled lists delegadas a Wrye Bash;
criterios de reversión que este ADR **no** satisface),
[ADR 0016](0016-etapa-6-wrye-bash-asistida.md) (etapa asistida de dos fases),
[ADR 0007](0007-mo2-broker-usvfs.md) (broker MO2/USVFS) y
[ADR 0011](0011-dyndolod-external-work-root.md) (dueño de output externo, patrón de work root).

## 1. Contexto, verificado contra el árbol y el rig

1. **El build del Bashed Patch no existe en el CLI estable de Wrye Bash.** Verificado en
   `Mopy/bash/barg.py` de v315: `-b/--backup` es backup de settings (destino en `-f`),
   `-r/--restore`, `-o/--oblivionPath` y rutas hermanas, `-q/--quiet-quit`, `--no-uac`,
   `--genHtml`; **ningún** flag reconstruye el parche y no hay posicionales. Por eso ADR 0016
   lo modeló como etapa asistida y el PR C retiró el camino headless del dispatcher (#862).
2. **La lógica de negocio está separada de la UI, con una excepción.** El **motor** de merge
   (`Mopy/bash/patcher/patchers/`, `PatchFile`) es independiente de wx; pero el **prototipo CLI
   sí importa basher**: `patch_cli.py:66-67` (`basher.constants`, `basher.gui_patchers`) y
   `patch_cli.py:114` (`basher.patcher_dialog.all_gui_patchers`). Por eso #750 apunta a extraer
   `config_patchers.py`: «headless» no es sólo boot, también es sacar la config de la GUI.
3. **Upstream ya prototipa ese modo.** Issue #600 (headless mode, desde 2021) y #750 (headless
   Bashed Patch, 2026) documentan el plan y los bloqueos de boot; según el árbol de `nightly`
   en GitHub (consulta externa, **no verificable desde el clon del spike**) existe
   `config_patchers.py` (parte de #750). Hay un commit de un colaborador,
   `e9439a34` («Add command line Bashed Patch build», 2026-06-22, **no mergeado**), con
   `Mopy/bash/patcher/patch_cli.py` y `Mopy/bash/patcher/patch_builder.py` (este último ya
   existía upstream), flags `--build-bashed-patch`, `--bashed-patch-name`,
   `--force-default-bashed-patch-config`, `--skip-bashed-patch-readme`,
   `--delete-unneeded-bashed-patch-parts`, y códigos de salida 1 (inesperado), 2
   (BoltError/OSError), 3 (configuración) y 4 (permisos). El prototipo todavía **importa wx
   para inicializar locale**; el objetivo final de #600 es no importar GUI en absoluto.
4. **El build tiene que correr inyectado por MO2/USVFS.** Si corre fuera de la vista virtual
   del perfil, Wrye Bash lee el `Data` físico y no ve los mods; lo mismo aplica a cualquier
   automatización, no sólo a la GUI. El único camino de lanzamiento bajo overlay que el repo
   tiene hoy es el broker/bridge de MO2 (ADR 0007), y **el bridge actual no acepta argv libre**
   (ver ítem 9). Además, el smoke F3 midió que MO2 lanzado por el harness (no interactivo)
   deniega la ejecución de binarios con `ERROR_ACCESS_DENIED (0x5)`; en aquel rig se
   necesitó abrir MO2 desde el Explorador. El health posterior de la VM usó `vmrun
   -interactive` dentro de la sesión descartable ya iniciada: es otro entorno y un
   worker de desarrollo, no una liberación del HOLD del rig.
5. **La activación del plugin en el perfil sigue siendo humana.** En el smoke, el artefacto
   quedó en `overwrite/` y `Bashed Patch, 0.esp` se activó a mano desde MO2. Cualquier modo
   desatendido necesita resolver esa mutación (API del perfil/refresh o contrato con el
   broker), que hoy no existe.
6. **Licencia.** El código propio de Sky-Claw se declara [GPL-3.0-or-later](../../README.md).
   El ejecutable combinado se declara [GPL-3.0-only](../../THIRD_PARTY_NOTICES.md).
   Wrye Bash declara GPL-3.0-or-later. El motor y su adaptador permanecen en el
   checkout de Wrye Bash, separados del paquete de Sky-Claw.
   La distribución concreta debe identificar componentes, fuentes correspondientes,
   licencias y atribuciones. Una frontera CLI o de procesos no demuestra por sí sola
   la compatibilidad de cualquier empaquetado; la distinción entre agregación y programa
   combinado depende también de la relación entre componentes
   ([FAQ de GNU](https://www.gnu.org/licenses/gpl-faq.en.html#MereAggregation)). Este spike
   local no aprobó ni publicó una distribución conjunta.
7. **El artefacto tiene una huella y un veredicto.** `verificar` de la etapa asistida mide
   existencia, regularidad, no-enlace, no-vacío, frescura y contexto (`wrye_bash_asistida.py`,
   `huella_de_artefacto`) y el testigo durable entre sesiones (#864/#870). El contrato headless
   **reusa esa huella** y agrega su propio chequeo de frescura y TES4, pero `success` del build
   **no reemplaza** a `verificar_etapa_asistida`: el wiring debe pasar por él antes de publicar
   la etapa como completa.
8. **El spike del 2026-11-07 midió el prototipo** (`final-report.md`, no
   versionado en este repo; informe externo con el detalle en `C:\SkyClaw_Spike_Sandbox\spike-headless-wb\INFORME.md`).
   Resumen: (a) **no arranca** out-of-the-box: `patch_cli` importa `bosh` antes de
   `detect_game`, y `bosh` desreferencia `bush.game` en el cuerpo de `ModInfo`
   (`AttributeError: 'NoneType' object has no attribute 'espm_extensions'`); (b) **su camino
   de error de boot cuelga**: el `except` externo de `bash.py:main` llama a `_show_boot_popup`,
   que entra en `MainLoop()` sin exit code (`bash.py:501-510`; el PID/ventana observados son
   del informe externo, no quedaron persistidos); (c) con un parche de orden de imports,
   **cuatro corridas con exit 0 capturado** (run4/5/6/8) y una (run7) terminada sin código
   capturado, en 12–30 s, **sin ventanas**: el argumento fuerte es de código
   (`bash.py:469-470` despacha el modo headless y `bash.py:541` hace `sys.exit(exit_code)`
   antes de `_main`, `bash.py:543`); el polling de 186 muestras/0 ventanas del informe externo
   **no dejó artefacto persistido**; (d) el sobre TES4 es idéntico al build por GUI, pero con
   defaults **el contenido no es equivalente** (67 registros con 5 masters vs 0 con 1 master)
   porque autohabilita Tweak Assorted/Settings/Timescale/Contents Checker; la config usada se
   persiste en `Table.dat` (`patch_builder.py:192`) y el CLI la relee (`patch_cli.py:174`);
   **el seed con el `Table.dat` real del GUI 315 se probó** y funciona mecánicamente (sólo
   Leveled Lists), pero el artefacto headless (fuente dev) dio LVLN/LVLI (1 827 B) donde el GUI
   315 dio un parche vacío (230 B): **la paridad no está demostrada** y el confusor principal
   es la versión de WB, no sólo la config; `--force-default-bashed-patch-config` sobrescribe la
   config guardada con defaults; (e) **reescribe `plugins.txt`** (borra la cabecera de MO2 y
   desactiva el Bashed Patch) y **nunca lo reactiva** (`bPromptActivateBashedPatch` sólo se
   consume en la GUI); (f) preserva el **`mtime`** entre rebuilds y no es byte-reproducible
   (timestamp del `SNAM` y un diferencial de 79 B en `CELL` sin mecanismo identificado) ⇒ la
   frescura va por sha256; (g) un `-o` inválido **no falla**: cae a `bash.ini`/registro y
   construye ahí (exit 0); (h) la evidencia tiene límites declarados: snapshot final ausente,
   exit codes/polling no persistidos, snapshots sin el juego real y corrida sin MO2/overlay.
9. **El bridge no tiene a Wrye Bash registrado, pero ya sabe lanzar tools GUI allowlisted.**
   El contrato (`sky_claw/local/mo2/plugin_bundle/skyclaw_bridge/runtime.py`) acepta sólo
   `launch_worker` con worker fijo y campos validados; **no es una puerta de ejecutables
   arbitrarios**, y eso es deliberado. Pero `vfs_worker._session_tool_handler` +
   `VFS_TOOL_EXECUTABLE_NAMES` ya lanzan **TexGen/DynDOLOD** con `executable`/`argv`/`cwd`
   validados bajo USVFS, con eventos y exit code. Agregar Wrye Bash es sumar un `tool_id`, su
   familia de ejecutable, un handler de sesión y un cliente runner (patrón
   `brokered_dyndolod.py`), no abrir argv arbitrario. Siguen pendientes MO2 abierto por el
   operador (`ERROR_ACCESS_DENIED`, F3), validar el bridge USVFS (smoke §9) y pasar `-l`/`-p`.
10. **El `Documents` real es OneDrive y el smoke dejó residuo.** `GetFolderPath('MyDocuments')`
    devuelve `C:\Users\<operador>\OneDrive\Documentos`; ahí el smoke E1 de las 10:23 dejó tres `.bak`
    de 0 B de settings de Wrye Bash, mientras los `.dat` reales quedaron intactos. El spike de
    las 15:54+ **no escribió** en ese path (último mtime del árbol 14:37); el residuo del smoke
    se copió a evidencia y se removió, y las snapshots originales (que miraban la ruta legacy
    inexistente) se corrigen con un chequeo post-hoc del known-folder. Ver
    `final-report.md` §4 (no versionado en este repo).
11. **La sonda UIA del 2026-11-07 verificó accesibilidad, pero la falsación bloqueó A.** La
    ventana `Wrye Smash 315 (Standalone): Default` expone el listado de plugins
    (`ListItemControl "Bashed Patch, 0.esp"`), y con `SetFocus` + doble click + `Shift+F10` se
    abre el menú top-level `Contexto` (`#32768`) con `MenuItemControl "Rebuild Patch…"`. Al
    invocarlo, el diálogo expone `Build Patch`, `Select All`, `Deselect All`, `Cancel` y la
    `CheckListBox` con `Leveled Lists`, `Tweak Assorted`, etc. **Pero** `GetTogglePattern()`
    devuelve `None` y el `LegacyIAccessiblePattern.State` no expone `CHECKED`; no se puede
    configurar «Leveled Lists ONLY» de forma robusta. El build por `InvokePattern` no quedó
    demostrado. Ver §11.

## 2. La pregunta

¿Cómo puede Sky-Claw construir el Bashed Patch **sin intervención humana**, sin
reimplementar el merge de leveled lists y sin incorporar el motor de Wrye Bash a Sky-Claw?

## 3. Opciones evaluadas

| Opción | Qué implica | Esfuerzo | Riesgo principal | Licencia | Veredicto |
|---|---|---|---|---|---|
| **A. UIA sobre la GUI** | Reusar la arquitectura DynDOLOD desatendido: contrato por `(tool, exe_sha256)`, helper desechable, exactly-once, ledger, aprobación remota; manejar «Rebuild patch», marcar sólo Leveled Lists, Build patch, esperar y cerrar | Sonda: navegación OK; **pattern-only: build con config preaprobada OK (78 374 B, 56,1 s); config de patchers NO** | No hay `TogglePattern`/`CHECKED`; requiere config aprobada por humano y `Shift+F10` sintético (no hay patrón UIA para el menú) | Ninguna (WB sigue siendo ejecutable externo) | **Parcial: A estrecho candidato; A completo no** |
| **B. Build headless nativo** | Consumir el CLI prototipado por upstream (o un binario GPL-3 pinneado de una rama propia) lanzado **bajo MO2**; Sky-Claw sólo aporta contrato de argv, gate de artefacto y activación | 1–2 semanas del lado Sky-Claw **+ upstream** (imports/error de boot/`-o`/salida), paridad de versión y extensión del bridge | Timeline upstream; paridad dev vs 315 no demostrada (seed); bridge worker fijo | Ejecutable externo con fuentes y avisos propios si se distribuye | **Largo plazo**; no cablear |
| **C. Merger propio (clean-room)** | Reimplementar unión LVLI/LVLN/LVSP + Relev/Delev + Bash Tags + escritura TES4 + partes/ESL | 2–3 meses | Semántica y casos borde; ADR 0001 exige análisis por subrecord (T-17/T-19) y matriz de rig (T-25) que todavía no existen | Desarrollo independiente sujeto a revisión de procedencia | **Diferido**; sólo con objetivo de producto explícito |
| **D. Patcher propio de Synthesis** | C#/Mutagen invocado por la integración existente de etapa 7 | 3–6 semanas | Toolchain .NET, DAG cambia (SOP: Synthesis después de WB), GPL de Synthesis/Mutagen | GPL-3 como dependencia | Descartado frente a A/B |

## 4. Decisión

1. **No se implementa A completo ni B ahora.** La etapa 6 sigue siendo la **asistida de dos
   fases** de ADR 0016, ya operativa y validada en rig (E1–E7). No hay evidencia que justifique
   romper un contrato estable.
2. **A estrecho queda como candidato, no como implementación.** El pattern-only sin clics de
   mouse **sí completó un build** (78 374 B en 56,1 s) con la config que ya estaba guardada,
   usando `SelectionItemPattern.Select` + `Shift+F10` + `InvokePattern` (Rebuild y Build
   Patch). Pero **no se puede editar la config de patchers** (`TogglePattern` ausente,
   `LegacyIAccessible` no-op, `CHECKED` no expuesto), no se verificó que la config guardada sea
   “Leveled Lists ONLY” y el `Shift+F10` es una entrada sintética que no tiene patrón UIA.
   Cualquier implementación futura debe declarar esos límites y aprobar la config una vez con
   humano; no se escribe driver hasta decidir ese alcance.
3. **B queda en largo plazo.** Mientras upstream no cierre imports/error de boot/`-o`/salida, no
   haya paridad de versión (el seed no reprodujo el artefacto GUI 315) y el bridge no lance la
   herramienta bajo MO2, no se cablea. El contrato del spike (frescura, pin, TES4, timeout) se
   conserva como research reutilizable.
4. **C no se inicia** mientras sigan sin cumplirse los criterios de reversión de ADR 0001
   (análisis de conflictos por subrecord y matriz de rig contra un parche de referencia). Este
   ADR no los relaja: el smoke de 2026-11-07 aporta un artefacto de referencia, no la matriz.
5. **La superficie de la etapa 6 no cambia de contrato.** `generate_bashed_patch`
   (`preparar`/`verificar`), el testigo durable y la vigencia contextual siguen siendo los
   mismos; cualquier automatización futura tiene que pasar por `verificar_etapa_asistida`
   (activación, frescura, contexto) antes de publicar la etapa.
6. **A y B comparten los bloqueantes de cableado** (lanzar WB bajo MO2/USVFS, snapshot y
   restauración de `plugins.txt`, activación explícita del parche y enmienda formal a ADR 0016
   por el spawn); no se implementa ninguno hasta que se apruebe el alcance de A estrecho o B
   cierre upstream.

## 5. Diseño de la integración (contrato congelado, aún sin cablear)

Spike registrado en la rama `research/etapa6-headless-wb`
(`sky_claw/local/tools/wrye_bash_headless.py` + `tests/test_wrye_bash_headless_build.py`):

- **argv congelado** contra el prototipo (`e9439a34`), orden fijo, sin shell:
  `Wrye Bash.exe --build-bashed-patch --bashed-patch-name "<nombre>" -o "<game>"
  [--skip-bashed-patch-readme] [--force-default-bashed-patch-config]
  [--delete-unneeded-bashed-patch-parts]`, más `-l`/`-p` (directorios de usuario) y
  `--no-uac` opt-in. **Bajo MO2 `-l`/`-p` no son opcionales de rig**: sin ellos WB usa los
  directorios reales del usuario, y el `bash.ini` debe fijar `sBashModData`/`sInstallersData`/
  `sOblivionMods` dentro del perfil. El wiring tiene que pasarlos o declararlo precondición.
- **ejecutor inyectado** (`EjecutorWryeBash`), no `subprocess`: el módulo no es un lanzador.
  En producción el ejecutor será el broker/bridge de MO2, para que el proceso herede la USVFS
  del perfil (si no, el build lee el `Data` físico), **registrando Wrye Bash como tool GUI
  allowlisted** en el patrón que ya usan TexGen/DynDOLOD; no hace falta abrir argv arbitrario
  (§1, ítem 9). **El ejecutor DEBE imponer timeout y matar el árbol**: el camino de error de
  boot de Wrye Bash abre un `MessageBox` y cuelga sin exit code (`bash.py:501-510`); el
  `TimeoutError` del ejecutor (y el `VfsJobTimeoutError` del broker, por nombre) se traduce a
  `MotivoBuild.TIMEOUT` (anclado por test).
- **preflight del `game_path`** (ruta **absoluta**, `<game>/SkyrimSELauncher.exe` presente y
  sin `SkyrimVR.exe`): el spike midió que un `-o` inválido **no falla** en Wrye Bash, cae a
  `bash.ini`/registro y construye en otro lado (H-2). El preflight convierte ese silencio en un
  `ValueError` de Sky-Claw antes de invocar (anclado por test). Límite: **no replica** todos los
  `game_detect_excludes` por variante (Epic/GOG/Store); al cablear, pasar el conjunto completo
  de marcadores de la variante detectada o usar un modo estricto upstream.
- **gate de artefacto con frescura y TES4**: se toma la huella del artefacto **antes** de
  invocar; exit 0 + artefacto regular/no vacío/no enlace **y** sha distinto del previo (o
  ausencia previa), y el contenido se valida con `read_plugin_header` (TES4 + masters). Un
  artefacto preexistente idéntico es `SIN_CAMBIO`; no-TES4/sin masters es
  `CONTENIDO_NO_ES_PLUGIN`. `exit 0` sin artefacto es `ARTEFACTO_AUSENTE`.
- **pin del binario**: el contrato acepta un `sha256_del_ejecutable` opcional y lo verifica
  antes de invocar; un binario ausente o distinto es `CONTRATO_INCOMPATIBLE`, no un fallo de
  build. Un release stock sin los flags también se detecta por el stderr de `argparse`.
- **vocabulario de motivos** propio para el build, con el subconjunto `ARTEFACTO_*` anclado
  por igualdad contra `MotivoAsistido` (un artefacto inválido no puede declarar éxito) y
  `SIN_CAMBIO` compartido.
- **resultado** con el contrato de tools (`success`, `message` canónico) + campos
  estructurados (`motivo`, `returncode`, `argumentos`, `artefacto`, `sha256`, `bytes`,
  `alcance`, `stdout`, `stderr`). `stdout`/`stderr` se **acotan** (64 KiB) y el `message` nunca
  los refleja: el saneo de contenido de terceros es del borde que lo expone al LLM.
  `alcance="build"` declara que no es el veredicto de la etapa.
- **ruta del artefacto inyectada** por el caller (en producción, la capa del overlay en
  `overwrite/` o el mod de salida): el módulo no la deriva del `game_path`, porque bajo MO2 el
  `Data` físico no es donde aterriza el parche; la ruta tiene que ser absoluta, `.esp` y
  coincidir con `nombre_del_parche`.
- **frescura por sha256/contenido, nunca por `mtime`**: el spike midió que el prototipo
  preserva el `mtime` entre rebuilds con contenidos distintos; el veredicto de la etapa
  asistida ya usa sha256 + parseo (`huella_de_artefacto`).
- **snapshot/restauración de `plugins.txt` y activación explícita del parche**: Wrye Bash
  reescribe `plugins.txt` (borra la cabecera de MO2 y desactiva el Bashed Patch) y su CLI
  nunca lo reactiva. El cableado debe snapshotear/restaurar el perfil alrededor del build y
  activar el plugin por el camino de mutación que corresponda (lock + journal/rollback o
  aprobación), igual que cualquier otra mutación de perfil.
- **configuración de patchers aprobada, no defaults**: sin config guardada, el prototipo
  autohabilita patchers que el SOP prohíbe (Tweak Assorted/Settings/Timescale/Contents
  Checker). El seed por `Table.dat` de un build GUI previo **se probó**: el CLI lo lee y corre
  sólo Leveled Lists, pero **no reproduce el artefacto de la GUI** (1 827 B LVLN/LVLI vs 230 B
  vacío) por el confusor de versión WB dev vs 315 y porque la normalización headless no
  preserva las fuentes elegidas. Caminos a validar: backport del CLI a la **misma versión** que
  la GUI y corregir la normalización de config, o flag upstream de configuración. `--force-default`
  queda explicitamente prohibido en producción (el contrato lo exige con
  `permitir_config_por_defecto`).
- **A (UIA) es el camino de corto/medio plazo**: driver con contrato por `(WB, sha256_del_exe)`,
  helper desechable por acción con deadline y revalidación (patrón DynDOLOD), ledger
  exactly-once, aprobación remota de la config (sólo Leveled Lists + fuentes), launch de WB
  bajo MO2 con el `-l` del perfil y `Shift+F10`/menú contextual como secuencia medida. **No**
  hay input sintético a ciegas: se re-evalúa la pantalla antes de Invoke/Click y un resultado
  ambiguo no se reintenta. El éxito lo sigue decidiendo `verificar_etapa_asistida` sobre el
  artefacto y la activación.
- **no parsear stdout para el veredicto**: el spike midió salida de texto libre, con mojibake
  y avisos de locale; el veredicto sale de exit code + artefacto + sha256 + `read_plugin_header`.

## 6. Lo que este ADR NO hace (alcance declarado)

- **No** cablea el build a `WryeBashPipelineService`, al dispatcher, a la GUI ni al agente
  LLM; no hay modo desatendido expuesto todavía.
- **No** resuelve la activación del plugin en el perfil ni el refresh del load order de MO2.
  Es un follow-up con su propio PR y debe cumplir el invariante de mutación de perfil
  (lock cross-process + journal/rollback o aprobación, según el camino de escritura).
- **No** declara paridad de contenido con la GUI: el seed con el `Table.dat` GUI se probó y el
  headless produjo LVLN/LVLI donde el GUI 315 produjo un parche vacío (confusor de versión);
  la paridad con la *misma* versión/config es lo que falta y bloquea la aceptación.
- **No** valida el overlay bajo MO2: el spike corrió contra el `Data` físico del sandbox; el
  build inyectado por el broker y la matriz de artefactos bajo overlay quedan pendientes.
- **No enmienda todavía la propiedad «Sky-Claw no spawnea nada» de ADR 0016.** El modo B
  necesita spawnear Wrye Bash bajo el bridge; la enmienda (lock, journal/rollback, HITL y
  activación) va en el ADR de cableado, no acá. Mientras siga vigente 0016, la etapa 6
  operativa es la asistida.
- **No** toca la decisión de retiro de HITL del dispatcher (#865) ni el contrato de
  `generate_bashed_patch`.
- **No** cierra el conocido residuo del smoke en el `Documents` real: lo detectó la revisión
  post-hoc, el spike no escribió ahí y el residuo (3 `.bak` de 0 B) se preservó/removió; la
  corrección de `docs/operations/etapa6_smoke_rig.md` (que afirma limpieza) va en su propio
  cambio documental.

## 7. Consecuencias y riesgos (medidos en el spike del 2026-11-07)

- **Bloqueante de upstream.** El prototipo sin parchear **no arranca** (ordena mal los imports de
  `bosh`) y su camino de error de boot **cuelga** en un `MessageBox`/`MainLoop` de wx sin exit
  code (el cuelgue se sostiene en `bash.py:501-510`; el PID/ventana observados son del informe
  externo, no quedaron persistidos). Mitigación: no aceptar B hasta que exista un binario con
  esos dos arreglos (PR upstream o fork GPL-3 pinneado); además el ejecutor impone timeout y
  kill-tree, de modo que un cuelgue se convierte en `TIMEOUT` accionable. El fix de orden de
  imports medido es mínimo (8 inserciones/4 borrados en `patch_cli.py`).
- **Riesgo de contenido (paridad).** Con defaults, el patch headless no es equivalente al de
  la GUI (67 registros/5 masters vs 0/1): autohabilita patchers que el SOP prohíbe. El seed con
  el `Table.dat` GUI **se probó**: restringe los patchers a Leveled Lists, pero el artefacto
  headless (dev) difiere del GUI (315): 1 827 B LVLN/LVLI vs 230 B vacío. El confusor principal
  es la **versión de Wrye Bash**, y además la normalización headless no preserva las fuentes
  elegidas (el `ListsMerger` guardado por el headless quedó vacío). Falta: backport del CLI a la
  versión del GUI + corregir la normalización, o un flag upstream de config. Sin paridad, B
  **no** puede reemplazar a la etapa asistida.
- **Riesgo de datos por `-o` inválido.** Wrye Bash no falla: cae a `bash.ini`/registro y
  construye ahí. Mitigado parcialmente en el contrato con el preflight del `game_path` (ruta
  absoluta + marcador + rechazo de `SkyrimVR.exe`); el preflight **no replica** todos los
  `game_detect_excludes` por variante (Epic/GOG/Store), así que conviene además un modo
  estricto upstream.
- **El bridge no tiene a Wrye Bash registrado (bloqueante de cableado).** El worker fijo ya
  lanza tools GUI allowlisted bajo USVFS (TexGen/DynDOLOD), pero WB no es uno de esos tool ids
  (§1, ítem 9). Registrarlo (tool id + familia de ejecutable + handler + cliente runner +
  mutation targets/attestation/tests) es trabajo previo al wiring, junto con validar el bridge
  USVFS (smoke §9, **no validado**) y asumir que MO2 está abierto (F3). Sin eso, «desatendido»
  no es alcanzable aunque el CLI headless o la UIA funcionen.
- **Overlay no verificado.** El spike corrió contra el `Data` físico del sandbox (sin MO2):
  prueba el motor, no la vista virtual. El build inyectado por el broker y la comparación bajo
  overlay siguen pendientes.
- **Mutación de perfil.** El CLI reescribe `plugins.txt` (borra cabecera MO2, desactiva el
  parche) y nunca lo reactiva: el wiring debe snapshotear/restaurar el perfil y activar el
  plugin explícitamente, con el invariante de mutación que corresponda.
- **Frescura y determinismo.** El `mtime` se preserva entre rebuilds y el resultado no es
  byte-reproducible (timestamp del `SNAM`; una diferencia de 79 B en un registro `CELL` entre el
  artefacto de run4 y el de 15 197 B, sin mecanismo identificado): comparar por contenido/sha256
  y parseo, nunca por bytes ni timestamp. El artefacto de run4/run7 no se conservó completo,
  así que la reproducibilidad byte a byte no tiene evidencia persistida.
- **Residuo del smoke en el `Documents` real.** El known-folder (`...\OneDrive\Documentos\...`)
  tenía 3 `.bak` de 0 B de WB creados por el smoke E1 (10:23); el spike (15:54+) no escribió
  ahí y el residuo se preservó en evidencia y se removió. `docs/operations/etapa6_smoke_rig.md`
  afirma que se limpió; esa corrección documental va en su propio cambio.
- **La decisión B-vs-A no está medida.** B acumula upstream sin mergear + extensión del bridge +
  paridad de versión + activación; A también necesita lanzar la GUI bajo MO2 (el bridge/lanzador
  no es gratis), pero no fork GPL ni CLI nuevo. Falta el spike de accesibilidad UIA para comparar
  time-to-value; este ADR no puede afirmar que B sea más barato hoy.
- **Salida no contractual.** stdout es texto libre con mojibake y avisos de locale; el
  veredicto no puede depender de parsearlo.
- **Timeline, coordinación y licencia.** El commit no está mergeado; #600/#750 siguen abiertos
  y el trabajo upstream de #750 (`config_patchers.py`) puede chocar con un PR nuestro: hay que
  coordinar antes de abrir uno, no duplicar. Plan B: fork GPL-3 pinneado **como herramienta
  externa**. Antes de distribuir un binario modificado se deben comprobar las
  fuentes correspondientes y los avisos del componente por separado. Costo de mantenimiento bajo una vez
  pinneado.
- **Alcance real de «desatendido».** No significa «sin MO2»: el operador abre MO2 (F3) y el
  bridge tiene que estar instalado/validado; la automatización es del paso de Wrye Bash y de la
  activación del parche, con aprobación remota de la config, no de la sesión de MO2.
- **La UIA (A) es viable pero no es gratis.** La sonda demuestra accesibilidad, no un driver:
  falta exactly-once con contrato por `(WB, sha256_del_exe)`, helper desechable, ledger y
  aprobación remota (patrón DynDOLOD), manejo de la ventana `wxPython: stdout/stderr`, scroll de
  patchers fuera de vista y verificación de checkboxes; el build real no se ejercitó. Además
  comparte con B el launch bajo MO2 con `-l` y la activación explícita. Su ventaja es no
  necesitar upstream/fork; su riesgo es fragilidad de la UI entre versiones, mitigable con el
  pin de binario y una GUI simulada en tests (como DynDOLOD).

## 8. Estado de implementación

- **Hecho (rama `research/etapa6-headless-wb`, sin cablear):** contrato argv/motivos/resultado,
  gate de artefacto **con frescura y validación TES4**, preflight del `game_path` (absoluto +
  marcador + rechazo de `SkyrimVR.exe`), pin opcional por sha256, detección de argparse de un
  stock, timeout del broker, tope de capturas, validación de timeout y cancelación, con
  ejecutor inyectado; tests que enumeran (no muestrean) argv literal, no-lanzador, layering
  `local → app`, fuente única del nombre, vocabulario compartido con `MotivoAsistido`, ausencia
  de escrituras propias, frescura/stale, TES4/no-plugin/sin-masters, pin y preflight del juego.
  ADR 0020 (Propuesta) + `final-report.md` del spike, que quedó en esa rama y no está en este repo
  (incluye el experimento de seed, el known-folder y la falsación UIA).
  Gates locales: **62 tests del contrato** + suites relacionadas en verde; `ruff check`/`format`
  limpios. La suite completa queda para CI (la rama no está pusheada) y no hay log persistido
  de los gates, sólo el resultado de la sesión.
- **Pendiente (bloquea la aceptación):**
  0. **A completo: no se implementa.** La config de patchers no es automatizable
     (`TogglePattern` ausente, `LegacyIAccessible` no-op, `CHECKED` no expuesto). **A estrecho es
     candidato**: el build con config preaprobada ya se demostró por patrones (78 374 B, 56,1 s),
     pero requiere decisión explícita de alcance, aceptar `Shift+F10` como excepción, aprobación
     humana de la config, contrato exactly-once y launch bajo MO2; no se escribe driver todavía.
  1. **Upstream/fork:** fix de orden de imports, camino de error headless (stderr + exit, sin
     popup), validación estricta de `-o`, salida estructurada/exit codes documentados y
     **paridad de versión**: el seed GUI no reproduce el artefacto porque el CLI corre sobre dev
     y el GUI del smoke es el release 315. Coordinar con #750 antes de un PR.
  2. **Bridge:** registrar Wrye Bash como tool GUI allowlisted en el worker VFS (tool id,
     familia de ejecutable, handler, cliente runner, mutation targets/attestation/tests), no
     abrir argv arbitrario; validar el bridge USVFS y documentar la precondición «MO2 abierto»
     (F3). Sirve a A y B.
  3. **Sky-Claw:** cableado al servicio (lock/journal/rollback), snapshot y restauración de
     `plugins.txt`, activación explícita del Bashed Patch y aprobación remota de la config;
     el wrapper debe pasar `-l`/`-p` y un `bash.ini` del perfil, y verificar la config
     (`ListsMerger`) antes de confiar en el seed.
  4. **Rig bajo MO2:** corrida con overlay real y comparación semántica contra el build por GUI
     con la *misma* versión y config (matriz con plugins que ejerciten leveled lists; hoy el
     perfil sandbox no tiene ninguno y el parche de referencia es mínimo).
  5. **Paridad y determinismo (B):** explicar la diferencia de 79 B en `CELL` y el timestamp
     del `SNAM`; decidir si el contrato tolera diferencias de timestamp.
  6. **Evidencia:** completar la snapshot final, persistir exit codes y muestras del poller, y
     cubrir el known-folder y el juego real desde el inicio (hoy hay chequeo post-hoc).
  7. **Documentación:** corregir la afirmación de limpieza de
     `docs/operations/etapa6_smoke_rig.md` (residuo de 0 B en el `Documents` real).
  8. **Cross-model:** corregir D5/D7 (hecho), y decidir D2/D3/D4 (runbook, preflight compartido,
     enmienda a ADR 0016) antes de cualquier implementación futura.
- **Evidencia:** smoke de la etapa 6 (PR #878) para el artefacto de referencia y el
  comportamiento de MO2/USVFS; spike 2026-11-07 para el motor headless (rig, fuera del repo;
  sus límites están declarados en §7 del informe versionado).

## 9. Criterios de reversión

Este ADR se rechaza (y se retira el spike) si: el prototipo upstream no construye el parche
en un entorno controlado; el build bajo MO2 produce un artefacto semánticamente distinto al
build por GUI sin explicación; no se consigue un binario con los arreglos bloqueantes
(imports, error de boot, config de patchers) ni por upstream ni por fork pinneado; el bridge
no se puede extender para lanzar la herramienta bajo USVFS sin rehacer su contrato de
seguridad; o el costo de mantener el fork/pin supera el de una etapa 6 asistida. En cualquiera
de esos casos sigue vigente el ADR 0016 sin cambios y se evalúa la opción A (UIA) como puente.

## 10. Revisión adversarial del spike (2026-11-07, rondas 1–2 + sonda UIA)

La revisión siguió el ciclo de duda: se extrajo el artefacto + contrato (sin la conclusión) y
se pasó por verificación propia contra archivos y evidencia, más **dos revisores frescos
independientes** (contrato/código y evidencia/decisión) y una **sonda UIA** que cambió la
recomendación. La ronda 1 documentó R1–R13; la ronda 2 incorporó R14–R24. **Cross-model no
ejecutado**: se ofrece al usuario, no se invoca sin su OK. Hallazgos y disposición:

| # | Hallazgo | Clasificación | Disposición |
|---|---|---|---|
| R1 | La evidencia no persistida (polling de ventanas, exit codes por corrida, PID/ventana del cuelgue) se citaba como si estuviera en `evidence/`. | válido + accionable | Informe corregido: se citan como evidencia del informe externo o se reemplazan por el argumento de código (`bash.py:469-470`, `541-543`, `501-510`); ADR baja la precisión de esas cifras. |
| R2 | `post-all-runs-snapshot.json` figuraba en el anexo pero no existe; las snapshots no cubren el juego real. | válido + accionable | Informe corregido; se hizo una verificación independiente de las zonas reales (config y `plugins.txt` intactos, juego real sin artefactos) y se declara como cobertura parcial. |
| R3 | El informe decía `plugins.txt` 209→146 B; el estado final era 167 B (dos parches) y había `.bak` de 209 B. | válido + accionable | Informe corregido con ambos valores y el `.bak`. |
| R4 | Se presentaban `dataSize` 206 vs 351 y `numRecords` 78 vs 67 como "diferencias no explicadas". | válido + accionable | Corregido: `dataSize` es el tamaño del registro TES4 (crece con masters; primer GRUP en 24+351); 78 = 67 registros + 11 GRUPs del walk; no se presentan como defecto. |
| R5 | "No hay forma de inyectar config" era demasiado fuerte: la config usada se persiste en `Table.dat` (`patch_builder.py:192`, `patch_cli.py:174`) y un build GUI previo podría sembrarla; `--force-default` la sobrescribe. | válido + accionable | ADR §1.8.d/§5/§7 actualizados: **seed probado** con el `Table.dat` GUI real (corre sólo Leveled Lists), pero **no reproduce el artefacto GUI** (1 827 B LVLN/LVLI vs 230 B vacío) por la versión WB; `--force-default` exige `permitir_config_por_defecto` y queda prohibido en producción. |
| R6 | El plan asumía que el ejecutor productivo sería el bridge, pero el bridge sólo lanza su worker fijo (`launch_worker`, `fixed_prefix` + campos validados); no acepta argv/ejecutables libres. | válido + accionable | ADR §1, ítem 9; extensión del bridge como prerrequisito y precondición «MO2 abierto» (F3; bridge USVFS no validado, smoke §9). |
| R7 | El preflight aceptaba `game_path` relativo: Sky-Claw lo resolvería contra su cwd y Wrye Bash contra `Mopy`, validando una ruta y construyendo en otra. | válido + accionable | **Corregido por TDD**: test rojo → ruta absoluta (+ `SkyrimVR.exe` rechazado) → verde (59 tests). |
| R8 | El preflight no replica los `game_detect_excludes` de Wrye Bash por variante (Epic/GOG/Store): puede dar falso pase y dejar el fallback silencioso. | trade-off declarado | Se mantiene preflight mínimo por ser fail-closed para el caso común; queda follow-up: pasar el conjunto completo de marcadores de la variante detectada o exigir modo estricto upstream. |
| R9 | El informe versionado no cumplía los metadatos mínimos de documentación ni estaba indexado en `docs/validation/README.md`. | válido + accionable | Encabezado con audiencia/estado/fuente/SHA; entrada en el índice (mismo PR). |
| R10 | "5 corridas exit 0" sobrestimaba: run7 no tiene exit code capturado. | válido + accionable | Corregido a cuatro corridas con exit 0 capturado + run7 sin código. |
| R11 | Distribuir un fork modificado de Wrye Bash tiene obligaciones GPL-3 (fuente/avisos) y el PR mínimo puede chocar con el trabajo de #750 (`config_patchers.py`). | trade-off documentado | ADR §7: coordinar con upstream antes de un PR, no duplicar; mantener el motor separado y comprobar las fuentes y los avisos del binario modificado antes de distribuirlo. |
| R12 | `construir_argv` es público y puede usarse sin pasar por el builder (salteando preflight/timeout). | trade-off declarado | El módulo no está cableado; el wiring deberá usar `construir_parche_headless`. Se documenta como límite de la rama spike. |
| R13 | El test de "no es un lanzador" no detectaba `subprocess.run` vía alias ni `import sky_claw.app` en un `Import` simple. | ruido / bajo | Endurecido (`1d353540`/`8fb46e35`): detecta alias de subprocess y `import sky_claw.*`; el ancla de escrituras del módulo ahora enumera operaciones. |
| R14 | El known-folder real es OneDrive y el smoke dejó 3 `.bak` de 0 B; las snapshots miraban la ruta legacy y el informe decía «Documents no existe». | válido + accionable | Confirmado en el rig: residuo preservado en evidencia y removido; `.dat` intactos; el spike no escribió ahí (último mtime 14:37 < 15:54); informe/ADR corregidos; corregir la guía del smoke queda como cambio documental aparte. |
| R15 | El seed de config GUI no se había probado y la ADR lo trataba como hipótesis. | válido + accionable | Experimento hecho: el CLI relee el `Table.dat` GUI y corre sólo Leveled Lists, pero **no reproduce el artefacto GUI** (versión WB dev vs 315; normalización headless vacía las fuentes). ADR/informe actualizados; paridad pendiente. |
| R16 | El gate de artefacto no probaba frescura: artefacto preexistente ajeno daba `success=True` y el test de éxito preescribía el artefacto con un ejecutor que no escribía. | válido + accionable | **Corregido por TDD** (`8fb46e35`): huella previa + `SIN_CAMBIO`; validación TES4 (header+masters); el artefacto debe ser `.esp` y coincidir con el nombre. |
| R17 | Sin pin efectivo, un stock 315 se reportaba como fallo de build; el timeout del broker (`VfsJobTimeoutError`) caía en `EJECUTOR_FALLO`; `stdout` sin tope y `--force-default` permitido. | válido + accionable | **Corregido** (`8fb46e35`): sha256 opcional + `CONTRATO_INCOMPATIBLE`, argparse detectado, timeout por nombre, capturas 64 KiB, guard de `--force-default`, to_thread. |
| R18 | La ADR decía que `patcher/` no importa basher; el prototipo CLI sí (`patch_cli.py:66-67,114`). | válido + accionable | §1.2 corregido: el **motor** es UI-independiente, el prototipo CLI no; #750 va por `config_patchers.py`. |
| R19 | B spawnea Wrye Bash y contradice la propiedad «Sky-Claw no spawnea nada» de ADR 0016 sin enmienda; además `success` del build no es el veredicto de la etapa. | válido + accionable | §6 declara que la enmienda va en el ADR de cableado y que `verificar_etapa_asistida` sigue siendo la autoridad; no se mergea B como etapa desatendida hasta entonces. |
| R20 | La ADR trataba el seed como «bloqueante de upstream» sin probarlo y subestimaba el costo de B frente a A. | válido + accionable | §4/§7 actualizados: seed probado (mecánico, sin paridad), B acumula upstream+bridge+versión; próximo paso es spike de accesibilidad UIA para comparar time-to-value. |
| R21 | El `README`/metadatos del informe no cumplían del todo el estándar y algunas citas (L-4, §1.9, 586) eran imprecisas. | válido + accionable | Corregido: metadatos, índice, referencias «§1, ítem 9», smoke §9; números de tests actualizados a 59/393. |
| R22 | Faltaba evidencia de accesibilidad para decidir A vs B; la ADR trataba A como puente condicional sin medirla. | válido + accionable | **Sonda UIA**: el listado, el menú `Rebuild Patch…` y el diálogo (Build Patch, Leveled Lists, etc.) son accesibles en el WB 315 stock. La decisión cambia a **A recomendado de corto/medio plazo** y B a largo plazo; driver A queda como próximo PR. |
| R23 | El probe UIA, sin `-l`/`sLocalAppDataPath`, escribió el `plugins.txt` real del usuario. | válido + accionable | Efecto detectado y corregido: se preservó evidencia, se restauró desde el `.bak` (75 B, sha `967DB8C8…`, mtime 2026-11-02) y se aisló el `bash.ini` del sandbox con `sLocalAppDataPath`. Requisito para A: lanzar WB con el `-l` del perfil. |
| R24 | El costo/beneficio de A frente a B no estaba medido y B seguía estimado como "1–2 semanas" sin upstream+bridge+paridad. | válido + accionable | §3/§4/§7 actualizados: A sin upstream/fork pero con driver exactly-once/approval y launch bajo MO2; B con upstream + bridge + paridad. A pasa a recomendación; B a largo plazo. **Superada por R25/R26.** |
| R25 | La sonda UIA solo probó accesibilidad, no la interacción que A necesita: toggle/scroll de patchers y build real. | válido + accionable | Falsación ejecutada: `ScrollIntoView`/`Select` funcionan, pero **`GetTogglePattern()` devuelve `None`** y `LegacyState` (0x300006) no expone `CHECKED`. Configurar “Leveled Lists ONLY” de forma robusta por UIA queda bloqueado; no se implementa A. |
| R26 | El build por `InvokePattern` no se había probado; el revisor cross-model lo marcó como prerrequisito. | válido + parcial | Intento de build: `InvokePattern` existe y el diálogo se cerró (~10 s), pero el artefacto quedó idéntico (15 197 B, mismo sha/mtime), el probe se cerró antes de leer el resultado y quedó un proceso WB (matado). **No se puede afirmar build exitoso**; requiere probe corregido con `BashBugDump` y lectura posterior. |
| R27 | El probe sin `-l` escribió el `plugins.txt` real; la revisión cross-model lo marcó como contaminación destructiva. | válido + accionable | Confirmado y corregido: evidencia preservada, restaurado desde `.bak` (75 B, sha `967DB8C8…`, mtime 2026-11-02), `bash.ini` del sandbox aislado con `sLocalAppDataPath`; los probes posteriores usaron `-l`/`-p`. |
| R28 | Bugs reales de código: detección de `argparse` dependiente de inglés (D5) y bucle AST duplicado (D7). | válido + accionable | **Corregidos** (`62 tests`): `_parece_error_de_argumentos` reconoce `usage:` y variantes en español; se eliminó el bucle duplicado del test de escrituras. |

**Lo que esta ronda NO afirma:** no valida el build bajo MO2/overlay, no prueba la paridad de
contenido con la GUI, no valida la extensión del bridge y no convierte `success` del build en
veredicto de la etapa 6. Esos siguen siendo los pendientes de §8.

## 11. Reconciliación de la revisión cross-model (2026-11-07)

La revisión cross-model (independiente) pidió **frenar A** y probar la interacción antes de
implementar. Se hizo: `Tools\probe_toggle_wb.py` y `Tools\probe_build_wb.py` en el sandbox
(evidencia `evidence/uia-probe/toggle-probe.json` y `build-probe.json`).

**Resultado:** `ScrollItemPattern.ScrollIntoView` y `SelectionItemPattern.Select` funcionan;
**`GetTogglePattern()` devuelve `None`** en `Leveled Lists` y `Tweak Assorted`; el
`LegacyIAccessiblePattern.State` (0x300006) no incluye el bit `CHECKED`, y
`DoDefaultAction()`/`SetValue()` son **no-op**. Por eso **A completo** (editar patchers) no es
viable.

**Pattern-only sin clics de mouse:** se repitió el flujo con `SelectionItemPattern.Select` +
`Shift+F10` (única entrada sintética; no hay patrón UIA para abrir el menú contextual) +
`InvokePattern` sobre Rebuild y Build Patch. **El build sí completó**: artefacto de
**78 374 B** (sha `FA7702A8…`) en **56,1 s**, con `mtime` preservado. Evidencia:
`evidence/uia-probe/legacy-probe.json` y `build-pattern-probe.json`. **A estrecho es candidato**;
no verifica “Leveled Lists ONLY” y necesita config aprobada una vez por humano.

Disposición de los puntos de la revisión cross-model:

| # | Hallazgo cross-model | Disposición |
|---|---|---|
| D1 | No implementar A sin probar toggle/scroll/build. | **Aceptado y ejecutado**: falsación hecha (config no automatizable); pattern-only demostró que **A estrecho** sí completa un build. No se implementa A completo; A estrecho queda como candidato a decidir. |
| D2 | El smoke dejó residuos en OneDrive y `etapa6_smoke_rig.md` afirma limpieza. | Reporte corregido y residuo preservado/removido; **la corrección del runbook va en su propio cambio documental** (no se tocó acá para no chocar con PR #883). |
| D3 | Preflight de juego sólo en el módulo headless; A/B lo necesitan. | Aceptado como requisito: si se implementa A estrecho, `_validar_ruta_de_juego` debe moverse a un módulo compartido; no se implementa sin driver. |
| D4 | A también spawnea WB y contradice ADR 0016; la enmienda no puede posponerse al cableado de B. | §6 actualizado: **cualquier automatización** (A o B) requiere enmienda formal de ADR 0016 por el spawn y el invariante de perfil. |
| D5 | `_parece_error_de_argumentos` falla con locale español. | **Corregido** (`62 tests`): acepta `usage:` y variantes en español. |
| D6 | Tests 100% mock, sin proceso real. | Trade-off aceptado: este contrato **no es un lanzador**; el proceso real es del wiring/ejecutor (bridge) y se probará ahí. Se documenta como límite. |
| D7 | Bucle AST duplicado en test de escrituras. | **Corregido**; test limpio. |

**Decisión final de esta ronda:** mantener la etapa 6 asistida; **no implementar driver A**;
conservar el contrato headless como research. A **estrecho** (config preaprobada + build por
patrones) queda como candidato y requiere: aceptar `Shift+F10` como excepción documentada,
aprobación humana de la config, contrato por `(WB, sha256)`, exactly-once/ledger, launch bajo
MO2 con `-l` y activación. B cuando upstream cierre los bloqueantes.

**Límite de método (decisión del operador, 2026-11-07):** los primeros probes usaron clics por
coordenadas; eso **no es una base de producto** y quedó prohibido. El pattern-only posterior
(**sin clics de mouse**) demostró que el build estrecho funciona con `Shift+F10` + `InvokePattern`;
no se sigue experimentando con UIA hasta decidir el alcance de A estrecho.

## Continuación nativa — 2026-11-11

El port estrecho WB 315 y su paridad previa dieron paso a una demostración real
por el bridge MO2/USVFS: builds LL ONLY con worker de desarrollo y worker VFS
onefile, comparación semántica independiente y pruebas nativas de cancelación,
timeout, drift y cuarentena. No se usó GUI de WB, Computer Use ni UIA en esta fase.
La capacidad sigue opt-in de laboratorio, sin activación del parche ni wiring del
pipeline productivo. El paquete completo de producción no fue validado.

Evidencia y límites: [informe ejecutado](../validation/2026-11-07_etapa6_wb_sidecar/15-native-usvfs-report.md).
**Este ADR sigue Propuesta; ADR 0016 conserva el camino asistido de producción.**

## Candidato integral de laboratorio — 2026-11-11

El RC4 onedir completo superó en VM los 35 tests de procesos/Jobs, un caso extra
de cleanup, cinco builds USVFS con baselines GUI 315 y cuatro fallos con
rollback/cuarentena. El host verificó los ESP y el inventario exportado. Las
variantes onefile anteriores fallaron y no se consideran resueltas por este
resultado. El GO se limita al piloto sintético en VM; no habilita producción ni
activación automática del parche. Este ADR continúa **Propuesta** y ADR 0016
continúa vigente.

Detalle: [candidato y evidencia ejecutada](../validation/2026-11-07_etapa6_wb_sidecar/18-release-candidate-report.md).
