"""Pantalla del asistente de WB315. Sólo presenta.

Qué se puede hacer en cada momento lo decide el controlador, que sigue trabajando aunque se cierre este cuadro. Un
reloj lee su estado, así dos pestañas o una página recargada muestran siempre lo mismo.
"""

from __future__ import annotations

import asyncio
from functools import partial
from typing import TYPE_CHECKING, Any

from nicegui import ui

from sky_claw.app.gui.task_tracking import create_tracked_task
from sky_claw.app.gui.views.sections.guia_etapa9 import _MARCAS
from sky_claw.avisos_legales import URL_CODIGO

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sky_claw.app.gui.controllers.asistente_wb315 import Asistente, Estado
    from sky_claw.local.mo2.wb315_asistente import Instaladas, Revisado
    from sky_claw.local.mo2.wb315_carpetas import Carpeta

_TITULO = "Parche automático · Wrye Bash"
_ENLACES = {
    "Mod Organizer 2.5.2": "https://github.com/ModOrganizer2/modorganizer/releases/tag/v2.5.2",
    "LOOT 0.29.2": "https://github.com/loot/loot/releases/tag/0.29.2",
    "Guía completa": f"{URL_CODIGO}/blob/main/docs/user/wb315.md",
}
_ACCIONES = {
    "revisar": "Revisar la copia",
    "preparar": "Preparar la copia",
    "abrir": "Abrir el Panel de la copia",
    "completar": "Completar la activación",
}
_NOTAS = {
    "preparar": (
        "Preparar descarga de GitHub y PyPI las fuentes del programa auxiliar y las compila en esta PC. También baja "
        "las listas de LOOT e instala el puente en la copia. No activa ningún parche. Puede tardar varios minutos."
    ),
    "abrir": (
        "Cerrá antes tu MO2 de siempre. Esta ventana de Sky-Claw se cierra y el Panel de la copia se abre en tu "
        "navegador. Ahí abrís su MO2, ordenás con LOOT, creás el parche y decidís si activarlo. Para volver a tu "
        "instalación, cerrá ese Panel y abrí Sky-Claw como siempre."
    ),
    "completar": "MO2 ya confirmó la activación. Falta terminar de anotarla para poder abrir la copia.",
}
_MIENTRAS_TRABAJA = "Podés ocultar este cuadro. Dejá abierta la ventana de Sky-Claw hasta que termine."
_COLORES = {"info": "#f0d9a8", "ok": _MARCAS["listo"]["color"], "error": _MARCAS["falta"]["color"]}
_TEXTO = "color:#d7c9ac; font-size:15px; line-height:1.45; overflow-wrap:anywhere;"
_ENLACE = "color:#ecd9a8; font-size:15px;"
#: Con la letra del texto, porque la de los botones no distingue mayúsculas.
_CARPETA = (
    "flex:1; min-width:0; text-align:left; overflow-wrap:anywhere;"
    "font-family:'EB Garamond',serif; font-size:15px; font-weight:400; letter-spacing:0;"
)
_PULSO = 0.5


def _boton(texto: str, al_tocar: Callable[..., Any], *, principal: bool = False) -> ui.button:
    return (
        ui.button(texto, on_click=al_tocar)
        .classes("sc-btn sc-btn--gold" if principal else "sc-btn sc-btn--ghost")
        .props("flat no-caps color=sc-tema text-color=sc-tema")
    )


def _columna(separacion: int) -> ui.element:
    return ui.element("div").style(f"display:flex; flex-direction:column; gap:{separacion}px;")


def _pasos(instaladas: Instaladas) -> list[str]:
    _, skyrim, datos, mods = instaladas
    donde = f" Están en {mods} y en {datos / 'profiles'}." if datos is not None and mods is not None else ""
    return [
        "Creá una carpeta nueva en una unidad con lugar, por ejemplo D:\\WB\\Copia. Va a ocupar lo mismo que tu Skyrim "
        "y tus mods.",
        "Adentro creá tres carpetas que se llamen exactamente «MO2», «Skyrim SE» y «LOOT».",
        "En «Skyrim SE» copiá tu Skyrim completo." + (f" Está en {skyrim}." if skyrim is not None else ""),
        "En «MO2» descomprimí Mod Organizer 2.5.2. Antes de abrirlo, creá al lado de ModOrganizer.exe un documento de "
        "texto vacío llamado portable.txt. Así ese MO2 usa sólo su carpeta y no la de siempre.",
        "Abrí ese MO2, elegí el Skyrim de la copia y cerralo. Si pregunta por los enlaces «nxm», elegí «No». Así las "
        "descargas de Nexus siguen yendo a tu MO2 de siempre.",
        f"Copiá en «MO2» tus carpetas «mods» y «profiles».{donde}",
        "En «LOOT» descomprimí LOOT 0.29.2. El que trae MO2 no sirve.",
        "Abrí otra vez el MO2 de la copia, elegí tu perfil, esperá a que cargue y cerralo.",
    ]


def _ayuda(instaladas: Instaladas) -> None:
    with ui.element("details"):
        with ui.element("summary").style("cursor:pointer; color:#ecd9a8;"):
            ui.label("Cómo armar la copia").style("display:inline; font-size:15px; text-decoration:underline;")
        for numero, paso in enumerate(_pasos(instaladas), start=1):
            ui.label(f"{numero}. {paso}").style(f"{_TEXTO} margin-top:6px;")
        with ui.element("div").style("display:flex; flex-wrap:wrap; gap:6px 18px; margin-top:8px;"):
            for nombre, direccion in _ENLACES.items():
                ui.link(nombre, direccion, new_tab=True).style(_ENLACE)


def _renglon(cumple: bool, nombre: str, detalle: str, enlace: str = "") -> None:
    marca = _MARCAS["listo" if cumple else "falta"]
    with ui.element("div").style("display:flex; gap:10px;"):
        ui.label(f"{marca['glifo']} {marca['palabra']}").style(
            f"color:{marca['color']}; font-size:14px; line-height:1.55; white-space:nowrap; min-width:62px;"
        )
        with ui.element("div").style("flex:1; min-width:0;"):
            ui.label(nombre).style("color:#efe3c6; font-size:15px; line-height:1.45;")
            if detalle:
                ui.label(detalle).style(_TEXTO)
            if enlace and not cumple:
                ui.link("Ir a la descarga oficial", enlace, new_tab=True).style(_ENLACE)


def _resultado(revisado: Revisado | None) -> None:
    """Todo lo que falta se ve junto, para corregirlo de una sola vez."""
    if revisado is None:
        return
    if (copia := revisado.copia) is None:
        _renglon(False, "Corregir la copia", revisado.problema)
    elif copia.situacion == "preparada":
        _renglon(True, "Copia", f"Ya está preparada con el perfil «{copia.perfil}».")
    else:
        a_medias = (
            " Quedó una preparación a medias. Lo anterior se guarda aparte." if copia.situacion != "nueva" else ""
        )
        _renglon(
            True,
            "Copia",
            f"Perfil «{copia.perfil}» con {copia.mods} mods y {copia.activos} plugins activos.{a_medias}",
        )
    for r in revisado.requisitos:
        _renglon(r.cumple, r.nombre, r.detalle, r.enlace)


def _selector(a: Asistente, elegir: Callable[[str], None]) -> tuple[ui.element, Callable[[str], Awaitable[None]]]:
    """Recorre carpetas de esta PC. No hay forma de abrir el explorador de Windows desde la página."""
    actual: Carpeta | None = None
    pedido = 0

    async def entrar(ruta: str) -> bool:
        """``False`` si no se pudo abrir. Vale la última que se pidió, aunque otra tarde más en responder."""
        nonlocal actual, pedido
        pedido += 1
        este = pedido
        carpeta, motivo = await a.carpetas(ruta)
        if caja.is_deleted or este != pedido:
            return True
        aviso.set_text(motivo)
        if carpeta is None:
            return False
        actual = carpeta
        donde.set_text(carpeta.ruta or "Esta PC")
        subir.set_visibility(carpeta.padre is not None)
        usar.set_visibility(carpeta.ruta != "")
        lista.clear()
        with lista:
            for hija in carpeta.hijas:
                with ui.element("div").style("display:flex; align-items:center; gap:10px;"):
                    _boton(f"▸ {hija.nombre}", partial(entrar, hija.ruta)).props("align=left").style(_CARPETA)
                    if hija.copia:
                        ui.label("Tiene las tres carpetas").style("color:#9bbf8e; font-size:14px;")
                        _boton("Elegir", partial(elegir, hija.ruta))
            if not carpeta.hijas:
                ui.label("No tiene carpetas.").style(_TEXTO)
            if carpeta.recortada:
                ui.label("Hay más carpetas. Escribí la ruta para llegar a las que faltan.").style(_TEXTO)
        return True

    async def subir_un_nivel() -> None:
        if actual is not None and actual.padre is not None:
            await entrar(actual.padre)

    async def abrir(ruta: str) -> None:
        """Desde la carpeta escrita. Si todavía no sirve, desde las unidades."""
        if not await entrar(ruta):
            await entrar("")

    caja = _columna(10).props('role=group aria-label="Elegir la carpeta de la copia"')
    with caja.style("padding:12px; background:rgba(5,4,3,.46);"):
        donde = ui.label().style(_TEXTO)
        lista = _columna(6).classes("sc-scroll").style("max-height:230px; overflow-y:auto;")
        aviso = ui.label().props("role=status").style(f"{_TEXTO} color:{_COLORES['error']};")
        with ui.element("div").style("display:flex; flex-wrap:wrap; gap:10px;"):
            subir = _boton("Subir un nivel", subir_un_nivel)
            usar = _boton("Usar esta carpeta", lambda: elegir(actual.ruta) if actual is not None else None)
    return caja, abrir


def _pintar(a: Asistente, cerrar: Callable[[], object]) -> None:
    visto: Estado | None = None
    volcando = False

    def volcar() -> None:
        """Los campos siguen al controlador. Sin la marca, el primero pisaría al otro con un valor viejo."""
        nonlocal volcando
        volcando = True
        try:
            copia.set_value(a.copia)
            trabajo.set_value(a.trabajo)
        finally:
            volcando = False

    def editar() -> None:
        if not volcando:
            a.editar(copia.value or "", trabajo.value or "")
            volcar()
            refrescar()

    def elegir(ruta: str) -> None:
        selector.set_visibility(False)
        copia.set_value(ruta)

    async def examinar() -> None:
        selector.set_visibility(not selector.visible)
        if selector.visible:
            await abrir_selector(copia.value or "")

    def refrescar() -> None:
        nonlocal visto
        if (copia.value, trabajo.value) != (a.copia, a.trabajo):
            volcar()
        e = a.estado()
        if e == visto:
            return
        antes, visto = visto, e
        if antes is None or e.revisado != antes.revisado:
            casilla.set_value(False)  # se autoriza lo que se ve
            resultado.clear()
            with resultado:
                _resultado(e.revisado)
        trabajando, quieto = e.operacion != "", e.operacion == "" and e.siguiente != ""
        for campo in (copia, trabajo, boton_examinar):
            campo.set_enabled(quieto)
        if not quieto:
            selector.set_visibility(False)
        casilla.set_visibility(e.siguiente == "preparar")
        nota.set_text(_MIENTRAS_TRABAJA if trabajando else _NOTAS.get(e.siguiente, ""))
        nota.set_visibility(nota.text != "")
        progreso.set_visibility(trabajando)
        paso.set_text(f"{e.texto} ({e.hecho} de {e.total})" if e.total else e.texto)
        barra.set_value(e.hecho / e.total if e.total else 0)
        barra.props(add="" if e.total else "indeterminate", remove="indeterminate" if e.total else "")
        aviso.set_text(e.aviso)
        aviso.set_visibility(e.aviso != "")
        aviso.style(f"color:{_COLORES[e.tipo]};")
        salir.set_text("Ocultar" if trabajando else "Cerrar")
        detener.set_visibility(e.se_detiene)
        detener.set_enabled(not e.deteniendo)
        detener.set_text("Deteniendo…" if e.deteniendo else "Detener")
        principal.set_visibility(e.siguiente != "")
        principal.set_text(
            "Volver a revisar"
            if e.siguiente == "revisar" and e.revisado is not None
            else _ACCIONES.get(e.siguiente, "")
        )
        habilitar()

    def habilitar() -> None:
        principal.set_enabled(visto is None or visto.siguiente != "preparar" or casilla.value is True)

    async def pedir() -> None:
        """La próxima acción sobre lo que esta pestaña está mostrando."""
        if visto is None:
            return
        acciones: dict[str, Callable[[], Any]] = {
            "revisar": lambda: a.revisar(copia.value or "", trabajo.value or ""),
            "preparar": lambda: a.preparar(visto.revisado, autorizado=casilla.value is True),
            "abrir": lambda: a.abrir(visto.revisado),
            "completar": lambda: a.completar(visto.revisado),
        }
        if (accion := acciones.get(visto.siguiente)) is not None:
            create_tracked_task(accion(), name=f"gui-asistente-wb315-{visto.siguiente}")
            await asyncio.sleep(0)  # deja que empiece, para mostrarlo ya
            refrescar()

    def pedir_detener() -> None:
        a.detener()
        refrescar()

    ui.label(_TITULO).classes("sc-seccion-titulo")
    with ui.element("div").classes("sc-scroll").style("overflow:auto; min-height:0; padding-right:8px;"), _columna(16):
        ui.label(
            "Sky-Claw puede crear el Bashed Patch sin que uses Wrye Bash. Trabaja en una copia aparte de MO2, Skyrim y "
            "LOOT. Tu instalación de siempre no cambia."
        ).style(_TEXTO)
        ui.label(
            "Sirve para Skyrim Special Edition actualizado y en inglés. Todavía no admite el contenido pago de "
            "Anniversary Edition."
        ).style(_TEXTO)
        _ayuda(a.instaladas)
        with ui.element("div").style("display:flex; align-items:center; gap:10px;"):
            copia = (
                ui.input(label="Carpeta de la copia", value=a.copia, on_change=editar)
                .props("outlined dark dense")
                .classes("sc-campo")
                .style("flex:1; min-width:0;")
            )
            boton_examinar = _boton("Examinar…", examinar)
        selector, abrir_selector = _selector(a, elegir)
        selector.set_visibility(False)
        trabajo = (
            ui.input(label="Carpeta de trabajo", value=a.trabajo, on_change=editar)
            .props("outlined dark dense")
            .classes("sc-campo w-full")
        )
        ui.label(
            "Ahí queda el programa auxiliar, que es software libre con licencia GPL, junto con sus fuentes. No la "
            "borres mientras uses la copia."
        ).style(f"{_TEXTO} margin-top:-8px; font-size:14px;")
        resultado = _columna(10)
    # El pie no se desplaza. En una ventana chica, el avance, los avisos y los botones siguen a la vista.
    with _columna(12).style("flex:none; padding-top:14px; border-top:1px solid rgba(200,168,106,.16);"):
        nota = ui.label().style(_TEXTO)
        casilla = ui.checkbox(
            "Es una copia independiente. Autorizo a instalar en ella el puente de Sky-Claw.", on_change=habilitar
        ).style(_TEXTO)
        with _columna(8) as progreso:
            paso = ui.label().style("color:#efe3c6; font-size:15px;")
            barra = ui.linear_progress(show_value=False).props('instant-feedback aria-label="Avance"')
        aviso = ui.label().props("role=status").style("font-size:15px; line-height:1.45; overflow-wrap:anywhere;")
        with ui.element("div").style("display:flex; flex-wrap:wrap; justify-content:flex-end; gap:10px;"):
            salir = _boton("Cerrar", cerrar)
            detener = _boton("Detener", pedir_detener)
            principal = _boton("", pedir, principal=True)

    refrescar()
    ui.timer(_PULSO, refrescar)
    if visto is not None and visto.siguiente == "revisar" and visto.revisado is None and a.copia:
        create_tracked_task(a.revisar(a.copia, a.trabajo), name="gui-asistente-wb315-revisar")


def entrada_asistente_wb315(
    asistente: Callable[[], Asistente], crear_dialogo: Callable[[str], ui.dialog], *, trabajando: bool
) -> None:
    """Se puede abrir mientras corre otra cosa, para mirar el avance. El controlador impide empezar dos trabajos."""

    def abrir() -> None:
        dialogo = crear_dialogo(_TITULO).props("persistent")
        with (
            dialogo,
            ui.element("div")
            .classes("sc-placa sc-placa--modal")
            .style(
                "width:min(680px, 94vw); max-width:none; max-height:90vh; padding:22px 24px; color:#e8e2d4;"
                "display:flex; flex-direction:column; gap:14px;"
            ),
        ):
            _pintar(asistente(), dialogo.close)
        dialogo.open()

    with ui.element("div").style("display:flex; flex-wrap:wrap; align-items:center; gap:8px 14px; margin-bottom:16px;"):
        _boton("Ver el avance" if trabajando else "Preparar parche automático", abrir)
        ui.label("Crea el Bashed Patch sin abrir Wrye Bash, en una copia aparte. Es experimental.").style(
            "color:#a69d88; font-size:14px;"
        )
