# Fuentes de verdad

> **Audiencia:** usuarios, desarrolladores, operadores y agentes.
>
> **Estado:** política vigente para resolver drift.
>
> **Fuentes canónicas:** código, ADR, instrucciones e índices del árbol actual.
>
> **Última verificación integral:** 2026-07-25 sobre `origin/main` `c6ab35e`.
>
> **Sincronización de política anti-drift y DB/lifecycle:** 2026-08-16 sobre
> `main` `7156718`; no implica reverificación integral del resto del mapa.

## Precedencia de instrucciones para agentes

Dentro del repositorio, el `AGENTS.md` aplicable es la fuente canónica de
instrucciones para agentes. Se leen desde la raíz hasta el subárbol concreto;
un archivo más profundo añade o especializa reglas dentro de su alcance. Ninguna
guía derivada, auditoría o comentario de PR puede sustituir esas invariantes.

## Precedencia para describir el runtime

1. Código ejecutable del árbol actual y comportamiento ejercitado por tests.
2. ADR aceptado para intención y decisión arquitectónica.
3. Referencia técnica verificada en `docs/api/`.
4. Guías de arquitectura, usuario y operación.
5. Estado OODA y backlogs.
6. Auditorías, especificaciones y comentarios de PR históricos.

Los tests prueban el comportamiento que ejercitan; no convierten una afirmación
de smoke real en verdadera.

### Regla de seguridad para agentes de IA

La documentación derivada puede quedar detrás del runtime. Si una guía, README,
diagrama, plan o auditoría contradice el código actual o un test conductual
relevante, el agente **no debe modificar producción para hacerla coincidir con
esa documentación**. Debe:

1. registrar la discrepancia como `DOCUMENTATION_DRIFT`;
2. trazar el caller productivo y el contrato vigente;
3. usar código + tests como autoridad de comportamiento mientras se verifica la
   intención arquitectónica;
4. consultar ADR vigentes cuando la contradicción sea de diseño;
5. corregir la documentación por separado cuando el contrato quede demostrado.

Un SHA o una fecha reciente en un documento no reemplazan esa verificación. No
se debe actualizar una marca de "última verificación" si no se revisó el alcance
que esa marca pretende cubrir.

## Mapa

| Tema | Fuente principal |
|---|---|
| Arranque, composición y cierre | `sky_claw/app_context.py`, `sky_claw/__main__.py` |
| Contratos Pydantic | `sky_claw/app/core/contracts.py`, `sky_claw/app/core/schemas.py` |
| Resultado común | `sky_claw/local/tools/tool_result.py` y tests ancla |
| Ruta LLM | `sky_claw/app/agent/router.py`, `sky_claw/app/agent/tools/` |
| Ruta de rituales | `sky_claw/app/orchestrator/supervisor.py`, `sky_claw/app/orchestrator/tool_dispatcher.py`, `sky_claw/app/orchestrator/tool_strategies/` |
| DB y lifecycle | `sky_claw/app/core/db_lifecycle.py`, `sky_claw/app/core/database.py`, `sky_claw/app/db/` |
| Buses | `sky_claw/app/core/event_bus.py`, `sky_claw/app/gui/gui_event_adapter.py` |
| Seguridad | `sky_claw/app/security/`, `sky_claw/config.py`, callers productivos |
| MO2/USVFS | `sky_claw/local/mo2/`, ADR 0007 |
| DAG de modding | `sky_claw/local/AGENTS.md` |
| Clean-room del generador nativo de parallax | `CLEAN_ROOM.md`, ADR 0013, `tests/test_clean_room_invariant.py` |
| Generador nativo de parallax: design brief, layout de producto y dependencias | ADR 0014 (`Aceptada`, 2026-10-19), `docs/design/research/2026-09-21-native-parallax-battle/50_sintesis_c.md`, issue #676 |
| CI | `.github/workflows/ci.yml` |
| Packaging | `sky_claw.spec`, `build.bat`, workflow Build |

## Procedimiento ante una contradicción

1. Refrescar `origin/main`.
2. Trazar el caller productivo, no sólo la definición aislada.
3. Verificar tests y ADR relevantes.
4. Corregir la página derivada o etiquetarla como histórica.
5. Registrar SHA y punto no verificado.

No crear una política nueva para “hacer coincidir” dos documentos antiguos.
