# Configuración

> **Audiencia:** usuarios y operadores.
>
> **Estado:** Implementado.
>
> **Fuentes canónicas:** `sky_claw/config.py`,
> `sky_claw/app/core/path_resolver.py` y
> `local_scripts/scripts/first_run.py`.
>
> **Última verificación:** 2026-08-09 sobre `origin/main` `272d4953`.

## Archivo y precedencia

`Config` carga valores por este orden:

1. defaults del código;
2. `~/.sky_claw/config.toml`;
3. secretos recuperados del keyring del sistema.

El TOML admite claves planas y compatibilidad para las secciones `[telegram]`,
`[nexus]` y `[paths]`. Las claves planas explícitas prevalecen sobre el valor
extraído de esas secciones.

## Campos no secretos

| Grupo | Claves |
|---|---|
| Instalaciones | `mo2_root`, `skyrim_path`, `install_dir` |
| Herramientas | `loot_exe`, `xedit_exe`, `pandora_exe`, `bodyslide_exe`, `wrye_bash_exe` |
| LLM | `llm_provider`, `anthropic_model`, `deepseek_model`, `openai_model`, `ollama_model` (Ollama hoy no funciona: pendiente P6) |
| Telegram | `telegram_chat_id` |
| Estado | `first_run` |

**Dónde se escriben.** Las claves de herramientas (`loot_exe`, `xedit_exe`, `pandora_exe`,
`bodyslide_exe`, `wrye_bash_exe`) van en la **raíz** del TOML, antes de cualquier cabecera de
sección. De la sección `[paths]` solo se leen `mo2_path` y `skyrim_path`
(`sky_claw/config.py`); cualquier otra clave puesta ahí se descarta sin aviso y el escáner de la
GUI no recibe la ruta.

**Modelo del chat.** Con `{provider}_model` vacío, Sky-Claw usa el que recomienda para
ese proveedor: `claude-sonnet-5` (Anthropic), `deepseek-flash` (DeepSeek) o `gpt-6-sol`
(OpenAI). También lo usa si quedó guardado uno que recomendaba antes y que el proveedor
cerró o va a cerrar. Cualquier otro nombre que escribas se respeta.

`llm_model` es una clave legacy: se copia en memoria al campo del proveedor
activo cuando éste está vacío; el archivo no se reescribe por esa migración.
El asistente inicial la borra al guardar.

## Estado administrado

Estas claves las escribe Sky-Claw al terminar una instalación y no deben editarse a
mano. No son defaults del código: aparecen en el archivo recién cuando la operación que
las produce se completa.

| Clave | Significado |
|---|---|
| `ngio_mods` | Nombres de los mods MO2 instalados para el precache de grass |
| `community_shaders_mods` | Nombres de los mods MO2 instalados por la operación de [Community Shaders](community_shaders.md) |

Ambas existen porque esos componentes no tienen ejecutable propio: el escaneo no puede
deducir qué instaló Sky-Claw, así que se deja constancia del nombre exacto de cada
directorio bajo `mods/`.

Son **un registro, no un disparador**. Se leen al cargar la configuración y se migran
desde el formato legacy, pero ninguna ruta de producción las usa para activar mods. La
activación en `modlist.txt` la hace la propia operación de instalación, en el momento de
instalar y con los nombres que acaba de devolver el instalador, sobre el perfil de la
sesión (ver [Community Shaders](community_shaders.md) y la
[referencia de tools](../api/tools_ref.md)). Escribir estas claves a mano no activa
nada, y que falten no impide ni deshace una activación: si hace falta, el operador puede
habilitar los mods a mano en MO2.

## Secretos

`Config` usa el servicio `sky_claw` del keyring. Incluye claves LLM, Nexus,
búsqueda, Telegram y autenticación WebSocket. Si detecta un secreto en TOML,
intenta migrarlo al keyring y guardar el archivo sin el valor. Si el keyring
falla, no debe usarse un TOML como fallback de texto plano.

No publicar capturas, logs o ejemplos con tokens reales.

## Variables de rutas

`PathResolver` centraliza `SKYRIM_PATH`, `MO2_PATH`, `MO2_MODS_PATH`,
`MO2_PROFILE`, `XEDIT_PATH`, `LOOT_EXE`, `DYNDLOD_EXE`, `TEXGEN_EXE`,
`SYNTHESIS_EXE`, `WRYE_BASH_PATH`, `PANDORA_EXE` y `XEDIT_BRIDGE_ROOT`. La GUI
puede completar variables no secretas después de su escaneo.

### Auditoría nativa con el xEdit Bridge

Para usar todas las funciones, seguí la [guía de xEdit Bridge 2.0](xedit_bridge.md).
Apuntá la variable a la carpeta que contiene `config.json` y `codex-mcp.example.toml`.
Las dos acciones originales también funcionan con las instalaciones anteriores descritas a continuación.

`auditar_plugin_nativo` y `admitir_plugin_nativo` ([ADR 0018](../adr/0018-auditoria-nativa-xedit-bridge.md))
necesitan una instalación del xEdit Bridge 1.1.0 o posterior (hasta 2.x). Hay que
apuntar `XEDIT_BRIDGE_ROOT` a su carpeta `BridgeTrabajo`, por ejemplo
`...\tools\xedit-bridge-1.1.0\Laboratorio\BridgeTrabajo`. La carpeta tiene que
estar dentro del sandbox, pero `XEDIT_BRIDGE_ROOT` **declara su propia raíz**:
si la variable apunta a un directorio absoluto que existe, Sky-Claw lo suma al
sandbox **sin reemplazar** las demás raíces ni cambiar `install_dir`. Con eso el
bridge puede estar en cualquier unidad (p. ej. `G:\Tools\...`) sin tocar
`config.toml`, y las herramientas que Sky-Claw descarga se siguen instalando donde
dice `install_dir`. Una variable vacía, relativa, inexistente o que apunta a un
archivo no agrega nada y las herramientas responden «no configurado». Sin la
variable, también. El intérprete y el arranque salen del `codex-mcp.example.toml`
del propio bridge: no hay otra variable que configurar.

(`install_dir` de `config.toml` sigue ganando sobre `--install-dir`; ya no hace
falta usarlo para el bridge.) Configuración mínima para Telegram:
`config.toml` con `telegram_chat_id` (tu ID de usuario, no el del bot),
`llm_provider`, el token del bot en el llavero y `XEDIT_BRIDGE_ROOT` en el
entorno del proceso.

La admisión copia el plugin y sus masters del perfil MO2 activo al laboratorio
del bridge. Pide aprobación y no modifica MO2. Después, la auditoría devuelve el
veredicto nativo de SSEEdit; solo `aprobado: true` significa «sin errores».

Desde Telegram o `/api/chat`, la admisión corre en segundo plano: el agente
responde enseguida con un `trabajo_id`. El pedido de aprobación y el aviso de
fin **no** viajan por `/api/chat`: llegan por el canal HITL del operador, el bot
de Telegram con el chat del operador configurado. Sin ese canal, la admisión se
deniega y no se copia nada. Cuando llega el aviso de fin, conviene auditar.
Desde el agente, la auditoría admite un timeout de motor de hasta 80 s; desde la
GUI, de hasta 120 s.

Las flags de CLI son otra entrada de configuración. Consultar
[la referencia de CLI](../api/cli_ref.md).

## Perfil de MO2

El perfil sale de `--profile`, y si no está, de `MO2_PROFILE`; sin ninguno de los
dos, `Default`. Es **uno solo para toda la sesión**: lo usan las herramientas del
agente, los rituales de la GUI, LOOT, DynDOLOD, Pandora, Wrye Bash, Synthesis y la
evaluación de `fileDependency` de FOMOD. No se puede cambiar en caliente —ni desde
el chat, ni desde la GUI— y el agente no acepta un perfil como argumento de sus
herramientas: para trabajar en otro hay que reiniciar Sky-Claw.

Un nombre de perfil con separadores de ruta o metacaracteres aborta el arranque
antes de tocar el filesystem.

## Criterio de parada

No ejecutar un ritual si una ruta no existe, apunta a otra instancia, el
perfil activo no coincide o el keyring no puede entregar la credencial
necesaria.
