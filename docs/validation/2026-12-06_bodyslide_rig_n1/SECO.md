# SECO — Rig real BodySlide N1 (enmienda 2026-12-08 (3))

> **Estado: SECO COMPLETO — 5/5 puntos PASS. No se selló, no se completó ningún
> `COMPLETAR AL SELLAR` y no se corrió ningún escenario (`N1-X-1`, `N1-1`, `N1-P-1`, `N1-F-1`).**
>
> Base: `origin/main` = `127e505d83ef415155de702fc1cfd383b4c8a91f` (PR #1146, enmienda (3) del
> preregistro), que incluye #1101 (`abfaaa44`) y #1139 (`a1d3af5f`). Worktree de evidencia
> `E:\Skyclaw_Main_Sync\.worktrees\rig-n1`, rama `docs/bodyslide-rig-n1`, sincronizada con
> `git merge origin/main --no-ff` (commit `11047f59`); sin rebase ni force-push.
> Fecha del seco: 2026-12-09 (America/Montevideo). `SECO.md` del intento 2 renombrado a
> `SECO_intento2_descartado.md` (sin commitear), como el del intento 1.
>
> **Resumen:** §6.1 PASS (grupo/preset propios, 0 conflictos, sin spawn). §6.2 PASS (señuelos
> re-verificados por hash, sin reconstruirlos). §6.3 PASS (grep 0, espía `is`, lector de presets,
> barrera `False`). §6.5 PASS: la corrida real termina en `PUBLISHED` con `success=true` y el log
> atribuido (fix #1139); lista blanca = una sola entrada, `overwrite\CalienteTools\BodySlide\Log_BS.txt`.
> §6.4 PASS: la restauración §9 repone las 7 capas **y** `mo2\profiles\N1\` + `mo2\ModOrganizer.ini`
> desde las copias de §4.6, y la verificación contra el inventario nuevo da `ok=true` sin errores.
>
> **Arnés vigente para los escenarios (hash global de sus archivos): `2a261d3cb8507ea2d633bae9649cc0a3d092039fd93278c911c72515c70a6cdf`.**

---

## 0. Verificaciones previas

| Verificación | Resultado |
|---|---|
| `git fetch origin` en el worktree | OK. Falló solo el ref colateral `refs/remotes/origin/arena/3e28f113-sky-claw`; no se usa. |
| `origin/main` | `127e505d83ef415155de702fc1cfd383b4c8a91f` — enmienda (3) del preregistro N1 (#1146) |
| `git merge-base --is-ancestor abfaaa44 origin/main` | **exit 0** (#1101, PR 3c) |
| `git merge-base --is-ancestor a1d3af5f origin/main` | **exit 0** (#1139, atribución del `Log_BS.txt` bajo MO2) |
| `git merge-base --is-ancestor 127e505d origin/main` | **exit 0** (#1146, enmienda (3)) |
| Sincronización | `git merge origin/main --no-ff` → `11047f59`; **sin rebase ni force-push** |
| `SECO.md` anterior | renombrado a `SECO_intento2_descartado.md` (sin commitear) |
| Leído completo | `AGENTS.md`; [PREREGISTRO.md](PREREGISTRO.md) con encabezado (enmiendas 2 y 3), §2.4, §2.5, §2.6, §3, §4 (incluido 4.6), §6 (incluida la regla de builds manuales), §9 y §11 |

---

## 1. Exe nuevo y bridge (§2.5 y §3)

| Dato | Valor |
|---|---|
| `main_sha` | `127e505d83ef415155de702fc1cfd383b4c8a91f` |
| `SETUPTOOLS_SCM_PRETEND_VERSION` | `0.0.0+g127e505d` (solo en la terminal del build; retirada al terminar) |
| Receta | `git archive --format=tar <main_sha>` → `python scripts/build_controlado.py --prepare-venv bvenv --profile base` → `python -m PyInstaller sky_claw.spec --clean --noconfirm` con ese venv |
| Python / PyInstaller | 3.11.9 / 6.22.3 |
| `source_archive_sha256` / bytes | `39af26eb267d82610fd7b2a7f4ba33fff6d30c4c17dea75fa2d97548598556c1` / 56.320.000 |
| `spec_sha256` | `05850ae532ee19d937062c6af836b0b543ec9cbc28eec3dbf2e38dabd63bd420` |
| `build_log_sha256` | `4879291e88f22e079503fc80d04a4b62c8f3d87f4d2b2c59ab1b3a16f68dcb8c` (`build_rc=0`) |
| **`exe_sha256` / `exe_bytes`** | **`ce6fc1f2c40ee5c6559d7290ab53f5d3ed9d522daa7f59f6fc36a644dcf26b55` / `56.432.264`** |
| Exe instalado | `G:\SkyClaw_Rigs\BodySlide_Rig\exe_127e505d\SkyClawApp.exe` (mismo SHA-256 y bytes) |
| Bridge reinstalado | `--mode install-vfs-bridge --mo2-root <rig>\mo2` con `SKYCLAW_ISOLATED=1` y HOME del rig; `worker_executable` = exe nuevo; `rc=0` |
| **`bridge_config.json` SHA-256** | **`43c589f948658f406504f7b3798e5d6a5df83456d235e2cbd70921ef6e702e17`** |
| **`bundle_digest`** | **`40023718f8b95b62a4d224f68399422c52c50dc3ffb822dbccefbc92b1b742eb`** |
| Artefactos junto al exe | `procedencia.txt` (SHA-256 `8a8887b0e38b73b6e4a9cad32a116a6b4ce5346209ec2632462f5a9943ae2f7f`), `MANIFIESTO.sha256` (SHA-256 `d21ffc2c3c97d676d096ba606e22257b71046a6d243a62699ffb828529c452ec`, verificado), `build_pyinstaller.log` |

El log del build contiene rutas del perfil de Windows: queda junto al exe, **fuera del repo**, y no
se commitea. El tamaño (~56,4 MB) es el esperado con el perfil `base` (sin `numpy`/`pillow`).

---

## 2. Preparación (§4)

1. **Reutilización verificada** del seco anterior: el mod `Sky-Claw N1 Catalogo` conserva sus dos
   archivos y hashes (`SliderGroups\skyclaw_n1.xml`
   `15238994c9b9ea0bec356db2d6900c076d8fc4000861cf56a726c4b9b46375c7` 147 B;
   `SliderPresets\skyclaw_n1.xml`
   `30b933881bf4f128d5a87bd9ebf0817393cb40461c8b1e206ac46aaf551919ee` 2.418 B) y los señuelos P/F
   conservan sus hashes (tabla §3.2). Perfil `N1` presente y normalizado.
2. **Prioridad de capas (aclaración de §3):** en `modlist.txt` (MO2 escribe de mayor a menor
   prioridad) la **primera línea habilitada** es `+Sky-Claw BodySlide Output`; en la tupla de
   prioridad creciente de `read_enabled_mods` es la última
   (`Scratch | CBBE | BodySlide | Sky-Claw N1 Catalogo | Output`). Nada tapa la salida.
3. **Sin pendientes de PR 2:** `Output`/`Scratch`/`overwrite` vacíos; sin journals, cuarentena,
   `*.rollback-*` ni `mo2\.skyclaw`; `Config.xml`/`BodySlide.xml`/`BuildSelection.xml` con sus hashes
   base (`decc27d4…`, `882f4cca…`, `83be048a…`); sin procesos del rig; `Data\CalienteTools` ausente.
4. **Arranque de preparación de MO2** (una vez, con entorno aislado y vía explorer): MO2 2.5.2 rev
   `9c130cbf`, USVFS 0.5.6.1, juego en `…\BodySlide_Rig\skyrim`; cierre limpio; sin cambios en el
   mod ni en las capas. Fue el **último arranque antes de §4.6/inventario**.
5. **§4.6 — copias de metadatos de MO2** (con MO2 cerrado, a `G:\SkyClaw_Rigs\BodySlide_Rig\mo2_metadatos_4_6\`,
   fuera de `mo2\` y de las capas; 11 archivos, copia == original verificada, **no se commitean**):

| Archivo copiado | Bytes | SHA-256 |
|---|---|---|
| `ModOrganizer.ini` | 7.373 | `8eee6294ee0801d457d82d87e98a7f5f33d3247dff5f80201eac9e6d1da73f0a` |
| `profiles\N1\archives.txt` | 421 | `30297693f4e08bdcc1536a0b78d19f78f86f29437087a3da6a957f4dc273c1c9` |
| `profiles\N1\initweaks.ini` | 36 | `c35e72b526cf46723f3559435de33c388f431966e48f66dfb6556283609cd27c` |
| `profiles\N1\loadorder.txt` | 271 | `e95b8fae0db24571c127d908db8d2bb9469f74c03961a37c46a39dc8c8244ba1` |
| `profiles\N1\lockedorder.txt` | 59 | `9962fbb07e4c40c4c39b6fe7cedf3f1527cdda5ad0a60d7d53a872b5ae52812d` |
| `profiles\N1\modlist.txt` | 408 | `bf3c94e37bb54f3ed0a2af84816bca11012c1651b57d14c82ba9bcf4674b3842` |
| `profiles\N1\plugins.txt` | 199 | `3ba21e174d224909d407ab08f42c643213cdfa9ebc2a940899d7e94eb41086c6` |
| `profiles\N1\settings.ini` | 85 | `254cb0319c188dff24ed91d7b6e99adfa2264e7ce1e04127970d404d6ae8deb6` |
| `profiles\N1\skyrim.ini` | 1.895 | `c093c6de43cf678657903432ea3033e8ccaf80a14f53a5f92a59cf2117b11e84` |
| `profiles\N1\skyrimcustom.ini` | 4.917 | `e60c8beb7b74eb808adc103e7b0f0c7119d760927e47292c7ffdc52da4d4004a` |
| `profiles\N1\skyrimprefs.ini` | 3.597 | `38e93bea5cc5482dcfe4d06f06d41b0d870a0e8743d39c9a817e90f0cd54f912` |

6. **Inventario nuevo (§4.5), inmediatamente después de §4.6 y sin volver a abrir MO2 en el medio**
   (todos los archivos de las 7 capas; 168,7 s). `ESTADO_INICIAL.json` = **`e1d08da41c4fbaac9dd0fa337a8ff197f9b06140aaf19e6cace76aa04805264f`**
   (`schema: bodyslide-rig-n1-estado-inicial-v2`); los hashes del inventario coinciden con los de las
   copias de §4.6 (`perfil_archivos` y `ModOrganizer.ini`).

| Capa | Archivos | Bytes | Mallas | Manifiesto SHA-256 |
|---|---|---|---|---|
| `mod:BodySlide and Outfit Studio` | 273 | 83.598.836 | 9 | `7faf58af1c6876812b9b41a44bce8934fbd4afe5ee3c12fa2af9b236d4dc5df2` |
| `mod:CBBE` | 83 | 199.404.065 | 37 | `90d20fd530bc2406bc6c3e314dc69bc1da449abc6bc2ffcf5d8fbeb22a1928d3` |
| `mod:Sky-Claw N1 Catalogo` | 2 | 2.565 | 0 | `91e0d85741c7292a61e62fbd7d9371b781e6b1afff04e8e7975c3a671158cccf` |
| `mod:Sky-Claw BodySlide Output` | 0 | 0 | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `mod:Sky-Claw BodySlide Scratch` | 0 | 0 | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `overwrite` | 0 | 0 | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `data` (`skyrim\Data`) | 22.987 | 18.598.632.046 | 4.825 | `eca8b7758467389d30a86c434e3093adf939f6f6cd2e6c28e63b2c64ab7a6954` |

---

## 3. Seco (§6) — 5/5 PASS

### 3.1 §6.1 — Grupo y preset — PASS

Script de seco aparte
`G:\Tests_Agentes\lead\bodyslide_rig_n1\seco_lead\seco_n1_enmienda.py`
(SHA-256 `28487ae5f9d6d3ce5135b6406a3ce814df4a8e55ee4a832b2267cb45443237e8`), informe
`…\seco_lead\tmp_enmienda3\informe.json` (SHA-256
`6ebc8de72ed6b4e293498ea7cb584d8353fe162792ebd578f9f4748d66d6f07f`). Corrió con
`SKYCLAW_ISOLATED=1`, HOME del rig, código de `origin/main`, **sin spawn** (0 procesos antes/después;
staging de prueba bajo `G:\Tests_Agentes\…`; no tocó el rig).

- procedencia del catálogo de la vista: `catalogo:v1:73f23d8f0e2d039f5f5144b22de8a537fd082b4fedd691560b7c540e4c6371c8`,
  con los dos archivos de `Sky-Claw N1 Catalogo` entre sus fuentes.
- `preset_verificado("SkyClaw N1", "SkyClaw N1")` → **`True`**.
- grupo `SkyClaw N1`: **1 miembro (`CBBE Body`)**, `conflictos = []`, salidas
  `…/femalebody_0.nif` y `…/femalebody_1.nif` (2).
- `_preparar_catalogo` **no** da `CONFLICT_IN_GROUP`: manifiesto con `preset_verified=True`,
  `nif_requeridos=2`, procedencia de la copia. Control negativo `SkyClaw-N1-Inexistente` →
  `PRECONDITION_FAILED` con el mensaje de preset no verificado.

### 3.2 §6.2 — Señuelos — PASS (re-verificación por hash)

No se reconstruyeron (la tarea lo permite: «alcanza con re-verificar sus hashes»); se re-verificaron
los 4 archivos contra los valores del seco anterior, todos coinciden:

| Señuelo | Archivo | Bytes | SHA-256 |
|---|---|---|---|
| P | `senuelo_proyecto\SliderSets\senuelo.osp` | 25.543 | `73755a333eac5ba9052fc5577287f847d83daa36066f6670fe02893a784629ce` |
| P | `senuelo_proyecto\SliderGroups\senuelo.xml` | 156 | `d9f04fb13bc9d1c9e99d02939f5c096316f45a5870cd16c297b60a38ac8387d7` |
| F | `senuelo_data\SliderSets\skyclaw_senuelo_f.osp` | 25.543 | `1e3e92edd7c7ba00f4adb695fc9b32453c9afd4d189253db5b08f8eb75ee0cac` |
| F | `senuelo_data\SliderGroups\skyclaw_senuelo_f.xml` | 156 | `128fe61db14041fb6c65e8d638b1fbdc634f6d88204e78d5ad894e71439c36d8` |

Se mantiene la regla de §6: en este seco **no se hizo ningún build manual de BodySlide**; los
señuelos siguen fuera de las capas y sin activar (F sin copiar al `Data` físico).

### 3.3 §6.3 — Parches del arnés — PASS

Arnés local no commiteado (`G:\Tests_Agentes\lead\bodyslide_rig_n1\harness\`). `fixtures.json`
SHA-256 `6b28d4b8d05636d027b46410d5925de13aabf1e40f2f5e2d919cd8ec2efb29a8`.

| Verificación | Resultado |
|---|---|
| Hashes del arnés | `harness.py` `22be28c93f8ab56080f304d1cabb4b2e774d6e97675acb2802ee8c019bb66e5c`; `orquestador.py` `2d2d7bf46a44e53274b3ce9a594afdb9de84a9d3132a6ff8232c0e5d61fa5ebc`; hash global `2a261d3cb8507ea2d633bae9649cc0a3d092039fd93278c911c72515c70a6cdf` |
| `grep` de §6.3 (`ManifiestoArtefactos`, `preset_verified=`, `_preparar_catalogo`, `evaluar_veredicto`) | **0 coincidencias** (los tokens se arman por concatenación) |
| Espía `run_batch` | pasa al original los **mismos objetos**: `args is` = True, `kwargs is` = True; registra `manifest`, `preset_verified`, `project_path`, `staging`, `target` |
| Lector de presets | `N1-X-1` → `{"SkyClaw N1": "SkyClaw-N1-Inexistente"}`; `N1-1`/`N1-P-1`/`N1-F-1` → `{"SkyClaw N1": "SkyClaw N1"}`, exacto en los cuatro |
| Parches literales de §2.2 | barrera solo en memoria; `identidad_de_maquina = lambda: MAQUINA`; `MAQUINA = "rig-n1-body-slide-2026-12"`; `quiet_verified=True`; lanzador brokered/destino/lock TTL 30 s directos; lector de presets; espía de solo lectura; **sin** wrapper de inyección |
| Barrera en archivo del repo | `_CONTENCION_BODYSLIDE_VERIFICADA = False` (releído; `es_false=True`) |
| `main_sha` del fixture | `127e505d83ef415155de702fc1cfd383b4c8a91f`; exe `ce6fc1f2…` / 56.432.264 |

### 3.4 §6.4 — Restauración (§9, con las copias de §4.6) — PASS

Después de la corrida real de §6.5, con MO2 cerrado: reconciliadores reales de arranque sin journals
pendientes; restauración de los tres XML del mod BodySlide; retiro de `Log_BS.txt`; vaciado de
`Output`/`Scratch`/`overwrite`; sin `mo2\.skyclaw`; sin cuarentena; **reposición de
`mo2\profiles\N1\` (sin archivos de más ni de menos) y `mo2\ModOrganizer.ini` desde las copias de
§4.6**, byte a byte (`coincide_con_copias: true`).

Evidencia del problema que la enmienda (3) resuelve: durante la corrida, MO2 vació
`profiles\N1\archives.txt` (quedó `e3b0c442…`) y reescribió `ModOrganizer.ini`
(`8eee6294…` → `c04515c9…`); la restauración los repuso y la verificación final quedó:

```json
{"ok": true, "errores": [], "capas_ok": {"mod_body_slide": true, "mod_cbbe": true, "mod_catalogo": true,
 "mod_output": true, "scratch": true, "overwrite": true, "data": true}}
```

`estado_antes.json` y `estado_despues.json` de la corrida son idénticos
(`962d0e4b404959d43e766dfa661d77ecbfb0fceb76eb04ef154dc93bf83997bc`): el rig volvió exactamente al
estado inicial, capas y metadatos.

### 3.5 §6.5 — Corrida real y lista blanca — PASS

Corrida real por el camino completo (broker + MO2 con perfil `N1` + worker congelado + BodySlide 6.2.0
real), con el exe de §1 (incluye #1139). Resultado del servicio (`resultado_servicio.json`):

```
estado: PUBLISHED   success: true   message: ""   duracion: 29,33 s
payload: {"success": true, "message": "", "return_code": 0, "published_shadowed": []}
```

El log quedó atribuido (requisito de `SUCCESS` del runner, único camino a `PUBLISHED`) y el log de la
corrida, capturado desde el `overwrite`, muestra:

```
BodySlideAppBuild.cpp(1367): Command-line build: 1 outfit(s) belong to the specified group(s).
BodySlideAppBuild.cpp(969): Processing 'CBBE Body' (1 of 1)...
BodySlideAppBuild.cpp(1496): All command-line build sets processed successfully!
```

Manifiesto del espía (`manifiesto.json`): `nif_rutas` = las dos
`meshes/actors/character/character assets/femalebody_{0,1}.nif`, `nif_requeridos=2`,
`procedencia = catalogo:v1:73f23d8f…`, `verificado=true`, `preset_verified=True`,
`project_path` = la copia fija. Publicado en el mod de salida (exactamente lo certificado):

| Capa | Acción | Ruta |
|---|---|---|
| `mod_output` | agregado | `meshes/actors/character/character assets/femalebody_0.nif` |
| `mod_output` | agregado | `meshes/actors/character/character assets/femalebody_1.nif` |
| `mod_output` | agregado | `.skyclaw/bodyslide_ownership.json` |

**Lista blanca observada (cambios fuera del mod de salida) — única entrada:**

| Capa | Acción | Ruta |
|---|---|---|
| `overwrite` | **agregado** | `CalienteTools/BodySlide/Log_BS.txt` (2.023 B, SHA-256 `b15d0fb7916638b462e382d2e8e0c473b1f5428f0d364c6b40bf54dfa12cecf4`) |

Ningún `.nif`/`.tri` cambió fuera del mod de salida; `CBBE`, `Sky-Claw N1 Catalogo`, scratch y `Data`
sin cambios; `published_shadowed=[]`.

---

## 4. Hashes para el sello (§11)

| Campo | Valor |
|---|---|
| `fecha_hora_sello_local` / `_utc` | `COMPLETAR AL SELLAR` (no se selló) |
| `main_sha` | `127e505d83ef415155de702fc1cfd383b4c8a91f` |
| `exe_sha256` / `exe_bytes` | `ce6fc1f2c40ee5c6559d7290ab53f5d3ed9d522daa7f59f6fc36a644dcf26b55` / `56.432.264` |
| `bridge_config_sha256` / `bundle_digest` | `43c589f948658f406504f7b3798e5d6a5df83456d235e2cbd70921ef6e702e17` / `40023718f8b95b62a4d224f68399422c52c50dc3ffb822dbccefbc92b1b742eb` |
| `grupo` / `preset` | `SkyClaw N1` / `SkyClaw N1` |
| `estado_inicial_json_sha256` | `e1d08da41c4fbaac9dd0fa337a8ff197f9b06140aaf19e6cace76aa04805264f` |
| manifiestos por capa | los 7 de la tabla §2.6 |
| `metadatos_mo2_sha256` | los 11 de la tabla §2.5 (`profiles\N1\*` + `ModOrganizer.ini`) |
| `senuelos_sha256` | P: `73755a33…629ce`, `d9f04fb1…387d7`; F: `1e3e92ed…e0cac`, `128fe61d…c36d8` |
| `config_xml_con_senuelo_sha256` | `d4d976327bd0806659f50e1552d4b16d44260776078fd0baae6340c9db33d96e` (6.005 B) |
| `seco_sha256` (`SECO.md`) | `COMPLETAR AL SELLAR` (hash de este archivo al sellar) |
| `barrera_en_archivo` | `False` (releído; `bodyslide_service.py` sin tocar) |
| `worktree_git_status` | sin commitear: `ESTADO_INICIAL.json`, `sha256sums/`, `SECO.md`, `SECO_intento1_descartado.md`, `SECO_intento2_descartado.md`, `prep__mo_interface.log` |
| `procesos_previos` | ninguno (sin MO2/BodySlide/OutfitStudio/SkyClawApp) |
| `hash_del_preregistro` | `COMPLETAR AL SELLAR` |

---

## 5. Incidentes y desvíos

1. **Bugs de presentación propios del arnés, corregidos después de la corrida (no afectan la corrida
   ni la evidencia):** (a) `publicado_nif` se calculaba con `f[0]` sobre cada ruta (daba lista vacía);
   (b) el chequeo del modo seco comparaba contra la cadena `"SUCCESS"` en vez del estado terminal del
   servicio (`PUBLISHED` + `success=true`, criterio de §5.2). El resultado de la corrida ya estaba
   escrito en `resultado_servicio.json`/`cambios.json`; se agregó `whitelist_corregido.json`
   (SHA-256 `d7ef6d918d2d8f80ec3dc92cc3bbeebecbfceb39957c90af4f985a6f408efc7a`) derivado de
   `cambios.json`, y `fixtures.json` se regeneró con el hash final del arnés. No se reintentó la
   corrida.
2. **No hubo escrituras en el `Data` físico** en este seco: no se hicieron builds manuales de
   BodySlide (solo re-verificación de hashes de los señuelos); `Data` quedó idéntico al inventario.
3. **Log del build** con rutas del perfil de Windows: junto al exe, fuera del repo, no se commitea.
4. **Ruido de cierre del broker:** el pipe del bridge registra un `ConnectionResetError` al bajar MO2;
   el worker había terminado limpio (`exit_code=0`, `job_empty=True`) y no afectó nada.
5. **Nada se commiteó**: ni `SECO.md`, ni `ESTADO_INICIAL.json`, ni `sha256sums/`, ni las copias de
   metadatos de §4.6, ni logs con rutas del perfil de Windows.

---

## 6. Estado final del rig

| Comprobación | Resultado |
|---|---|
| Capas (7) vs inventario nuevo | **todas iguales** (hash completo, incluido `Data` 18,6 GB) |
| `mo2\profiles\N1\` y `mo2\ModOrganizer.ini` | **byte a byte iguales a las copias de §4.6** (11/11) |
| `Output` / `Scratch` / `overwrite` | vacíos |
| Journals / cuarentena / `mo2\.skyclaw` / `*.rollback-*` | ninguno |
| Procesos del rig | ninguno |
| Perfil `N1` y mod `Sky-Claw N1 Catalogo` | presentes (mismos hashes); prioridad de Output = mayor |
| Señuelos | P en `senuelo_proyecto\`; F en `senuelo_data\`; fuera de capas, sin activar |
| Bridge | reinstalado; `worker_executable` = `exe_127e505d\SkyClawApp.exe` |
| `Data\CalienteTools` | ausente |

---

## 7. Reproducción

```powershell
# Exe: git archive 127e505d + venv controlado + PyInstaller; instalación y bridge
G:\Tests_Agentes\lead\bodyslide_rig_n1\scripts\build_exe_n1_enmienda3.ps1
<exe>\SkyClawApp.exe --mode install-vfs-bridge --mo2-root G:\SkyClaw_Rigs\BodySlide_Rig\mo2

# Última apertura de preparación de MO2 (después: §4.6 + inventario, sin reabrir MO2)
G:\Tests_Agentes\lead\bodyslide_rig_n1\scripts\prep_03_abrir_mo2_enmienda3.ps1
G:\Tests_Agentes\lead\bodyslide_rig_n1\exe_127e505d\bvenv\Scripts\python.exe `
  G:\Tests_Agentes\lead\bodyslide_rig_n1\scripts\prep_05_inventario_enmienda3.py

# Seco §6.1 (catálogo, sin spawn)
G:\Tests_Agentes\lead\bodyslide_rig_n1\exe_127e505d\bvenv\Scripts\python.exe `
  G:\Tests_Agentes\lead\bodyslide_rig_n1\seco_lead\seco_n1_enmienda.py `
  G:\Tests_Agentes\lead\bodyslide_rig_n1\seco_lead\tmp_enmienda3 N1

# Seco §6.3/§6.5/§6.4 (arnés local)
$py = 'G:\Tests_Agentes\lead\bodyslide_rig_n1\exe_127e505d\bvenv\Scripts\python.exe'
$h  = 'G:\Tests_Agentes\lead\bodyslide_rig_n1\harness\orquestador.py'
& $py $h --modo fixtures
& $py $h --modo whitelist
& $py $h --modo estado
```

Evidencia cruda local (no se commitea): `G:\Tests_Agentes\lead\bodyslide_rig_n1\seco\` (incluye
`corrida_real\`), `…\seco_lead\tmp_enmienda3\`, `…\exe_127e505d\` y las copias de §4.6 en el rig.
En el repo quedan, sin commitear, `ESTADO_INICIAL.json`, `sha256sums/*.sha256`,
`prep__mo_interface.log`, `SECO.md` y los dos `SECO_intento*_descartado.md`.

---

## Anexo A — Contenido exacto de los dos XML de `Sky-Claw N1 Catalogo` (sin cambios)

`CalienteTools\BodySlide\SliderGroups\skyclaw_n1.xml` (147 B, UTF-8 sin BOM, LF):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<SliderGroups>
    <Group name="SkyClaw N1">
        <Member name="CBBE Body"/>
    </Group>
</SliderGroups>
```

`CalienteTools\BodySlide\SliderPresets\skyclaw_n1.xml` (2.418 B, UTF-8 sin BOM, LF): `<Preset
name="SkyClaw N1" set="CBBE Body">` con `<Group name="SkyClaw N1"/>` y copia literal de los 42
`SetSlider` de `CBBE Curvy`. Contenido idéntico al del intento 2 (ver
`SECO_intento2_descartado.md`, Anexo A); su SHA-256 es
`30b933881bf4f128d5a87bd9ebf0817393cb40461c8b1e206ac46aaf551919ee`.

## Anexo B — Evidencia principal del intento 3

| Artefacto | SHA-256 |
|---|---|
| `ESTADO_INICIAL.json` | `e1d08da41c4fbaac9dd0fa337a8ff197f9b06140aaf19e6cace76aa04805264f` |
| `seco_lead\tmp_enmienda3\informe.json` | `6ebc8de72ed6b4e293498ea7cb584d8353fe162792ebd578f9f4748d66d6f07f` |
| `seco\fixtures.json` | `6b28d4b8d05636d027b46410d5925de13aabf1e40f2f5e2d919cd8ec2efb29a8` |
| `seco\corrida_real\resultado_servicio.json` | `091a83bd707bfd754f678c1a75dd5a188566f1ed8d71b7e75f4df26654d9b436` |
| `seco\corrida_real\manifiesto.json` | `0da0fdb43d93d069590b0dc378fafd6fc14431d797d7fb7115e7e0b3f34a28de` |
| `seco\corrida_real\cambios.json` | `7d3831c7a1594b6b8466ebcd9433e73f9ca37f5f0bc9ab630731ae5f442b6f9d` |
| `seco\corrida_real\whitelist.json` | `c4227bc093954e3675d8fc677bd1fcb5ea56856dfa55a4b8661ef95dd0a84cdc` |
| `seco\corrida_real\whitelist_corregido.json` | `d7ef6d918d2d8f80ec3dc92cc3bbeebecbfceb39957c90af4f985a6f408efc7a` |
| `seco\corrida_real\restauracion.json` | `41e71f7860964e123e62675b6138ce37df4103f47d66ddabe12977a55fce2adb` |
| `seco\corrida_real\estado_despues.json` | `962d0e4b404959d43e766dfa661d77ecbfb0fceb76eb04ef154dc93bf83997bc` |
| `seco\corrida_real\logs\BodySlide__Log_BS.txt` | `b15d0fb7916638b462e382d2e8e0c473b1f5428f0d364c6b40bf54dfa12cecf4` |
