# AGENTS.md — runners y servicios de tools

Aplican [`../AGENTS.md`](../AGENTS.md), que contiene el DAG canónico, y las
reglas raíz.

## Fuentes obligatorias

El runner, su service, `tool_result.py`, tests contractuales y el
`AGENTS.md` de MO2 si la ejecución usa VFS.

## Invariantes

- Nuevos resultados incluyen `success: bool` y `message: str` — **salvo la
  excepción registrada abajo**. La regla vale para lo que un dispatcher pueda
  alcanzar; una excepción sin registrar acá es un defecto, no un permiso.
- Sólo `normalize_tool_result()` conoce las claves legacy comunes.
- Construir subprocess como argumentos, validar paths y aplicar timeout.
- En timeout/cancelación: terminar árbol y reap antes de devolver.
- No afirmar smoke real a partir de un mock.

## Excepción registrada al contrato `success`/`message`

`dyndolod_uia_preflight.ResultadoPreflightUIA` **no** lleva `success`/`message`,
y es deliberado. Vive acá por dominio —observa la GUI de TexGen/DynDOLOD— pero no
es un tool: no está cableado a `tool_dispatcher` ni a `AsyncToolRegistry`, a
propósito. El motivo es de semántica, no de comodidad: un `success=True` sobre un
preflight de UI Automation se lee como *"DynDOLOD va a escribir bien"*, y eso es
exactamente lo que la observación **no** puede afirmar — entre lo que muestra la
caja de texto y dónde aterrizan los bytes hay un preset y un `-o:` cuya autoridad
relativa todavía no está establecida. El veredicto va en un enum de TRES valores
(`MATCH` / `MISMATCH` / `UNKNOWN`), porque con dos no hay dónde poner la
ambigüedad.

Qué la verifica —sin esto la excepción envejece como cualquier otra prosa—:
`tests/test_dyndolod_uia_preflight.py::test_el_resultado_no_expone_un_success_booleano`
falla si alguien le agrega el campo, y `test_las_razones_estan_congeladas` exige
que toda razón nueva se declare en vez de reciclar una existente.

**Cuándo deja de aplicar:** el día que T5-v2 exponga esta capacidad como tool
—desde la GUI, desde el agente LLM, o desde ambos—, el resultado que cruce esa
frontera sí debe cumplir el contrato. La traducción se hace en el borde; el enum
de tres valores no se aplana a un booleano para conseguirlo.

## texconv (generador nativo de parallax, NP-E0b)

`texconv_runner.py` es el **único** camino que ejecuta `texconv`, y siempre sobre una COPIA verificada contra el pin
(`native_parallax/export.py`, `TEXCONV_PIN_VIGENTE`) en un directorio privado. Un segundo camino a `texconv` rompe
`tests/test_texconv_invariant.py`: decidí su receta antes de agregarlo. Sus tests usan un `texconv` FALSO; el smoke con
el binario real es `tests/test_texconv_real.py` (Windows, `SKYCLAW_TEXCONV_EXE`) y es lo único que sostiene afirmaciones
sobre el binario. Detalle y límites: ADR 0014, «Actualización de NP-E0b». El directorio de trabajo se borra con
`rmtree_link_aware(limpiar_readonly=True)` y nunca con `shutil.rmtree` (`tests/test_borrado_recursivo.py`, junto a la
tabla de procedencia de flags de `tests/test_contrato_argumentos_cli.py`: un lanzador nuevo entra en las dos anclas).

## Verificación segura

Tests unitarios para argumentos y contratos; integración para lifecycle; rig
real por runner antes de una garantía operativa.

## QuickAutoClean en «Limpiar Archivos»

El [ensayo con SSEEdit 4.1.5f](../../../docs/validation/2026-12-31_quickautoclean.md)
verificó cinco pasadas del ritual sobre copias independientes. Conservar la doble
pasada de Dawnguard, la comprobación de cada informe y archivo, y los avisos
manuales de `xedit_service.py`. Falta la aceptación humana del recorrido integrado.
