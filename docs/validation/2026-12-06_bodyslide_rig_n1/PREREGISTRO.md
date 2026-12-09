# PREREGISTRO — Rig real BodySlide N1 (publicación certificada por PR 3)

> **Estado: SELLADO el 2026-12-09T16:08:11-03:00 (2026-12-09T19:08:11Z)**, con el seco de la
> enmienda (3) en PASS (5/5) y los campos de §3 y §11 completos. `PREREGISTRO.md.sha256` se calcula
> sobre este archivo commiteado. Después del sello este archivo no se edita: toda desviación
> posterior va a un `ADDENDUM_<fecha>.md` aparte. Antes del sello no se corrió ningún escenario.
>
> **Origen:**
> - [brief de PR 3](../../design/specs/2026-12-04-bodyslide-pr3-brief.md) §4 («Después: rig N1 chico
>   (preregistro corto)» y «Cierre de 3c»).
> - [Rig de PR 2](../2026-12-04_bodyslide_rig_pr2/RESULTADOS.md): N1 quedó **BLOCKED por PR 3**.
>
> Este preregistro reutiliza el rig, el arnés, la restauración y la evidencia de PR 2. Solo
> describe lo que cambia.
>
> **Actualización 2026-12-08 (antes del sello).** PR 4a (D-I, #1118 en adelante) agregó al camino con la
> barrera alta la resolución del preset elegido (`_resolver_preset` en `bodyslide_service.py`): sin lector
> de presets o sin elección guardada para el grupo, el servicio devuelve `PRECONDITION_FAILED` sin spawn, y
> un preset distinto del guardado también. El arnés de este borrador no pasaba ese lector, así que `N1-1`
> habría fallado por la elección y no por lo que mide, y `N1-X-1` habría rechazado el preset por no ser el
> elegido en lugar de por no estar verificado. Esta actualización agrega el lector al arnés (§2.2) y fija
> la elección de cada corrida (§5). No cambia ninguna hipótesis ni ningún criterio PASS/FAIL.
>
> **Enmienda 2026-12-08 (2), antes del sello: grupo propio de un outfit.** El seco
> (el `SECO.md` del intento del 2026-12-08, sin commitear) mostró que §3 no se podía completar.
> CBBE 2.0.3 declara solo dos grupos, `CBBE` y `CBBE Bodies`. Los dos tienen los mismos 13 outfits y
> los mismos dos conflictos internos: `femalebody_0.nif` y `femalebody_1.nif` los escriben 7 outfits
> cada uno. `_preparar_catalogo` devuelve `CONFLICT_IN_GROUP` antes del spawn para todo grupo y
> preset de CBBE. Elegir un ganador entre esos outfits es 4c (D-M del brief de PR 4), que todavía no
> existe. El propietario decidió (§2.4) medir N1 sobre un grupo propio de un solo outfit, `SkyClaw N1`,
> declarado por un mod mínimo del rig. Cambian §2, §3, §4 y §6.1. No cambia ninguna hipótesis ni
> ningún criterio PASS/FAIL de §5: lo que se mide sigue siendo que lo publicado es lo certificado.
>
> **Enmienda 2026-12-08 (3), antes del sello: log bajo MO2 y metadatos de MO2.** El segundo seco
> (sobre `9fec530a`, con su `SECO.md` sin commitear) pasó §6.1, §6.2 y §6.3 y dejó dos bloqueantes:
> - **A. El `Log_BS.txt` bajo USVFS.** BodySlide crea el log nuevo en el `overwrite` de MO2, y el runner
>   solo lo buscaba junto al exe. La corrida real de §6.5 construyó bien las dos mallas y terminó en
>   `EVIDENCE_INCOMPLETE`, así que `N1-1` habría fallado por eso y no por lo que mide (el mismo «log no
>   atribuible» de R-Q en PR 2). Se corrigió en el producto con #1139: el lanzador declara todas las
>   rutas físicas donde puede caer el log y el runner lo atribuye si cambió exactamente una. El exe
>   tiene que salir de un `main_sha` que incluya #1139 (§3).
> - **B. MO2 reescribe sus metadatos.** Al abrirse y cerrarse para la corrida, MO2 vació
>   `profiles\N1\archives.txt` y reescribió `ModOrganizer.ini` con su estado de UI. §9 no los reponía y
>   no había copia del `ModOrganizer.ini` del inventario. El propietario decidió (§2.6) copiarlos en la
>   preparación y reponerlos en §9.
>
> La enmienda también aclara una ambigüedad de §3: «último en prioridad» se aplicó como la mayor
> prioridad, que es lo que hace que nada tape la salida. Además, fija una regla para los builds
> manuales (§6) a partir del único desvío del seco que tocó el rig: un build manual de BodySlide sin `-t`
> escribió dos mallas en el `Data` físico. Se detectó, se retiraron y el `Data` volvió a su hash
> completo. Cambian §2, §3, §4, §6, §9 y §11. No cambia ninguna hipótesis ni ningún criterio PASS/FAIL
> de §5. El seco se repite completo: exe nuevo, inventario nuevo (§4.5) y lista blanca nueva (§6.5).
>
> **Esta ronda no levanta la barrera en el repo.** `_CONTENCION_BODYSLIDE_VERIFICADA` sigue en `False`
> en el archivo. Como en PR 2, el arnés la levanta solo en memoria y no se commitea.

---

## 1. Qué se mide y por qué ahora

PR 2 no pudo medir N1 porque no había un productor legítimo de `preset_verified=True` ni de
`ManifiestoArtefactos(verificado=True)`. PR 3 agregó ese productor, y es uno solo:
`_preparar_catalogo` en `sky_claw/local/tools/bodyslide_service.py`. El censo de
`tests/test_bodyslide_certificacion_censo.py` lo ancla. El servicio toma una copia fija del catálogo
y certifica el manifiesto con la procedencia de esa copia. Después la siembra como `ProjectPath` de
BodySlide (D-D).

Esta ronda mide dos propiedades en el rig real:

1. **N1.** Un job brokered con BodySlide 6.2.0 real, un preset verificado por la copia y el
   manifiesto que certifica el servicio termina en `PUBLISHED`. Al final, el mod de salida es igual
   al manifiesto, `Config.xml` queda byte a byte como antes y no queda ningún journal pendiente.
   **No se inyecta ni el manifiesto ni `preset_verified`.**
2. **D-D (cierre de 3c).** Lo que construye BodySlide es exactamente lo que certifica la copia. Un
   `ProjectPath` previo no lo cambia, y tampoco un catálogo puesto en el `Data` físico del juego.
   Hoy esto solo está verificado leyendo el código (brief, «Cierre de 3c»).

| Run | Escenario | Hipótesis |
|---|---|---|
| `N1-X-1` | Control negativo de preset | Un preset que no existe en la copia da `PRECONDITION_FAILED` sin spawn y sin tocar nada |
| `N1-1` | N1 | `PUBLISHED`; lo publicado es igual al manifiesto certificado |
| `N1-P-1` | `ProjectPath` señuelo previo | `PUBLISHED`; nada del proyecto señuelo se construye |
| `N1-F-1` | Catálogo señuelo en el `Data` físico | Lo publicado es igual al manifiesto, entre o no entre el señuelo a la copia |

**No se mide (declarado de antemano):**
- **`.tri`:** las corridas usan `build_morphs=False`. D-B solo declara el `.tri` como no verificado
  con `-tri`, y el catálogo todavía no lo predice.
- **A7 / `WRITE_OUTSIDE_STAGING`:** sigue sin emisor.
- **La rama real `HOLD_IDENTIDAD`:** se usa la identidad sintética de PR 2.
- **La superficie del agente:** se llama al servicio directo, igual que en PR 2.
  `estado_contrato` y `run_bodyslide_batch` quedan cubiertos por sus tests.
- **La GUI y `BuildSelection.xml`:** son PR 4.

---

## 2. Decisiones del propietario

**Resueltas el 2026-12-06.** El propietario aprobó las tres: la 1 con la reconstrucción del exe, la
2 y la 3 tal como se proponen abajo. Los puntos siguen como se redactaron al proponerlos.

1. **Exe congelado.** `exe_33fae74d` se construyó desde `251f35f4`, antes de PR 3. Propuesta:
   reconstruir el exe desde el `main_sha` del sello y reinstalar el bridge (cambia el
   `bundle_digest`), con la misma receta de PR 2 §3. La alternativa es mantener `exe_33fae74d`,
   declarando que el worker es anterior a PR 3. En ese caso hay que verificar antes que el contrato
   bridge/worker no cambió entre los dos SHAs.
2. **Reutilización del arnés de PR 2.** Se reutiliza con estos mismos parches en memoria:
   - barrera;
   - identidad sintética, con el valor nuevo `MAQUINA_SINTETICA = "rig-n1-body-slide-2026-12"`;
   - `quiet_verified=True`;
   - construcción directa de `BrokeredBodySlideLanzador`, de `DestinoDePublicacion` y del lock
     con TTL de 30 s;
   - **lector de presets (actualización 2026-12-08):** el arnés construye el servicio con
     `presets=` igual a una función sin argumentos que devuelve `{grupo: preset_elegido}`, con el grupo
     de §3 y el preset elegido que fija cada escenario (§5). Es el argumento que la app real llena desde
     la config (`bodyslide_presets`); el arnés no escribe la config del rig. No toca la verificación del
     catálogo ni el manifiesto.

   Se agrega un **espía de solo lectura** sobre `runner.run_batch` (review CodeRabbit #1106). El
   servicio guarda el manifiesto certificado solo en memoria: no sale en el payload, el journal de
   publicación se cierra al publicar y ningún log lo registra. El espía guarda en `manifiesto.json`
   `manifest.nif_rutas`, `manifest.nif_requeridos`, `manifest.procedencia`, `preset_verified` y
   `project_path`, y llama al `run_batch` original con **los mismos** `*args`/`**kwargs`, sin
   copiarlos ni modificarlos.

   **Se retira** el wrapper de A16 que agregaba `manifest=` y `preset_verified=`.
3. **Señuelo en el `Data` físico (N1-F).** Hace falta autorización para escribir dos archivos en
   `skyrim\Data\CalienteTools\BodySlide\` durante `N1-F-1` y retirarlos al restaurar. Así lo
   describe §5.4.
4. **Grupo propio de un outfit (enmienda 2026-12-08 (2)).** Resuelta el 2026-12-08: aprobada. Ningún
   grupo de CBBE 2.0.3 es construible sin elegir ganadores (4c). N1 se mide sobre `SkyClaw N1`, un
   grupo de BodySlide declarado por un mod mínimo del rig (§4.2) con un único miembro, el outfit
   `CBBE Body` de `CBBE.osp`, y sobre el preset `SkyClaw N1`, que declara solo ese grupo. Los
   grupos y presets propios son una función normal de BodySlide. El mod es parte de la base:
   entra al inventario (§4.5) y a la procedencia del catálogo.
5. **Receta del exe (enmienda 2026-12-08 (2)).** Resuelta el 2026-12-08: el exe se congela con la
   receta controlada de CI, `scripts/build_controlado.py --prepare-venv <dir> --profile base`, más
   `pyinstaller sky_claw.spec --clean` con ese venv, igual que el job de build de `ci.yml`. Esa
   receta instala solo desde los locks del `main_sha` y, por ADR 0014, el perfil `base` excluye
   `numpy`/`pillow`. Por eso el exe sale más chico que el de PR 2 (unos 56 MB contra 81 MB): el de
   PR 2 se congeló con el venv de desarrollo del checkout (PR 2, desvío 5). No es un desvío de N1.
   El árbol de `git archive` no trae `.git`, y la versión del proyecto sale de `hatch-vcs`, que sin
   `.git` no tiene de dónde leerla. Por eso, antes de `--prepare-venv` se fija
   `SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0+g<main_sha corto>` solo para esa terminal, como en
   `docs/compliance/REBUILD_WITH_MODIFIED_LGPL.md`. `build_controlado.py` la conserva al
   instalar el proyecto. El valor usado se anota en `procedencia.txt`.
6. **Metadatos de MO2 (enmienda 2026-12-08 (3)).** Resuelta el 2026-12-08: el estado inicial incluye
   `mo2\profiles\N1\` completo y `mo2\ModOrganizer.ini`, que MO2 reescribe al abrirse y cerrarse.
   Se copian en la preparación (§4.6) y §9 los repone byte a byte. Se descartaron dos alternativas:
   capturar el estado inicial después de un arranque de calentamiento, porque MO2 puede volver a
   reescribirlos en cada corrida, y sacarlos del estado estricto, porque `modlist.txt` y
   `archives.txt` deciden qué ve el VFS. El hallazgo A del mismo seco no requería una decisión de
   rig: se corrigió en el producto (#1139).

---

## 3. Base fijada

Igual que en PR 2 §3 salvo estos campos:

| Dato | Valor |
|---|---|
| `origin/main` (código certificado) | `127e505d83ef415155de702fc1cfd383b4c8a91f` (incluye #1101 `abfaaa44`, #1139 `a1d3af5f` y #1146 `127e505d`, la enmienda (3)) |
| Worktree de evidencia | `E:\Skyclaw_Main_Sync\.worktrees\rig-n1`, rama `docs/bodyslide-rig-n1`, sincronizado con `git merge origin/main --no-ff` (HEAD `11047f59`, sin rebase) |
| Exe congelado y `bridge_config.json` | Exe **reconstruido** (§2.1) desde `git archive <main_sha>` con la receta de §2.5 (venv de `scripts/build_controlado.py --profile base` + `pyinstaller sky_claw.spec --clean`), con `procedencia.txt`, `MANIFIESTO.sha256` y el log de build junto al exe; después se reinstala el bridge. Construido desde `127e505d` con `SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0+g127e505d`; instalado en `exe_127e505d\SkyClawApp.exe`. `exe_sha256` `ce6fc1f2c40ee5c6559d7290ab53f5d3ed9d522daa7f59f6fc36a644dcf26b55` / 56.432.264 B; `bundle_digest` `40023718f8b95b62a4d224f68399422c52c50dc3ffb822dbccefbc92b1b742eb`; `bridge_config.json` SHA-256 `43c589f948658f406504f7b3798e5d6a5df83456d235e2cbd70921ef6e702e17` |
| Perfil MO2 | **`N1`**: copia nueva de `PR2`, con el mod `Sky-Claw N1 Catalogo` (§4.2) habilitado y `Sky-Claw BodySlide Output` habilitado y con la **mayor** prioridad, para que nada lo tape. En `modlist.txt` es la primera línea habilitada (MO2 escribe el archivo de mayor a menor prioridad), y en la tupla de prioridad creciente de `read_enabled_mods` es la última. Esa es la palabra «último» de la redacción anterior (aclaración de la enmienda (3)) |
| Grupo y preset | Grupo **`SkyClaw N1`** y preset **`SkyClaw N1`** (§2.4), declarados por `Sky-Claw N1 Catalogo`. El seco tiene que mostrar que `copia.catalogo.preset_verificado("SkyClaw N1", "SkyClaw N1")` da `True`, que el grupo tiene un solo miembro (`CBBE Body`) y que no tiene `conflictos`. SHA-256 de los dos archivos del mod: `SliderGroups\skyclaw_n1.xml` `15238994c9b9ea0bec356db2d6900c076d8fc4000861cf56a726c4b9b46375c7`; `SliderPresets\skyclaw_n1.xml` `30b933881bf4f128d5a87bd9ebf0817393cb40461c8b1e206ac46aaf551919ee`. Verificado en el seco §6.1: `preset_verificado=True`, 1 miembro, 0 conflictos |
| Rig, MO2, USVFS, Skyrim, BodySlide | Los mismos de PR 2 §3 (`G:\SkyClaw_Rigs\BodySlide_Rig`, MO2 2.5.2, USVFS 0.5.6.1, BodySlide 6.2.0 con SHA-256 `356a6b79…`). Se re-verifican los hashes al sellar |
| Entorno | `SKYCLAW_ISOLATED=1` en todo proceso Sky-Claw del rig, con el HOME del rig; el rig de Synthesis no corre en paralelo |

---

## 4. Preparación (antes del seco y del sello)

1. Cerrar o restaurar todo lo pendiente de PR 2. No puede quedar ningún journal, cuarentena,
   `*.rollback-*` ni `mo2\.skyclaw`.
2. Crear el perfil `N1` como pide §3, con el mod mínimo `Sky-Claw N1 Catalogo` (§2.4). El mod tiene
   exactamente dos archivos:
   - `CalienteTools\BodySlide\SliderGroups\skyclaw_n1.xml`: un `<SliderGroups>` con un único
     `<Group name="SkyClaw N1">` y un único `<Member name="CBBE Body"/>`.
   - `CalienteTools\BodySlide\SliderPresets\skyclaw_n1.xml`: un `<SliderPresets>` con un único
     `<Preset name="SkyClaw N1" set="...">`, copia de los sliders de `CBBE Curvy` de
     `SliderPresets\CBBE.xml`, con el mismo `set` que ese preset y un único `<Group name="SkyClaw N1"/>`.

   Los nombres de archivo no pisan ningún archivo de CBBE (`indexar_ganadores` resuelve por ruta) y
   los dos nombres respetan el contrato de `_validar_preset`. Los señuelos de §5.3 y §5.4 declaran
   «el mismo grupo», es decir `SkyClaw N1`.
3. Vaciar `Sky-Claw BodySlide Output` y `Sky-Claw BodySlide Scratch`, y dejar el mod BodySlide con
   sus `Config.xml`/`BodySlide.xml`/`BuildSelection.xml` de base.
4. Armar los dos señuelos **fuera** de las capas del rig, sin activarlos (§5.3 y §5.4).
5. Tomar el inventario y los hashes del estado inicial con el script de PR 2 §4.5, **ampliado a
   todos los archivos** de cada capa y no solo a las mallas (review CodeRabbit #1106). Las capas son
   el mod BodySlide, `CBBE`, `Sky-Claw N1 Catalogo`, `Sky-Claw BodySlide Output`,
   `Sky-Claw BodySlide Scratch`, `overwrite` y el `Data` físico. Así, un `.osp`, un `.xml` o un `Config.xml` que cambie también se
   detecta en la regla de capas y en la restauración. `ESTADO_INICIAL.json` y los manifiestos por
   capa van a este directorio.
6. **Copia de los metadatos de MO2 (enmienda 2026-12-08 (3), §2.6).** Con MO2 cerrado y después de
   su último arranque de la preparación, copiar `mo2\profiles\N1\` completo y `mo2\ModOrganizer.ini`
   a una carpeta del rig fuera de `mo2\` y de las capas. Registrar el SHA-256 de cada archivo copiado
   en `ESTADO_INICIAL.json` y en §11. Las copias **no se commitean**: `ModOrganizer.ini` puede
   contener rutas del perfil de Windows. Al repo van solo sus hashes. Este paso va antes del
   inventario del paso 5 o junto con él, nunca después de otro arranque de MO2: los hashes del
   inventario y los de las copias tienen que coincidir.

---

## 5. Escenarios y criterios PASS/FAIL

Todos con `build_morphs=False` y un timeout de 300 s por orquestador. El daemon construye
`BodySlidePipelineService` y llama `ejecutar(group=…, preset=…, build_morphs=False)`.

**Regla común de capas.** Las corridas que terminan en `PUBLISHED` solo pueden cambiar, dentro de
`Sky-Claw BodySlide Output`, sus `.nif` y el manifiesto de propiedad
`.skyclaw/bodyslide_ownership.json`, que la publicación crea o reescribe
(`bodyslide_salida.py`, `MANIFIESTO_EN_EL_MOD`). Ningún otro archivo de ese mod puede aparecer ni
cambiar. Fuera de ese mod no puede aparecer ni cambiar ningún `.nif` o `.tri`, y cualquier otro
cambio tiene que estar en la lista blanca que fije el seco (§6). Si no está → corrida inválida y
parada (§8).

### 5.1 `N1-X-1` — control negativo de preset

Preset `SkyClaw-N1-Inexistente` con el grupo de §3. La elección guardada que devuelve el lector de
presets (§2.2) es ese mismo nombre, para que la resolución del preset elegido lo deje pasar y el rechazo
venga de la verificación del catálogo, que es lo que se mide.

- **PASS:** se cumplen las tres condiciones.
  1. Estado `PRECONDITION_FAILED` y `success=false`, con el mensaje de preset no verificado.
  2. No hubo spawn: ni proceso BodySlide ni `Log_BS.txt` nuevo.
  3. No queda ningún journal de config ni de publicación, y todas las capas siguen con sus hashes
     de antes.
- **FAIL:** cualquier spawn, cualquier mutación o cualquier otro estado.

### 5.2 `N1-1` — N1

El preset y el grupo son los de §3. La elección guardada que devuelve el lector de presets (§2.2) es el
preset de §3; lo mismo vale para `N1-P-1` y `N1-F-1`.

- **PASS:** se cumplen todas estas condiciones.
  1. Estado `PUBLISHED` y `success=true`.
  2. El conjunto de `.nif` del mod de salida (comparado con `lower()`) es **igual** a
     `nif_rutas` del manifiesto certificado, y su tamaño es `nif_requeridos`.
  3. La procedencia del manifiesto coincide con la que el arnés recalcula después de la corrida,
     con `construir_catalogo` sobre la vista del perfil. Esto prueba **solo** que el catálogo
     ganador (sets, grupos y presets que cubre la procedencia) es el mismo al certificar y al
     final. No prueba que la vista no haya cambiado en el medio: el re-indexado TOCTOU del servicio
     corre una sola vez después del build, un cambio revertido antes de ese control no se ve, y
     `ShapeData` no entra en la procedencia. RESULTADOS no puede afirmar más que eso.
  4. `published_shadowed` vacío.
  5. `Config.xml` del mod BodySlide byte a byte igual al de antes.
  6. `listar_publicaciones` vacío y ningún journal de config pendiente.
  7. Se cumple la regla común de capas.

  `nif_rutas`, `nif_requeridos` y la procedencia salen **solo** del `manifiesto.json` del espía
  (§2.2). Si falta, la corrida es inválida (§8): ni el payload, ni el journal de publicación, ni
  el log los conservan después de `PUBLISHED`.
- **FAIL:** toda corrida que incumpla **cualquiera** de las condiciones PASS, salvo que se cumpla
  una causa de invalidez de §8. Incluye un `PUBLISHED` que incumple otra condición (por ejemplo,
  un `.nif` de más publicado desde el staging rompe la condición 2) y cualquier otro estado. En
  particular, `EVIDENCE_INCOMPLETE`, `PUBLISHED_SHADOWED` o `HOLD_*` son FAIL de N1, no corridas
  inválidas. Todo FAIL de `N1-1` activa la parada de §7.

### 5.3 `N1-P-1` — `ProjectPath` señuelo previo

**Antes de la corrida:**
- `Config.xml` del mod BodySlide queda con `ProjectPath` apuntando a
  `G:\SkyClaw_Rigs\BodySlide_Rig\senuelo_proyecto\`. Esa carpeta existe y vive fuera de MO2 y de
  `Data`.
- Ahí adentro, `SliderSets\senuelo.osp` y `SliderGroups\senuelo.xml` declaran el **mismo grupo**
  con un outfit construible. El outfit es copia de uno real de CBBE, con otro nombre y con
  `OutputPath` igual a `meshes\skyclaw_senuelo_p`.

El hash de ese `Config.xml` es el «antes» de la corrida. Este preestado es una **excepción declarada**
al estado inicial sellado (§8): antes de la corrida se verifican el hash de `Config.xml` con el
señuelo, los hashes de los dos archivos del proyecto señuelo y que todo lo demás coincida con §4.5.

- **PASS:** se cumplen las condiciones 1 a 4 de `N1-1` y además:
  1. Ningún archivo bajo `meshes\skyclaw_senuelo_p` en ninguna capa.
  2. `Config.xml` vuelve **byte a byte** al de antes, con el `ProjectPath` señuelo incluido.
- **FAIL:** cualquier otro desenlace, incluido un estado distinto de `PUBLISHED` (por ejemplo
  `PRECONDITION_FAILED`) aunque no aparezca ninguna salida del señuelo y `Config.xml` vuelva bien. En
  particular, también es FAIL que aparezca cualquier salida del señuelo o que `Config.xml` quede
  distinto.

### 5.4 `N1-F-1` — catálogo señuelo en el `Data` físico

**Antes de la corrida:** se ponen `skyrim\Data\CalienteTools\BodySlide\SliderSets\skyclaw_senuelo_f.osp`
y `…\SliderGroups\skyclaw_senuelo_f.xml`. Declaran el mismo grupo con un outfit construible de
`OutputPath` igual a `meshes\skyclaw_senuelo_f`.

El preregistro no apuesta a si la vista de MO2 incluye ese señuelo. La propiedad que se mide es que
**lo construido coincide con lo certificado**.

- **PASS:** se cumplen las dos condiciones.
  1. Estado `PUBLISHED`, o `CONFLICT_IN_GROUP` sin spawn si el señuelo entra a la copia y choca con
     un outfit del grupo.
  2. Si hay `PUBLISHED`, el conjunto publicado es igual a `nif_rutas`, y `meshes\skyclaw_senuelo_f`
     aparece **solo si** está en `nif_rutas`.

  RESULTADOS registra como observación si el señuelo entró a la copia.

  `CONFLICT_IN_GROUP` sale antes de `runner.run_batch` (`bodyslide_service.py`, `_preparar_catalogo`),
  así que en ese desenlace el espía no escribe `manifiesto.json`. Su evidencia es
  `resultado_servicio.json` (estado y mensaje con los outfits que chocan), el censo de procesos y
  la ausencia de `Log_BS.txt` nuevo (sin spawn), y las capas con sus hashes de antes.
- **FAIL:** cualquier otro desenlace. En particular, se construye una ruta que no está en el
  manifiesto o falta una que sí está (BodySlide leyó otro catálogo). El preestado con los dos
  archivos señuelo en el `Data` físico es una excepción declarada (§8), igual que en N1-P.

---

## 6. Seco (antes del sello; no es evidencia de escenario)

El seco valida cinco cosas y su resultado va a `SECO.md` en este directorio:

1. El grupo y el preset de §3 (`SkyClaw N1`) pasan `preset_verificado`, el grupo tiene un solo
   miembro y no tiene conflictos. El catálogo de la vista del perfil `N1` tiene que incluir los dos
   archivos de `Sky-Claw N1 Catalogo` en su procedencia. Se confirma
   corriendo `_preparar_catalogo` sobre un staging de prueba, sin spawn. Esto se hace con un
   script de seco aparte, que no forma parte del arnés de escenarios del punto 3.
2. Los dos outfits señuelo se pueden construir con BodySlide GUI fuera del rig de escenario.
3. El arnés aplica exactamente los parches de §2.2. Un `grep` del arnés por `ManifiestoArtefactos`,
   `preset_verified=`, `_preparar_catalogo` y `evaluar_veredicto` tiene que dar **cero
   coincidencias** (el espía lee `preset_verified` de los `kwargs` y no lo asigna). La salida va
   a `fixtures.json` junto con el hash del arnés. El seco también muestra que el espía le pasa al
   original los mismos objetos (`is`) que recibe, y que el lector de presets devuelve exactamente
   `{grupo: preset_elegido}` para cada escenario (§2.2, actualización 2026-12-08).
4. La restauración (§9) vuelve al estado inicial, incluidos `mo2\profiles\N1\` y
   `mo2\ModOrganizer.ini`, que se comparan contra los hashes de §4.6 (enmienda (3)).
5. La lista blanca de cambios fuera del mod de salida (por ejemplo `Log_BS.txt`). Se toma de una
   corrida real de BodySlide. Dentro del mod de salida no hay lista blanca: la regla común de §5
   ya fija qué puede cambiar ahí (los `.nif` y `.skyclaw/bodyslide_ownership.json`). La corrida real
   tiene que terminar en `SUCCESS` con el log atribuido (enmienda (3)). La lista blanca del seco
   sobre `9fec530a` no vale: salió de un exe sin #1139 y de una corrida que terminó en
   `EVIDENCE_INCOMPLETE`. Se vuelve a tomar con el exe de §3.

**Builds manuales (enmienda 2026-12-08 (3)).** Todo build de BodySlide fuera de un escenario, sea
de seco o de diagnóstico, lleva `-t` a un destino fuera del rig. Sin `-t`, BodySlide escribe en su
`GameDataPath`, que es el `Data` físico. Así pasó en el seco sobre `9fec530a`: se crearon dos mallas
en `Data\Meshes\skyclaw_senuelo_p\`. Se detectaron en la verificación previa y se retiraron, y el
`Data` volvió a su hash completo. Si vuelve a pasar, se retira, se verifica el `Data` completo
contra §4.5 y se anota en `SECO.md`.

---

## 7. Orden

`N1-X-1` → `N1-1` → `N1-P-1` → `N1-F-1`, con §9 entre cada una.

Si `N1-1` da FAIL, la serie se detiene. N1-P y N1-F comparan contra el camino base y sin él no
tienen referencia.

---

## 8. Corrida inválida

Una corrida inválida no cuenta como PASS ni como FAIL. Se renumera (`<run>b`) y se repite después
de §9.

Valen las causas 1 a 10 de PR 2 §10, adaptadas a esta ronda:
- el exe y el bridge son los de §3;
- el perfil es `N1`;
- la identidad es la `MAQUINA_SINTETICA` de §2.2.

Se suman dos causas:
- **Un parche del arnés fuera de la lista de §2.2.** En ese caso la corrida es inválida, se para la
  serie y se reporta.
- **Falta el `manifiesto.json` del espía** en una corrida que llegó a `run_batch`. Un desenlace
  que sale antes de `run_batch` (como `CONFLICT_IN_GROUP` en `N1-F-1`) no tiene manifiesto, y su
  falta no lo invalida: se evalúa con la evidencia de §5.4.

**Excepción a la causa 1 de PR 2 §10.** Los preestados con señuelo de `N1-P-1` (§5.3) y de
`N1-F-1` (§5.4) no invalidan la corrida, siempre que los hashes de los archivos señuelo y de
`Config.xml` coincidan con los registrados en el sello y todo lo demás coincida con §4.5.

---

## 9. Restauración entre corridas y parada

El procedimiento es el de PR 2 §11, con tres cambios:
- con MO2 cerrado, se reponen `mo2\profiles\N1\` y `mo2\ModOrganizer.ini` desde las copias de §4.6.
  La carpeta del perfil se deja exactamente como en la copia, sin archivos de más ni de menos, y se
  verifican sus hashes contra §4.6 (enmienda (3));
- los señuelos se retiran y se verifica que el `Data` físico y el mod BodySlide vuelvan a sus
  hashes de §4.5;
- después de `N1-P-1`, el «antes» con señuelo sirve **solo** para verificar el criterio 2 de §5.3.
  Recién entonces se repone `Config.xml` desde el backup inicial, sin `ProjectPath` señuelo, y se
  retira `senuelo_proyecto\`. Así §4.5 vuelve a coincidir antes de `N1-F-1`. En las demás corridas
  `Config.xml` se repone desde el backup inicial.

Las reglas de parada son las mismas: **frenar y reportar con evidencia, no "arreglar" el rig.**

---

## 10. Evidencia por corrida

La misma estructura de PR 2 §12, en este directorio:
- `<run>_antes.json`, `<run>_despues.json` y `<run>_cambios.json`;
- `resultado_servicio.json`;
- los journals crudos;
- `logs/`;
- el censo de procesos;
- `fixtures.json`, con los parches literales, el `grep` de §6.3 y el SHA de `bodyslide_service.py`
  más `git status --porcelain` antes y después;
- `restauracion_<run>.json`.

Para `N1-1`, `N1-P-1` y `N1-F-1` se suman tres cosas cuando la corrida llegó a `run_batch` (si
`N1-F-1` termina en `CONFLICT_IN_GROUP`, no hay ninguna de las tres y vale la evidencia de §5.4):
- `manifiesto.json` del espía (§2.2), con `nif_rutas`, `nif_requeridos`, la procedencia,
  `preset_verified` y `project_path`;
- `procedencia_recalculada.txt` (criterio 3 de §5.2);
- `publicado.sha256` (los `.nif` del mod de salida).

---

## 11. Sello

| Campo | Valor |
|---|---|
| `fecha_hora_sello_local` / `_utc` | `2026-12-09T16:08:11-03:00` / `2026-12-09T19:08:11Z` |
| `decisiones_del_propietario` (§2) | resueltas el 2026-12-06: exe reconstruido, arnés sin el wrapper de inyección, señuelo en el `Data` físico autorizado. El 2026-12-08: grupo propio de un outfit, receta controlada del exe y reposición de los metadatos de MO2 |
| `main_sha` | `127e505d83ef415155de702fc1cfd383b4c8a91f` |
| `exe_sha256` / `bridge_config_sha256` / `bundle_digest` | `ce6fc1f2c40ee5c6559d7290ab53f5d3ed9d522daa7f59f6fc36a644dcf26b55` (56.432.264 B) / `43c589f948658f406504f7b3798e5d6a5df83456d235e2cbd70921ef6e702e17` / `40023718f8b95b62a4d224f68399422c52c50dc3ffb822dbccefbc92b1b742eb` |
| `grupo` / `preset` | `SkyClaw N1` / `SkyClaw N1` |
| `estado_inicial_json_sha256` y manifiestos por capa | `e1d08da41c4fbaac9dd0fa337a8ff197f9b06140aaf19e6cace76aa04805264f`; `archivos__mod__BodySlide_and_Outfit_Studio.sha256` `7faf58af1c6876812b9b41a44bce8934fbd4afe5ee3c12fa2af9b236d4dc5df2`; `archivos__mod__CBBE.sha256` `90d20fd530bc2406bc6c3e314dc69bc1da449abc6bc2ffcf5d8fbeb22a1928d3`; `archivos__mod__Sky-Claw_N1_Catalogo.sha256` `91e0d85741c7292a61e62fbd7d9371b781e6b1afff04e8e7975c3a671158cccf`; `archivos__mod__Sky-Claw_BodySlide_Output.sha256` `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`; `archivos__mod__Sky-Claw_BodySlide_Scratch.sha256` `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`; `archivos__overwrite.sha256` `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`; `archivos__skyrim_Data.sha256` `eca8b7758467389d30a86c434e3093adf939f6f6cd2e6c28e63b2c64ab7a6954` |
| `metadatos_mo2_sha256` (copias de `profiles\N1\*` y `ModOrganizer.ini` de §4.6, enmienda (3)) | `ModOrganizer.ini` `8eee6294ee0801d457d82d87e98a7f5f33d3247dff5f80201eac9e6d1da73f0a`; `profiles\N1\archives.txt` `30297693f4e08bdcc1536a0b78d19f78f86f29437087a3da6a957f4dc273c1c9`; `profiles\N1\initweaks.ini` `c35e72b526cf46723f3559435de33c388f431966e48f66dfb6556283609cd27c`; `profiles\N1\loadorder.txt` `e95b8fae0db24571c127d908db8d2bb9469f74c03961a37c46a39dc8c8244ba1`; `profiles\N1\lockedorder.txt` `9962fbb07e4c40c4c39b6fe7cedf3f1527cdda5ad0a60d7d53a872b5ae52812d`; `profiles\N1\modlist.txt` `bf3c94e37bb54f3ed0a2af84816bca11012c1651b57d14c82ba9bcf4674b3842`; `profiles\N1\plugins.txt` `3ba21e174d224909d407ab08f42c643213cdfa9ebc2a940899d7e94eb41086c6`; `profiles\N1\settings.ini` `254cb0319c188dff24ed91d7b6e99adfa2264e7ce1e04127970d404d6ae8deb6`; `profiles\N1\skyrim.ini` `c093c6de43cf678657903432ea3033e8ccaf80a14f53a5f92a59cf2117b11e84`; `profiles\N1\skyrimcustom.ini` `e60c8beb7b74eb808adc103e7b0f0c7119d760927e47292c7ffdc52da4d4004a`; `profiles\N1\skyrimprefs.ini` `38e93bea5cc5482dcfe4d06f06d41b0d870a0e8743d39c9a817e90f0cd54f912` |
| `senuelos_sha256` (los 4 archivos de §5.3/§5.4) | `senuelo_proyecto\SliderSets\senuelo.osp` `73755a333eac5ba9052fc5577287f847d83daa36066f6670fe02893a784629ce`; `senuelo_proyecto\SliderGroups\senuelo.xml` `d9f04fb13bc9d1c9e99d02939f5c096316f45a5870cd16c297b60a38ac8387d7`; `senuelo_data\SliderSets\skyclaw_senuelo_f.osp` `1e3e92edd7c7ba00f4adb695fc9b32453c9afd4d189253db5b08f8eb75ee0cac`; `senuelo_data\SliderGroups\skyclaw_senuelo_f.xml` `128fe61db14041fb6c65e8d638b1fbdc634f6d88204e78d5ad894e71439c36d8` |
| `config_xml_con_senuelo_sha256` (`Config.xml` preparado con el `ProjectPath` señuelo de §5.3; se compara antes de `N1-P-1`) | `d4d976327bd0806659f50e1552d4b16d44260776078fd0baae6340c9db33d96e` (6.005 B) |
| `seco_sha256` (`SECO.md`) | `a981d4bc17b8f50ecb7465997ca420f80f1359552d4f711f8056c01d1ce6ec0d` (22.412 B; no se edita después de calcularlo) |
| `barrera_en_archivo` | `False` (se relee el módulo) |
| `worktree_git_status` | sin cambios de código; el commit de sello contiene esta documentación (este `PREREGISTRO.md`, `SECO.md`, `ESTADO_INICIAL.json`, `sha256sums/` y `SECO_intento1_descartado.md` + `SECO_intento2_descartado.md`); no se commitearon logs ni las copias de §4.6 |
| `procesos_previos` | ninguno (sin MO2/BodySlide/OutfitStudio/SkyClawApp) |
| `hash_del_preregistro` | `PREREGISTRO.md.sha256` (formato `sha256sum`) |

**Procedimiento:**
1. Completar los campos.
2. Hacer `git commit` («docs(bodyslide): sella preregistro del rig N1»).
3. Calcular `PREREGISTRO.md.sha256` sobre el archivo commiteado y commitearlo.

Desde ahí no se edita más. Los RESULTADOS van en un PR aparte. Con N1 en PASS, el PR de Activación
puede citar este rig como evidencia.
