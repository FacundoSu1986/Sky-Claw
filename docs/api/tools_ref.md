# Referencia de tools

> **Audiencia:** desarrolladores y agentes que extienden o trazan tools.
>
> **Estado:** Implementado.
>
> **Fuentes canónicas:** `sky_claw/app/agent/tools/`,
> `sky_claw/app/orchestrator/tool_dispatcher.py`,
> `sky_claw/app/orchestrator/tool_strategies/` y
> `sky_claw/local/tools/tool_result.py`.
>
> **Última verificación:** 2026-08-10 sobre `origin/main` `60f7957` más este cambio.
>
> **Sincronización parcial:** 2026-09-04 sobre `main` `10354c2b` (#548); cubre
> únicamente la frontera read-only de `run_xedit_script`. No reverifica el resto de
> la referencia.

> **Sincronización parcial:** 2026-10-12 sobre `main` `da738b7` (#549); cubre
> únicamente el contrato de `summary` de `list_all_conflicts.pas`. No reverifica el
> resto de la referencia.

## Ruta LLM

`AsyncToolRegistry` registra descriptores con modelo Pydantic estricto, publica
JSON Schema y ejecuta handlers async. Su inventario incorporado verificado es:

`search_mod`, `install_mod`, `download_mod`, `search_nexus`,
`check_load_order`, `detect_conflicts`, `run_loot_sort`,
`run_xedit_script`, `preview_mod_installer`, `install_mod_from_archive`,
`resolve_fomod`, `analyze_esp_conflicts`, `run_pandora`, `run_bodyslide`,
`generate_bashed_patch`, `uninstall_mod`, `restore_mod`, `toggle_mod`, `launch_game`,
`close_game`, `setup_tools` y `diagnosticar_parallax_perfil` (NP-A0h: solo lectura; el LLM solo manda
`mod`, el perfil es el de la sesión y lo que sale del disco se sanea antes de llegar al modelo; es el
hermano de la tool homónima del dispatcher de la GUI). `diagnosticar_crash` también es de solo lectura: explica por qué se
cerró Skyrim, acepta un `crash_id` opcional y es hermana de la homónima del dispatcher
([ADR 0021](../adr/0021-lectura-de-crash-logs-del-juego.md) §2.13).

La allowlist de sesión filtra tanto la enumeración visible como la ejecución.

`run_xedit_script` es **read-only** (#548). El handler cableado vive en
`sky_claw/app/agent/tools/xedit_readonly_tool.py` y sólo acepta una allowlist de
scripts de diagnóstico bundleados: `dump_record_detail.pas`, `list_all_conflicts.pas`,
`list_grass_worldspaces.pas`, `list_zero_bound_grass.pas`, más el alias legacy
`list_conflicts.pas` que se canonicaliza a `list_all_conflicts.pas`. El schema
Pydantic (`XEditAnalysisParams.script_name`, tipo `XEditAgentScriptName`) y el runtime
comparten esa misma política (`XEDIT_AGENT_ALLOWED_SCRIPT_NAMES` en
`sky_claw/app/agent/tools/xedit_policy.py`): el schema anuncia exactamente lo que la
ejecución acepta, y un nombre desconocido falla cerrado tanto en la validación del
schema como en el handler. Antes de ejecutar se exige **pre-staging canónico** vía
`ensure_scripts_staged()`; un runner que no exponga ese método queda bloqueado
(fail-closed). Es pre-staging canónico, no atestación en el lanzamiento: el handler
ignora el resultado de `ensure_scripts_staged()` y ejecuta por nombre de archivo, por
lo que queda una ventana TOCTOU. Cada script se enruta a su parser/analyzer específico
(`XEditOutputParser`, `parse_dump_output`, `GrassAnalyzer`). Ancla:
`tests/test_xedit_agent_readonly_policy.py`. Esto **no** implica que todas las rutas
internas de xEdit sean read-only: los rituales del orquestador ejecutan xEdit mutante
por otra frontera (`XEditPipelineService`, con lock/journal/rollback), con contratos
distintos.

**Contrato de `summary` en `list_all_conflicts.pas` (#549).** La clave `summary` está
siempre presente y su tipo distingue las dos ramas de lectura. Con stdout de protocolo,
`summary` es el dict validado de `SUMMARY|...` (`total_conflicts` presente y consistente
con `conflicts`); un `SUMMARY` ausente o un conteo que no cierra es un error, no un éxito
con payload dudoso. Si un adapter heredado entrega un `XEditResult` ya preparseado y sin
stdout, no existió ningún resumen que describa esa corrida: `summary` es `None` —ausencia
explícita y estable— y nunca un `{}` que se lea como un resumen estructurado con cero
campos. El conteo no se deriva de `len(conflicts)` porque `total_conflicts` es la
afirmación de xEdit de que el script llegó a `Finalize`, no un recuento nuestro. Ningún
caller productivo cae en la rama legacy: el único `run_script` de producción
(`XEditRunner`) construye su resultado con `XEditOutputParser.parse`, que siempre conserva
`raw_stdout`. Anclas: `tests/test_xedit_agent_readonly_policy.py` (conducta en las dos
ramas) y `tests/test_xedit_summary_contract_invariant.py` (censo AST de todo lector de
`parse_summary_line`, congelado por igualdad literal).

Ninguna tool acepta un perfil de MO2 como argumento. El perfil queda fijo durante la
sesión (`--profile` / `MO2_PROFILE`, ver [configuración](../user/configuration.md)) y
lo inyecta `AsyncToolRegistry`, así que `check_load_order`, `detect_conflicts`,
`run_loot_sort`, `analyze_esp_conflicts`, `install_mod_from_archive`,
`toggle_mod` y `launch_game` operan todas sobre la misma vista. Un `profile` que el
modelo mande igual se ignora: esas tools ya no declaran ese campo en su schema. El
nombre se valida al construir el registry, que es el único punto por el que entra.
Ancla enumerativa: `tests/test_perfil_sesion_invariante.py`.

`toggle_mod` pide aprobación siempre (también con «Modo local») y dice qué mod y en qué perfil. No pregunta si no hay
nada que cambiar: un mod que ya está así (o que quedó así mientras esperaba la respuesta) responde `sin_cambios: true`, y uno que no está en el perfil responde
`success: false`. Ancla: `tests/test_toggle_mod_aprobacion.py`.

`uninstall_mod` y `restore_mod` no usan el perfil de la sesión: `mods/` es de la instancia, así que
editan todos los perfiles. `uninstall_mod` pide aprobación siempre (también con «Modo local»), se niega si
mientras esperaba la respuesta cambió algo de lo que mostró (la carpeta del mod, sus plugins o sus perfiles) y **no borra**: mueve el mod a
`<padre de mods>/.skyclaw/papelera/<carpeta de mods>/<fecha>-<id>/` y responde `status`
(`uninstalled` o `uninstalled_partial`, este con `success: false` y los `perfiles_sin_actualizar`),
`papelera`, `como_deshacer` y `avisos`. `restore_mod` devuelve el último mod desinstalado con ese nombre
(`restored` o `restored_partial`; si un perfil no se dejó escribir, pedirlo de nuevo completa lo que faltó) y
exige MO2 cerrado. Las dos se rechazan con Skyrim abierto. Ancla:
`tests/test_desinstalar_mod_papelera.py`.

`install_mod_from_archive`, `uninstall_mod`, `restore_mod`, `toggle_mod` y la activación de
`setup_tools` cambian los mods bajo un candado que LOOT también toma. Mientras LOOT ordena, o sin
gestor de candados, responden `success: false` con el motivo y no cambian nada; `setup_tools` deja
lo que ya instaló en disco, sin activar. Al revés, LOOT no arranca con una instalación a medio
copiar. Quien agregue otra forma de cambiar mods toma `candado_de_mods`
(`sky_claw/local/mo2/candado_de_mods.py`). Ancla: `tests/test_candado_de_mods.py`.

`setup_tools` acepta `loot`, `xedit`, `pandora`, `bodyslide`, `ngio` y
`community_shaders`. Su lista por defecto contiene los cinco primeros:
`community_shaders` queda fuera a propósito y sólo se despacha por nombre explícito,
porque sus prerrequisitos de host no los puede satisfacer Sky-Claw. Ver
[Community Shaders](../user/community_shaders.md).

`ngio` y `community_shaders` instalan mods de MO2 bajo `mods/`, no ejecutables, y
instalar no los activa: sin `+<Nombre>` en el `modlist.txt` del perfil el VFS no los
monta. Por eso `setup_tools` recibe el `mo2` y el perfil de la sesión (los mismos que
inyecta `AsyncToolRegistry`) y activa cada mod instalado con `add_mod_to_modlist`. Un
único helper (`_activar_en_modlist`) resuelve esa activación para las dos ramas. Cada
entrada devuelve `activados` y `activacion` (`ok`, `parcial`, `fallo`, `no_disponible`,
`denegada` o `vacio`); al salir de la activación `success` vale exactamente `activacion == "ok"` y
`message` sólo es vacío en éxito. Sin `mo2` o sin perfil la activación es `no_disponible`
y `success` es `false`: el mod quedó en disco pero no se afirma que esté activo.
`vacio` significa que el instalador no devolvió ningún componente (ni siquiera hay qué
activar): se reporta como fallo para que una lista vacía no se lea como «todo activado».
Hoy ningún instalador lo produce; existe como guard del helper y lo ejerce un test con
Community Shaders.

Esa activación pide aprobación siempre (también con «Modo local»), aparte de las de descarga y
aunque los mods ya estuvieran en disco (SEC-08). El pedido nombra sólo los mods que va a activar:
si ya están todos activos en el perfil no pregunta y responde `ok`. Sin aprobación (rechazo, 60 s
sin respuesta o sin canal) no toca el `modlist.txt` y responde `success: false`, `status: "denied"`
y `activacion: "denegada"`: lo instalado queda en disco y `activados` lista lo que ya estaba activo.
Si acaba de instalar algo guarda igual el registro en la configuración; si ya estaba todo instalado
no lo reescribe. `ngio` y `community_shaders` en la misma llamada son dos pedidos, y el router
suma tiempo por uno solo: conviene pedirlos por separado.
Ancla: `tests/test_seguridad_autorizacion_binding.py`.

El guardado de la configuración corre **después** y puede degradar el resultado, sin
tocar `activacion`:

| Activación | Guardado | `success` | `activacion` | `message` |
|---|---|---|---|---|
| `ok` | falla | `false` | `ok` (los mods sí quedaron activados) | sólo el aviso de persistencia |
| distinta de `ok` | falla | `false` | la de la activación | el motivo de la activación **más** el aviso de persistencia |

Por eso `success: false` con `activacion: "ok"` significa «activado, pero no se guardó el
registro». El aviso se suma al motivo de la activación en vez de reemplazarlo. La GUI
activa sólo Community Shaders (NGIO no tiene ritual de GUI).
Anclas: `tests/test_cs_activacion_modlist.py` (mismos escenarios para ambas tools, con un
`MO2Controller` real, y censo por AST de las ramas de `setup_tools` que instalan bajo
`mods/`) y `tests/test_mo2_modlist_priority.py` (censo de los mutadores del modlist).

`ensure_skse` **no** está en esta ruta: sólo se alcanza desde la GUI, porque escribe
ejecutables en el directorio del juego y la aprobación debe ser la del operador. El
recorte está congelado por igualdad literal en `tests/test_ritual_install.py`.

Una tool de `setup_tools` que quedó instalada en disco pero cuyo campo de configuración
no se pudo guardar se devuelve con `success: false` y un mensaje que lo dice, conservando
sus campos estructurados (`status`, `exe_path`, `mods`): la operación fue parcial, y
reportarla como éxito total esconde que lo que esa operación escribió no quedó aplicado.
El aviso no afirma que la clave falte en el archivo: los `save` son atómicos, así que un
fallo deja intacto lo que ya estaba y una tool ya registrada en una corrida previa lo
sigue estando.
Eso cubre los fallos de persistencia conocidos —disco, permisos, config ilegible o no
persistible—, que ya no se propagan como excepción. Uno desconocido sí se relanza tras
loggearse: disfrazarlo de fallo de disco afirmaría un estado que nadie verificó. El
conjunto de ramas que participan del aviso está congelado por AST en
`tests/test_setup_tools_persistencia.py`.

## Ruta de orquestación

`build_orchestration_dispatcher()` registra `ToolStrategy` y middleware. Los
nombres comprobados son:

`query_mod_metadata`, `scan_asset_conflicts`, `scan_asset_conflicts_json`,
`quick_auto_clean`, `execute_loot_sorting`, `generate_animations`,
`generate_lods`, `generate_bashed_patch`, `validate_plugin_limit`,
`resolve_conflict_with_patch`, `analyze_grass_prerequisites`,
`generate_grass_cache`, `preview_chain`, `execute_synthesis_pipeline` y
`diagnosticar_parallax_perfil` (NP-A0h, solo lectura, sin gate HITL: qué gana en el perfil de
MO2 para un mod del generador nativo de parallax, y si la salida tapa el parallax que otro mod
ya trae; el perfil es el de la sesión y el payload solo lleva `mod`). La GUI lo invoca desde el
botón de lupa de cada fila de la lista de mods
(NP-A0i, `run_diagnostico_parallax` en `ritual_runner.py`). `diagnosticar_crash` tampoco lleva gate: contesta por qué se
cerró Skyrim, desde la tarjeta del Panel (`run_diagnostico_crash`).

El dispatcher devuelve un dict. Una tool desconocida conserva
`{"status": "error", "reason": "ToolNotFound"}`. El middleware cubre HITL,
idempotencia, guardrail de loops, errores y forma del dict según la estrategia
configurada. `ProgressMiddleware` existe como capacidad separada; comprobar su
wiring antes de prometer eventos de progreso en una ruta concreta.

## Resultados

Los runners pueden emitir shapes legacy. `normalize_tool_result()` es la única
pieza que conoce `details`, `error`, `logs`, `stderr`, `errors` y `reason`, y
produce la vista común con `success` y `message`. El consumidor de producción
comprobado está en `gui/controllers/ritual_runner.py`. Ante un `success` booleano real
prevalece ése sobre `status`, así que una entrada con `status: "installed"` y
`success: false` —la instalación parcial de arriba— normaliza a fallo con su mensaje.

No aplicar el schema estricto de un resultado normalizado a un dict legacy
antes de normalizar: podría descartar el detalle de diagnóstico.

## Extensión

Seguir [creación de tools](../agents/tool_creation.md) y
[validación de schemas](../agents/schema_validation.md). Elegir una sola ruta
según el caller; no crear una tercera abstracción.
