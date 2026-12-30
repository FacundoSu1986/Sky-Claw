"""Cuánto puede esperar una tool del agente la aprobación del operador DENTRO del round del router.

LOOT, Pandora, ``toggle_mod``, ``uninstall_mod`` y la activación de ``setup_tools`` corren dentro del round de
tools, que el router corta a ``DEFAULT_TOOL_ROUND_TIMEOUT`` CANCELANDO la llamada. Su pedido de aprobación vence a :data:`PLAZO_APROBACION_EN_ROUND_S`, y el router
les suma ese mismo plazo al presupuesto del round (``presupuesto_del_round``): la espera de la
aprobación no le come tiempo a la corrida. Sin esa suma, aprobar tarde dejaba a LOOT con menos tiempo
que su propio runner (120 s) y el router podía cancelarlo a mitad.

Módulo liviano a propósito: lo leen el router y ``aprobacion_corridas`` sin importarse entre sí.
"""

from __future__ import annotations

#: Plazo del pedido de aprobación de las tools que esperan dentro del round del router.
PLAZO_APROBACION_EN_ROUND_S = 60.0

#: Las tools que piden aprobación DENTRO del round (BodySlide pregunta en su trabajo en segundo plano y no
#: está). Congelado por igualdad en ``tests/test_aprobacion_corridas_agente.py`` contra las recetas.
HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND: frozenset[str] = frozenset(
    {
        "run_loot_sort",
        "run_pandora",
        "generate_bashed_patch",
        "toggle_mod",
        "uninstall_mod",
        # SEC-01: la etapa 9 asistida pregunta antes de lanzar el trabajo, dentro del round. Ya no es
        # «lock-only» (#217) para esa corrida; el modo desatendido sigue preguntando en el pipeline.
        "generate_lods",
        # SEC-08: activar en modlist.txt los mods de ngio/community_shaders pide aprobación dentro del round.
        "setup_tools",
    }
)

#: Límite del job que construye el Bashed Patch (``timeout_seconds`` del backend headless; igualdad anclada en
#: ``tests/test_aprobacion_corridas_agente.py``). El router lo suma al round: con los 120 s de siempre cancelaba
#: un build sano a mitad de camino. El arranque de MO2 y sus chequeos entran en el round base.
PLAZO_CONSTRUCCION_DEL_BASHED_PATCH_EN_ROUND_S = 240.0

#: Las tools que pueden construir dentro del round. En la vía asistida es sólo un techo: responde en segundos.
HERRAMIENTAS_QUE_CONSTRUYEN_EL_BASHED_PATCH_EN_EL_ROUND: frozenset[str] = frozenset({"generate_bashed_patch"})

#: Plazo con el que las tools de abajo esperan, ANTES de preguntar, a que el backend pueda servir (H-6, #1204):
#: LOOT espera al bridge de MO2 con el ``_BRIDGE_CONNECT_TIMEOUT`` del broker (igualdad anclada en
#: ``tests/test_aprobacion_corridas_agente.py``; acá no se importa el broker para que el módulo siga liviano).
#: El router lo suma al round: un MO2 que reconecta tarde no le recorta tiempo a la corrida.
PLAZO_PREFLIGHT_DEL_BACKEND_EN_ROUND_S = 10.0

#: Las tools que hacen ese preflight dentro del round.
#: ``generate_lods`` ejecuta ``verificar_backend_listo()`` en ``_rechazo_antes_de_lanzar`` antes de
#: preguntar en modo asistido (H-6, mismo ``_BRIDGE_CONNECT_TIMEOUT`` del broker que LOOT).
HERRAMIENTAS_CON_PREFLIGHT_DEL_BACKEND_EN_EL_ROUND: frozenset[str] = frozenset({"run_loot_sort", "generate_lods"})

__all__ = [
    "HERRAMIENTAS_CON_PREFLIGHT_DEL_BACKEND_EN_EL_ROUND",
    "HERRAMIENTAS_QUE_CONSTRUYEN_EL_BASHED_PATCH_EN_EL_ROUND",
    "HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND",
    "PLAZO_APROBACION_EN_ROUND_S",
    "PLAZO_CONSTRUCCION_DEL_BASHED_PATCH_EN_ROUND_S",
    "PLAZO_PREFLIGHT_DEL_BACKEND_EN_ROUND_S",
]
