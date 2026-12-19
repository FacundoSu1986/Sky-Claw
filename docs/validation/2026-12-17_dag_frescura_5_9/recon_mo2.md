# Reconocimiento MO2 real y verdad de terreno de etapas 6/7/8 — Etapa 2

- **Fecha:** 2026-12-17 (America/Montevideo), solo lectura.
- **Worktree de código:** `G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa2_dag\repo` — `git rev-parse HEAD` = `e88b186a9ead679db8ea72ef06ff7fc3a587a48e`; `git status --porcelain` vacío antes y después.
- **Método:** lectura directa de INIs/perfiles/overlays, `link_kind_or_raise` + `lstat().st_reparse_tag` + `fsutil reparsepoint query`, y ejecución **de solo lectura** de `stage_readiness.capturar_perfil` y `etapas_previas_lods.verificar_etapas_previas_de_lods` con el venv del worktree (`Python 3.11.9`), `SKYCLAW_ISOLATED=1`, `PYTHONDONTWRITEBYTECODE=1`. No se abrió GUI/MO2/Skyrim, no se lanzó DynDOLOD/TexGen/Synthesis/Wrye Bash/LOOT, no se escribió en configs, perfiles, estado, `etapa6_testigos.json` ni repo.
- **Artefactos de evidencia (temporales):**
  - `...\etapa2_dag\tmp\analyze_groundtruth.py` — script que produjo todo el JSON y ejecutó `capturar_perfil`/`verificar_etapas_previas_de_lods`.
  - `...\etapa2_dag\tmp\groundtruth.json` — salida completa (incluye listas de 85 mods habilitados, todas las cadenas de enlaces, etc.).
  - `...\etapa2_dag\tmp\groundtruth_summary.txt` — resumen legible.
  - `...\etapa2_dag\tmp\fsutil_reparse.txt` — salida de `fsutil reparsepoint query` + atributos.
  - `...\etapa2_dag\evidence\probe_readiness_output.json` — sonda previa (store vacío) que coincide en los tres casos canónicos.

> Convención de niveles de MO2 usada por Sky-Claw: `InstallRoot` = directorio de `ModOrganizer.exe`; `DataRoot` = `base_directory` del INI o el directorio del INI portable; `ModsDir` = `[Settings] mod_directory` o `DataRoot/mods`; `Overwrite` = `DataRoot/overwrite`.

---

## 0. Resumen ejecutivo (veredicto)

| Perfil | Instancia / data root | Etapa 6 (Wrye Bash) | Etapa 7 (Synthesis) | Etapa 8 (grass) |
|---|---|---|---|---|
| `NGIO_Descartable` | `G:\SkyClaw_R0_Rig_G\mo2` (portable; `selected_profile` `NGIO_Descartable`) | **MISSING** — `BASHED_PATCH_NO_HABILITADO` | **MISSING** — `SYNTHESIS_NO_HABILITADO` | **COMMITTED_FRESH** — 307 `.cgid` normales no vacíos en `overwrite\Grass` |
| `<perfil-real>` | `G:\Modding\MO2\SkyrimSE` (datos; `selected_profile` `<perfil-real>`) | **MISSING** — `BASHED_PATCH_NO_HABILITADO` (si `game` resuelve; si no, **STALE** con `RAIZ_FALTANTE_ETAPA6`) | **MISSING** — `SYNTHESIS_NO_HABILITADO` (si `SYNTHESIS_PIPELINE_SETTINGS` está fijado: **STALE** `SYNTHESIS_V2_NO_VERIFICABLE`) | **MISSING** — `GRASS_CACHE_NO_VISIBLE` |

**Dos condiciones de entorno cambian el resultado y no están fijadas por la config:**

1. El perfil activo de Sky-Claw **no** sale de `selected_profile` del INI: es `--profile` → `MO2_PROFILE` → `Default` (`path_resolver.resolver_perfil_activo`). Sin inyectarlo, el rig resuelve `profiles\Default` (inexistente → captura fallida → 6/7/8 **STALE** `CAPTURA_DE_PERFIL_FALLIDA`) y la instancia real resuelve `profiles\Default` (existe, pero es otro perfil).
2. La etapa 6 usa `game = resolver.get_skyrim_path()`, que lee **solo la variable de entorno `SKYRIM_PATH`** (`path_resolver.py:1163-1165`). La GUI la exporta desde el scanner (`app/gui/_bootloader.py:207-216`), pero un harness headless debe exportarla. Con la config de usuario `C:` tal cual, `skyrim_path` apunta a un clon inexistente y el INI global también: `game=None` → 6 **STALE**.

---

## 1. Instancias, perfiles y archivos candidatos

### 1.1 Configs leídas

`G:\SkyClaw_R0_Rig_G\home\.sky_claw\config.toml` (180 bytes, mtime 22/11/2026 16:28:47; rig usa `HOME=USERPROFILE=G:\SkyClaw_R0_Rig_G\home` y `SKYCLAW_ISOLATED=1`, ver `HANDOFF_recorrida_brokered_2.md` L38-40):

```toml
mo2_root = "G:\\SkyClaw_R0_Rig_G\\mo2"
skyrim_path = "G:\\SkyClaw_R0_Rig_G\\skyrim"
external_work_root = "G:\\SkyClaw_R0_Rig_G\\work\\ext_root"
dyndolod_backend = "standalone"
```

`C:\Users\<usuario>\.sky_claw\config.toml` (850 bytes, mtime 23/11/2026 08:30:04):

```toml
skyrim_path = "G:\\Modding\\FrozenClones\\clone-p7-01"   # NO existe
# ... sin mo2_root ...
[golden_master]
storage_root = "G:\\Modding\\FrozenRuntime"               # NO existe
mo2_instance_dir = "%LOCALAPPDATA%\\ModOrganizer\\Skyrim Special Edition"
clone_id = "clone-p7-01"
outgoing_manual_runtime_root = "G:\\Modding\\Skyrim_Runtime_1.6.1170"  # existe
managed_source_root = "G:\\SteamLibrary\\steamapps\\common\\Skyrim Special Edition" # existe
stock_source_root = "G:\\Modding\\GoldenMaster_Source_1.6.1170"        # existe
```

### 1.2 Instancias encontradas

| Ruta | Qué es | `ModOrganizer.exe` | INI relevante |
|---|---|---|---|
| `G:\SkyClaw_R0_Rig_G\mo2` | **instancia portable del rig** (`portable.txt`, 2 bytes) | **sí**, 5.028.352 bytes | `G:\SkyClaw_R0_Rig_G\mo2\ModOrganizer.ini` (5.227 bytes) |
| `G:\Modding\MO2\SkyrimSE` | **datos de la instancia real** (`mods`, `profiles`, `overwrite`, `downloads`), sin exe | **no** | `G:\Modding\MO2\SkyrimSE\modorganizer.ini` (16.015 bytes) |
| `%LOCALAPPDATA%\ModOrganizer\Skyrim Special Edition` | **instancia global de usuario** (solo INI/datos; sin `ModOrganizer.exe`) | **no** | `...\ModOrganizer.ini` (15.924 bytes, mtime 8/12/2026 15:23:37) |
| `G:\Modding\MO2\SandboxInstance` | copia/sandbox de datos con `Synthesis.esp`; no es el perfil real | no | sin INI propio |
| `C:\MO2Portable` | default de `AppContext`; solo `downloads/` | **no** | sin INI |
| `G:\Modding\SSEDIT\Laboratorio\MO2Prueba\Bin` | MO2 de laboratorio aparte (`selected_profile=AuditB`, `gamePath=...\MO2Prueba\Game`, `base_directory=...\MO2Prueba\State`) | sí | no es candidato |
| `G:\Modding\Skyrim_Runtime_1.6.1170` | juego real declarado por `G:\Modding\MO2\SkyrimSE\modorganizer.ini`; `SkyrimSE.exe` + `Data` presentes | — | — |
| `G:\SkyClaw_R0_Rig_G\skyrim` | juego del rig; `SkyrimSE.exe` + `Data` presentes | — | — |

Claves de los INIs (`Select-String`):

```text
# G:\SkyClaw_R0_Rig_G\mo2\ModOrganizer.ini
selected_profile=@ByteArray(NGIO_Descartable)
gamePath=@ByteArray(G:\\SkyClaw_R0_Rig_G\\skyrim)
# sin base_directory/mod_directory/overwrite => data root = dir del INI, mods = <data>/mods, overwrite = <data>/overwrite

# G:\Modding\MO2\SkyrimSE\modorganizer.ini
selected_profile=@ByteArray(<perfil-real>)
gamePath=@ByteArray(G:\\Modding\\Skyrim_Runtime_1.6.1170)
base_directory=G:/Modding/MO2/SkyrimSE
# download_directory => I:\Archivo_Frio_DiscoG\Modding_Caches\MO2_SkyrimSE_downloads (existe)

# %LOCALAPPDATA%\ModOrganizer\Skyrim Special Edition\ModOrganizer.ini
selected_profile=@ByteArray(<perfil-real>)
gamePath=@ByteArray(G:\\Modding\\FrozenClones\\clone-p7-01)   # NO existe
base_directory=G:/Modding/MO2/SkyrimSE
```

`G:\Modding\FrozenClones` no existe; `G:\Modding\FrozenRuntime` no existe; `G:\Modding\FrozenClones\clone-p7-01` no existe. `G:\Modding\SSEDIT`, `G:\SteamLibrary\...\Skyrim Special Edition`, `G:\Modding\GoldenMaster_Source_1.6.1170`, `G:\Modding\Skyrim_Stock_1.6.1170`, `C:\Users\<usuario>\Synthesis_Workspace` y `I:\Archivo_Frio_DiscoG\Modding_Caches\MO2_SkyrimSE_downloads` sí existen.

### 1.3 Perfiles candidatos — archivos

**A) Rig — `G:\SkyClaw_R0_Rig_G\mo2\profiles\NGIO_Descartable`** (perfil seleccionado en el INI portable)

| Archivo | Bytes | BOM | CRLF / LF-solo | UTF-8 estricto | Primeros bytes | mtime |
|---|---:|---|---|---|---|---|
| `plugins.txt` | 210 | no | 8 / 0 | OK | `23 20 54 68 69 73 20 66 69 6c 65 20` (`# This file…`) | 15/12/2026 16:03:21 |
| `loadorder.txt` | 281 | no | 13 / 0 | OK | ídem | 15/12/2026 16:03:21 |
| `modlist.txt` | 566 | no | 22 / 0 | OK | ídem | 15/12/2026 15:45:18 |

`plugins.txt` completo:

```text
# This file was automatically generated by Mod Organizer.
ccBGSSSE001-Fish.esm
ccBGSSSE025-AdvDSGS.esm
ccQDRSSE001-SurvivalMode.esl
ccBGSSSE037-Curios.esl
_ResourcePack.esl
FNIS.esp
*ModSoloOverlay.esp
```

- **Habilitados según `parse_load_order_bytes` (solo líneas con `*`)**: `ModSoloOverlay.esp` (1). Deshabilitados: los 6 restantes (incluye base/CC/FNIS; `Skyrim.esm`/`Update.esm`/DLC no aparecen porque son primarios).
- **Mods habilitados (`parsear_modlist_bytes`, prioridad creciente)**: `NGIO-Rig SKSE 2.2.6`, `NGIO-Rig Address Library v13`, `NGIO-Rig NGIO 1.0.17`, `PR_I_Overlay_Fixture` (4). El archivo los escribe MO2 en orden descendente; el parser los invierte.
- `loadorder.txt`: 12 entradas (`Skyrim.esm`…`ModSoloOverlay.esp`).
- `huella_base` = `a2f88da4d2601a5fef00b33bba5b01a5128d67ebee774851bad754f82df35d16`.
- Perfiles vecinos (no activos): `NGIO_Smoke`, `R0_Descartable`. **No existe `profiles\Default`.**
- Estado durable esperado con `HOME=G:\SkyClaw_R0_Rig_G\home`: `G:\SkyClaw_R0_Rig_G\home\.sky_claw\state\etapa6_testigos.json` → **NO existe** (verificado también con `Path.home()` forzado a `G:\SkyClaw_R0_Rig_G\home`: `runtime_state_dir = G:\SkyClaw_R0_Rig_G\home\.sky_claw\state`).

**B) Instancia real — `G:\Modding\MO2\SkyrimSE\profiles\<perfil-real>`** (perfil seleccionado en el INI portable y en el INI global de `C:`)

| Archivo | Bytes | BOM | CRLF / LF-solo | UTF-8 estricto | Primeros bytes | mtime |
|---|---:|---|---|---|---|---|
| `plugins.txt` | 1.351 | no | 48 / 0 | OK | `23 20 54 68 69 73 20 66 69 6c 65 20` | 14/12/2026 16:05:09 |
| `loadorder.txt` | 3.415 | no | 128 / 0 | OK | ídem | 14/12/2026 16:05:09 |
| `modlist.txt` | 3.019 | no | 112 / 0 | OK | ídem | 14/12/2026 16:02:43 |

- **Plugins habilitados (`*`)**: 45; **deshabilitados (sin `*`)**: `NordicMonument.esp`, `MinimalPatcher.esp`. Entre habilitados/deshabilitados **no** hay `Bashed Patch*`, `Synthesis.esp`, `DynDOLOD.*`, `Occlusion.esp` ni `TexGen`; el único match de grass es `Folkvangr - Grass and Landscape Overhaul.esp` (mod de pasto, no caché).
- **Mods habilitados**: 85; relevantes: `DynDOLOD Resources SE` (+), `TexGen Output` (+), `Folkvangr - Grass and Landscape Overhaul` (+). **No** hay `DynDOLOD Output`, `Grass Cache Helper NG`, `Sky-Claw - Grass Precache Config`, NGIO/GCH/Seasons. Deshabilitados: `Synthesis Output`, `SkyClaw - Synthesis Output Test`, `PandoraOutput`, `ParallaxGen Output`, `Sky-Claw - Native Parallax Output`, etc.
- `loadorder.txt`: 127 entradas (sin Bashed/Synthesis/DynDOLOD/Occlusion/TexGen).
- `huella_base` = `39eb00f9588e53860dc0ca49f03873c173e77112018eaee2ac17df8d618931dc`.
- El directorio del perfil también tiene backups `plugins.txt.bak_*`, `loadorder.txt.bak_*`, `modlist.txt.bak_*`; el guard lee **solo** los tres nombres exactos.
- Estado durable con la config de usuario (HOME `C:\Users\<usuario>`): `C:\Users\<usuario>\.sky_claw\state\etapa6_testigos.json` → **existe, 2 bytes, `7b 7d` = `{}`**, regular, sin BOM, no enlace. `C:\Users\<usuario>\.sky_claw\state\.etapa6_testigos.json.lock` ya existía (0 bytes, mtime 9/11/2026 14:49:08) y no fue creado por esta sonda.

### 1.4 ¿Perfil "efectivamente en uso"?

- **A nivel MO2:** el rig cargaría `NGIO_Descartable` (es el `selected_profile` de su INI portable). La instancia de datos `G:\Modding\MO2\SkyrimSE` cargaría `<perfil-real>` (coincide el `selected_profile` de su `modorganizer.ini` y el del INI global de `C:`). No hay procesos MO2/Skyrim/SkyClaw/Synthesis/DynDOLOD/TexGen/Wrye Bash/LOOT corriendo (`Get-Process` vacío para esos nombres).
- **A nivel Sky-Claw:** `selected_profile` **no se usa** en ningún lugar del camino de resolución de perfil (`resolver_perfil_activo` = `--profile` → `MO2_PROFILE` → `Default`; `selected_profile` solo aparece en comentarios y en `frozen_runtime/effective_runtime/mo2_ini.py`, que lee `gamePath`, no el perfil). Por lo tanto:
  - rig: solo se usa `NGIO_Descartable` si el harness pasa `--profile NGIO_Descartable` o `MO2_PROFILE=NGIO_Descartable`; si no, intenta `profiles\Default` → `capturar_perfil` lanza `FileNotFoundError` (`...\profiles\Default\plugins.txt`).
  - real: solo se usa `<perfil-real>` si se inyecta perfil; si no, usa `profiles\Default` (existe; `plugins.txt` 59 bytes, `loadorder.txt` 2.168, `modlist.txt` 3.019), que es **otro** perfil.

---

## 2. Enlaces, junctions y reparse points (y `capturar_perfil`)

Se inspeccionó cada componente con `sky_claw.app.security.links.link_kind_or_raise` y `os.lstat().st_reparse_tag`, y además con `fsutil reparsepoint query` + atributos (`tmp\fsutil_reparse.txt`). **Resultado: ningún symlink/junction/reparse point en ninguna cadena relevante.** Atributos observados: directorios `Directory` (0x10), archivos `Archive` (0x20), `G:\` `Hidden, System, Directory` (0x16, no reparse).

### 2.1 Cadena del perfil (perfil + todos sus parents, como exige `capturar_perfil`)

| Perfil | Componentes inspeccionados | `link_kind_or_raise` | `st_reparse_tag` |
|---|---|---|---|
| `G:\SkyClaw_R0_Rig_G\mo2\profiles\NGIO_Descartable` | perfil, `profiles`, `mo2`, `SkyClaw_R0_Rig_G`, `G:\` | `None` en los 5 | `0x00000000` en los 5 |
| `G:\Modding\MO2\SkyrimSE\profiles\<perfil-real>` | perfil, `profiles`, `SkyrimSE`, `MO2`, `Modding`, `G:\` | `None` en los 6 | `0x00000000` en los 6 |

`fsutil reparsepoint query` sobre cada componente devolvió en todos los casos: `El archivo o directorio no es un punto de análisis repetido.` (salida completa en `tmp\fsutil_reparse.txt`).

### 2.2 Archivos capturados

`plugins.txt`, `loadorder.txt` y `modlist.txt` de ambos perfiles: `lstat` regular, `link_kind=None`, `st_reparse_tag=0x00000000`, sin atributo `ReparsePoint`. (Un enlace en el archivo o en un ancestro haría fallar `capturar_perfil`; no es el caso.)

### 2.3 Mods dirs / overwrite / Grass (overlay de grass)

| Ruta | Resultado |
|---|---|
| `G:\SkyClaw_R0_Rig_G\mo2\mods` + cadena de parents | real; `link_kind=None` en toda la cadena |
| `G:\SkyClaw_R0_Rig_G\mo2\mods\<mod>` de los 4 mods habilitados | los 4 existen, `link_kind=None`, `st_reparse=0x00000000`; ninguno tiene `Grass` en su raíz |
| `G:\SkyClaw_R0_Rig_G\mo2\overwrite` + cadena | real; sin enlaces |
| `G:\SkyClaw_R0_Rig_G\mo2\overwrite\Grass` | real; sin enlaces; 307 `.cgid` regulares, 0 enlaces, 0 de 0 bytes, 0 estacionales, 0 `dgid`/`fail`, 0 subdirectorios |
| `G:\Modding\MO2\SkyrimSE\mods` + cadena | real; sin enlaces |
| 85 mods habilitados de `<perfil-real>` | los 85 existen; `link_kind=None`, `st_reparse=0x00000000`; ninguno tiene `Grass` en su raíz |
| `G:\Modding\MO2\SkyrimSE\overwrite` + cadena | real; sin enlaces; sin carpeta `Grass` |
| `G:\Modding\MO2\SkyrimSE\profiles\<perfil-real>` (archivos) | ya cubierto; sin enlaces |

También son reales y sin enlaces: `G:\SkyClaw_R0_Rig_G\skyrim` y `G:\Modding\Skyrim_Runtime_1.6.1170` y sus `Data` (relevante para el chequeo de ancestros del ganador en `evaluar_etapa6`).

### 2.4 Resultado de `capturar_perfil`

- `capturar_perfil(G:\SkyClaw_R0_Rig_G\mo2\profiles\NGIO_Descartable)` → **OK**, `{plugins.txt: 210, loadorder.txt: 281, modlist.txt: 566}`.
- `capturar_perfil(G:\Modding\MO2\SkyrimSE\profiles\<perfil-real>)` → **OK**, `{plugins.txt: 1351, loadorder.txt: 3415, modlist.txt: 3019}`.
- `capturar_perfil(G:\SkyClaw_R0_Rig_G\mo2\profiles\Default)` → **lanza** `FileNotFoundError: [WinError 3] … 'G:\\SkyClaw_R0_Rig_G\\mo2\\profiles\\Default\\plugins.txt'` (no existe).
- `capturar_perfil(G:\Modding\MO2\SkyrimSE\profiles\Default)` → **OK** (existe, perfil distinto).

**Conclusión:** en estos dos perfiles no hay ningún junction/symlink que bloquee `capturar_perfil`; la captura funciona. El único fallo de captura previsible es por elegir `Default` en el rig (no por enlaces). Si el harness quiere probar la rama de enlaces, tendrá que crear un fixture propio (no existe en el rig).

---

## 3. Verdad de terreno de etapas 6/7/8

### 3.1 Etapa 6 — Bashed Patch y recibos

- **No existe `Bashed Patch, 0.esp`** en ninguno de los árboles relevantes:
  - `G:\SkyClaw_R0_Rig_G\mo2` (mods/overwrite/profiles), `G:\SkyClaw_R0_Rig_G\skyrim`,
  - `G:\Modding\MO2\SkyrimSE` (mods/overwrite/profiles), `G:\Modding\Skyrim_Runtime_1.6.1170`,
  - `G:\Modding\MO2\SandboxInstance`, `G:\Modding\Skyrim_Stock_1.6.1170`, `G:\Modding\GoldenMaster_Source_1.6.1170`, `G:\SteamLibrary\steamapps\common\Skyrim Special Edition`.
  - `bashed_patch_en_overlay(...)` devuelve en ambos perfiles el ganador `Capa = "Data del juego"` (`G:\SkyClaw_R0_Rig_G\skyrim\Data\Bashed Patch, 0.esp` / `G:\Modding\Skyrim_Runtime_1.6.1170\Data\Bashed Patch, 0.esp`), `cobertura_completa=True`, `exists=False`.
- **No está habilitado** en `plugins.txt` de ninguno de los dos perfiles (ni aparece en `loadorder.txt`).
- **Recibos:** `C:\Users\<usuario>\.sky_claw\state\etapa6_testigos.json` = `{}` (2 bytes, JSON objeto vacío válido) → `AlmacenJSON.leer_recibo(clave)` = `None`; `G:\SkyClaw_R0_Rig_G\home\.sky_claw\state\etapa6_testigos.json` no existe → `None`. `recibo_leido=False` y `testigo_leido=False` para ambas claves:

```text
rig : ["g:\\skyclaw_r0_rig_g\\mo2\\profiles\\ngio_descartable\\plugins.txt","g:\\skyclaw_r0_rig_g\\skyrim\\data\\bashed patch, 0.esp"]
real: ["g:\\modding\\mo2\\skyrimse\\profiles\\<perfil-real>\\plugins.txt","g:\\modding\\skyrim_runtime_1.6.1170\\data\\bashed patch, 0.esp"]
```

- Con `evaluar_etapa6`: sin recibo devuelve **MISSING** de inmediato para ambos (antes de mirar el archivo). No hay forma de que 6 sea `COMMITTED_FRESH` con el estado actual.
- Nota: el testigo `{}` no está corrupto ni es un enlace; simplemente no contiene recibos. No se escribió en él (mtime sigue 9/11/2026 15:36:11).

### 3.2 Etapa 7 — Synthesis

- **`Synthesis.esp` no existe** en el overlay de ninguno de los dos perfiles:
  - `Synthesis*.esp` bajo `G:\SkyClaw_R0_Rig_G\mo2` (mods/overwrite/profiles) → 0;
  - bajo `G:\Modding\MO2\SkyrimSE` (mods/overwrite/profiles) → 0;
  - bajo `G:\Modding\Skyrim_Runtime_1.6.1170`, `Skyrim_Stock`, `GoldenMaster_Source`, Steam → 0.
  - **El único `Synthesis.esp` del disco está en otra instancia:** `G:\Modding\MO2\SandboxInstance\overwrite\Synthesis.esp` (1.348.668 bytes, mtime 2/11/2026 17:47:48), con copias en `SandboxInstance\.skyclaw_sandbox\xedit_env\Data\Synthesis.esp` y `...\xedit_eval_data\Synthesis.esp`. Su perfil `SkyClaw_Synthesis_Inspection` sí habilita `*Synthesis.esp`; `SkyClaw_Synthesis_Sandbox` (en ese sandbox) no. Eso **no** es evidencia para `<perfil-real>` ni para el rig.
  - En `G:\Modding\MO2\SkyrimSE\mods`: `Synthesis Output` (solo `meta.ini`, **deshabilitado**), `SkyClaw - Synthesis Output Test` (solo `meta.ini`, **deshabilitado**), `Sky-Claw - Synthesis Output Test` (deshabilitado). `SkyClaw_Synthesis_Sandbox` (perfil de `SkyrimSE`) tiene `plugins.txt` = solo `FNIS.esp` sin `*`; no hay `Synthesis.esp` en `SkyrimSE\overwrite`.
- **No está habilitado `Synthesis.esp`** en `plugins.txt` de `NGIO_Descartable` ni de `<perfil-real>` (ni ningún otro plugin de Synthesis).
- **`PipelineSettings.json`:** existe `G:\Modding\Tools\Synthesis\PipelineSettings.json` (2.348 bytes, mtime 2/11/2026 17:41:45):
  - `Version: 2`; `Shortcircuit: true`; `WorkingDirectory: "C:\\Users\\<usuario>\\Synthesis_Workspace"` (existe).
  - Un solo perfil: `Nickname = "SkyClaw_Synthesis_Sandbox"`, `ID = "f03b417c-2d09-42b7-a37a-7bf321894d01"`, `TargetRelease = "SkyrimSE"`.
  - Grupos: `Synthesis` → `On: true`; patchers: `SpeedAndReachFixes` (GitHub); `SplitIfMaxMastersExceeded: true`.
  - **Ninguno de los dos perfiles objetivo (`NGIO_Descartable`, `<perfil-real>`) existe en ese settings.**
- Cómo lo resuelve el guard (`descubrir_grupos_de_synthesis` / `descubrir_plugins_de_synthesis`, `etapas_previas_lods.py:322-443`):
  - **Sin `SYNTHESIS_PIPELINE_SETTINGS`** (estado actual): `usar_cwd=False` → no lee `PipelineSettings.json` → `grupos=None` → default legado `("Synthesis.esp",)`. Resultado esperado de 7: **MISSING `SYNTHESIS_NO_HABILITADO`**.
  - **Con `SYNTHESIS_PIPELINE_SETTINGS=G:\Modding\Tools\Synthesis\PipelineSettings.json`**: `inspect_synthesis_settings(profile_identifier=<perfil>)` no encuentra el perfil (`<perfil-real>`/`NGIO_Descartable`) → `descubrir_grupos_de_synthesis` devuelve `()` → `plugins_de_synthesis=()` → 7 **STALE `SYNTHESIS_V2_NO_VERIFICABLE`** (verificado; ver §4). Con `SkyClaw_Synthesis_Sandbox` sí devuelve `("Synthesis",)` y esperaría `Synthesis.esp`.
  - `descubrir_plugins_de_synthesis` recibe `carpetas_de_salida = (overwrite, mods/Synthesis Output, mods/Sky-Claw Synthesis Output)`; en `SkyrimSE` no hay splits `Synthesis_2..N.esp` (no hay ningún `Synthesis*.esp`).
  - Si en el entorno se define `SYNTHESIS_PROFILE_IDENTIFIER`, este pisa al perfil MO2 (misma precedencia que el servicio).

### 3.3 Etapa 8 — caché de grass

**Rig (`NGIO_Descartable`) — hay caché normal visible:**

- Proveedor único: `overwrite` → `G:\SkyClaw_R0_Rig_G\mo2\overwrite\Grass` (real, sin enlace; `overwrite` siempre se monta por encima de los mods, aunque no figure en `modlist.txt`).
- `inventariar(...)`: `normales=307`, `estacionales={}`, `dgid=0`, `fail=0`; `tiene_cache_normal=True`.
- Los 307 son `.cgid` con nombre de celda NGIO (`WhiterunWorldx<X>y<Y>.cgid`, p. ej. `WhiterunWorldx-001y-001.cgid`, `WhiterunWorldx0011y0006.cgid`), **todos regulares, todos > 0 bytes** (mín. 62, máx. 93.170 bytes), 0 subdirectorios, 0 enlaces, 0 estacionales (`.WIN/.SPR/.SUM/.AUT`), 0 `dgid`/`fail`.
- Ningún mod habilitado (`NGIO-Rig SKSE 2.2.6`, `NGIO-Rig Address Library v13`, `NGIO-Rig NGIO 1.0.17`, `PR_I_Overlay_Fixture`) tiene carpeta `Grass` en su raíz. `F0 GCH-NG`, `F0 Seasons`, `F0 NGIO-NG`, `NGIO Smoke Config` están **deshabilitados**.
- `hay_cache_de_pasto_visible(...) = True` → etapa 8 **COMMITTED_FRESH**.
- Contexto de estaciones/NGIO: en `overwrite\SKSE\Plugins` hay `GrassControl.ini` (11.943 bytes) y `po3_SeasonsOfSkyrim.ini` (2.564 bytes; `Season Type = 5` = seasonal), y `overwrite\Seasons\MainFormSwap_WIN.ini` + `Serialization.ini`. Pero el único DLL de pasto habilitado es `NGIO-Rig NGIO 1.0.17\SKSE\Plugins\NGIO-NG.dll`; `po3_SeasonsOfSkyrim.dll` (en `F0 Seasons`) y `GrassCacheHelperNG.dll` (en `F0 GCH-NG`) están en mods **deshabilitados**. No hay ningún `.WIN/.SPR/.SUM/.AUT.cgid`; la caché presente es normal.
- **Frescura:** mtime de los 307 `.cgid` = **6/12/2026 18:36:29–31**; `modlist.txt`/`plugins.txt` del perfil = **15/12/2026 15:45/16:03**. La caché es anterior a los últimos cambios del perfil. El guard **no** comprueba frescura (solo visibilidad), así que igual dará `COMMITTED_FRESH`; ver §6.

**Real (`<perfil-real>`) — no hay caché visible:**

- 0 `.cgid` bajo `G:\Modding\MO2\SkyrimSE` (overwrite y mods), y también 0 bajo `G:\Modding\Skyrim_Runtime_1.6.1170`, `G:\Modding\Skyrim_Stock_1.6.1170`, `G:\Modding\GoldenMaster_Source_1.6.1170`, `G:\Modding\MO2\SandboxInstance`, `G:\SkyClaw_R0_Rig_G\skyrim`.
- `overwrite` no tiene carpeta `Grass`; ningún mod habilitado tiene `Grass` en su raíz. Solo existen carpetas de **texturas/mallas** llamadas `grass` dentro de mods (`Folkvangr...\meshes\landscape\grass`, `...\textures\landscape\grass`, `Mari's flora\textures...`, `Skyland AIO\textures\landscape\Grass`, `Skyland AIO Complex Parallax\textures\Landscape\Grass`), que no son caché.
- `proveedores_de_grass(...) = ()`; `hay_cache_de_pasto_visible(...) = False` → etapa 8 **MISSING `GRASS_CACHE_NO_VISIBLE`**.

### 3.4 Plugins de salida DynDOLOD/TexGen, overwrite y mods relevantes

**Rig:**

- `mods`: 12 dirs: `DynDOLOD DLL NG and Scripts`, `DynDOLOD Output` (contiene `DynDOLOD.esm`, `DynDOLOD.esp`, `Occlusion.esp`, `meshes`, `textures`, `meta.ini`), `F0 GCH-NG 1.0.3 (Nexus)`, `F0 NGIO-NG 2.3.1 (Nexus)`, `F0 Seasons 1.9.2 (Nexus)`, `NGIO Smoke Config`, `NGIO-Rig Address Library v13`, `NGIO-Rig NGIO 1.0.17`, `NGIO-Rig SKSE 2.2.6`, `PR_I_Overlay_Fixture` (contiene `ModSoloOverlay.esp`), `R0 Canary`, `TexGen Output` (solo `textures`).
- **Ningún plugin de salida DynDOLOD/TexGen está activo:** `DynDOLOD Output`, `DynDOLOD DLL NG and Scripts`, `TexGen Output`, `R0 Canary`, `F0 Seasons`, `F0 GCH-NG`, `F0 NGIO-NG`, `NGIO Smoke Config` están **deshabilitados** en `modlist.txt`; `plugins.txt` solo habilita `ModSoloOverlay.esp`. `overwrite` tiene solo `Grass/`, `Seasons/`, `SKSE/`.

**Real:**

- `mods`: 107 entradas = 101 dirs + 6 archivos `.bak` sueltos. Relevantes: `TexGen Output` (**habilitado**; solo `meta.ini` + `textures`, sin plugin), `DynDOLOD Resources SE` (**habilitado**; recursos: `DynDOLOD`, `Interface`, `Meshes`, `Scripts`, `Textures`), `Folkvangr - Grass and Landscape Overhaul` (+), `PandoraOutput` (−), `ParallaxGen Output` (−), `Sky-Claw - Native Parallax Output` (−), `SkyClaw - Synthesis Output Test` (−), `SkyClaw_VFS_Rig_Canary` (−), `Synthesis Output` (−), `TexGen Output` (+). **No existe** `DynDOLOD Output` en `mods`.
- **Ningún plugin de salida DynDOLOD/TexGen activo:** no hay `DynDOLOD.esm/esp`, `Occlusion.esp` ni `TexGen` en `plugins.txt`; `TexGen Output` no aporta plugin.
- `overwrite`: dirs `interface`, `MCM`, `ShaderCache`, `SKSE`, `SSEEdit Cache`; archivos CC (`cc*.esm/esl/bsa`, ~80) + `EscudoDwember.esp.bak` + `Settings.json` (225 bytes; `gameDataPath = G:\Modding\Skyrim_Runtime_1.6.1170\Data`, `outputPath = G:\Modding\MO2\SkyrimSE\mods\PandoraOutput`). Sin `Bashed Patch`, `Synthesis.esp`, `DynDOLOD.*`, `Occlusion.esp` ni `Grass`.
- `overwrite` no tiene `Grass`; el único `Synthesis.esp` está en `SandboxInstance` (ver §3.2).

---

## 4. Predicción y contraste ejecutado (solo lectura)

Ejecutado con:

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'; $env:SKYCLAW_ISOLATED='1'
& 'G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa2_dag\repo\.venv\Scripts\python.exe' `
  'G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa2_dag\tmp\analyze_groundtruth.py'
```

El script llama a `verificar_etapas_previas_de_lods(...)` con los mismos argumentos que arma `DynDOLODPipelineService.verificar_etapas_previas` (`dyndolod_service.py:698-768`): `plugins_txt=perfil/plugins.txt` (resuelto), `modlist_txt=perfil/modlist.txt`, `mods_dir=<data>/mods`, `overwrite_dir=<data>/overwrite`, `plugins_de_synthesis=descubrir_plugins_de_synthesis(profile_identifier=<perfil>, carpetas_de_salida=carpetas_de_salida_de_synthesis(...), usar_cwd=False)`, `perfil`, `game`, `mo2=<data>`, y `almacen=AlmacenJSON(<state real>)` explícito (equivale a `almacen_por_defecto()`; el servicio no pasa `almacen`). No se invocó el servicio completo ni se escribió nada.

### 4.1 Casos ejecutados

| # | Perfil | `game` | Almacén | 6 | 7 | 8 | Motivos |
|---|---|---|---|---|---|---|---|
| 1 | `NGIO_Descartable` | `G:\SkyClaw_R0_Rig_G\skyrim` | rig state (ausente) | **MISSING** | **MISSING** | **COMMITTED_FRESH** | `BASHED_PATCH_NO_HABILITADO` (6, MISSING), `SYNTHESIS_NO_HABILITADO` (7, MISSING) |
| 2 | `NGIO_Descartable` | `G:\SkyClaw_R0_Rig_G\skyrim` | `C:` state (`{}`) | **MISSING** | **MISSING** | **COMMITTED_FRESH** | igual al #1 (sin recibos en `{}`) |
| 3 | `NGIO_Descartable` | `None` | rig state | **STALE** | **MISSING** | **COMMITTED_FRESH** | `BASHED_PATCH_NO_HABILITADO` (MISSING) + `RAIZ_FALTANTE_ETAPA6` (STALE) → 6 STALE; `SYNTHESIS_NO_HABILITADO` |
| 4 | `<perfil-real>` | `G:\Modding\Skyrim_Runtime_1.6.1170` | `C:` state (`{}`) | **MISSING** | **MISSING** | **MISSING** | `BASHED_PATCH_NO_HABILITADO`, `SYNTHESIS_NO_HABILITADO`, `GRASS_CACHE_NO_VISIBLE` |
| 5 | `<perfil-real>` | `None` (config C: tal cual) | `C:` state | **STALE** | **MISSING** | **MISSING** | `BASHED_PATCH_NO_HABILITADO` (MISSING) + `RAIZ_FALTANTE_ETAPA6` (STALE) → 6 STALE; 7 y 8 como #4 |
| 6 | `<perfil-real>` | `G:\Modding\FrozenClones\clone-p7-01` (Path inexistente) | `C:` state | **MISSING** | **MISSING** | **MISSING** | igual al #4: sin recibo `evaluar_etapa6` devuelve MISSING y `bashed_habilitado=False` → `BASHED_PATCH_NO_HABILITADO` (MISSING) |
| 7 | `SkyrimSE\profiles\Default` | `G:\Modding\Skyrim_Runtime_1.6.1170` | `C:` state | **MISSING** | **MISSING** | **MISSING** | perfil distinto; mismos códigos que #4. Es lo que correría sin `--profile`/`MO2_PROFILE` |
| 8 | `rig\profiles\Default` (no existe) | `G:\SkyClaw_R0_Rig_G\skyrim` | rig state | **STALE** | **STALE** | **STALE** | `CAPTURA_DE_PERFIL_FALLIDA` en las tres |
| 9 | `NGIO_Descartable` | rig skyrim | rig state | **MISSING** | **STALE** | **COMMITTED_FRESH** | con `plugins_de_synthesis=()` (simula `SYNTHESIS_PIPELINE_SETTINGS` con perfil ausente): 7 `SYNTHESIS_V2_NO_VERIFICABLE` |
| 10 | `<perfil-real>` | Runtime | `C:` state | **MISSING** | **STALE** | **MISSING** | con `plugins_de_synthesis=()`: 7 `SYNTHESIS_V2_NO_VERIFICABLE` |

Los estados se derivan de los motivos (`evidencia_desde_motivos`): `STALE` domina a `MISSING`; sin motivos, `COMMITTED_FRESH`. No aparece `NOT_APPLICABLE` en 6/7/8: `run_texgen=False` solo añade `texgen=NOT_APPLICABLE` (no toca 6/7/8).

### 4.2 Predicción final para la Etapa 2

- **Rig, si se ejecuta con perfil `NGIO_Descartable`, `SKYRIM_PATH=G:\SkyClaw_R0_Rig_G\skyrim` (o la GUI que lo exporta) y el estado de `HOME=G:\SkyClaw_R0_Rig_G\home`:**
  - 6 = **MISSING** (`BASHED_PATCH_NO_HABILITADO`).
  - 7 = **MISSING** (`SYNTHESIS_NO_HABILITADO`), salvo que se fije `SYNTHESIS_PIPELINE_SETTINGS`, en cuyo caso 7 = **STALE** (`SYNTHESIS_V2_NO_VERIFICABLE`).
  - 8 = **COMMITTED_FRESH** (sin motivo).
- **Perfil real `<perfil-real>`, con `game=G:\Modding\Skyrim_Runtime_1.6.1170` y estado de `C:`:**
  - 6 = **MISSING** (`BASHED_PATCH_NO_HABILITADO`).
  - 7 = **MISSING** (`SYNTHESIS_NO_HABILITADO`); con `SYNTHESIS_PIPELINE_SETTINGS` → **STALE** (`SYNTHESIS_V2_NO_VERIFICABLE`).
  - 8 = **MISSING** (`GRASS_CACHE_NO_VISIBLE`).
- **Con la config `C:` tal cual (sin `--profile` y sin `SKYRIM_PATH`)**: 6 = **STALE** (`BASHED_PATCH_NO_HABILITADO` + `RAIZ_FALTANTE_ETAPA6`), 7 = **MISSING**, 8 = **MISSING**; y el perfil capturado es `Default`, no `<perfil-real>`. Si además se inyecta perfil pero no `SKYRIM_PATH`, 6 sigue **STALE** por `RAIZ_FALTANTE_ETAPA6`.

La sonda previa `evidence\probe_readiness_output.json` (store vacío) coincide en los tres casos canónicos (rig: MISSING/MISSING/COMMITTED_FRESH; real: MISSING/MISSING/MISSING) y en el caso `game=None` (6 STALE). La diferencia de esta sonda es que usó los almacenes reales (`{}` en `C:`, ausente en rig) y `carpetas_de_salida` reales; los resultados para 6/7/8 son idénticos.

**Prueba de solo lectura:** al terminar, `C:\Users\<usuario>\.sky_claw\state\etapa6_testigos.json` sigue con 2 bytes y mtime 9/11/2026 15:36:11; `.etapa6_testigos.json.lock` sigue con mtime 9/11/2026 14:49:08; `G:\SkyClaw_R0_Rig_G\home\.sky_claw\state` no ganó `etapa6_testigos.json`; `git status --porcelain` del worktree quedó vacío.

---

## 5. Qué instancia "real" resuelve Sky-Claw con cada config

### 5.1 Reglas de resolución (código de referencia, HEAD `e88b186a`)

- `AppContext._start_full_inner` (`app_context.py:1736-1766`): `mo2_root = args.mo2_root` (default `C:\MO2Portable`); si `config.mo2_root` está y `args` es el default, o si `config.mo2_root` existe, usa el de config; **solo si `mo2_root` no existe** llama a `AutoDetector.find_mo2()`. Para Skyrim: si `config.skyrim_path` está vacío recién busca (`juego_declarado_por_la_instancia_mo2` → `AutoDetector.find_skyrim`).
- `PathResolutionService._directorio_instalacion_mo2` (`path_resolver.py:711-756`): instalación inyectada → `MO2_PATH` → `detect_mo2_path()`. `descubrir_metadata_instancia_mo2` (`path_resolver.py:292-411`): (1) `ModOrganizer.ini` portable junto al exe; (2) `MO2_PATH` con semántica de datos; (3) única instancia global bajo `%LOCALAPPDATA%\ModOrganizer\*`.
- `resolver_perfil_activo` (`path_resolver.py:34-78`): `--profile` → `MO2_PROFILE` → `Default`. **No lee `selected_profile`.**
- `get_skyrim_path` (`path_resolver.py:1163-1165`): `validate_env_path(os.environ["SKYRIM_PATH"])`; no lee `config.skyrim_path`. La GUI exporta `SKYRIM_PATH`/`MO2_PATH` en `app/gui/_bootloader.py:207-216` a partir del scanner; sin GUI/harness que los exporte, el fallback del agente/validador es `None`.
- `juego_declarado_por_la_instancia_mo2` (`local/auto_detect.py:379+`): lee `gamePath` del INI portable (o global si no hay portable) y lo acepta solo si contiene `SkyrimSE.exe`.

### 5.2 Resultados de las sondas de resolución

| Consulta | `G:\SkyClaw_R0_Rig_G\mo2` | `C:\MO2Portable` (default de `C:`) | `G:\Modding\MO2\SkyrimSE` |
|---|---|---|---|
| `descubrir_metadata_instancia_mo2` | `raiz_datos = G:\SkyClaw_R0_Rig_G\mo2`, `mods = ...\mods`, `origen = portable`, `ini = ...\ModOrganizer.ini` | `raiz_datos = G:\Modding\MO2\SkyrimSE`, `mods = G:\Modding\MO2\SkyrimSE\mods`, `origen = global`, `ini = %LOCALAPPDATA%\ModOrganizer\Skyrim Special Edition\ModOrganizer.ini` | `raiz_datos = G:\Modding\MO2\SkyrimSE`, `mods = ...\mods`, `origen = portable`, `ini = G:\Modding\MO2\SkyrimSE\modorganizer.ini` |
| `juego_declarado_por_la_instancia_mo2` | `G:\SkyClaw_R0_Rig_G\skyrim` | **`None`** (INI global: gamePath `clone-p7-01` sin exe) | `G:\Modding\Skyrim_Runtime_1.6.1170` |
| `AutoDetector._find_mo2_inner()` (sin aislamiento) | — | **`None`** | — |

`_MO2_COMMON` = `C:\Modding\MO2`, `D:\Modding\MO2`, `E:\Modding\MO2`, `C:\MO2Portable`, `D:\MO2Portable`, `C:\Games\MO2`, `D:\Games\MO2`; ninguno tiene `ModOrganizer.exe`. La única instancia global (`%LOCALAPPDATA%\ModOrganizer\Skyrim Special Edition`) tampoco tiene `ModOrganizer.exe`; `C:\Program Files*` no tiene MO2. **La auto-detección de MO2 no encuentra nada en esta máquina.** El rig funciona por `mo2_root` explícito; la instancia real se resuelve por la rama (3) del INI global, no por auto-detección.

### 5.3 Veredicto por config

**Config del rig (`G:\SkyClaw_R0_Rig_G\home\.sky_claw\config.toml`):**

- `mo2_root = G:\SkyClaw_R0_Rig_G\mo2` existe y tiene `ModOrganizer.exe` → **instancia real resuelta = MO2 portable del rig** (`InstallRoot = DataRoot = G:\SkyClaw_R0_Rig_G\mo2`; `ModsDir = ...\mods`; `Overwrite = ...\overwrite`).
- `skyrim_path = G:\SkyClaw_R0_Rig_G\skyrim` existe y tiene `SkyrimSE.exe`; `juego_declarado` confirma el mismo path.
- Perfil: `NGIO_Descartable` **solo si** se inyecta `--profile`/`MO2_PROFILE`; el `selected_profile` del INI coincide, pero Sky-Claw no lo lee.
- Estado: `G:\SkyClaw_R0_Rig_G\home\.sky_claw\state` (con `HOME=USERPROFILE=G:\SkyClaw_R0_Rig_G\home`); no hay `etapa6_testigos.json`.

**Config del usuario (`C:\Users\<usuario>\.sky_claw\config.toml`):**

- **No declara `mo2_root`.** `AppContext` toma el default `C:\MO2Portable`; ese directorio **existe** (solo `downloads/`), así que **ni siquiera intenta** `AutoDetector.find_mo2()`. `InstallRoot` de Sky-Claw queda `C:\MO2Portable` (sin `ModOrganizer.exe`, sin `mods/`).
- La metadata de instancia, sin INI portable en `C:\MO2Portable`, cae a la única instancia global `%LOCALAPPDATA%\ModOrganizer\Skyrim Special Edition\ModOrganizer.ini` → **`DataRoot = G:\Modding\MO2\SkyrimSE`**, `ModsDir = G:\Modding\MO2\SkyrimSE\mods`, `Overwrite = G:\Modding\MO2\SkyrimSE\overwrite`. Es decir, **la instancia "real" que resuelve Sky-Claw con la config C: es la de datos `G:\Modding\MO2\SkyrimSE`**, no el rig; pero el `InstallRoot` es un directorio falso (`C:\MO2Portable`) y el único ejecutable MO2 real del rig no se usa.
- **Limitaciones de la config C:**
  1. `skyrim_path = G:\Modding\FrozenClones\clone-p7-01` **no existe** (`G:\Modding\FrozenClones` no existe); el `gamePath` del INI global apunta al mismo clon inexistente. `get_skyrim_path()` no tiene un path válido → `game=None` → etapa 6 **STALE** (`RAIZ_FALTANTE_ETAPA6`) salvo que el harness exporte `SKYRIM_PATH=G:\Modding\Skyrim_Runtime_1.6.1170`. Ojo: `G:\Modding\Skyrim_Runtime_1.6.1170` **sí** es el `gamePath` declarado por el `modorganizer.ini` portable de `G:\Modding\MO2\SkyrimSE` y por `overwrite\Settings.json`, pero no es el que lee la config C:.
  2. `[golden_master].storage_root = G:\Modding\FrozenRuntime` **no existe**; `clone_id = clone-p7-01` no existe. El golden master/clon está desactualizado respecto del rig actual (aunque `managed_source_root`, `stock_source_root`, `outgoing_manual_runtime_root` y el digest aprobado sí existen).
  3. `mo2_root` ausente → sin `MO2_PATH` el `InstallRoot` es `C:\MO2Portable`; herramientas que necesiten el ejecutable/VFS de MO2 no tendrían una instalación real. El `DataRoot` correcto llega por la instancia global, que es un efecto lateral del fallback, no una declaración de la config.
  4. Perfil: `selected_profile` (en el INI portable y en el global) es `<perfil-real>`, pero sin `--profile`/`MO2_PROFILE` Sky-Claw usa `Default`.
  5. Si el harness fija `MO2_PATH=G:\Modding\MO2\SkyrimSE` (semántica de datos: sin exe, con `mods/`), `descubrir_metadata_instancia_mo2` la toma como `mo2_path_datos`/portable y `juego_declarado` empieza a devolver `G:\Modding\Skyrim_Runtime_1.6.1170`; es la vía más limpia para probar la instancia real en solo lectura, aunque `InstallRoot` sigue sin `ModOrganizer.exe`.

---

## 6. Hallazgos que pueden afectar la validez de la Etapa 2

1. **`selected_profile` no es la fuente del perfil de Sky-Claw.** Sin `--profile`/`MO2_PROFILE`, el rig falla la captura (`Default` inexistente → 6/7/8 STALE `CAPTURA_DE_PERFIL_FALLIDA`) y la instancia real evalúa `Default` en vez de `<perfil-real>`. Hay que inyectar el perfil en el harness.
2. **`SKYRIM_PATH` es el único insumo de `game` para la etapa 6 en el servicio** (`get_skyrim_path`); la config `skyrim_path` no llega por sí sola al validador. La GUI lo exporta desde el scanner; un harness headless debe exportar `SKYRIM_PATH` (rig: `G:\SkyClaw_R0_Rig_G\skyrim`; real: `G:\Modding\Skyrim_Runtime_1.6.1170`). Si no, 6 = STALE por `RAIZ_FALTANTE_ETAPA6`, no MISSING.
3. **El estado durable depende de `HOME`/`USERPROFILE`:** rig → `G:\SkyClaw_R0_Rig_G\home\.sky_claw\state` (sin archivo); usuario → `C:\Users\<usuario>\.sky_claw\state\etapa6_testigos.json` = `{}` (2 bytes, JSON válido, sin recibos). Un `{}` no es "archivo corrupto": es "sin recibos"; `AlmacenJSON.leer_recibo` devuelve `None` y no escribe. Para 6, ninguna ruta puede dar `COMMITTED_FRESH` sin recibo, y además el Bashed Patch no existe/no está habilitado.
4. **`PipelineSettings.json` no corresponde a ninguno de los perfiles objetivo** (perfil `SkyClaw_Synthesis_Sandbox`, grupo `Synthesis`, patcher `SpeedAndReachFixes`). Como el servicio llama con `usar_cwd=False`, sin `SYNTHESIS_PIPELINE_SETTINGS` se usa el default legado `Synthesis.esp` (7 MISSING `SYNTHESIS_NO_HABILITADO`); si el harness fija esa variable, 7 cambia a **STALE `SYNTHESIS_V2_NO_VERIFICABLE`** (verificado). Fijar el entorno de forma determinista en el harness; `SYNTHESIS_PROFILE_IDENTIFIER` también pisa al perfil.
5. **La etapa 7 solo prueba presencia en `plugins.txt`** (no que el `.esp` exista en disco), y la **etapa 8 solo prueba visibilidad de un `.cgid` normal no vacío** (no frescura ni estación activa). Son contratos documentados en el módulo; no son bugs del harness, pero un `COMMITTED_FRESH` de 8 en el rig significa "hay 307 `.cgid` normales visibles", no "la caché se regeneró después del cambio de load order" (mtime 6/12 vs perfil 15/12). Anotarlo al contrastar con la GUI/DynDOLOD.
6. **La caché del rig es normal, no estacional.** `overwrite\Grass` tiene 307 `.cgid` normales; `overwrite\SKSE\Plugins\po3_SeasonsOfSkyrim.ini` tiene `Season Type = 5` y `overwrite\Seasons` existe, pero `F0 Seasons` (`po3_SeasonsOfSkyrim.dll`) y `F0 GCH-NG` (`GrassCacheHelperNG.dll`) están deshabilitados; el único DLL de pasto habilitado es `NGIO-Rig NGIO 1.0.17\SKSE\Plugins\NGIO-NG.dll`. Si en una corrida real se habilitan Seasons/GCH, la caché normal deja de ser lo que GCH lee (`.WIN/.SPR/.SUM/.AUT.cgid`, sin fallback) y el guard no lo modela.
7. **No confundir archivos "sin `*`" con habilitados.** En el rig, `plugins.txt` solo activa `*ModSoloOverlay.esp`; los `cc*`/`_ResourcePack.esl`/`FNIS.esp` figuran sin `*` (inactivos para `parse_load_order_bytes`). En `<perfil-real>`, `NordicMonument.esp` y `MinimalPatcher.esp` están sin `*` (deshabilitados) aunque `Nordic Monument SE…` y `NordicMonument_SE_SeamFix` estén como mods habilitados. El parser canónico exige `*`.
8. **El único `Synthesis.esp` del disco está en `G:\Modding\MO2\SandboxInstance\overwrite`** (con `SkyClaw_Synthesis_Inspection` habilitándolo), y el `Synthesis.esp` de `SandboxInstance` no debe contarse como evidencia de `<perfil-real>` ni del rig. Tampoco `SkyrimSE\mods\Synthesis Output` (solo `meta.ini`, deshabilitado) ni los `.bak` del perfil.
9. **La instancia real `G:\Modding\MO2\SkyrimSE` no tiene `ModOrganizer.exe`.** Para el guard de solo lectura no importa, pero si la Etapa 2 intenta lanzar MO2/VFS/LOOT/DynDOLOD sobre ella, el `InstallRoot` resuelto por la config C: es `C:\MO2Portable` (también sin exe) y el `DataRoot` correcto es `G:\Modding\MO2\SkyrimSE`. No hay auto-detección que lo salve (`AutoDetector` → `None`).
10. **La config C: está orientada a un clon/golden master inexistente** (`FrozenClones\clone-p7-01`, `FrozenRuntime`); sus `skyrim_path`/`gamePath` no sirven para la instancia real actual. Para reproducir la Etapa 2 real hay que usar `G:\Modding\Skyrim_Runtime_1.6.1170` como juego (vía `SKYRIM_PATH` o corrigiendo config) y el perfil `<perfil-real>` (vía `--profile`/`MO2_PROFILE`).
11. **Enlaces:** no hay junctions/symlinks/reparse points en las cadenas de perfiles, archivos capturados, `mods`, `overwrite` ni `overwrite\Grass`. `capturar_perfil` funciona en ambos perfiles objetivo. La única falla de captura esperable es por `Default` en el rig. (Si se desea cubrir la rama de enlaces, hace falta un fixture; no existe en el rig.)
12. **Datos de MO2 no triviales:** `G:\Modding\MO2\SkyrimSE\mods` tiene 107 entradas = 101 directorios + 6 archivos `.bak`; `overwrite` contiene plugins/BSAs de Creation Club y `EscudoDwember.esp.bak`/`Settings.json`, que no son salidas de las etapas 6/7/8. `R0 Canary`, `DynDOLOD Output`, `TexGen Output` del rig están deshabilitados; `TexGen Output` y `DynDOLOD Resources SE` del real están habilitados pero no aportan plugins de salida.
13. **Riesgo de paridad de superficies:** `verificar_etapas_previas` es el guard; el checklist de la GUI/agente (`#997`) puede cortar antes por otras precondiciones. Para la predicción de este informe se usó el validador puro con los mismos inputs que el servicio; ver `evidence\recon_code.md` (task 2) para el recorrido de superficies.

---

## 7. Comandos de reproducción (extracto)

```powershell
# Configs e INIs
Get-Content 'G:\SkyClaw_R0_Rig_G\home\.sky_claw\config.toml' -Raw
Get-Content 'C:\Users\<usuario>\.sky_claw\config.toml' -Raw
Select-String -Path 'G:\SkyClaw_R0_Rig_G\mo2\ModOrganizer.ini' -Pattern '^(selected_profile|gamePath|base_directory)'
Select-String -Path 'G:\Modding\MO2\SkyrimSE\modorganizer.ini' -Pattern '^(selected_profile|gamePath|base_directory|download_directory)'
Select-String -Path "$env:LOCALAPPDATA\ModOrganizer\Skyrim Special Edition\ModOrganizer.ini" -Pattern '^(selected_profile|gamePath|base_directory)'

# Metadatos y huellas (bytes, BOM, CRLF, UTF-8, links, estados, grasses, artefactos, verificación)
$env:PYTHONDONTWRITEBYTECODE='1'; $env:SKYCLAW_ISOLATED='1'
& 'G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa2_dag\repo\.venv\Scripts\python.exe' `
  'G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa2_dag\tmp\analyze_groundtruth.py'
# => tmp\groundtruth.json, tmp\run_groundtruth.log

# fsutil + atributos (cadenas completas; salida en tmp\fsutil_reparse.txt)
fsutil reparsepoint query 'G:\SkyClaw_R0_Rig_G\mo2\profiles\NGIO_Descartable'
fsutil reparsepoint query 'G:\Modding\MO2\SkyrimSE\profiles\<perfil-real>'
fsutil reparsepoint query 'G:\SkyClaw_R0_Rig_G\mo2\overwrite\Grass'

# Búsquedas de artefactos
Get-ChildItem 'G:\Modding\MO2\SkyrimSE','G:\SkyClaw_R0_Rig_G\mo2','G:\Modding\Skyrim_Runtime_1.6.1170','G:\Modding\MO2\SandboxInstance' `
  -Recurse -File -Force -Include 'Bashed Patch*','Synthesis*.esp','*.cgid'

# Prueba de no-escritura
Get-Item 'C:\Users\<usuario>\.sky_claw\state\etapa6_testigos.json' | Select Length,LastWriteTime   # 2, 9/11/2026 15:36:11
git -C 'G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa2_dag\repo' status --porcelain   # vacío
```

**No ejecutado (por instrucción):** MO2/GUI, DynDOLOD, TexGen, Synthesis, Wrye Bash, LOOT, `SkyrimSE.exe`, migración de perfiles, escritura en `etapa6_testigos.json`, commits/push.
