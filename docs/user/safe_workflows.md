# Flujos seguros

> **Audiencia:** usuarios y operadores que ejecutan tools de modding.
>
> **Estado:** Implementado en sus controles; la cobertura end-to-end varía por
> runner.
>
> **Fuentes canónicas:** `sky_claw/local/AGENTS.md`,
> `sky_claw/app/orchestrator/` y `sky_claw/local/mo2/`.
>
> **Última verificación:** 2026-07-25 sobre `origin/main` `c6ab35e`.

## Primer arranque

1. Usar un perfil MO2 descartable.
2. Completar configuración y escaneo sin ejecutar herramientas.
3. Confirmar instancia, perfil, ejecutables y rutas sandbox.
4. Instalar y validar el bridge USVFS.
5. Crear un baseline conocido y conservar evidencia fuera del perfil.

## Antes de una operación

- No hay otro escritor sobre el mismo perfil o load order.
- El preflight coincide con la intención.
- El preview no muestra rutas fuera del sandbox.
- Existe snapshot o backup para cada archivo mutable.
- La aprobación HITL corresponde a la operación que se ejecutará.

## Durante y después

No cambiar de perfil ni cerrar MO2 durante una ejecución brokerizada. Al
finalizar, revisar resultado, journal, artefactos y procesos. Un `success=true`
sin artefacto esperado no basta para una validación real.

## Desinstalar un mod y deshacer

Pedíselo al agente por el chat o por Telegram: «desinstalá SkyUI». Antes de tocar nada te muestra en qué
perfiles está activo y qué plugins trae, y espera tu aprobación.

- **No se borra nada.** El mod se mueve a la papelera de Sky-Claw y sale de todos los perfiles.
- **Para deshacer:** cerrá Mod Organizer y pedile «restaurá SkyUI». Vuelve con el mismo estado (activo o no)
  y la misma prioridad. Si ya instalaste otro mod con ese nombre, no lo pisa: te avisa.
- **Cerrá Skyrim antes.** Con el juego abierto no se desinstala ni se restaura.
- **Si LOOT está ordenando,** Sky-Claw te avisa y no toca nada: pedilo de nuevo cuando termine.
- **Si el mod cambia mientras esperás para aprobar** (lo reinstalaste, editaste un plugin o lo activaste en otro perfil), no lo toca y
  te pide que lo intentes de nuevo.
- **Si al restaurar un perfil no se deja escribir,** el mod vuelve igual y Sky-Claw recuerda cómo estaba ahí: volvé a
  pedir que lo restaure antes de abrir Mod Organizer.
- **Partidas guardadas:** si el mod trae plugins, una partida creada con ellos puede fallar sin el mod.
- **Espacio en disco:** la papelera no se vacía sola. Está al lado de tu carpeta `mods`, en
  `.skyclaw\papelera\mods` (el último nombre es el de tu carpeta de mods). Cada mod es una subcarpeta con
  fecha, y su `ficha.json` dice cuál es. Cuando estés seguro de no necesitarlos, borrá esas subcarpetas desde
  el Explorador.

## Orden del pipeline

El DAG canónico vive en `sky_claw/local/AGENTS.md`. xEdit/QAC pertenece a la
etapa 1 y LOOT a la etapa 5. CAO es una acción por mod y no una barrera global,
pero esa propiedad no altera el orden canónico de xEdit y LOOT.

## Criterios de parada

Detener nuevas operaciones ante drift de perfil, pérdida de lock, timeout sin
reap comprobado, rollback incompleto, backup preservado por fallo de rollback
o ausencia de visibilidad USVFS.
