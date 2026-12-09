# SECO — Rig real BodySlide N1

> **Estado: SECO DETENIDO EN §6.1 — no se selló, no se preparó el rig, no se reinstaló el bridge
> y no se corrió ningún escenario (`N1-X-1`, `N1-1`, `N1-P-1`, `N1-F-1`).**
>
> **Motivo (regla 5 del pedido).** El [preregistro](PREREGISTRO.md) §3 fija que el grupo salga de
> `CBBE.osp` (CBBE 2.0.3) y §6.1 exige que `preset_verificado` dé `True` **y que el grupo no tenga
> conflictos**. Medido sobre la vista del perfil `PR2` (equivalente al `N1` que se iba a crear) con el
> código de `origin/main`: **los dos únicos grupos que declara CBBE (`CBBE` y `CBBE Bodies`) tienen
> los mismos 2 conflictos internos** (`femalebody_0.nif` y `femalebody_1.nif`, escritas por 7 outfits
> cada una). `_preparar_catalogo` devuelve `CONFLICT_IN_GROUP` **antes del spawn** para cualquier
> combinación grupo/preset. No hay por lo tanto grupo ni preset que puedan completar §3, y `N1-1`
> daría `CONFLICT_IN_GROUP` (FAIL de §5.2 → parada de §7) por el choque del grupo, no por lo que la
> serie mide.
>
> No se "arregló" el rig (no se agregó un mod, no se editó `CBBE.xml`, no se cambió el perfil). Las
> opciones quedan para el propietario en §6.
>
> Fecha del seco: 2026-12-08 (America/Montevideo). Base: `origin/main` = `229dab77` (HEAD del worktree).
> Esta versión del archivo reemplaza a la anterior (sin commitear, mismo bloqueo) y lo re-verifica con
> script e informe propios; **no se modificó ningún archivo del repo** (este `SECO.md` sigue sin
> commitear).

---

## 0. Verificaciones previas

| Verificación | Resultado |
|---|---|
| `git fetch origin` | OK. Falló solo el ref `refs/remotes/origin/arena/3e28f113-sky-claw` («reference already exists»); `origin/main` quedó en el commit esperado y no se usa. |
| `git merge-base --is-ancestor 229dab77 origin/main` | **exit 0** (contiene el PR #1134) |
| `git rev-parse origin/main` | `229dab77b574b914dda9b6853495b1ae15a4681b` |
| Worktree de evidencia | `E:\Skyclaw_Main_Sync\.worktrees\rig-n1`, rama `docs/bodyslide-rig-n1` en `229dab77` (ya existía, reutilizado); `git status --porcelain` = solo `?? docs/validation/2026-12-06_bodyslide_rig_n1/SECO.md` |
| Leído completo | `AGENTS.md`; [PREREGISTRO N1](PREREGISTRO.md) (versión de `origin/main`, con la «Actualización 2026-12-08»); preregistro de PR 2 (§3, §4.5, §10, §11), `RESULTADOS.md` y `ADDENDUM_2026-12-04.md` del [rig PR 2](../2026-12-04_bodyslide_rig_pr2/); brief de PR 3 (§4, D-E) |
| Rig | `G:\SkyClaw_Rigs\BodySlide_Rig` (el de PR 2 §3). El directorio de trabajo de la sesión (`G:\SkyClaw_R0_Rig_G`) **no** es el rig de esta ronda. |

---

## 1. §6.1 — Grupo y preset (BLOQUEANTE)

**Método.** Script de seco **aparte** (no es el arnés de escenarios):
`G:\Tests_Agentes\lead\bodyslide_rig_n1\seco_lead\seco_catalogo_lead.py`
SHA-256 `b31a4b00e2edb1bf5e43a0202c1a7c0826cba55ad263ece6c0a1f6682c8fada7`.
Corre con el código de `origin/main` del worktree (`sys.path` al worktree; `sky_claw` importado desde
ahí), `SKYCLAW_ISOLATED=1` y `HOME/USERPROFILE/APPDATA/LOCALAPPDATA` = `G:\SkyClaw_Rigs\BodySlide_Rig\home`.
Construye el catálogo con el mismo índice que la corrida (`_indexar_catalogo` + `construir_catalogo`)
sobre la vista del perfil `PR2` y ejecuta `_preparar_catalogo` sobre un staging de prueba **sin spawn**.
Informe crudo: `G:\Tests_Agentes\lead\bodyslide_rig_n1\seco_lead\tmp\informe.json`
SHA-256 `a5db313ffe27d781210c1b26e1ced4de12aeca7a942b6bf4a6f33db2f271237f`.

**No hubo spawn ni mutación:** ningún proceso `ModOrganizer`/`BodySlide`/`OutfitStudio`/`SkyClawApp`
antes ni después; sin `Log_BS.txt` nuevo (el único del rig es el del backup de C4); journals = 0;
`mo2\.skyclaw` ausente; `Output`/`Scratch`/`overwrite` con 0 entradas; `Config.xml`/`BodySlide.xml`/
`BuildSelection.xml` con sus hashes de base (`decc27d4…`, `882f4cca…`, `83be048a…`). El staging de
prueba vive bajo `G:\Tests_Agentes\…` (183 archivos, 209.116.755 B) y no toca el rig.
La barrera `_CONTENCION_BODYSLIDE_VERIFICADA` se leyó en el módulo importado: **`False`**
(`bodyslide_service.py` SHA-256 `7913e9ba6d5f287db3a83ad22082a89a0ffb72b47eeb28e91d3ca51b78564727`).

**Catálogo de la vista** (3 fuentes, todas del mod `CBBE` 2.0.3):

`procedencia = catalogo:v1:68ec19c5bed9c6b05402fcce63ed98f056ff38f0174073e9442169465ce27cca`

| Fuente (ruta virtual) | Capa | SHA-256 |
|---|---|---|
| `CalienteTools/BodySlide/SliderSets/CBBE.osp` | `CBBE` | `80573ccbc04f99d7afa2e441f02857cdb9248f1f9445cab538bdb4f781ec9ba2` |
| `CalienteTools/BodySlide/SliderGroups/CBBE.xml` | `CBBE` | `1636854aaecbc0d7ba80a687807e6095021b8bd2eac39c4cb2d31befd04613c4` |
| `CalienteTools/BodySlide/SliderPresets/CBBE.xml` | `CBBE` | `4b6015cd19d349a462bc5dc820f7c642d9ca8b4745328ddd35201cf4a5e7f937` |

(Los directorios de catálogo del mod `BodySlide and Outfit Studio` están vacíos; `skyrim\Data\CalienteTools`
no existe. Por eso la vista son esas 3 fuentes.)

| Grupo | Outfits | Conflictos internos | Presets verificados | Presets que pasan el contrato de nombres |
|---|---|---|---|---|
| `CBBE` | 13 | **2** | 14 | **12** |
| `CBBE Bodies` | 13 | **2** | **0** (ningún preset declara ese grupo) | 0 |

Conflictos de ambos grupos (los mismos, porque ambos grupos listan los mismos 13 outfits):
`meshes/actors/character/character assets/femalebody_0.nif` y
`…/femalebody_1.nif`, cada una escrita por **7 outfits**: `CBBE Body`, `CBBE Body Physics`,
`CBBE Body Special`, `CBBE NeverNude`, `CBBE NeverNude Physics`, `CBBE Underwear`,
`CBBE Underwear Physics`.

**Presets de CBBE (14) que declaran el grupo `CBBE`** — contrato del runner `^[a-zA-Z0-9_.\- ]+$`
(`_validar_preset`, `bodyslide_headless.py`; sin paréntesis, sin `/ \ ? :`, sin `.xml`, 1–128 chars):

Válidos (12): `- Zeroed Sliders -`, `CBBE Athletic`, `CBBE Chubby`, `CBBE Curvy`, `CBBE Fetish`,
`CBBE Fetish v2`, `CBBE Oppai`, `CBBE Petite`, `CBBE SevenBase`, `CBBE Slim`, `CBBE Strong`,
`CBBE Vanilla`.

Rechazados por contrato (2): `CBBE Curvy (Outfit)`, `CBBE Slim (Outfit)` (paréntesis).

**`_preparar_catalogo` sobre el staging de prueba (sin spawn):**

| Etiqueta | Grupo / preset | Estado devuelto | Mensaje (resumido) |
|---|---|---|---|
| propuesto | `CBBE` / `CBBE Curvy` | **`CONFLICT_IN_GROUP`** | «outfits del grupo 'CBBE' chocan: '…/femalebody_0.nif' la escriben CBBE Body, CBBE Body Physics, …» |
| alternativa | `CBBE` / `CBBE Vanilla` | `CONFLICT_IN_GROUP` | ídem |
| alternativa | `CBBE` / `- Zeroed Sliders -` | `CONFLICT_IN_GROUP` | ídem |
| control negativo | `CBBE` / `SkyClaw-N1-Inexistente` | `PRECONDITION_FAILED` | «el preset 'SkyClaw-N1-Inexistente' no está verificado para el grupo 'CBBE' (…)» |
| sin preset | `CBBE` / — | `CONFLICT_IN_GROUP` | el conflicto es del grupo, no del preset |
| grupo alternativo | `CBBE Bodies` / — | `CONFLICT_IN_GROUP` | mismos 2 choques |
| preset cruzado | `CBBE Bodies` / `CBBE Curvy` | `PRECONDITION_FAILED` | «no está verificado para el grupo 'CBBE Bodies'» |

**Conclusión.** No existe grupo sin conflictos ni preset verificado para un grupo sin conflictos; §3 y
§6.1 no se pueden completar con la base fijada. `N1-1` daría `CONFLICT_IN_GROUP` (FAIL de §5.2, dispara
la parada de §7) en vez de `PUBLISHED`; `N1-P-1` y `N1-F-1` arrastran el mismo choque del grupo base.
Único desenlace que no depende del conflicto: `N1-X-1`, que falla en la verificación del preset, antes
del chequeo de conflictos (`PRECONDITION_FAILED`, como exige §5.1).

---

## 2. Estado del rig al frenar (sin tocar)

| Comprobación | Resultado |
|---|---|
| Perfil `N1` | **no creado** (`mo2\profiles\N1` no existe; `selected_profile` sigue en `PR2`) |
| `mo2\mods\Sky-Claw BodySlide Output` / `…\Scratch` / `mo2\overwrite` | **vacíos** (0 entradas cada uno) |
| Journals de BodySlide (`home\.sky_claw\state\bodyslide_journal`) | directorio existente y **vacío** |
| Cuarentena (`bodyslide-meshes.cuarentena.json`) | **ninguna** |
| `mo2\.skyclaw` | **no existe** |
| `*.rollback-*` bajo `mo2\mods` | **ninguno** |
| `Config.xml` / `BodySlide.xml` / `BuildSelection.xml` del mod BodySlide | `decc27d4…0aa15` / `882f4cca…666b` / `83be048a…45f0` (baseline de PR 2) |
| Procesos MO2 / BodySlide / OutfitStudio / SkyClawApp | **ninguno** |
| `Log_BS.txt` fuera del backup | **ninguno** (el del backup `c4_residuos_2026-12-04` es residuo respaldado de PR 2) |
| Rig de Synthesis | no se corrió |
| Bridge | **no reinstalado**: sigue el de PR 2 (`bridge_config.json` SHA-256 `4d98c09c…80310`, `bundle_digest=24a1869e…256b0`, `worker_executable=exe_33fae74d`) |
| Log del HOME del rig | `home\.sky_claw\logs\sky_claw.log` (3.900 B) con `mtime 2026-12-08T16:05:28-03:00`, del smoke previo del exe nuevo; **este seco no escribió nada en el rig** |

Residuos benignos de PR 2 que quedan: `state\locks\locks.db` (12.288 B), `vfs_bridge\` vacío, 5 logs
`logs\workers\vfs-worker-*.log` y `mo2\plugins\skyclaw_bridge\__pycache__`. `backup\presentes` y
`backup\c4_residuos_2026-12-04` (107 archivos / 52.038.582 B) no se tocaron.

---

## 3. Pasos no ejecutados (serie frenada en §6.1)

| Ítem | Estado / motivo |
|---|---|
| §4.A — preparación (perfil `N1`, señuelos, inventario completo `ESTADO_INICIAL.json` + manifiestos por capa) | **NO EJECUTADA.** El sello necesita `grupo`/`preset` (§11) y la base de §3 no los admite; preparar antes de decidir arriesga basura y un inventario que habría que repetir si cambia la base. |
| §5.B — reinstalar el bridge con el exe nuevo | **NO EJECUTADO** (el exe está construido y verificado, §4, pero no se instaló). |
| §6.2 — los dos outfits señuelo se construyen con BodySlide GUI fuera del rig | **NO EJECUTADO**: dependen de «el mismo grupo de §3», que no existe. |
| §6.3 — grep del arnés, hash en `fixtures.json`, espía `is`, lector de presets por escenario | **NO EJECUTADO.** El arnés N1 no existe (el de PR 2 vive fuera del repo en `G:\Tests_Agentes\lead\bodyslide_rig_pr2\harness\`); sin grupo/preset de §3 no se pueden fijar los cuatro escenarios. Por diseño (§2.2) el lector devolvería `{"CBBE": "SkyClaw-N1-Inexistente"}` en `N1-X-1` y `{"CBBE": "<preset de §3>"}` en `N1-1`/`N1-P-1`/`N1-F-1`; **no se ejecutó**. |
| §6.4 — la restauración (§9) vuelve al estado inicial | **NO EJECUTADO** (no hay corrida ni arnés; el rig está en el estado inicial de PR 2). |
| §6.5 — lista blanca de cambios fuera del mod de salida | **NO EJECUTADO**: requiere una corrida real de BodySlide, que no se hace antes de sellar y con la serie bloqueada. |

---

## 4. Exe congelado reconstruido (construido y verificado; **no instalado**)

Construido en la sesión previa desde `229dab77` y re-verificado ahora contra `procedencia.txt`,
`MANIFIESTO.sha256` y el worktree:

| Dato | Valor |
|---|---|
| `main_sha` | `229dab77b574b914dda9b6853495b1ae15a4681b` |
| Método | `git archive --format=tar 229dab77` → `src_229dab77`; `python -m PyInstaller sky_claw.spec --clean --noconfirm` (PyInstaller **6.22.3**, Python **3.11.9**) |
| `source_archive_sha256` | `79a49279079e32567c90d2edf2e54311bd416bab9e014ddda58804a6aa0ecfaa` (verificado) |
| `spec_sha256` | `05850ae532ee19d937062c6af836b0b543ec9cbc28eec3dbf2e38dab63bd420` (== `sky_claw.spec` del worktree) |
| `build_log_sha256` | `c892a2a905370170d698fae92ad45edf33de6eac9210e0aaea81b6fbb9729d6a` |
| `exe_sha256` / `exe_bytes` | `f1fa941e16ef1c63c30a31a78c8b2728e33431b82ff8909e33c52a5c04af7067` / `56.410.913` |
| `build_rc` | `0` (63,7 s) |
| Artefactos | `G:\Tests_Agentes\lead\bodyslide_rig_n1\exe_229dab77\` (`SkyClawApp.exe`, `procedencia.txt`, `MANIFIESTO.sha256`, `build_pyinstaller.log`); `MANIFIESTO.sha256` re-verificado |

**Desvío a decidir (no bloqueante por sí solo):** el build usó un venv armado con `requirements.lock` +
`requirements-build.lock` de `origin/main` (sin extra `dev`), mientras que el exe de PR 2 se congeló con
el venv del checkout principal (`uv sync --extra dev`). Explica el tamaño: PR 2 = 81.455.719 B, N1 =
56.410.913 B (sin `numpy`/`Pillow`, que el ADR 0014 excluye del ejecutable congelado). Smokes previos:
`--help` OK y `--mode bodyslide-recovery --bodyslide-recovery-action status` rc=0 (no re-ejecutados acá).

---

## 5. Hashes para el sello (§11) — parcial

| Campo | Valor |
|---|---|
| `fecha_hora_sello_local` / `_utc` | `COMPLETAR AL SELLAR` |
| `main_sha` | `229dab77b574b914dda9b6853495b1ae15a4681b` |
| `exe_sha256` / `exe_bytes` | `f1fa941e16ef1c63c30a31a78c8b2728e33431b82ff8909e33c52a5c04af7067` / `56.410.913` (construido, **no instalado**) |
| `bridge_config_sha256` / `bundle_digest` | `COMPLETAR` (bridge **no reinstalado**; hoy tiene los de PR 2: `4d98c09c…80310` / `24a1869e…256b0`) |
| `grupo` / `preset` | **sin valor válido**: `CBBE` y `CBBE Bodies` tienen 2 conflictos; `CBBE Bodies` no tiene presets verificados |
| `estado_inicial_json_sha256` + manifiestos por capa | `COMPLETAR` (inventario no capturado: freno antes de preparar) |
| `senuelos_sha256` | `COMPLETAR` (señuelos no armados) |
| `config_xml_con_senuelo_sha256` | `COMPLETAR` |
| `seco_sha256` | `COMPLETAR AL SELLAR` (hash de la versión que se presente al sello) |
| `barrera_en_archivo` | `False` (releído el módulo importado desde el worktree) |
| `worktree_git_status` | `?? docs/validation/2026-12-06_bodyslide_rig_n1/SECO.md` (único archivo nuevo, sin commitear) |
| `procesos_previos` | ninguno (sin MO2/BodySlide/OutfitStudio/SkyClawApp) |
| `hash_del_preregistro` | `COMPLETAR AL SELLAR` |

---

## 6. Opciones para el propietario (ninguna aplicada)

1. **Agregar a la base un mod mínimo con un grupo sin conflictos y un preset que lo declare**
   (p. ej. un `SliderGroups` con el grupo `CBBE N1` y miembro único un outfit de `CBBE.osp`, y un
   `SliderPresets` con el preset propuesto declarando `CBBE N1`). Cambia la base de §3, la
   `procedencia` del catálogo y el inventario de §4.5; exige enmienda del preregistro y re-sello.
2. **Cambiar de mod de cuerpo/outfits** en el rig por uno cuyo grupo tenga un solo outfit construible.
   Cambia la base de §3 y todo el inventario.
3. **Enmendar el preregistro** para medir N1 sobre otro grupo sin conflictos de otro mod (con su preset
   verificado), ajustando §3/§5/§11. Requiere decisión explícita.
4. **Esperar la resolución de conflictos de PR 4** (`BuildSelection.xml` + GUI): hoy no hay camino para
   que un ganador llegue a BodySlide (brief PR 3, D-E). Implicaría re-diseñar N1 y su preregistro.
5. **No continuar con N1**: dejar el rig como está (el exe construido queda en `G:\…` sin instalar) y
   resolver primero el diseño en un PR de preregistro.

---

## 7. Reproducción

```powershell
# catálogo + _preparar_catalogo, sin spawn, con HOME del rig y SKYCLAW_ISOLATED=1
G:\Tests_Agentes\lead\bodyslide_rig_n1\venv\Scripts\python.exe `
  G:\Tests_Agentes\lead\bodyslide_rig_n1\seco_lead\seco_catalogo_lead.py `
  G:\Tests_Agentes\lead\bodyslide_rig_n1\seco_lead\tmp PR2
```

Evidencia cruda local (no se commitea): `G:\Tests_Agentes\lead\bodyslide_rig_n1\seco_lead\tmp\informe.json`
y el staging de prueba. El exe y su procedencia viven en `…\exe_229dab77\`. El arnés de escenarios de PR 2
(no reutilizado todavía) vive en `G:\Tests_Agentes\lead\bodyslide_rig_pr2\harness\`.
