# BodySlide PR 4 — elección del preset por el operador, GUI y conflictos con `BuildSelection.xml` (brief)

Fecha: 2026-12-06. Estado: **APROBADO por el propietario el 2026-12-06** (decisiones en §7).
Antecedentes: [brief de PR 3](2026-12-04-bodyslide-pr3-brief.md) §3 (D-C, D-E, D-G) y §5;
[preregistro del rig N1](../../validation/2026-12-06_bodyslide_rig_n1/PREREGISTRO.md) (sin sellar).

## 1. Problema

El estilo de cuerpo que construye BodySlide es el **preset**. Es una decisión de gusto del operador,
no un dato técnico que Sky-Claw pueda deducir. Hoy:

- La única superficie que lanza BodySlide es la tool del agente LLM `run_bodyslide`
  (`sky_claw/app/agent/tools/__init__.py`, `BodySlideBatchParams` en `schemas.py`). Su `preset` vale
  `None` por defecto.
- Con `preset=None` el runner no emite `-p` y BodySlide construye con el `SelectedPreset` que guardó
  su propia GUI (`bodyslide_runner.py`, comentario de `preset_efectivo_verificado`). Sky-Claw no sabe
  cuál es: el brief de PR 3 §1 lo clasifica como preset efectivo desconocido ⇒ `EVIDENCE_INCOMPLETE`.
- Con un preset explícito, el servicio lo verifica sobre la copia fija (`_preparar_catalogo`,
  `bodyslide_service.py`): existe una sola vez y declara el grupo, o `PRECONDITION_FAILED` sin spawn.
- **La GUI no tiene ningún camino a BodySlide.** `sky_claw/app/orchestrator/` (supervisor,
  `tool_dispatcher`, estrategias) no menciona BodySlide (verificado con `grep -rni bodyslide`).
- Un conflicto dentro del grupo (`CONFLICT_IN_GROUP`) frena antes del spawn y no tiene salida:
  el operador no puede elegir ganador (PR 3 D-E lo dejó para acá).

## 2. Hechos verificados en el repo

| Hecho | Dónde |
|---|---|
| `Catalogo.preset_verificado(nombre, grupo)` es la única definición de «preset válido» | `sky_claw/local/tools/bodyslide_catalogo.py` |
| El catálogo guarda los presets declarados (`PresetDeclarado`, nombre y grupos) | mismo archivo, `Catalogo.__init__` |
| `preset_verified=True` solo lo produce el servicio (censo D-G) | `tests/test_bodyslide_certificacion_censo.py` |
| La config tiene `bodyslide_exe` y ningún campo de preset ni de grupo | `sky_claw/config.py` (`_load_defaults`), `sky_claw/local/local_config.py` |
| Persistir campos de config es `escribir_campo` + `persistir_campo` / `guardar_config` | `AGENTS.md`, «Persistencia de config» |
| `serializar_build_selection` existe y no tiene llamador | `sky_claw/local/tools/bodyslide_headless.py` |
| Todo sigue detrás de `_CONTENCION_BODYSLIDE_VERIFICADA = False` | `bodyslide_service.py` |

## 3. Decisiones propuestas

**D-H — El preset lo elige el operador, y una sola vez por grupo.** La elección se guarda en la
config como un mapa `bodyslide_presets: {grupo: preset}`. Se escribe **una entrada por vez** con
una única función de guardado por grupo: bajo el lock de escritura compartido
(`_obtener_lock_de_escritura`), relee el mapa **desde el disco**, cambia solo la entrada del grupo,
reasigna la clave entera con `escribir_campo` y persiste. Reasignar el mapa que una instancia de
`Config` tiene en memoria no alcanza: el merge-on-save de `Config.save()` compara por clave de primer
nivel, así que un mapa viejo pisaría las entradas que otra superficie guardó mientras tanto (la GUI
guarda G2, el agente guarda G1 desde su copia vieja y G2 desaparece sin error). La GUI y el agente usan
esa misma función. Sky-Claw nunca elige un preset por su cuenta. Las corridas siguientes del mismo grupo usan el preset
guardado sin volver a preguntar: el operador elige **una sola vez** por grupo.

**D-I — Sin preset no se construye.** Se elimina el significado «`None` = el último que usó
BodySlide». Si la llamada no trae preset, el servicio lo toma de `bodyslide_presets[grupo]`. Si
tampoco está ahí, devuelve `PRECONDITION_FAILED` sin spawn, con un mensaje que le dice al operador
que elija uno. El agente LLM, ante ese estado, le **pregunta** al operador y no reintenta solo.
La resolución vive en `BodySlidePipelineService`, no en la tool ni en la GUI.

Un preset **explícito** en la llamada no reemplaza la elección guardada por sí solo: que el catálogo lo
verifique prueba que existe, no que el operador lo eligió. El servicio lo acepta solo si coincide con
`bodyslide_presets[grupo]`; si difiere, devuelve `PRECONDITION_FAILED` sin spawn y pide confirmarlo.
Cambiar la elección es una escritura de config confirmada por el operador, nunca un efecto lateral de
`ejecutar`. Hoy ninguna tool del agente escribe `bodyslide_presets` (las escrituras de config del
agente en `external_tools.py` solo guardan rutas de ejecutables), así que **4a agrega una tool del
agente dedicada a guardar la elección**. Sus argumentos no cuentan como confirmación: el agente
podría pasar un grupo o un preset que el operador no eligió. Por eso la tool valida el nombre con el
contrato del runner (`_validar_preset`) y después pide aprobación explícita al operador con
`HITLGuard.request_approval`, mostrando el grupo y el preset exactos (el mismo mecanismo de
aprobación específica que ya usan, por ejemplo, las tools de `nexus_tools.py`). Sin `HITLGuard`, con
la aprobación rechazada o vencida, no escribe nada y devuelve `success=False`. Solo con la aprobación
llama a la función de guardado por grupo de D-H. No lanza BodySlide; la verificación contra el
catálogo sigue siendo la de la corrida (D-C). En la GUI de 4b la confirmación es la acción del
operador en la vista, y escribe con la misma función, así las dos superficies guardan la elección en
el mismo lugar. Por eso 4a también saca de la descripción del parámetro `preset` de la tool la instrucción de
usar `Zeroed Sliders` por su cuenta.

**Alcance de D-I respecto de la barrera.** Con `_CONTENCION_BODYSLIDE_VERIFICADA = False`, `ejecutar`
corre el camino legacy: ahí `preset=None` sí lanza BodySlide con su `SelectedPreset`, y un preset
explícito lo rechaza el runner antes del spawn porque ese camino no produce `preset_verified`. D-I se
aplica **solo en el camino con la barrera alta** (`_publicar`), que es el único que verifica el preset
sobre la copia fija y puede publicar. El camino legacy no cambia en 4a: nunca publica, y retirarlo es
decisión del PR de Activación.
*Propiedad del mecanismo:* «el preset efectivo es conocido solo si TODAS las superficies lo resuelven
en el mismo lugar».

**D-J — La lista que ve el operador es la verificada.** El servicio expone una lectura
`presets_verificados(grupo)` calculada con `Catalogo.preset_verificado` sobre la vista del perfil y
filtrada además por el contrato de nombres del runner (`_validar_preset` en `bodyslide_headless.py`:
sin rutas, sin `?`/`:`, sin `.xml` y solo `[a-zA-Z0-9_.\- ]`). Un preset único pero con un nombre que
el runner rechaza (por ejemplo `Curvy (CBBE)`) no se ofrece. La GUI solo ofrece esos nombres. La verificación de la corrida (D-C sobre la copia fija) **no
cambia**: un preset que dejó de ser válido entre la elección y la corrida sigue dando
`PRECONDITION_FAILED`.

**D-J2 — La primera elección arranca con el último preset de BodySlide.** Cuando un grupo todavía no
tiene preset guardado, la GUI lee el último preset que usó BodySlide (`SelectedPreset`) y, si
`presets_verificados(grupo)` lo incluye, lo muestra ya marcado: el operador solo confirma. Si no es
válido o no se puede leer, la GUI muestra la lista sin marcar. Ese valor es **solo una sugerencia**:
nunca llega a `-p` sin pasar por la confirmación y por D-H. *NO_VERIFICADO:* en qué archivo y bajo
qué clave guarda BodySlide ese valor; Sky-Claw hoy no lo lee en ningún lado (`grep SelectedPreset`
solo da comentarios). Se verifica contra upstream en 4b, antes de escribir el lector.

**D-K — Sugerencia para OBody NG / AutoBody, nunca decisión.** Si el perfil tiene uno de esos mods,
la GUI sugiere `Zeroed Sliders` y el operador confirma. *NO_VERIFICADO:* cómo se detecta cada mod
(nombre del plugin o de la carpeta en el perfil); se define en 4b con fixtures.

**D-L — La GUI entra al mismo servicio.** La operación se agrega al despachador de la GUI
(`SupervisorAgent` → `tool_dispatcher`) y llama a `BodySlidePipelineService`, el mismo dueño de lock,
journal, destino y certificación que usa el agente. El censo de superficies se extiende: enumera por
AST quién construye `BodySlidePipelineService` y quién llama `ejecutar`, congelado por igualdad.

**D-M — Conflictos dentro del grupo (`BuildSelection.xml`).** Ante `CONFLICT_IN_GROUP`, el operador
elige un ganador por salida. BodySlide **no** lee la selección de la copia fija: `GetBuildSelection`
usa `Config["AppDir"] + "/BuildSelection.xml"` (informe C4,
`docs/validation/2026-11-29_bodyslide_c4/INFORME_REVISION_PROMPT.md`). 4c tiene que definir cómo
entregar el archivo escrito con `serializar_build_selection` en el `AppDir` efectivo, guardando el
`BuildSelection.xml` del operador y restaurándolo después con journal, verificar la selección en esa
ruta antes del spawn e incluirla en el manifiesto. *Abierto:* el mecanismo concreto se diseña en 4c.
Un ganador declarado así puede llegar a `PUBLISHED`; una selección que el plan no declaró sigue en
`EVIDENCE_INCOMPLETE`. Persistencia de los ganadores: misma receta que D-H.

## 4. Corte propuesto (cada uno dormido detrás de la barrera, TDD y con su ancla)

| PR | Contenido | Ancla |
|---|---|---|
| **4a** | Campo `bodyslide_presets` en la config; resolución del preset en el camino con la barrera alta (D-H, D-I); tool del agente que guarda la elección confirmada por el operador (D-I); la tool `run_bodyslide` deja de aceptar «último usado», su descripción dice que pregunte y pierde la instrucción de `Zeroed Sliders` | test de la tool de guardado (persiste y sobrevive a recargar la config; un nombre que `_validar_preset` rechaza no se guarda; sin aprobación, rechazada o sin `HITLGuard` no se escribe nada); test de carrera de la función de guardado por grupo (una instancia guarda G2, otra con el mapa viejo guarda G1, y las dos entradas sobreviven en disco); test paramétrico sobre las dos superficies (tool del agente y llamada directa al servicio), con la barrera alta parcheada en el test: sin preset ni config ⇒ `PRECONDITION_FAILED` sin spawn; con config ⇒ el preset guardado llega a `-p`; preset explícito distinto del guardado ⇒ `PRECONDITION_FAILED` sin spawn; ancla AST de que la resolución vive solo en el servicio; test de que el camino legacy no cambia |
| **4b** | `presets_verificados(grupo)`; operación en el despachador de la GUI y su vista de elección; preselección D-J2 y sugerencia D-K | censo de constructores y llamadores de `ejecutar` (igualdad literal); test de la vista con catálogo sintético; paridad GUI ↔ agente sobre el mismo campo de config |
| **4c** | Elección de ganadores ante `CONFLICT_IN_GROUP` y su escritura en la copia (D-M); `evaluar_veredicto` distingue selección declarada de no declarada | tests de veredicto por cada combinación (declarada / no declarada / ganador ausente en disco); censo de llamadores de `serializar_build_selection` |

4a y 4b entran en este ciclo. **4c va antes del PR de Activación** (decisión del propietario del
2026-12-08, que reemplaza la del 2026-12-06; ver §7.3). Con la barrera alta, 4a hace que el agente no construya con un preset desconocido.
Mientras la barrera siga baja, el camino legacy no cambia: `preset=None` todavía lanza BodySlide con su
`SelectedPreset` (sin publicar nunca), y cerrarlo es decisión del PR de Activación.

## 5. Fuera de alcance

Levantar la barrera (PR de Activación, después del rig N1 sellado), la verificación de los `.tri`,
presets por ruta (`ruta.xml?nombre`), `conformaddons`, `CONFLICT_BETWEEN_GROUPS` (sigue en HOLD) y
cambiar el preregistro N1 (ahí el preset se fija a mano en §3).

## 6. Riesgos

| Riesgo | Mitigación |
|---|---|
| Una superficie resuelve el preset y la otra no (la regla del hermano) | D-I pone la resolución en el servicio; 4a la ancla por AST y con un test que recorre las dos superficies |
| Guardar el preset de un grupo borra el de otro (mapa viejo en memoria) | una única función de guardado por grupo que relee el disco bajo el lock; test de carrera en 4a |
| El agente guarda un preset que el operador no eligió | la tool de guardado exige aprobación explícita (`HITLGuard`) con grupo y preset exactos |
| El campo nuevo de config se pierde al reiniciar | `escribir_campo` + persistencia con lock; entra al cierre paramétrico de `tests/test_local_config_persistencia.py` |
| El preset elegido deja de existir (mod desinstalado) | la verificación de la corrida no cambia: `PRECONDITION_FAILED` sin spawn y el operador vuelve a elegir |
| Romper llamadas existentes que pasan `preset=None` | con la barrera baja no hay corridas productivas; el cambio de contrato se documenta en la descripción de la tool |

## 7. Decisiones del propietario (2026-12-06)

1. **Sin preset no se construye (D-I): aprobado.** Primero se pidió conservar «`None` = último que
   usó BodySlide» para no tener que elegir cada vez. Se descartó porque sin `-p` verificado el
   veredicto es `EVIDENCE_INCOMPLETE` (`bodyslide_headless.py`, `evaluar_veredicto`) y la corrida
   nunca se publica; además, un cambio manual en la GUI de BodySlide cambiaría las mallas sin que
   Sky-Claw lo sepa. La comodidad se cubre con D-H (se elige una vez por grupo) y D-J2 (la primera
   vez se sugiere el último preset de BodySlide, verificado).
2. **Un preset por grupo (`{grupo: preset}`): aprobado.**
3. **4c: antes del PR de Activación** (revisada el 2026-12-08; la decisión del 2026-12-06 era
   «después»). El seco del rig N1 mostró que los dos grupos de CBBE 2.0.3 (`CBBE` y `CBBE Bodies`)
   tienen conflictos internos: siete outfits escriben `femalebody_0.nif` y `femalebody_1.nif`
   (`docs/validation/2026-12-06_bodyslide_rig_n1/PREREGISTRO.md`, enmienda 2026-12-08 (2)). Sin 4c,
   con la barrera alta, construir CBBE desde Sky-Claw daría siempre `CONFLICT_IN_GROUP`. N1 se mide
   igual sobre un grupo propio de un outfit, porque mide la publicación y no la elección de ganadores.
