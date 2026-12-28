"""Seam puro para presentar el resultado estructurado de LOOT en la GUI (H-02).

Mantiene paridad con las claves estructuradas que la tool del agente LLM reenvía
desde ``LootSortingService`` (``system_tools._CLAVES_DEL_SERVICIO``), anclada en
``tests/test_gui_loot_resultado.py``. No importa NiceGUI para permanecer 100%
testeable en unidad.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from sky_claw.app.gui.controllers.ritual_runner import (
    RITUAL_RESULT_PAYLOAD_KEY,
    RITUAL_RESULT_TOOL_KEY,
    _resultados_por_owner,
    _seleccionar_resultado_owned,
    clear_ritual_result_owned,
)
from sky_claw.local.tools.tool_result import aviso_de_historial

if TYPE_CHECKING:
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

#: Conjunto congelado de claves estructuradas de ``LootSortingService`` que esta
#: vista consume. Debe coincidir con ``system_tools._CLAVES_DEL_SERVICIO``
#: (ancla en ``tests/test_gui_loot_resultado.py``).
CLAVES_ESTRUCTURADAS_LOOT: frozenset[str] = frozenset(
    {
        "outcome",
        "outcome_detail",
        "failure_reason",
        "rolled_back",
        "rollback_vetoed",
        "snapshots",
        "loot_log",
        "verification",
        "masterlist",
        "masterlist_telemetria",
        "cutover_requerido",
        "reserva_pendiente",
        "aviso_historial",
    }
)

_TITULOS_POR_OUTCOME: dict[str, str] = {
    "changed": "LOOT: orden de carga actualizado",
    "no_change": "LOOT: sin cambios necesarios",
    "fail": "LOOT: no se pudo completar el ordenamiento",
}

_ETIQUETAS_MOTIVO_FALLO: dict[str, str] = {
    "precondition_failed": "Precondición no cumplida",
    "execution_not_attributable": "Ejecución no atribuible (LOOT ya abierto o mutex ocupado)",
    "process_error": "Error al ejecutar LOOT",
    "timeout": "Tiempo de espera agotado",
    "state_unobservable": "No se pudo observar el estado del orden de carga",
    "active_plugins_changed": "Cambió la lista de plugins activos",
    "wrong_game": "LOOT apuntó a otra instalación del juego",
    "protocol_error": "Error de comunicación con el worker USVFS",
}

TonoResumenLoot = Literal["positive", "warning", "negative", "critical"]


@dataclass(frozen=True, slots=True)
class ResumenResultadoLoot:
    """Hechos estructurados del último sort de LOOT listos para renderizar en GUI."""

    tono: TonoResumenLoot
    titulo: str
    outcome: str
    detalle: str
    motivo_fallo: str | None
    restaurado: bool
    rollback_vetado: bool
    snapshots: tuple[tuple[str, str], ...]
    masterlist_acciones: tuple[tuple[str, str], ...]
    masterlist_avisos: tuple[str, ...]
    log_fatales: tuple[str, ...]
    log_errores: tuple[str, ...]
    verificacion_testigo: str | None
    load_order_reescrito: bool | None
    plugins_activos_preservados: bool | None
    plugins_sucios: tuple[tuple[str, int, int, int, str], ...] = ()
    bash_tags_plugins: tuple[tuple[str, tuple[str, ...]], ...] = ()
    telemetria_avisos: tuple[str, ...] = ()
    tags_condicionales_omitidos: int = 0
    sin_verificar_crc: int = 0
    #: Usuario nuevo sin la autoridad de load-order: el panel ofrece «Habilitar orden de carga» (rig MVP, P11).
    cutover_requerido: bool = False
    #: Una corrida anterior dejó la reserva de load-order pendiente: el panel ofrece recuperarla (rig MVP 10/12, P24).
    reserva_pendiente: bool = False
    #: El orden quedó aplicado, pero el historial no lo registró (H-3).
    aviso_historial: str | None = None


def _extraer_snapshots(raw: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(raw, list):
        return ()
    pares: list[tuple[str, str]] = []
    for item in raw:
        if isinstance(item, Mapping):
            orig = item.get("original_path")
            snap = item.get("snapshot_path")
            if isinstance(orig, str) and isinstance(snap, str) and orig and snap:
                pares.append((orig, snap))
    return tuple(pares)


def _extraer_masterlist(raw: object) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    if not isinstance(raw, Mapping):
        return (), ()
    acciones_raw = raw.get("acciones")
    acciones: list[tuple[str, str]] = []
    if isinstance(acciones_raw, Mapping):
        for clave, valor in acciones_raw.items():
            if isinstance(clave, str) and isinstance(valor, str):
                acciones.append((clave, valor))
    avisos_raw = raw.get("avisos")
    avisos: list[str] = []
    if isinstance(avisos_raw, list):
        for aviso in avisos_raw:
            if isinstance(aviso, str) and aviso.strip():
                avisos.append(aviso.strip())
    return tuple(acciones), tuple(avisos)


def _extraer_loot_log(raw: object) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not isinstance(raw, Mapping):
        return (), ()
    fatales_raw = raw.get("fatales")
    errores_raw = raw.get("errores")
    fatales = (
        tuple(x.strip() for x in fatales_raw if isinstance(x, str) and x.strip())
        if isinstance(fatales_raw, list)
        else ()
    )
    errores = (
        tuple(x.strip() for x in errores_raw if isinstance(x, str) and x.strip())
        if isinstance(errores_raw, list)
        else ()
    )
    return fatales, errores


def _extraer_verificacion(raw: object) -> tuple[str | None, bool | None, bool | None]:
    if not isinstance(raw, Mapping):
        return None, None, None
    testigo_raw = raw.get("execution_witness")
    testigo = testigo_raw if isinstance(testigo_raw, str) and testigo_raw else None
    reescrito_raw = raw.get("load_order_rewritten")
    reescrito = reescrito_raw if isinstance(reescrito_raw, bool) else None
    preservados_raw = raw.get("active_plugins_preserved")
    preservados = preservados_raw if isinstance(preservados_raw, bool) else None
    return testigo, reescrito, preservados


def _entero_seguro(valor: object) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        return 0
    return valor


def _extraer_masterlist_telemetria(
    raw: object,
) -> tuple[
    tuple[tuple[str, int, int, int, str], ...],
    tuple[tuple[str, tuple[str, ...]], ...],
    tuple[str, ...],
    int,
    int,
]:
    if not isinstance(raw, Mapping):
        return (), (), (), 0, 0
    sucios: list[tuple[str, int, int, int, str]] = []
    sucios_raw = raw.get("sucios")
    if isinstance(sucios_raw, list):
        for item in sucios_raw:
            if not isinstance(item, Mapping):
                continue
            plugin = item.get("plugin")
            if not isinstance(plugin, str) or not plugin.strip():
                continue
            util_raw = item.get("util")
            util = util_raw.strip() if isinstance(util_raw, str) else ""
            sucios.append(
                (
                    plugin.strip(),
                    _entero_seguro(item.get("itm")),
                    _entero_seguro(item.get("udr")),
                    _entero_seguro(item.get("nav")),
                    util,
                )
            )
    tags_plugins: list[tuple[str, tuple[str, ...]]] = []
    tags_raw = raw.get("bash_tags")
    if isinstance(tags_raw, list):
        for item in tags_raw:
            if not isinstance(item, Mapping):
                continue
            plugin = item.get("plugin")
            etiquetas = item.get("tags")
            if not isinstance(plugin, str) or not plugin.strip() or not isinstance(etiquetas, list):
                continue
            limpias = tuple(t.strip() for t in etiquetas if isinstance(t, str) and t.strip())
            if limpias:
                tags_plugins.append((plugin.strip(), limpias))
    avisos_raw = raw.get("avisos")
    avisos = (
        tuple(a.strip() for a in avisos_raw if isinstance(a, str) and a.strip()) if isinstance(avisos_raw, list) else ()
    )
    tags_cond = _entero_seguro(raw.get("tags_condicionales_omitidos"))
    sin_crc = _entero_seguro(raw.get("sin_verificar_crc"))
    return tuple(sucios), tuple(tags_plugins), avisos, tags_cond, sin_crc


def extraer_resumen_loot(resultado: object) -> ResumenResultadoLoot | None:
    """Convierte el dict devuelto por ``LootSortingService`` en :class:`ResumenResultadoLoot`.

    Devuelve ``None`` si ``resultado`` no es un dict o no contiene ninguna de
    las claves estructuradas de LOOT (evita renderizar paneles vacíos ante
    respuestas de otros rituales o dicts genéricos de error).
    """
    if not isinstance(resultado, Mapping):
        return None
    if not any(clave in resultado for clave in CLAVES_ESTRUCTURADAS_LOOT):
        return None

    outcome_raw = resultado.get("outcome")
    outcome = outcome_raw if isinstance(outcome_raw, str) and outcome_raw else ""
    detalle_raw = resultado.get("outcome_detail")
    detalle = detalle_raw.strip() if isinstance(detalle_raw, str) else ""

    reason_raw = resultado.get("failure_reason")
    motivo_fallo: str | None = None
    if isinstance(reason_raw, str) and reason_raw:
        etiqueta = _ETIQUETAS_MOTIVO_FALLO.get(reason_raw)
        motivo_fallo = f"{etiqueta} ({reason_raw})" if etiqueta else reason_raw

    rollback_vetado = bool(resultado.get("rollback_vetoed", False))
    restaurado = bool(resultado.get("rolled_back", False)) and not rollback_vetado
    snapshots = _extraer_snapshots(resultado.get("snapshots"))
    acciones_ml, avisos_ml = _extraer_masterlist(resultado.get("masterlist"))
    plugins_sucios, bash_tags_plugins, avisos_telemetria, tags_cond, sin_crc = _extraer_masterlist_telemetria(
        resultado.get("masterlist_telemetria")
    )
    fatales, errores = _extraer_loot_log(resultado.get("loot_log"))
    testigo, reescrito, preservados = _extraer_verificacion(resultado.get("verification"))
    aviso_historial = aviso_de_historial(resultado)

    if rollback_vetado:
        tono: TonoResumenLoot = "critical"
    elif outcome in ("changed", "no_change") and resultado.get("success", False) is True:
        # Fail-closed (P2-1): sin ``success=True`` explícito nunca es verde; con avisos,
        # errores en el log de LOOT o plugins sucios confirmados se degrada a ``warning``.
        con_avisos = avisos_ml or avisos_telemetria or plugins_sucios or fatales or errores or aviso_historial
        tono = "warning" if con_avisos else "positive"
    else:
        tono = "negative"

    cutover_requerido = resultado.get("cutover_requerido") is True
    reserva_pendiente = resultado.get("reserva_pendiente") is True
    if cutover_requerido:
        titulo = "LOOT: falta habilitar el orden de carga"
    elif reserva_pendiente:
        titulo = "LOOT: el orden de carga quedó reservado por una corrida anterior"
    else:
        titulo = _TITULOS_POR_OUTCOME.get(outcome, "LOOT: resultado del ordenamiento")
    return ResumenResultadoLoot(
        tono=tono,
        titulo=titulo,
        outcome=outcome,
        detalle=detalle,
        motivo_fallo=motivo_fallo,
        restaurado=restaurado,
        rollback_vetado=rollback_vetado,
        snapshots=snapshots,
        masterlist_acciones=acciones_ml,
        masterlist_avisos=avisos_ml,
        log_fatales=fatales,
        log_errores=errores,
        verificacion_testigo=testigo,
        load_order_reescrito=reescrito,
        plugins_activos_preservados=preservados,
        plugins_sucios=plugins_sucios,
        bash_tags_plugins=bash_tags_plugins,
        telemetria_avisos=avisos_telemetria,
        tags_condicionales_omitidos=tags_cond,
        sin_verificar_crc=sin_crc,
        # Sólo un ``True`` explícito: cualquier otro valor no ofrece habilitar (fail-closed).
        cutover_requerido=cutover_requerido,
        reserva_pendiente=reserva_pendiente,
        aviso_historial=aviso_historial,
    )


def resolve_loot_resultado(store: ReactiveStore, tab_id: str | None) -> ResumenResultadoLoot | None:
    """Devuelve el resumen estructurado de LOOT visible para ``tab_id``, o ``None``.

    Reutiliza la misma selección multi-owner de ``ritual_runner`` para que una
    pestaña nunca vea el resultado estructurado de otra.
    """
    seleccion = _seleccionar_resultado_owned(_resultados_por_owner(store), tab_id)
    if seleccion is None:
        return None
    _owner, envelope = seleccion
    if envelope.get(RITUAL_RESULT_TOOL_KEY) != "loot":
        return None
    return extraer_resumen_loot(envelope.get(RITUAL_RESULT_PAYLOAD_KEY))


def clear_loot_result_owned(store: ReactiveStore, tab_id: str | None) -> bool:
    """Limpia el resultado visible de ``tab_id`` sólo si corresponde a LOOT (fail-closed).

    Evita que la ``×`` del panel de LOOT borre accidentalmente un resultado
    accionable de otro ritual (p. ej. «Continuar DynDOLOD» o Wrye Bash) si el
    slot de la pestaña cambió entre el render y el clic.
    """
    seleccion = _seleccionar_resultado_owned(_resultados_por_owner(store), tab_id)
    if seleccion is None:
        return False
    owner_seleccionado, envelope = seleccion
    if envelope.get(RITUAL_RESULT_TOOL_KEY) != "loot":
        return False
    clear_ritual_result_owned(store, owner_seleccionado)
    return True
