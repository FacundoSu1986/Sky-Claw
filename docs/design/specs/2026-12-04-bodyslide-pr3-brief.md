# BodySlide PR 3 — catálogo, preset verificado y manifiesto certificado (brief)

Fecha: 2026-12-04. Estado: **PROPUESTA — requiere aprobación del propietario antes de código.**
Antecedentes: [brief de PR 2](2026-11-23-bodyslide-pr2-concepts-brief.md) §9 («Para PR 3») y C5;
[resultados del rig PR 2](../../validation/2026-12-04_bodyslide_rig_pr2/RESULTADOS.md) (N1 BLOCKED por PR 3).

## 1. Problema

Hoy ningún camino de producción puede llegar a `SUCCESS`/`PUBLISHED`, por diseño:

- `construir_argv` rechaza `-p` sin `preset_verified=True`, y nadie lo produce
  (`bodyslide_headless.py`, cierre #1003). Sin `-p`, BodySlide construye con el
  `SelectedPreset` guardado por la GUI ⇒ preset efectivo desconocido ⇒ `EVIDENCE_INCOMPLETE`.
- `ManifiestoArtefactos(verificado=True)` exige procedencia, y nadie la produce. Sin manifiesto,
  o con uno de solo conteo, el veredicto es `EVIDENCE_INCOMPLETE`.

PR 3 crea el **productor legítimo** de esas dos evidencias. No levanta la barrera
`_CONTENCION_BODYSLIDE_VERIFICADA` (eso es el PR de Activación, con rig N1 y firma).

## 2. Hechos de upstream (verificados en el código fuente)

Fuente: ousnius/BodySlide-and-Outfit-Studio, commit `99103c3b52fff84beeb7a7bb2aab0bad2b5d4250`
(tag v6.2.0, el mismo que cita `bodyslide_headless.py`).

| Hecho | Dónde |
|---|---|
| Un slider set (`SliderSets/*.osp`) declara `<OutputPath>` y `<OutputFile GenWeights=".." PreventMorphFile="..">`; `GenWeights` vale `true` por defecto | `src/components/SliderSet.cpp` (`LoadSliderSet`, ~l. 336–348) |
| Ruta de salida = `OutputPath + sep + OutputFile`; con `GenWeights` se escriben `_0.nif` y `_1.nif`, si no `.nif` | `SliderSet.cpp::GetOutputFilePath`; `src/bodyslide/BodySlideAppBuild.cpp` (~l. 497–520) |
| El `.tri` se escribe como `<ruta>.tri` solo si la corrida pidió `-tri` y el set no tiene `PreventMorphFile` (y además depende de que el set tenga morfos) | `BodySlideAppBuild.cpp::WriteBuildMorphs` (~l. 167–205) |
| Un grupo (`SliderGroups/*.xml`) es `<Group name><Member name/>…`; el build por `-g` toma los miembros | `src/components/SliderGroup.cpp` (~l. 79–87) |
| Un preset (`SliderPresets/*.xml`) es `<SliderPresets><Preset name set><Group name/>…<SetSlider name size value/>` | `src/components/SliderPresets.cpp` (~l. 171–250) |
| Un preset inexistente **no da error**: `GetBigPresetValue` cae a defaults sin log | ya citado en `bodyslide_headless.py` |
| Con `-q`, varios outfits que escriben la misma salida resuelven por la elección guardada o la primera, sin preguntar | `BodySlideAppBuild.cpp::BuildListBodies` (~l. 81–97) |
| Los add-ons apilados se construyen con su base | `BodySlideAppBuild.cpp::GetCmdLineBuildOutfits` |

Consecuencia: el conjunto **exacto** de `.nif` esperados de un grupo es derivable del catálogo, sin
correr BodySlide. El de `.tri` lo es solo en parte (depende de si el set tiene morfos).

## 3. Decisiones propuestas

**D-A — De dónde sale «verificado».** El catálogo se lee de la **vista fusionada de MO2** del
perfil activo: para `CalienteTools/BodySlide/{SliderSets,SliderGroups,SliderPresets}` se resuelve el
mod ganador de cada archivo con `sky_claw/local/mo2/ganadores.py::indexar_ganadores` (ya existe, falla
cerrado, `overwrite` gana). Nada se adivina por carpeta física. La procedencia del manifiesto es
`"catalogo:v1:<sha256>"`, donde el hash cubre la lista ordenada `(ruta virtual, mod ganador, sha256 del
archivo)` de **todos** los archivos de las tres carpetas, no solo de los que la decisión usó: así un
archivo agregado o quitado en cualquier lugar del catálogo cambia el hash.

**D-B — Qué certifica el manifiesto.** Rutas **exactas**, no solo conteo: `ManifiestoArtefactos`
gana un campo opcional con las rutas `.nif` esperadas (relativas a `-t`), y `evaluar_veredicto`
exige que estén todas en el staging. Los conteos actuales siguen como piso. El `.tri` entra como
requisito solo cuando la corrida emitió `-tri` **y** el set no tiene `PreventMorphFile` **y** el set
declara morfos. Si no se puede afirmar, el `.tri` no se exige: el veredicto lo deciden las mallas y el
informe declara «`.tri` no verificado». 3a no predice morfos, así que hasta que una pieza lo haga
ningún `.tri` es requisito.

*Frescura:* el staging nace vacío en cada corrida (PR 2d-1, `bodyslide_staging.py`: `mkdir` sin
`exist_ok`), así que una malla presente en el staging la escribió esta corrida. Si ese invariante
cambia, D-B deja de valer.

*Rutas obligatorias y veto de sombra:* las rutas `.nif` del manifiesto certificado son también los
`obligatorios` de la publicación. Hoy `armar_mod_nuevo` acepta `obligatorios` pero el servicio no se
los pasa (`bodyslide_salida.py`, `bodyslide_service.py`) y el informe de sombra es solo informativo.
3b los propaga y una ruta obligatoria tapada por un mod de mayor prioridad impide `SUCCESS`. **Decisión
del propietario pendiente:** qué pasa con el mod ya publicado cuando el veto salta (dejarlo publicado
con estado distinto de `SUCCESS`, o revertir la publicación).

**D-C — `preset_verified`.** Verdadero solo si el nombre existe **una sola vez** en la vista fusionada
de `SliderPresets` **y** declara pertenencia (`<Group name>`) al grupo que se construye. Un nombre
duplicado entre archivos o un preset sin el grupo ⇒ `preset_verified=False` ⇒ se rechaza `-p` (fail
closed, igual que hoy).

**D-D — TOCTOU del catálogo.** Al terminar la corrida se vuelve a indexar la vista completa de las
tres carpetas y se recalcula la procedencia. Además de los bytes, la huella de cada archivo incluye
tamaño y `mtime_ns`: un cambio que se revierte durante la corrida (A→B→A) deja otro `mtime`. Si algo
difiere ⇒ `EVIDENCE_INCOMPLETE` («catálogo cambiado durante el build»), nunca `SUCCESS`. **Límite:**
quien restaure también el `mtime` a mano no se detecta; el catálogo no se defiende de un actor que
falsifica marcas de tiempo (fuera del modelo de amenaza, igual que el resto del pipeline).

**D-E — Conflictos de salida.** Dentro del grupo (dos outfits escriben la misma ruta) el catálogo los
detecta **antes del spawn** y la corrida **no se lanza** (HOLD), porque `-q` elegiría solo. PR 3 no
resuelve conflictos: hoy no hay camino para que un ganador llegue a BodySlide (`construir_argv` no
recibe ganador y `serializar_build_selection` no tiene llamador) y `evaluar_veredicto` trata «applied
saved BuildSelection» como `EVIDENCE_INCOMPLETE` sin distinguir quién guardó la selección. Resolverlo
—escribir la elección en `BuildSelection.xml`, verificarla antes del spawn y dejar que un ganador
declarado por el plan llegue a `SUCCESS` mientras una selección no declarada sigue en
`EVIDENCE_INCOMPLETE`— queda para PR 4, junto con la GUI que elige. `CONFLICT_BETWEEN_GROUPS` (dos
grupos del mod de salida chocan) sigue en HOLD; PR 3 solo agrega al mensaje qué outfits chocan.

**D-F — Estado del contrato al agente.** El campo `estado` de la tool ya es el ciclo de vida del
trabajo (`en_curso`/`exitoso`/`fallido`/`cancelado`, `run_bodyslide`/`bodyslide_status`) y no cambia.
El veredicto del contrato (`SUCCESS`/`EVIDENCE_INCOMPLETE`/`FAILURE`/HOLDs) viaja en un campo
**separado**, `estado_contrato`, dentro del resultado terminado, además de `success`/`message`.

**D-G — Superficies.** El catálogo y las dos evidencias se calculan en `BodySlidePipelineService`, el
dueño único de lock, journal y destino desde PR 2a, nunca en la tool ni en la GUI. Así la GUI de PR 4
hereda lo mismo. El censo de superficies de 2a se extiende con un ancla que enumere quién construye
`ManifiestoArtefactos(verificado=True)` y quién pasa `preset_verified=True`: hoy nadie, después solo el
servicio.

## 4. Corte propuesto (cada uno dormido detrás de la barrera, TDD y con su ancla)

| PR | Contenido | Ancla |
|---|---|---|
| **3a** | `bodyslide_catalogo.py`, puro y sin wiring: parser de `.osp`/grupos/presets con límites de tamaño y XML seguro, resolución por `indexar_ganadores`, salidas esperadas por grupo, conflictos internos y hash de procedencia | tests con fixtures sintéticas por cada hecho de §2; igualdad literal del vocabulario de errores |
| **3b** | `ManifiestoArtefactos` con rutas exactas, `evaluar_veredicto` actualizado, `preset_verified` y manifiesto certificado producidos por el servicio, re-indexado TOCTOU, `obligatorios` propagados a la publicación y veto de sombra | censo AST de productores de `verificado=True`/`preset_verified=True` (solo el servicio); tests de A→B→A, archivo agregado durante la corrida, sombra sobre una ruta obligatoria y `.tri` no verificado que no cambia el veredicto |
| **3c** | HOLD antes del spawn ante conflictos internos del catálogo; detalle de outfits en `CONFLICT_BETWEEN_GROUPS`; `estado_contrato` en la tool del agente | paridad de esquema de la tool y tests de comportamiento |

Después: rig N1 chico (preregistro corto) y el PR de Activación, que siguen fuera de PR 3.

## 5. Fuera de alcance

GUI y resolución de conflictos con `BuildSelection.xml` (PR 4), levantar la barrera, emisor D3 de `WRITE_OUTSIDE_STAGING`, decisión de A2 (HOLD de hasta
600 s), regex/`-b`/`-f` de upstream, presets por ruta (`ruta.xml?nombre`) y `conformaddons`.

## 6. Riesgos

| Riesgo | Mitigación |
|---|---|
| XML hostil o enorme en mods de terceros | parser con tope de bytes y sin entidades externas; archivo ilegible ⇒ el catálogo falla cerrado, no se omite |
| `.tri` mal predicho ⇒ falso FAILURE o falso verde | D-B: el `.tri` solo se exige cuando se puede afirmar; si no, no entra al veredicto y el informe lo declara no verificado |
| La vista estructural de MO2 no es lo que USVFS mapea | ya cubierto por el canary del broker (PR 2c); el catálogo declara que es estructural |
| Nombres con mayúsculas distintas (Windows) | rutas comparadas con `lower()`, nunca `casefold()`, igual que `ganadores.py` (#838/#852) |
