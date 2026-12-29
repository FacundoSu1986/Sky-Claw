# Contratos vigentes — detalle

> **Audiencia:** agentes de IA y humanos que supervisan cambios asistidos.
>
> **Estado:** norma vigente. Es el detalle de la sección «Contratos vigentes» de
> [`AGENTS.md`](../../AGENTS.md), que conserva por contrato la propiedad y su test ancla.
> Si difieren, manda `AGENTS.md`; si cualquiera de los dos contradice el código, mandan
> el código y sus tests (ver [fuentes de verdad](../documentation/source_of_truth.md)).
>
> **Origen:** texto trasladado sin cambios desde `AGENTS.md` (`origin/main` `7fe14d2`),
> salvo el enlace al ADR 0011, reescrito relativo a esta carpeta.

Leé el contrato del área antes de tocarla: los tests ancla fallan si se viola, pero
explican el *qué*, no el *por qué*.

**Resultado de tools.** Todo tool nuevo emite `success: bool` + `message: str` (canónico,
vacío en éxito) además de sus campos estructurados. `normalize_tool_result`
(`sky_claw/local/tools/tool_result.py`) es la única pieza que conoce las claves legacy
(`details`/`error`/`logs`/`stderr`/`errors`/`reason`); "error desconocido" solo puede
originarse en su fallback. Tests ancla: `tests/test_tool_result.py` (shapes legacy reales)
y `tests/test_tool_result_contract.py` (retorno de error por servicio). *Historia: cada
servicio reportaba errores bajo claves distintas y el summarizer adivinaba — parcheado dos
veces (#214, #216) antes del fix de raíz.*

**Aviso de historial.** *Una corrida exitosa nunca calla que el journal no la registró.* El commit que cierra una
corrida ya aplicada pasa por `commitear_o_avisar` (`sky_claw/local/tools/cierre_historial.py`): reintenta una vez y,
si vuelve a fallar, el servicio devuelve `success=True`, `message=""` y el texto bajo `aviso_historial`, que los
consumidores leen con `aviso_de_historial` (`tool_result.py`). La transacción queda `PENDING`: `sweep_stale_pending`
todavía puede marcarla como deshecha más adelante, y por eso el aviso lo dice. Lo que decide es **qué se confirma
primero**: si el disco va antes que la base, un fallo del journal ya no revierte nada y hay que avisar. DynDOLOD hace
las dos cosas: sus cierres con handoff (resume y supersede) confirman el disco primero y avisan; el cierre sin handoff
commitea primero, su fallo revierte la salida y sale como error. Pandora también avisa cuando deja la transacción
`PENDING` a propósito porque no pudo restaurar `Settings.json` (#1215). En lo que vuelve al agente el aviso no depende
del orden de las claves: si el JSON pasa `MAX_TOOL_RESULT_CHARS`, el router acorta los campos largos y deja enteros los
cortos (`sky_claw/app/agent/recorte_de_resultado.py`, ancla `tests/test_recorte_de_resultado_de_tool.py`). Y si un
texto parece una instrucción, el router bloquea ese texto y no el resultado, así que un éxito no llega como fallo (ancla
`tests/test_seguridad_dato_dudoso_no_tapa_el_resto.py`). Test ancla:
`tests/test_commit_de_historial.py`, que enumera por AST cada commit de `sky_claw/` por (función, método) y congela por
qué su fallo no queda callado.

**Capa del agente LLM**: política base lock-only, **sin middleware HITL
general** (decisión documentada en #217). Los handlers que reciben un
`HITLGuard` explícito, como `download_mod`, conservan su aprobación específica.
`run_loot_sort`, `run_pandora`, `run_bodyslide`, `generate_bashed_patch`, `generate_lods`, `toggle_mod`, `uninstall_mod` y `setup_tools` (activación en `modlist.txt` de `ngio`/`community_shaders`, SEC-08) piden
aprobación propia vía `crear_aprobador` (`aprobacion_corridas.py`); el conjunto está
congelado por igualdad en `tests/test_aprobacion_corridas_agente.py`.
`generate_bashed_patch` pregunta sólo cuando va a construir (`headless_experimental` +
`preparar`, ADR 0020): lo exige el punto único `ejecutar_fase_asistida`, para la GUI, el
supervisor y el agente, y sin canal falla cerrado (`tests/test_stage6_aprobacion_headless.py`).
`generate_lods` pregunta acá sólo en modo asistido, desde el gestor del trabajo; en desatendido la configuración exacta
la pide el pipeline (`dyndolod_desatendido`) (`tests/test_etapa9_pide_aprobacion.py`). «Modo local» las deja correr,
menos a `toggle_mod`, `uninstall_mod` y `setup_tools` (están en `HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE`),
sin preguntar solo en el turno del chat de la GUI que lo trae prendido (ContextVar de
`sky_claw/app/security/modo_local_del_pedido.py`); el único que lo arma es `/ws/ui`,
congelado por AST en `tests/test_modo_local_del_pedido.py`.

**Papelera de mods.** *Desinstalar nunca borra*: `uninstall_mod` escribe la ficha y mueve la
carpeta con un rename a `<padre de mods>/.skyclaw/papelera/<carpeta de mods>/` (`sky_claw/local/mo2/papelera.py`), y
`restore_mod` la devuelve con su estado y prioridad por perfil. Las dos toman `candado_de_mods`, el que LOOT
también toma mientras ordena (sin él fallan cerrado), y editan TODOS los perfiles, porque `mods/` es de la
instancia: por eso no reciben `profile`. Con Skyrim abierto se rechazan; con MO2 abierto se desinstala con aviso, pero no se restaura
(MO2 reescribiría el `modlist.txt`). Se mueve solo lo que se aprobó: `desinstalar_mod` recibe la inspección, no un
nombre, y la compara bajo el candado. La ficha dura hasta usarse en cada perfil: una restauración incompleta se termina
pidiéndola de nuevo. `papelera.py` no borra árboles y nada vacía la papelera solo. Ancla:
`tests/test_desinstalar_mod_papelera.py`.

**Persistencia de config.** Hay **dos** clases de config y no son
intercambiables: `Config` (`sky_claw/config.py`, TOML, estado en `_data`, la que
inyecta `AppContext` y a la que apunta `AppContext.config_path`) y `LocalConfig`
(dataclass, JSON, formato legacy). Escribí campos con `escribir_campo` y
persistí con `guardar_config`/`persistir_campo`
(`sky_claw/local/local_config.py`) — nunca con `load`/`save` crudos, que son
JSON-only. `Config.__getattr__` solo lee de `_data`, así que un
`local_cfg.campo = valor` crudo crea un atributo que funciona en la sesión y que
ningún `save` mira: se pierde al reiniciar, sin error. Anclas (todas en
`tests/test_local_config_persistencia.py`, por AST y por igualdad literal):
quién puede importar `load`/`save` crudos —hoy solo `app_context.py`, y solo
`load`, para la migración legacy—, cuántas asignaciones crudas sobre
`local_cfg` hay por módulo —hoy cero—, y la frontera exacta de lo que
serializa la sección de carrera GUI↔agente (ver debajo). *Historia: el mismo
defecto en las dos superficies del PR #442 (la GUI reescribía `config.toml`
con JSON de defaults y el agente escribía un atributo muerto sobre `Config`)
más cuatro hermanos en `app_context.py` que hacían que la autodetección
zero-config nunca persistiera; los tests pasaban porque los fixtures usaban
`LocalConfig` y un `.json` de conveniencia.*

Ambos `save` (TOML y JSON) escriben **atómicamente** (temporal + `os.replace`
en el mismo directorio que el destino): un fallo a mitad de la serialización
ya no puede truncar la config existente a 0 bytes. `persistir_campo_bloqueante`
(GUI) y `guardar_config_bloqueante` (agente) además serializan con un lock
compartido de proceso (`sky_claw/local/local_config.py`,
`_obtener_lock_de_escritura`) — usalos en vez de las variantes sync + `to_thread`
crudo desde cualquier código nuevo que persista sobre el mismo `config.toml`.
El lock evita que dos escrituras concurrentes intercalen sus `os.replace`
(archivo corrupto). Desde **F1**, el contenido tampoco se pierde:
`Config.save()` hace merge-on-save — relee el disco bajo un threading.Lock por
path y aplica solo las generaciones que cambiaron contra su baseline (snapshot
sincronizado al construir / tras cada save), así que un objeto `Config` de vida
larga ya no puede pisar un campo que otro camino escribió con lectura fresca.
Para valores mutables, la intención se expresa reasignando la clave completa
(`cfg._data[campo] = valor` / `escribir_campo`): mutar una lista o dict *in-place*
no avanza su generación y no se persiste. Los dos
locks no son redundantes: el threading.Lock por path dentro de `Config.save()`
es el coordinador del ARCHIVO — toda mutación del TOML pasa por ahí con
lectura fresca, sea `persistir_campo` o un `.save()` directo que se saltea el
lock asyncio — y el lock asyncio además serializa los ciclos de los wrappers
(ambos locks se anclan con el interleaving "GUI lee → agente escribe → GUI
reemplaza" en los tests de carrera). Los borrados
(secretos, secciones legacy) van DESPUÉS del merge para no resucitar. Anclas:
tests de la sección "Carrera GUI ↔ agente LLM" en
`tests/test_local_config_persistencia.py` (cierre paramétrico sobre campos que
SÍ vienen de `_load_defaults()` + ancla AST de serializadores TOML) y
`tests/test_config_secretos_sin_keyring.py`. Todo escritor nuevo de config
participa por construcción porque el merge vive en `Config.save()`, no en un
wrapper — si agregás un serializador que escriba el TOML por fuera, el ancla
AST se rompe a propósito: decidí si participa del merge o es una exención.

**Secretos en `Config.save()`.** Fail-closed en las **dos** direcciones: no baja
plaintext nuevo al TOML si el keyring falla, y tampoco borra el secreto que ya
estaba en el archivo cuando no lo pudo mover (perder la key es tan malo como
filtrarla, y no hay backup ni escritura atómica). Sin una escritura explícita,
el valor vivo del keyring prevalece sobre memoria o plaintext obsoletos; una
escritura rechazada queda pendiente para reintento. Ancla:
`tests/test_config_secretos_sin_keyring.py`.

**Perfil aislado (`SKYCLAW_ISOLATED=1`).** Un `HOME` aislado **no** aísla el keyring de Windows, el
registro ni las bibliotecas de Steam: son del usuario, no del perfil. Todo arnés, rig o script que
construya `AppContext`/`Config` fuera de producción activa la variable (el runbook del rig la exige,
regla 7). Con ella el keyring pasa a un backend que **falla** —nunca el nulo, con el que
`set_password` «funciona» sin guardar y `Config._load_from_keyring` borraría el secreto del TOML— y
`AutoDetector`/`EnvironmentScanner` dejan de descubrir la máquina real (Skyrim, MO2 y las herramientas
de las raíces comunes, Program Files y `PATH`), y el arranque de `AppContext` tampoco escanea LOOT ni
xEdit en rutas comunes (`_scan_tool_paths`, único llamador de `scan_common_paths`, anclado por AST);
las rutas y ejecutables que el perfil fija en su config
siguen valiendo, y `_migrate_legacy_json` conserva el JSON legado si algún secreto no se pudo guardar
(perder la key es tan malo como filtrarla). La propiedad del mecanismo: *el aislamiento solo protege si TODOS los
accesos participan*. Todo acceso al keyring pasa por el backend global (`sky_claw/aislamiento.py`
instala uno solo) y lo anclan los censos por AST de `tests/test_aislamiento_perfil.py`: los módulos
que importan `keyring` o `winreg` están congelados por igualdad, ninguno instancia un backend propio
y toda llamada sobrevive a un backend que falla. Un módulo nuevo que toque keyring o lea el registro
rompe el ancla hasta que se decide su receta. **Identidad de máquina:** el journal de BodySlide no se
abre sin una, y con el perfil aislado `MachineGuid` no se lee. El rig la declara con
`SKYCLAW_ISOLATED_MACHINE_ID` (`maquina_del_perfil_aislado`): letras, números, puntos o guiones, hasta
64. Queda con el prefijo `aislada:`, que ninguna identidad real lleva, así que un journal del rig nunca se
restaura en el uso normal ni al revés; sin el perfil aislado la variable se ignora. Anclas en
`tests/test_bodyslide_journal.py`. **Excepción abierta:** la lectura de solo lectura de
`HKCU\...\CurrentInstance` de `mo2_instance.py` (la identidad de la instancia de MO2 que el runtime
congelado compara) **no** se aísla: figura como «exento» en el censo y la decisión de aislarla sigue
abierta. Su otro uso sí se aísla: elegir entre varias instancias globales (`_instancia_activa_de_mo2`,
ancla `tests/test_mo2_instancia_activa.py`). **El hook del paquete no importa `keyring`**: solo fija
`PYTHON_KEYRING_BACKEND`, porque `import keyring` llama a `platform.system()` (en Windows lanza
`cmd.exe /c ver`) y el worker VFS importa el paquete antes de probar su Job (H-02); lo ancla
`test_importar_sky_claw_no_importa_keyring_ni_llama_a_platform_system`. Los descubridores de
herramientas se enumeran por el registro (`iter_external_tool_specs`), no por caso. Bajo aislamiento,
`FileSnapshotManager` tampoco snapshotea ni restaura dentro del `%LOCALAPPDATA%` REAL. Lo lee del perfil
de la cuenta (token) y de la Known Folder, nunca de variables que el arnés redirige, y exceptúa su `Temp`. Ancla:
`tests/test_aislamiento_localappdata.py` (incidente F0, auditoría D-01 §R7.5.14). *Historia: en R0 un `AppContext` con `HOME` aislado leyó
el token de Telegram del operador y ejecutó long-polling (más de 700 llamadas, todas 401).*

**Propiedad del `external_work_root` (P0 de [ADR 0011](../adr/0011-dyndolod-external-work-root.md)).**
`sky_claw/local/tools/dyndolod_workspace.py` contesta **una sola vez** las cuatro
preguntas del work root externo —admisión, binding, estado y coordinación— porque
repartirlas garantizaba el defecto de arriba: cada superficie que resolviera
"¿puedo usar este root?" por su cuenta contestaría distinto. Cuatro propiedades
del mecanismo, cada una con su receta:

- *la creación del binding es single-winner sólo si la primitiva es
  no-reemplazante*: `os.open` con `O_CREAT | O_EXCL`, nunca `os.replace` (que
  sustituiría el binding de un publicador concurrente). `os.replace` queda
  reservado a reescribir el binding PROPIO. Ancla: `test_single_winner_entre_dos_procesos_reales`
  (DOS PROCESOS reales — dos coroutines verían exclusión aunque la primitiva
  fuera un `threading.Lock`); quitarle el `O_EXCL` al código lo hace fallar.
- *el lock del ritual sólo excluye si TODOS los mutadores lo toman en la MISMA
  base*: la coordinación de etapa 9 vive en `SystemPaths.runtime_state_dir()`, no
  en `.skyclaw_backups/`, que es relativo al cwd. Anclas:
  `test_dos_procesos_con_cwd_distinto_no_entran_al_mismo_ritual` y
  `test_el_reconciliador_rutea_el_ritual_de_etapa9_a_la_base_durable` — el
  servicio y el recovery son hermanos y los dos se verifican.
- *un lock sólo excluye si está ABIERTO y si TODAS las leases de la corrida
  participan*. Las dos mitades de la misma clase, y las dos aparecieron acá: la
  coordinación abría su DB de forma perezosa y entregaba el manager crudo por una
  property SÍNCRONA, que no tiene dónde cumplir esa promesa — el recovery del
  arranque recibía un manager cerrado y su `LockError` abortaba el barrido
  ENTERO, invisible dentro de un boundary best-effort; y el servicio entraba al
  lock cross-process pero descartaba el objeto, así que el veto de rollback y los
  fences de provenance miraban sólo la otra lease. Recetas: el acceso al manager
  es `async` (`Stage9Coordination.manager_del_ritual`) y no hay accesor síncrono,
  así que no se puede sostener sin haberlo abierto; y el veto/los fences se
  verifican por AST contra un conjunto de leases congelado por igualdad literal.
  Anclas: `test_el_barrido_de_arranque_corre_con_una_coordinacion_recien_construida`
  (reproduce el `LockError` real),
  `test_la_coordinacion_no_expone_el_manager_por_una_property_sincrona` y
  `test_todas_las_leases_de_la_corrida_participan_del_veto_y_de_los_fences`.
- *P0 CAPABILITY != PR-2 ACTIVATION*: P0 configura, valida y coordina, pero el
  `-o:` productivo sigue siendo `<game>/Sky-Claw/DynDOLOD`. Anclas:
  `test_p0_no_cambia_el_output_productivo_del_runner` (sobre el argv REAL) y
  `test_ni_output_targets_ni_el_runner_conocen_el_workspace` (cierra la clase por
  import, no sólo el caso de hoy).

La máquina de estados A–H se **enumera** caso por caso con su disco montado
(`test_maquina_de_estados_enumerada`) y la tabla de veredictos se congela por
igualdad literal; el schema v1 del binding es cerrado (cualquier campo de más ⇒
caso E fail-closed) y el censo de constructores del servicio DynDOLOD exige que
todo sitio de producción pase la coordinación. *Historia: el contrato se decidió
en #570 y se implementó en P0; el test de dos procesos encontró la ventana entre
el `O_EXCL` y la escritura del contenido, que ningún test de una sola coroutine
podía ver.*
