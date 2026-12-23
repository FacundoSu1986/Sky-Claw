# Validación empírica en rig Windows — PR-E: `remove()` bajo USVFS `0.5.6.1` y verificación brokered (`PR_E_RIG_PASS`)

- **Estado:** `PR_E_RIG_PASS` (cierra puerta `D-E6` de PR-E)
- **Vigencia (nota del 2026-12-23):** esta evidencia es del commit indicado abajo, anterior a #1246. Desde #1246 `main`
  rechaza la generación NGIO vía broker (`NGIO_BROKERED_UNAVAILABLE`), así que PR-E no habilita todavía ninguna corrida.
  Cuando el broker vuelva a admitir NGIO hay que repetir el rig, esta vez con Skyrim y NGIO reales.
- **Fecha de ejecución:** 2026-12-19 (UTC 2026-12-20)
- **Commit validado:** `a5696761c691782ec6a8c1b19a12ffd5d0c7330d` (rama `feat/grass-pr-e-seguridad-usvfs`, base `origin/main` `4757c60b`)
- **Entorno real del rig:** `G:\SkyClaw_R0_Rig_G` (instancia portable aislada), **Mod Organizer 2 `2.5.2`**, **USVFS `0.5.6.1`**, `instance_id = mo2-e51d9782e19a167d`, `SKYCLAW_ISOLATED=1`, `HOME`/`USERPROFILE`/`state_dir` aislados dentro de la carpeta del run en `G:\Tests_Agentes\`, worker Python `3.11` nativo (no trampoline de venv).
- **Alcance de seguridad:** no se lanzó `SkyrimSE.exe` ni NGIO; no se tocó `skyrim\Data` real ni ninguno de los `307` `.cgid` reales de `mo2\overwrite\Grass\`; todos los señuelos usaron prefijo exclusivo `PR_E_`.
- **Evidencia cruda externa (fuera del repo):** `G:\Tests_Agentes\pr-e-usvfs-remove-20261219-211450\pr_e_rig_report.json` (incluye baseline SHA-256, logs USVFS de R1 y R2, script de rollback y resultados crudos).

---

## 1. Experimento R1 — Semántica real de `os.remove()` bajo USVFS `0.5.6.1` (MO2 `2.5.2`)

Con un perfil temporal descartable (`PR_E_R1_Temp`) y el mod señuelo `PR_E_Senuelo_USVFS_Remove`, el proceso sonda Python ejecutado bajo USVFS observó **310 archivos** en `skyrim\Data\Grass\` (307 reales + 3 señuelos `PR_E_*`). Luego ejecutó `os.remove()` sobre las 3 rutas virtuales, salió, y se inspeccionó el disco físico con USVFS desmontado (0 procesos MO2):

| Caso | Archivo señuelo | SHA-256 esperado | Antes (en USVFS) | Resultado `os.remove()` | Después (en USVFS) | Disco físico tras desmontar USVFS |
| --- | --- | --- | --- | --- | --- | --- |
| **R1a (solo en mod)** | `PR_E_SoloModx0000y0000.cgid` | `D10340F5757EB03DD5E7282B5436F83CF0082ACDA94F29DA4581D71780AB8D52` | `exists=true`, `31` B, SHA `D10340F5…` | `ok=true`, sin excepción | `exists=false` | **BORRADO FÍSICAMENTE** del mod (`mo2\mods\PR_E_Senuelo_USVFS_Remove\Grass\…` → `exists=false`). Sin tombstone ni copy-on-write. |
| **R1b (solo en overwrite)** | `PR_E_SoloOverwritex0000y0000.cgid` | `979026F610782BDEFAAD927FC33BDBB86DE6708B509070C2674B6C6D6D5E25A4` | `exists=true`, `37` B, SHA `979026F6…` | `ok=true`, sin excepción | `exists=false` | **BORRADO FÍSICAMENTE** de `mo2\overwrite\Grass\` (`exists=false`), sin tombstones/whiteouts ni residuos. |
| **R1c (sombreado: A en mod, B en overwrite)** | `PR_E_Sombreadox0000y0000.cgid` | A=`D7B63B0AB8690C3E9457286896CC87FE4E505C037A84E436F760D21079960D8A`, B=`0CDEFAA1CFA1A3B4C0FC4578E6D354AE152E4CAB768A37CE914D8763C1A52FAF` | `exists=true`, sirvió **B** (`32` B, `0CDEFAA1…`) | `ok=true`, sin excepción | `exists=false` *(no destapó A en esa sesión)* | **B borrado físicamente** de `mo2\overwrite\Grass\` (`exists=false`); **A preservado intacto** en el mod (`26` B, SHA `D7B63B0A…`, `matches_expected=true`). |

- **Invariantes físicos verificados tras R1:** `overwrite_real_cgid_307_intact = true`, `overwrite_extra_entries = []`, `overwrite_non_file_entries = []`, `skyrim_data_grass_exists = false`.
- **Conclusión empírica (`D-E6`):** USVFS `0.5.6.1` **sí ejecuta borrado destructivo directo** sobre archivos que residen únicamente en un mod activo (R1a). En un archivo sombreado (R1c) borra solo la capa ganadora (`overwrite`) y oculta la ruta en esa sesión, por lo que una corrida posterior sin exclusión I-2 alcanzaría la copia del mod. La exclusión I-2 del clon + atestación de `modlist.txt` + verificación post-corrida de PR-E es estrictamente necesaria.

---

## 2. Experimento R2 — Validación real de PR-E (`a5696761c`) con `mode="new"`, `ack_usvfs_no_verificado=False` y VFS Broker real

Ejecución en el orden real de producción (`ModOrganizer.exe` abierto en `NGIO_Descartable`, `overwrite\Grass\` apartado para simular `mode="new"`, mod señuelo legítimo `SkyClaw - Grass Cache [NGIO_Descartable]` con `grass\PR_E_Publicadox0000y0000.cgid` + `skyclaw_grass_manifest.json` + INIs de consumo, y `F0 GCH-NG 1.0.3 (Nexus)` habilitado con `SetGrassLoadCreate=1`):

- **Pre-lanzamiento (`a5696761c`):**
  - `create_clone_profile` → `excluir_proveedores_de_grass` → `build_config_mod(["Tamriel"])` → `preparar_modlist_brokered` → `autenticar_evidencia_i2(broker_activo=True)` → `preparar_arranque(modo="new", ack_usvfs_no_verificado=False, evidencia_usvfs=ev_auth)`.
  - Resultado: **`cobertura_usvfs = "i2_broker_verificada"`** (sin `ack_usvfs_no_verificado`), `gch_habilitado = true`, `set_grass_load_create = 1`, `mods_excluidos = ["SkyClaw - Grass Cache [NGIO_Descartable]"]`.
  - **`ev_auth.modlist_digest`:** `b3925095aa15df81dbd590cfdf79adeb2c2626d5147606484d204ca81ebe9e46`.

- **R2a (`VfsExecutionBroker` real, `tool_id="health"`, canario `SKSE/Plugins/GrassControl.ini`):**
  - **`intento 0` (`job_id=593d7d8e-4f2e-45ba-b421-ee3a89a12cf2`):** `exigir_challenge_con_modlist` **PASS** pre y post-job (`section_digests["modlist.txt"] == b3925095…`). El worker no congelado (`python.exe -m …` desde el worktree) en cold start superó `_GRANDCHILD_TIMEOUT_SECONDS = 10.0` y falló cerrado (`success = false`, `exit_code = null`, `stderr = "attestation del proceso nieto falló: "`).
  - **`intento 1` (`job_id=3d465cc1-8a31-4903-8ac6-a6e8edc5b98c`):** `exigir_challenge_con_modlist` **PASS** pre y post-job (`section_digests["modlist.txt"] == b3925095…`), `success = true`, `exit_code = 0`, `profile_fingerprint = ee0ab67d861166346b5ad72f4f06c94c8ae7c48cd194d0b0fdf1b9aa3d5cca1f`, `visible_sha256 == grandchild_sha256 == 6ef1dc1721a181e95eca071dcff0f2f291d304469c6a1cd637b7848e734dcd4a`.

- **R2b (aislamiento I-2 real dentro de USVFS del clon `SkyClaw-GrassCache`):**
  - `modlist_digest_pre_r2b == b3925095…` (`R2b_pre_modlist_match_ev_auth = true`).
  - Dentro de USVFS: `SKSE\Plugins\GrassControl.ini` visible (`762` B), `virtual_grass_listing = []`, y `PR_E_Publicadox0000y0000.cgid` → `publicado_cgid_exists = false` (`FileNotFoundError: [Errno 2]`).

- **R2c (verificación post-corrida de integridad):**
  - `_verificar_snapshot_proveedores_excluidos` → `incidente = null`, `intacto = true`, SHA-256 `7AD5CDA2511066726EE0ECEC01B633FE2C4F89D7969765C10758B497CA19C936` coincidente.

- **R2d (prueba negativa `D-E4` en `state_dir` aislado):**
  - Se invirtió 1 byte en el señuelo `SkyClaw - Grass Cache [NGIO_Descartable]\grass\PR_E_Publicadox0000y0000.cgid` (`7ad5cda2…` → `c5571899…`).
  - `_verificar_snapshot_proveedores_excluidos` detectó el cambio (`estado = "alterado"`), `GrassCacheService._invalidar_certificacion` degradó `completed_certified → completed_unverified` con `verdict_razones = ["integridad_proveedor_excluido_violada"]`, se persistió atómicamente `state_dir\hold_usvfs_incidente.json`, y el siguiente `preparar_arranque(ack_usvfs_no_verificado=True, evidencia_usvfs=ev_auth)` bloqueó con **`codigo == "usvfs_incidente_integridad"`**.

- **Teardown del clon:** `fallidos = []`, `clone_exists_after = false`, `config_mod_exists_after = false`.

---

## 3. Nota `🟡` operativa (sin cambios de código en PR-E)

En el **1.º intento de R2** (lanzando `ModOrganizer.exe -p SkyClaw-GrassCache` *después* de `autenticar_evidencia_i2`), MO2 `2.5.2` reescribió `modlist.txt`: convirtió `LF → CRLF` e insertó `-F0 Seasons 1.9.2 (Nexus)` (carpeta presente en `mo2\mods\` que no figuraba en `NGIO_Descartable\modlist.txt`). PR-E falló cerrado correctamente con `VfsAttestationError`. Se clasifica como limitación `🟡` operativa: si se agrega una carpeta nueva a `mo2\mods\` sin abrir MO2 antes de generar, MO2 puede reescribir `modlist.txt` y disparar el rechazo fail-closed (seguro, sin riesgo de borrado). Adicionalmente, en `R2a intento 0` el cold start del worker no congelado superó el timeout del nieto (`10 s`); el worker congelado de producción (`SkyClawApp.exe`) no sufre el mismo overhead de importación por `PYTHONPATH`.

---

## 4. Rollback y verificación final

`restaurar_pr_e_rig.ps1` ejecutó y devolvió **`ROLLBACK_VERIFICATION=100_PERCENT_MATCH`** (`ROLLBACK_ALL_OK = true`):

- `profile_NGIO_Descartable`: `11/11` SHA-256 match
- `overwrite_SKSE_Plugins`: `2/2` SHA-256 match
- `overwrite_Grass`: **`307/307`** SHA-256 match
- `plugin_skyclaw_bridge`: `9/9` SHA-256 match
- `home_vfs_bridge`: `1/1` SHA-256 match
- `home_config_toml`: SHA-256 match (`4DB1D2B75857…`)
- `mo2_ModOrganizer_ini`: SHA-256 match (`AD1012DE911D…`)
- `skyrim\Data`: `51` entradas intactas, `Grass` ausente
- Clones/señuelos residuales: `0`; procesos `ModOrganizer`/`SkyrimSE`/`SSEEdit`/`SkyClawApp`: `0`.

Qué **NO** certifica este documento: no ejecutó `SkyrimSE.exe` ni NGIO completo, ni validó Seasons/`.cgid` renombrados (PR-S) ni superficie GUI/CLI (PR-M/PR-N).
