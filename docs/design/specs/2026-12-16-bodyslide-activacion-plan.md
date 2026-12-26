# BodySlide — plan de Activación

Fecha: 2026-12-16. Base: `origin/main` `0964584d`. Estado: **cerrado con el PR C (#1265),
con el rig en PASS, la auditoría y la firma del propietario** (§8). Antes, PR A (#1217) y PR B (#1244).
Antecedentes: [brief de PR 2](2026-11-23-bodyslide-pr2-concepts-brief.md) (D3, D7, D8, C5, §9),
[brief de 4c](2026-12-09-bodyslide-pr4c-brief.md) y la fila de BodySlide en
[`pending_ooda_status.md`](../../pending_ooda_status.md).

## 1. Hallazgo principal: prender la barrera hoy no alcanza

La fila de estado dice que falta «levantar la barrera, retirar el camino legacy y la firma». Leyendo el
código falta además cableado:

| # | Qué pasa | Dónde | Efecto si solo se pone `True` |
|---|---|---|---|
| H1 | La app construye `BodySlideConfig` sin `quiet_verified`; el registro de binarios atestiguados (D7) no existe | `app/agent/tools/__init__.py` (`_resolve_bodyslide_runner`), `local/tools/bodyslide_runner.py` (gate 1a) | Toda corrida termina en `CAPABILITY_UNKNOWN` |
| H2 | Nadie en producción llama a `resolve_bodyslide_lanzador`; el runner usa `LanzadorStandalone` por defecto | `local/mo2/brokered_bodyslide.py`, ancla `test_el_backend_brokered_no_tiene_call_site_productivo` | BodySlide correría **fuera de MO2**, sin ver los mods |
| H3 | El censo de BodySlide/Outfit Studio abiertos (D8, caso A9) no está implementado | docstring de `brokered_bodyslide.py` | Dos escritores sobre la misma config |

H1 falla cerrado y hoy tapa a H2: resolver H1 sin H2 sería peligroso. Van en el mismo PR.

Los rigs N1 y 4c corrieron bajo MO2 porque el arnés cableó el backend. **El camino real desde la
ventana y el agente hasta la construcción nunca se ejecutó.**

## 2. Corte propuesto (tres PRs y un rig)

### PR A — Cableado, todavía apagado

- Registro cerrado de binarios atestiguados (SHA-256 y versión) del que se **deriva** `quiet_verified`.
  Primera entrada: BodySlide 6.2.0, `356a6b79…` (preregistro del rig 4c). Hash desconocido:
  `CAPABILITY_UNKNOWN` sin spawn.
- Cablear el backend brokered en el único resolvedor que usan las dos superficies (`bodyslide_cableado`),
  con scratch como `overwrite_mod`. Sin broker o sin bridge: falla cerrado, nunca degrada a standalone.
- Anclas: registro por igualdad literal; el ancla de «sin call site» pasa a enumerar el único call site
  permitido; paridad GUI ↔ agente.

### PR B — Protecciones previas, todavía apagado

- Censo de procesos antes y después de la corrida (D8): abierto ⇒ `PRECONDITION_FAILED` sin siembra.
- Corte a ~30 s al perder el bridge, **solo** en jobs de BodySlide (decisión del 2026-12-14). El
  presupuesto del build sigue en 600 s.
- Anclas: caso A9 con proceso real; prueba de que los demás `tool_id` conservan su plazo.

### PR C — Activación

- `_CONTENCION_BODYSLIDE_VERIFICADA = True`.
- Retirar el camino legacy (`preset=None` sin publicar ni manifiesto) y actualizar sus censos y tests.
- Guía del operador: bridge instalado y fuera de `[pluginBlacklist]`, mod
  `Sky-Claw BodySlide Output` y mod scratch, creados y habilitados los dos.
- README, `pending_ooda_status.md` y mensajes de la GUI.

### Rig de Activación (antes de mergear PR C)

Ejecutable construido desde la rama de PR C, **sin arnés que cablee nada**: se maneja desde la ventana
y desde el agente. Preregistro sellado y `SKYCLAW_ISOLATED=1`. Casos mínimos:

1. Construcción desde la GUI: `PUBLISHED`, con procesos vistos bajo MO2.
2. La misma desde el agente, con aprobación.
3. Conflicto sin ganador y con ganador.
4. BodySlide abierto antes de forjar: rechazo sin tocar nada.
5. Cerrar MO2 a mitad: `HOLD` en ~30 s y recuperación por el operador.
6. Binario con otro hash: rechazo sin spawn.

Después: informe de un auditor distinto de quien corrió el rig, y firma del propietario.

## 3. Decisiones del propietario

| Decisión | Recomendación |
|---|---|
| Versiones de BodySlide admitidas | Solo la medida (6.2.0, por hash). Otra versión se rechaza hasta atestiguarla en rig |
| Censo de procesos (D8) | Implementarlo (PR B) |
| `WRITE_OUTSIDE_STAGING` sin emisor (A7) | Aceptar como límite; el scratch contiene la escritura |
| Archivos `.tri` sin verificar | Aceptar con el aviso actual en el resultado |
| `CONFLICT_BETWEEN_GROUPS` | Dejar en `HOLD` |
| A1 (`job_empty=False`) y A14 automática | Aceptar como no medidos |
| Modal «Choose output set» con `-q` | No se observó cuelgue, pero su supresión no está probada: cubrirlo en el caso 3 |

## 4. Criterio de cierre

PR A y B: CI verde con la barrera en `False`. PR C: CI verde, rig en PASS, auditor y firma. Un caso del
rig que falle deja la barrera en `False`.

## 5. No verificado al escribir este plan

No se ejecutó nada. Los hallazgos salen de leer el código y los informes versionados. No se revisó de
dónde saca la app las raíces de MO2 y el broker que necesita el backend (primer paso de PR A), ni el
instalador del bridge para un usuario final.

## 6. Revisión adversarial del PR A (2026-12-17)

Una revisión externa sobre `4285a113` reportó seis hallazgos. Se verificaron contra el código antes de
aplicar nada:

| Hallazgo | Veredicto | Qué se hizo |
|---|---|---|
| El mod scratch puede desaparecer entre la aprobación y el lanzamiento; un enlace pasaba | Real | `BrokeredBodySlideLanzador.lanzar` lo revalida (carpeta propia, no enlace) antes de pedir el job; el resolver usa la misma función (`motivo_de_entorno_invalido`) |
| Ruta de Skyrim inexistente sustituida por la instalación de MO2 (`_runner_game_path`) | Real | Sin `Data` del juego el resolver devuelve la guardia fail-closed, y `lanzar` lo repite |
| D7: un exe con dos enlaces físicos pasaba | Real | `es_binario_atestiguado` y `lanzar` exigen archivo regular, sin enlaces y `nlink == 1` |
| D7: un exe pisado por otro de mayor prioridad en el perfil | 🟡 Diferido (PR B/C) | No se demostró que corra un binario desconocido: el worker re-hashea el exe **virtual** y lo compara con el hash del job, así que falla cerrado. Falta adelantar el rechazo en la previa con el ganador físico (`indexar_ganadores`) |
| Carpetas de staging que quedan tras un rechazo previo al spawn | Resuelto en el PR C (§8) | Era el servicio, que conserva el staging mientras no haya un resultado con terminalidad probada (`conservar_staging`). Un rechazo anterior al spawn sí prueba que nada se lanzó: decidirlo es cambiar esa regla y va con la Activación, no en un PR dormido |
| El rig con `SKYCLAW_ISOLATED=1` no puede construir | Resuelto en el PR C (§8), decisión del propietario del 2026-12-24 | `identidad_de_maquina()` devolvía `None` bajo aislamiento (lo dice su docstring) y sin identidad la corrida no empieza. El rig 4c usó una identidad sintética. Opciones: inyectar una identidad de rig por variable de entorno, o exentar esa lectura como la de `CurrentInstance`. Hasta decidirlo, el §2 de este plan no puede cumplirse tal cual |

El rig del 2026-12-25 midió que MO2 2.5.2 **no** acepta como «overwrite personalizado» un mod deshabilitado en el perfil
([AC-1](../../validation/2026-12-24_bodyslide_rig_activacion/RESULTADOS.md)). `motivo_de_entorno_invalido` exige ahora que la
carpeta exista, sea propia, esté habilitada y tenga el nombre exacto: MO2 lo compara letra por letra.

La misma función rechaza ahora una copia de `Config.xml`, `BodySlide.xml` o `BuildSelection.xml` en una capa de mayor
prioridad que la de `BodySlide.exe`. El brief del PR 2 (§13, D4) pide sembrar y restaurar sobre el ganador físico, y el
journal lo hace siempre junto al exe: con otra copia encima, BodySlide no lee el ganador elegido. C4-3 midió que construir
a mano desde MO2 deja dos de esos archivos en el `overwrite`. Los seis casos del rig no lo muestran, porque sus tres XML están
en el mod de BodySlide y nada los tapa: se midió aparte, con una copia en el `overwrite` (M7). Scratch va arriba de todo en la
lista de MO2.

La rama quedaba atrás de `main` (que avanza solo): se sincroniza con merge antes de mergear.

## 7. PR B, tal como quedó (2026-12-22)

| Protección | Dónde | Qué ve el usuario |
|---|---|---|
| BodySlide u Outfit Studio abierto antes de construir | `BodySlideRunner.run_batch`, último gate antes de sembrar | Qué programa cerrar; no se cambió nada (`PRECONDITION_FAILED`) |
| Abierto al terminar | el mismo lugar, después de la terminalidad | El resultado no se usa y la config se restaura (`CONCURRENT_MODIFICATION`) |
| No se puede leer la lista de procesos | ídem | No construye, o no lo da por bueno (`PRECONDITION_FAILED` / `EVIDENCE_INCOMPLETE`) |
| MO2 cerrado a mitad | `vfs_broker._esperar_resultado`, común a `submit` y a las sesiones | `HOLD_TERMINALITY_UNKNOWN` a los ~30 s y no a los 600 s |

El corte usa la gracia que ya tenía el broker (`_BRIDGE_LOSS_FENCE_GRACE_SECONDS`, 30 s): una desconexión que
vuelve antes no interrumpe el build. `TOOLS_QUE_CORTAN_SIN_BRIDGE` lo limita a `bodyslide` y un test recorre
las demás herramientas.

**Límites que quedan para PR C o para el propietario (🟡):**

- Un BodySlide que se abre **y se cierra** durante la construcción no aparece en ninguno de los dos censos. D8
  pedía además comparar `Config.xml` con la siembra al terminar. No se hizo: BodySlide puede reescribir ese
  archivo por su cuenta y no está medido, así que la comparación podría rechazar corridas buenas. Conviene
  medirlo en el rig.
- Otro BodySlide abierto pudo leer la config sembrada y guardarla al cerrarse, después de la restauración. El
  censo avisa, no lo impide.
- La restauración del arranque (`recuperar_todos`) y `confirm-terminal` del operador no miran el censo: siguen
  exigiendo sus propias pruebas.
- Siguen en pie los tres diferidos del §6. El de la identidad del rig con `SKYCLAW_ISOLATED=1` bloquea el rig
  de PR C. Recomendación: identidad inyectada por variable de entorno, leída **solo** con el perfil aislado;
  así ningún acceso a la máquina real queda exento y el usuario final no nota nada.

**No verificado:** Windows con MO2 y BodySlide reales. El proceso de A9 es un sustituto real con ese nombre.

## 8. PR C, tal como quedó (2026-12-24, sin mergear)

| Qué | Dónde | Qué cambia |
|---|---|---|
| Barrera en `True` | `bodyslide_service.py` | La ventana y el agente construyen. Con la barrera baja el servicio rechaza todo sin leer presets ni lanzar: ya no hay un camino legacy detrás |
| Camino legacy retirado | `BodySlidePipelineService.ejecutar` | Un solo camino: exige destino y preset, y el único éxito es `PUBLISHED`. `SUCCESS` queda como éxito del runner, nunca del servicio |
| Identidad de máquina en el rig | `aislamiento.maquina_del_perfil_aislado` | La declara `SKYCLAW_ISOLATED_MACHINE_ID`, solo con `SKYCLAW_ISOLATED=1`. Queda con el prefijo `aislada:` para que un journal del rig y uno real nunca se crucen |
| Staging tras un rechazo previo al spawn | `bodyslide_service.py` y `bodyslide_runner.py` | Se borra solo si el runner probó que no queda un BodySlide vivo (`mark_confirmed_terminality`). El veto de rollback le gana |
| Mensajes | Runner, mod de salida y ventana | Dicen qué hacer: crear o habilitar el mod, instalar la 6.2.0, los dos pasos para seguir después de un `HOLD` |

**Hallazgo al escribir la guía:** cerrar MO2 a mitad deja **dos** trabas, el journal en `LANZADO` y la instancia
MO2 en cuarentena del broker. El mensaje nombraba solo la primera. Ahora nombra las dos.

**Rig:** [preregistro](../../validation/2026-12-24_bodyslide_rig_activacion/PREREGISTRO.md) sellado y
[guía del operador](../../validation/2026-12-24_bodyslide_rig_activacion/GUIA_DEL_OPERADOR.md). La primera serie dio FAIL en AC-1
([resultados](../../validation/2026-12-24_bodyslide_rig_activacion/RESULTADOS.md)); la segunda, con las dos correcciones, dio PASS
en los seis casos. La construcción dura entre 9 y 19 s en ese rig, así que el caso 5 cierra MO2 con un script. La
[auditoría](../../validation/2026-12-24_bodyslide_rig_activacion/AUDITORIA.md) dio APTO CON LIMITACIONES y el propietario firmó el
2026-12-26.

**Límites (🟡):**

- El runner conserva su destino por defecto `<juego>/BodySlide_Output/<grupo>` para usarlo aislado. El único
  llamador productivo pasa siempre el staging; lo ancla un censo por AST.
- D7, exe pisado por otro mod del perfil: sigue fallando cerrado en el worker, no antes.
- Un BodySlide abierto y cerrado durante la construcción no se detecta. El rig midió que el BodySlide de la construcción no
  reescribe `Config.xml` (M2) y que uno abierto a mano tampoco lo cambió al cerrarse (AC-4). Si ese archivo cambia, lo cambió
  otro programa; que no cambie no prueba nada.
- Con Steam cerrado, MO2 pregunta «Launch Steam» antes de lanzar y Sky-Claw no avisa que está esperando. Si nadie contesta,
  corta a los 11 minutos y medio y pide los dos comandos de recuperación (M5).
- Una corrida cortada deja su carpeta de trabajo en `mo2\.skyclaw\bodyslide` (29 MB con `CBBE`): Sky-Claw no la borra.
- `recuperar_todos` y `confirm-terminal` no miran el censo de procesos.
- Seguir después de un `HOLD` pide dos comandos. Un botón en la ventana sería más simple: queda para después.
- El usuario crea a mano los dos mods de MO2. Que los cree Sky-Claw es una mejora aparte.
