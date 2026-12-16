# BodySlide — plan de Activación

Fecha: 2026-12-16. Base: `origin/main` `0964584d`. Estado: **propuesta, sin implementar**.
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
  `Sky-Claw BodySlide Output` creado y habilitado, mod scratch.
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
