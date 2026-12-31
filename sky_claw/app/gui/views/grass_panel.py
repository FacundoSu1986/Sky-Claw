"""Panel de pasto de la Forja. Sólo un pedido explícito lee el perfil, el reloj lee la tarea en memoria."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from nicegui import ui

from sky_claw.app.agent.tools.grass_tools import mensaje_de_certificacion

ACCIONES_GRASS = {
    "grass_status": "Revisar perfil",
    "analyze_grass_prerequisites": "Analizar",
    "generate_grass_cache": "Generar",
    "activate_grass_cache": "Publicar y activar",
    "deactivate_grass_cache": "Desactivar",
}
_MODOS = {"new": "Generar", "resume": "Reanudar", "rebuild": "Reconstruir"}
_FASES = {
    "launching": "Abriendo Skyrim",
    "scanning": "Generando pasto",
    "crashed": "Skyrim se cerró",
    "relaunching": "Reiniciando Skyrim",
    "finished": "Verificando la salida",
}
_ESTADO = "grass_status"
_GENERAR = "generate_grass_cache"
_ANALIZAR = "analyze_grass_prerequisites"
_ACTIVAR = "activate_grass_cache"
_APAGAR = "deactivate_grass_cache"


def acciones_disponibles(estado: dict[str, Any] | None, *, confirmacion: str = "", ocupado: bool = False) -> set[str]:
    """Ni el botón ni el agente fabrican la palabra de confirmación. El servicio revalida cada pedido."""
    if ocupado:
        return set()
    acciones = {_ESTADO}
    if not estado or estado.get("success") is not True:
        return acciones
    acciones.add(_ANALIZAR)
    if estado.get("puede_activar"):
        acciones.add(_ACTIVAR)
    if estado.get("puede_desactivar"):
        acciones.add(_APAGAR)
    generar = estado.get("generar") or {}
    if generar.get("disponible"):
        acciones.update(_MODOS.keys() & set(generar.get("modos", [])))
        if confirmacion != "REBUILD":
            acciones.discard("rebuild")
    return acciones


def _avance(progreso: dict[str, Any]) -> str:
    if "cgid_count" not in progreso:
        return ""
    minutos = int(progreso.get("elapsed_s", 0) // 60)
    return (
        f"{progreso['cgid_count']} archivos · {progreso.get('cache_size_mb', 0):.1f} MB · "
        f"{progreso.get('crash_count', 0)} caídas · {minutos // 60} h {minutos % 60} min"
    )


def describir_trabajo(trabajo: dict[str, Any] | None) -> str:
    """Se muestra la evidencia disponible. NGIO no da un porcentaje de avance fiable."""
    if not trabajo:
        return ""
    nombre = trabajo["nombre"]
    estado = trabajo["estado"]
    resultado = trabajo.get("resultado") or {}
    progreso = trabajo.get("progreso") or {}
    lineas = []
    if estado == "en_curso":
        fase = _FASES.get(progreso.get("phase", ""), "En curso")
        lineas.append(f"{ACCIONES_GRASS[nombre]} · {fase}")
    elif estado in ("fallido", "cancelado"):
        lineas.append("Se canceló la operación." if estado == "cancelado" else "No se completó la operación.")
        lineas.append(str(resultado.get("message", "")))
    elif nombre == _ANALIZAR:
        if resultado.get("ready"):
            lineas.append(f"Análisis listo. Se detectaron {resultado.get('cantidad_mundos', 0)} mundos con pasto.")
            if resultado.get("editor_ids"):
                lineas.append(", ".join(resultado["editor_ids"]))
        else:
            lineas.append("El análisis encontró impedimentos para generar.")
    elif nombre == _GENERAR and resultado.get("publicable"):
        lineas.append(
            f"{mensaje_de_certificacion(resultado)} Cerrá MO2 y Skyrim y revisá el perfil para publicar y activar."
        )
    elif nombre == _APAGAR:
        lineas.append("Consumo desactivado en el perfil. Se conservan los archivos.")
    elif nombre == _ACTIVAR:
        lineas.append("Caché publicada y activada en el perfil.")
    if avance := _avance(resultado) or _avance(progreso):
        lineas.append(avance)
    for clave in ("motivos", "bloqueos", "verdict_razones", "avisos", "teardown_failures", "limpieza_errores"):
        lineas.extend(str(v) for v in resultado.get(clave, []))
    for clave in ("aviso", "aviso_historial"):
        if aviso := resultado.get(clave):
            lineas.append(str(aviso))
    return "\n".join(dict.fromkeys(linea for linea in lineas if linea))


def _describir_perfil(estado: dict[str, Any]) -> str:
    if not estado.get("success"):
        return str(estado.get("message") or "No se pudo consultar el perfil.")
    if not estado.get("perfil"):
        return ""
    if bool(estado.get("gch_habilitado")) != bool(estado.get("mod_habilitado")):
        componente = "GCH" if estado.get("gch_habilitado") else "el mod de caché"
        consumo = f"activación parcial · sólo está habilitado {componente}"
    else:
        consumo = "consumo habilitado" if estado.get("activa") else "consumo desactivado"
    lineas = [
        f"{estado['perfil']} · {consumo} · {estado.get('archivos_en_overwrite', 0)} archivos en overwrite",
        str(estado.get("explicacion", "")),
        str((estado.get("generar") or {}).get("motivo", "")),
        *estado.get("detalles", []),
    ]
    return "\n".join(linea for linea in lineas if linea)


def crear_panel_grass(
    pedir: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
    leer: Callable[[], dict[str, Any] | None],
) -> None:
    """El estado de los controles es de la pestaña. El trabajo y su progreso sobreviven a una recarga."""
    estado: dict[str, Any] | None = None
    ultimo = leer()
    consultando = False
    botones: dict[str, ui.element] = {}

    def pintar() -> None:
        ocupado = consultando or bool(ultimo and ultimo["estado"] == "en_curso")
        habilitadas = acciones_disponibles(estado, confirmacion=palabra.value or "", ocupado=ocupado)
        generacion = (estado or {}).get("generar") or {}
        reconstruir = bool(generacion.get("disponible") and "rebuild" in generacion.get("modos", []))
        peligro.set_visibility(reconstruir and not ocupado)
        for clave, boton in botones.items():
            boton.set_visibility(clave in habilitadas or clave in {_ESTADO, "rebuild"})
            if clave in habilitadas:
                boton.props(remove="disabled")
            else:
                boton.props("disabled")
        avance.set_text(describir_trabajo(ultimo))

    def actualizar() -> None:
        nonlocal ultimo, estado
        foto = leer()
        if foto == ultimo:
            return
        ultimo = foto
        if estado is not None:
            estado = None
            perfil.set_text("Volvé a revisar el perfil al terminar para ver las acciones disponibles.")
            palabra.set_value("")
        pintar()

    def boton(clave: str, titulo: str) -> None:
        async def pulsar() -> None:
            nonlocal estado, consultando
            if consultando or clave not in acciones_disponibles(estado, confirmacion=palabra.value or ""):
                return
            datos: dict[str, Any] = {}
            if clave in _MODOS:
                datos["mode"] = clave
                if clave == "rebuild":
                    datos["rebuild_approval"] = palabra.value
            consultando = True
            pintar()
            perfil.set_text("Revisando el perfil…" if clave == _ESTADO else "Enviando el pedido…")
            try:
                respuesta = await pedir(_GENERAR if clave in _MODOS else clave, datos)
                if clave == _ESTADO or not respuesta.get("success"):
                    estado = respuesta
                    perfil.set_text(_describir_perfil(respuesta))
                else:
                    estado = None
                    perfil.set_text("Revisá el perfil al terminar para ver las acciones disponibles.")
            finally:
                consultando = False
                palabra.set_value("")
                actualizar()
                pintar()

        control = ui.element("button").classes("sc-btn sc-btn--ghost").props("type=button")
        control.style("padding:10px 16px; min-height:44px; font-size:13px;")
        with control:
            ui.label(titulo)
        control.on("click", pulsar)
        botones[clave] = control

    with (
        ui.element("section")
        .props('aria-label="Caché de pasto"')
        .classes("w-full")
        .style(
            "background:linear-gradient(110deg,#1e2923,#151813 70%); border:1px solid #656243;"
            "border-left:3px solid #a0b67b; padding:17px 20px; margin:8px 0 20px; overflow-wrap:anywhere;"
        )
    ):
        with ui.row().classes("items-center gap-3"):
            ui.icon("grass").props("aria-hidden=true").style("color:#b5d193;font-size:28px;")
            ui.label("Caché de pasto").props("role=heading aria-level=2").style(
                "font:700 18px Cinzel,serif; color:#f1e1b6; letter-spacing:.07em;"
            )
            ui.label("ETAPA 8  ·  NGIO").style("color:#c8d9b3; font-size:12px; letter-spacing:.12em;")
        ui.label(
            "Abrí Steam y MO2. Ejecutá LOOT desde Sky-Claw antes de generar. Skyrim se reinicia si se cae. "
            "Para activar o desactivar, cerrá MO2 y Skyrim."
        ).style("color:#ddd5bd; margin:7px 0; line-height:1.5;")
        estilo = "white-space:pre-line;line-height:1.55;margin:6px 0;"
        perfil = ui.label("").props("role=status").style(estilo + "color:#efdfbb;")
        avance = ui.label("").props("role=status aria-live=polite").style(estilo + "color:#d4e9bd;")
        with ui.row().classes("items-center gap-2"):
            for nombre, texto in ACCIONES_GRASS.items():
                if nombre == _GENERAR:
                    for modo in ("new", "resume"):
                        boton(modo, _MODOS[modo])
                else:
                    boton(nombre, texto)
        with ui.expansion("Reconstruir desde cero").classes("w-full").style("color:#efd3a3;") as peligro:
            ui.label("NGIO borrará la caché anterior de overwrite tras verificar el respaldo. Requiere aprobación.")
            with ui.row().classes("items-center gap-3"):
                palabra = (
                    ui.input("Escribí REBUILD para confirmar")
                    .props("outlined dark autocomplete=off")
                    .classes("sc-campo w-64")
                )
                palabra.on_value_change(lambda: pintar())
                boton("rebuild", _MODOS["rebuild"])
        pintar()
        ui.timer(1.5, actualizar)
