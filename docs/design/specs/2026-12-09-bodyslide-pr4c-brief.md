# BodySlide PR 4c — ganadores ante `CONFLICT_IN_GROUP` y su entrega en `BuildSelection.xml` (brief)

Fecha: 2026-12-09. Estado: **PROPUESTO** (pendiente de aprobación del propietario).
Antecedentes: [brief de PR 4](2026-12-06-bodyslide-pr4-brief.md) §3 D-M (deja el mecanismo «abierto:
se diseña en 4c») y §7.3 (4c va antes del PR de Activación); [preregistro del rig N1](../../validation/2026-12-06_bodyslide_rig_n1/PREREGISTRO.md),
enmienda 2026-12-08 (2): los grupos `CBBE` y `CBBE Bodies` de CBBE 2.0.3 tienen siete outfits que
escriben `femalebody_0.nif`/`femalebody_1.nif`.

## 1. Problema

Con la barrera alta, un grupo con dos o más outfits que escriben la misma salida da
`CONFLICT_IN_GROUP` antes del spawn (`bodyslide_service.py`) y no tiene salida: el operador no puede
decir cuál gana. Construir CBBE desde Sky-Claw sería imposible.

## 2. Hechos verificados

Upstream: `ousnius/BodySlide-and-Outfit-Studio` @ `99103c3b` (v6.2.0), leído por fuente el 2026-12-09.

| Hecho | Dónde |
|---|---|
| BodySlide lee la selección de `Config["AppDir"] + "/BuildSelection.xml"`, no de `ProjectPath` (la copia fija) | `BodySlideAppBuildRecords.cpp:18-27` (`GetBuildSelection`) |
| La clave de cada salida es `OutputPath` (con separadores del SO) + `\` + `OutputFile`, **sin** sufijo `_0`/`_1` ni `.nif`. Las salidas se agrupan **sin distinguir mayúsculas** (`outFileCount` usa `case_insensitive_compare`) y el mapa conserva la grafía del primer outfit insertado | `SliderSet.cpp:1260-1276` (`GetSetOutputFilePath`), `BodySlideAppOutfits.cpp:316-318`, `BodySlideApp.h:300` (`outFileCount`) |
| La elección se busca con la grafía **exacta** de esa clave retenida (`compare(...) == 0`) | `BuildSelection.cpp:146-152` (`HasOutputPath`), `:166` (`GetOutputChoice`) |
| La elección guardada gana: primero `OutputChoice` de esa clave; solo si no nombra un outfit que escribe la salida se usa el `BuildRecord` del data folder | `BodySlideAppBuildRecords.cpp:29-48` (`GetDefaultOutputChoice`) |
| El build por línea de comandos aplica la elección guardada ANTES del manejo de conflictos, saca a los perdedores y lo deja en el log: «Command-line build applied saved BuildSelection for output '%s': selected '%s', skipped %d conflicting choice(s).» | `BodySlideAppBuild.cpp:1438-1481` |
| Si no hay elección aplicable, el modo quiet elige el primero y avisa «Outfits '%s' all write '%s', building '%s'.» | `BodySlideAppBuild.cpp:879-884` |
| En batch, los `ZapChoice` también se leen de ese archivo | `BodySlideAppBuild.cpp:1043-1072` |
| El journal ya respalda `BuildSelection.xml` y, al volverse terminal, adopta como esperado lo que BodySlide dejó (sus build records) para restaurar el original | `bodyslide_journal.py` (`ARCHIVOS_JOURNALEADOS`, `_archivos_con_lo_observado`) |
| El journal hoy **siembra** solo `Config.xml` (`ARCHIVO_SEMBRADO`), en el mismo `AppDir` | `bodyslide_journal.py`, `TransaccionDeConfig.sembrar` |
| `resolver_conflictos` y `serializar_build_selection` existen y no tienen llamador productivo | `bodyslide_headless.py` |
| El veredicto trata hoy la marca «applied saved BuildSelection» como `EVIDENCE_INCOMPLETE` (la elección no es del plan) y «all write» como `FAILURE` | `bodyslide_headless.py` (`_MARCA_DE_CONFLICTO_VERIFICABLE`, `_MARCA_DE_CONFLICTO_SIN_GANADOR`) |
| El catálogo mide los choques sobre la malla expandida (`<salida>_0.nif`), no sobre la clave de upstream | `bodyslide_catalogo.py` (`ConflictoInterno`) |

## 3. Decisiones propuestas

**D-N1 — El operador elige antes, por nombre, una vez por grupo.** No se construyen todos los
candidatos para comparar: escriben el mismo archivo (harían falta N corridas, cada una con su propio
`BuildSelection.xml`) y Sky-Claw no tiene visor de mallas, así que la elección sería igual por nombre.
Sky-Claw **nunca** elige ganador por su cuenta (orden, prioridad de MO2, último construido): no hay
sugerencia marcada. Construir todos para comparar queda como mejora futura, fuera de 4c.

**D-N2 — La clave es la de upstream.** Cada conflicto se identifica por la clave que usa BodySlide
(`OutputPath` + `\` + `OutputFile`, con separadores de Windows), agrupada como upstream: **sin
distinguir mayúsculas** (clave `lower()` para agrupar, coherente con `ganadores`). El catálogo pasa a
exponer, junto a cada choque, esa clave y los outfits que la escriben.
- **Grafía:** upstream busca la elección con la grafía exacta de la clave que retuvo, que depende del
  orden de carga de los outfits. Para no depender de ese orden, D-N5 escribe una `OutputChoice` con el
  mismo ganador **por cada grafía distinta** que declaran los outfits del choque: cualquiera que retenga
  BodySlide tiene su entrada. Test con los dos órdenes de outfits.
- **Choque sin clave común (fail-closed):** si los outfits que escriben la misma malla expandida no
  comparten una clave de upstream (por ejemplo, `body` con pesos, que da `body_0.nif`, contra `body_0`
  sin pesos), BodySlide los trata como salidas distintas y ninguna `OutputChoice` saca al perdedor. Ese
  choque es `CONFLICT_IN_GROUP` **sin** elección posible: no se ofrece selector y no se lanza.

**D-N3 — Persistencia: misma receta que D-H.** Campo de config `bodyslide_ganadores:
{grupo: {clave: outfit}}`, con dueño único en `bodyslide_presets.py`. Guardar cambia **una** entrada
`(grupo, clave)` bajo `_obtener_lock_de_escritura`, releyendo el mapa del disco, y persiste con
`escribir_campo` + `guardar_config`. Un valor guardado que no es un mapa de textos es ilegible: no se
interpreta ni se sobrescribe.

**D-N4 — Resolución en el servicio, antes del spawn.** En `_publicar` (barrera alta), sobre la copia
fija: para cada choque del grupo, el ganador sale de `bodyslide_ganadores[grupo][clave]`.
- Algún choque sin ganador guardado ⇒ `CONFLICT_IN_GROUP` sin spawn; el mensaje enumera clave y
  outfits para que el operador elija.
- Ganador guardado que ya no escribe esa salida en la copia (outfit borrado o renombrado) ⇒
  `PRECONDITION_FAILED` sin spawn, con un código de detalle propio (`GANADOR_INVALIDO`) que nombra
  grupo, clave y candidatos actuales, para que las superficies ofrezcan volver a elegir (D-N7).
- Entradas guardadas para claves que ya no chocan se ignoran (no se escriben al archivo).
La validación final es `resolver_conflictos` (ya existe). La resolución vive solo en el servicio:
ancla AST como la de `resolver_preset`.

**D-N5 — Entrega: el journal siembra `BuildSelection.xml` en `AppDir`, junto a `Config.xml`.**
`ARCHIVO_SEMBRADO` pasa a ser un conjunto `{Config.xml, BuildSelection.xml}`, dentro de la **misma**
`TransaccionDeConfig` (mismo `PREPARADO → SEMBRADO → LANZADO → TERMINAL → RESTAURADO`, misma
recuperación fail-closed). En el camino del operador (`registrar_terminalidad_por_operador`,
`conservar_sembrado=True`) **todo** archivo sembrado conserva el hash de la siembra como único esperado,
no solo `Config.xml`: una edición del operador hecha durante la espera nunca se toma por salida de la
corrida ni se pisa. Consecuencia aceptada: si BodySlide alcanzó a escribir sus build records, la
recuperación lo ve como contenido de terceros (`CONCURRENT_MODIFICATION`) y no toca nada; el operador
decide. Test: una edición intermedia queda intacta. Contenido sembrado, serializado con `serializar_build_selection`:
- por cada choque resuelto (D-N4), una `OutputChoice` por grafía distinta de su clave (D-N2), todas
  con el mismo ganador; nada más;
- los `ZapChoice` del archivo del operador, **copiados tal cual**: hoy BodySlide ya los lee en cada
  corrida y 4c no cambia esa conducta (ver §5);
- **sin** `BuildRecord` y sin otras `OutputChoice`: el fallback a records solo aplica cuando la
  `OutputChoice` no es válida, y una salida sin elección del plan ya frenó en D-N4.
Un archivo del operador que no se puede parsear con el schema conocido ⇒ `PRECONDITION_FAILED` sin
sembrar. Un grupo **sin** choques no siembra `BuildSelection.xml` (conducta actual intacta).
Antes del spawn se relee la ruta de `AppDir` y sus bytes deben ser los sembrados.

**D-N6 — Veredicto: selección declarada contra la del log.** `EvidenciaDeBuild` recibe los ganadores
declarados por el plan y las marcas «applied saved BuildSelection» del log atribuido, por clave.
| Caso | Veredicto |
|---|---|
| Cada clave declarada tiene exactamente una marca con `selected` == ganador declarado, y no hay «all write» | puede llegar a `SUCCESS`/`PUBLISHED` (si el resto de la evidencia lo permite) |
| Marca para una clave que el plan no declaró | `EVIDENCE_INCOMPLETE` (conducta actual) |
| Clave declarada sin marca, o con `selected` distinto del declarado | `FAILURE` (la selección no se aplicó como se sembró) |
| Cualquier «all write» | `FAILURE` (conducta actual) |
Las mallas publicadas se cotejan como hoy contra el manifiesto; el manifiesto agrega `ganadores`
(`{clave: outfit}`) y el sha256 del `BuildSelection.xml` sembrado.

**D-N7 — Superficies de elección.** Agente LLM: tool dedicada `guardar_ganador_bodyslide(grupo, clave,
outfit)` con aprobación explícita por `HITLGuard.request_approval` mostrando los tres valores, igual que
la de presets de 4a; sin `HITLGuard`, rechazada o vencida ⇒ no escribe y `success=False`. Antes de pedir
aprobación valida contra la copia actual que la clave choca en ese grupo y que el outfit la escribe.
GUI: la vista de 4b ofrece un selector por clave con los outfits candidatos ante `CONFLICT_IN_GROUP`
**y** ante `PRECONDITION_FAILED` con `GANADOR_INVALIDO` (ganador obsoleto); además, la vista del grupo
permite cambiar un ganador guardado en cualquier momento. Escribe con la misma función de D-N3. Los
choques sin clave común (D-N2) se muestran sin selector, con el motivo. Propiedad del mecanismo: *el ganador efectivo es conocido solo si
TODAS las superficies lo guardan y lo resuelven en el mismo lugar*.

## 4. Corte (todo dormido detrás de `_CONTENCION_BODYSLIDE_VERIFICADA = False`, TDD)

| PR | Contenido | Ancla |
|---|---|---|
| **4c-1** | D-N2 (clave upstream en el catálogo), D-N3, D-N4, D-N5, D-N6 | tests de veredicto por cada fila de D-N6 (declarada / no declarada / distinta / ausente / «all write»); test del servicio: sin ganador ⇒ `CONFLICT_IN_GROUP` sin spawn, ganador ausente ⇒ `PRECONDITION_FAILED` sin spawn, ganador guardado ⇒ `BuildSelection.xml` sembrado con esos bytes y restaurado al terminar; journal: recuperación de un `BuildSelection.xml` sembrado en cada estado (igualdad literal del conjunto `ARCHIVO_SEMBRADO`); carrera de guardado por `(grupo, clave)`; censo de llamadores de `serializar_build_selection` y de `resolver_conflictos` (igualdad literal); choque por grafías distintas de la misma clave ⇒ una `OutputChoice` por grafía, con los dos órdenes de outfits; choque sin clave común (`body` con pesos contra `body_0`) ⇒ `CONFLICT_IN_GROUP` sin selector y sin spawn; ganador obsoleto ⇒ `GANADOR_INVALIDO`; recuperación por el operador con un `BuildSelection.xml` editado en la espera ⇒ intacto |
| **4c-2** | D-N7: tool del agente y selector de la GUI | test de la tool (persiste; la GUI ofrece el selector ante `CONFLICT_IN_GROUP` y `GANADOR_INVALIDO` y no ante un choque sin clave común; sin aprobación, rechazada o sin `HITLGuard` no escribe; clave que no choca u outfit ajeno rechazados); paridad GUI ↔ agente sobre el mismo campo; censo de quién conoce `bodyslide_ganadores` (AST) |

## 5. Fuera de alcance y límites

- **`ZapChoice`**: se siembran los del operador sin verificarlos. Es la conducta actual (BodySlide ya
  los lee del archivo en cada corrida, también en el rig N1); certificarlos es decisión aparte.
- `CONFLICT_BETWEEN_GROUPS` (sigue en HOLD), construir todos los candidatos para comparar, levantar la
  barrera (PR de Activación).
- **Medición en rig (antes de la Activación, no en 4c):** que bajo MO2/USVFS el `AppDir` que lee
  BodySlide sea la carpeta donde el journal siembra. Es el mismo supuesto que ya cubre `Config.xml` en
  N1 (sembrado y leído con éxito); para `BuildSelection.xml` se verifica con una corrida de CBBE que
  deje la marca «applied saved BuildSelection» con el ganador sembrado.

## 6. Riesgos

| Riesgo | Mitigación |
|---|---|
| Clave mal formada (barras, mayúsculas) ⇒ BodySlide ignora la `OutputChoice` | la clave se arma con la regla de upstream y se escribe en todas sus grafías (D-N2); si igual no se aplica, falta la marca y D-N6 da `FAILURE` |
| BodySlide escribe build records en `BuildSelection.xml` | el journal ya adopta lo observado al terminar y restaura el original del operador |
| Perder el `BuildSelection.xml` del operador | el original queda en el journal desde `PREPARADO`; la recuperación es la existente |
| Ganador guardado se vuelve inválido tras actualizar el mod | D-N4: `PRECONDITION_FAILED` sin spawn y mensaje para volver a elegir |
