"""Tarjeta del cofre sobre el panel normal y su frontera de callbacks."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.gui.views.sections import cofre


def _estado(
    estado,
    acciones,
    *,
    version=None,
    ruta=None,
    steam=None,
    actualizado=None,
    puede_configurar=False,
    ruta_copia=None,
    revision="",
    en_curso=False,
    aviso="",
):
    return SimpleNamespace(
        estado=estado,
        acciones=acciones,
        version_cofre=version,
        ruta_mo2=ruta,
        ruta_copia=ruta_copia,
        version_steam=steam,
        steam_actualizado=actualizado,
        detalle="",
        puede_configurar=puede_configurar,
        revision=revision,
        en_curso=en_curso,
        aviso=aviso,
    )


@pytest.fixture
def ui_cofre(monkeypatch):
    ui = MagicMock()
    etiquetas = []
    botones = {}
    ui.campos = {}

    def elemento(texto):
        control = MagicMock()
        control.text = texto
        control.classes.return_value = control
        control.props.return_value = control
        control.style.return_value = control
        return control

    def etiqueta(texto):
        control = elemento(texto)
        etiquetas.append(control)
        return control

    def boton(texto, *, on_click):
        control = elemento(texto)
        control.clic = on_click
        botones[texto] = control
        return control

    def campo(etiqueta):
        control = elemento(etiqueta)
        control.value = ""
        ui.campos[etiqueta] = control
        return control

    ui.input.side_effect = campo
    ui.label.side_effect = etiqueta
    ui.button.side_effect = boton
    monkeypatch.setattr(cofre, "ui", ui)
    return ui, etiquetas, botones


async def test_la_tarjeta_muestra_el_cofre_la_ruta_y_el_cambio_de_steam(ui_cofre):
    ui, etiquetas, botones = ui_cofre
    leer = AsyncMock(
        return_value=_estado(
            "Cofre sellado",
            ("abrir",),
            version="1.6.1170",
            ruta="G:/Cofre/Skyrim",
            steam="1.6.1200",
            actualizado=True,
        )
    )
    solicitar = AsyncMock()

    cofre.crear_tarjeta_cofre(leer, solicitar)
    await ui.timer.call_args.args[1]()

    textos = " ".join(etiqueta.text for etiqueta in etiquetas)
    assert "Guardar en el cofre" in textos
    assert "Con el cofre sellado, MO2 sigue usando" in textos
    # Fijo en todos los estados: no puede afirmar desde dónde arranca MO2 ahora.
    assert "Skyrim. MO2 sigue usando" not in textos
    assert "Cofre sellado" in textos
    assert "1.6.1170" in textos
    assert "G:/Cofre/Skyrim" in textos
    assert "1.6.1200" in textos
    assert "Steam ya actualizó su copia" in textos
    assert not {"generation", "clone", "binding"} & set(textos.lower().split())
    botones["Volver a abrir"].set_visibility.assert_called_with(True)
    botones["Sellar"].set_visibility.assert_called_with(False)

    await botones["Actualizar estado"].clic()
    assert leer.await_count == 2
    solicitar.assert_not_awaited()


async def test_un_clic_solo_envia_la_accion_disponible_y_vuelve_a_leer_el_estado(ui_cofre):
    ui, etiquetas, botones = ui_cofre
    leer = AsyncMock(
        side_effect=[
            _estado("Cofre preparado", ("sellar",)),
            _estado("Hay un sellado pendiente", ("completar",)),
        ],
    )
    finalizar = asyncio.Event()
    iniciado = asyncio.Event()

    async def solicitar(accion):
        iniciado.set()
        await finalizar.wait()
        assert accion == "sellar"
        return "Revisá la solicitud en Telegram."

    accion = AsyncMock(side_effect=solicitar)
    cofre.crear_tarjeta_cofre(leer, accion)
    await ui.timer.call_args.args[1]()
    await botones["Preparar el cofre"].clic()
    pendiente = asyncio.create_task(botones["Sellar"].clic())
    await iniciado.wait()
    await botones["Sellar"].clic()
    finalizar.set()
    await pendiente

    accion.assert_awaited_once_with("sellar")
    assert "Hay un sellado pendiente" in [etiqueta.text for etiqueta in etiquetas]
    assert "Revisá la solicitud en Telegram." in [etiqueta.text for etiqueta in etiquetas]
    botones["Sellar"].set_visibility.assert_called_with(False)
    botones["Completar el sellado"].set_visibility.assert_called_with(True)


async def test_verificar_avisa_que_tarda_y_despues_muestra_el_resultado(ui_cofre):
    ui, etiquetas, botones = ui_cofre
    leer = AsyncMock(
        side_effect=[
            _estado("Cofre sellado", ("abrir", "verificar"), revision="Cofre sin revisar en esta sesión."),
            _estado("Cofre sellado", ("abrir", "verificar"), revision="Cofre revisado completo el 23/12."),
        ]
    )
    durante = []

    async def solicitar(accion):
        assert accion == "verificar"
        durante.extend(etiqueta.text for etiqueta in etiquetas)
        return "El cofre está intacto."

    cofre.crear_tarjeta_cofre(leer, solicitar)
    await ui.timer.call_args.args[1]()
    assert "Cofre sin revisar en esta sesión." in [etiqueta.text for etiqueta in etiquetas]

    await botones["Verificar el cofre"].clic()

    assert "Releyendo Skyrim. Puede tardar varios minutos." in durante
    textos = [etiqueta.text for etiqueta in etiquetas]
    assert "El cofre está intacto." in textos
    assert "Cofre revisado completo el 23/12." in textos
    assert "Cofre sin revisar en esta sesión." not in textos


async def test_una_lectura_fallida_quita_las_acciones_y_no_muestra_detalles_internos(ui_cofre):
    ui, etiquetas, botones = ui_cofre
    leer = AsyncMock(side_effect=[_estado("Cofre preparado", ("sellar",)), OSError("mensaje interno")])
    accion = AsyncMock()
    cofre.crear_tarjeta_cofre(leer, accion)
    await ui.timer.call_args.args[1]()

    await botones["Actualizar estado"].clic()
    await botones["Sellar"].clic()

    botones["Sellar"].set_visibility.assert_called_with(False)
    accion.assert_not_awaited()
    textos = [etiqueta.text for etiqueta in etiquetas]
    assert "No se pudo consultar el cofre." in textos
    assert all("mensaje interno" not in texto for texto in textos)


@pytest.mark.parametrize("nueva", [OSError("sin disco"), _estado("El cofre necesita revisión", ())])
async def test_actualizar_quita_el_resultado_de_la_revision_anterior(ui_cofre, nueva):
    ui, etiquetas, botones = ui_cofre
    sellado = _estado("Cofre sellado", ("abrir", "verificar"))
    cofre.crear_tarjeta_cofre(
        AsyncMock(side_effect=[sellado, sellado, nueva]), AsyncMock(return_value="El cofre está intacto.")
    )
    await ui.timer.call_args.args[1]()
    await botones["Verificar el cofre"].clic()
    assert "El cofre está intacto." in [etiqueta.text for etiqueta in etiquetas]

    await botones["Actualizar estado"].clic()

    assert "El cofre está intacto." not in [etiqueta.text for etiqueta in etiquetas]


async def test_un_pedido_fallido_conserva_su_aviso_aunque_falle_la_lectura(ui_cofre):
    ui, etiquetas, botones = ui_cofre
    leer = AsyncMock(side_effect=[_estado("Cofre preparado", ("sellar",)), OSError("sin disco")])
    cofre.crear_tarjeta_cofre(leer, AsyncMock(side_effect=OSError("sin red")))
    await ui.timer.call_args.args[1]()

    await botones["Sellar"].clic()

    assert "No se pudo solicitar el paso. Revisá el estado del cofre." in [etiqueta.text for etiqueta in etiquetas]


async def test_la_configuracion_inicial_pide_las_cinco_carpetas_y_actualiza_la_tarjeta(ui_cofre):
    ui, etiquetas, botones = ui_cofre
    leer = AsyncMock(
        side_effect=[
            _estado("Cofre sin configurar", (), puede_configurar=True),
            _estado("Cofre listo para preparar", ("preparar",)),
        ]
    )
    guardar = AsyncMock(return_value="Carpetas guardadas.")
    cofre.crear_tarjeta_cofre(leer, AsyncMock(), guardar)
    await ui.timer.call_args.args[1]()

    await botones["Usar estas carpetas"].clic()
    guardar.assert_not_awaited()
    assert "Completá las cinco carpetas." in [etiqueta.text for etiqueta in etiquetas]

    valores = {
        "Copia de Skyrim con SKSE": " E:/Copia Skyrim ",
        "Carpeta vacía para el cofre": " G:/Cofre ",
        "Carpeta vacía para arrancar con MO2": " G:/Arranque ",
        "Skyrim en Steam": " E:/Steam/Skyrim Special Edition ",
        "Instancia de MO2": " E:/MO2 ",
    }
    assert set(ui.campos) == set(valores)
    for nombre, campo in ui.campos.items():
        campo.value = valores[nombre]
    await botones["Usar estas carpetas"].clic()
    await botones["Usar estas carpetas"].clic()

    guardar.assert_awaited_once_with(
        copia_skyrim="E:/Copia Skyrim",
        carpeta_cofre="G:/Cofre",
        carpeta_arranque="G:/Arranque",
        carpeta_steam="E:/Steam/Skyrim Special Edition",
        instancia_mo2="E:/MO2",
    )
    assert "Carpetas guardadas." in [etiqueta.text for etiqueta in etiquetas]
    botones["Preparar el cofre"].set_visibility.assert_called_with(True)


async def test_volver_a_abrir_actualiza_y_muestra_la_ruta_de_la_copia_guardada(ui_cofre):
    ui, etiquetas, botones = ui_cofre
    leer = AsyncMock(
        side_effect=[
            _estado("Cofre sellado", ("abrir",), version="1.6.1170", ruta="G:/Juego"),
            _estado(
                "Copia guardada, arranque sin confirmar",
                ("abrir",),
                version="1.6.1170",
                ruta="E:/Steam/Skyrim",
                ruta_copia="G:/Juego",
            ),
        ],
    )
    solicitar = AsyncMock()
    cofre.crear_tarjeta_cofre(leer, solicitar)
    await ui.timer.call_args.args[1]()

    await botones["Volver a abrir"].clic()
    assert leer.await_count == 2
    solicitar.assert_not_awaited()
    assert botones["Volver a abrir"].text == "Cerrar detalles"
    textos = [etiqueta.text for etiqueta in etiquetas]
    assert "Ruta de la copia guardada" in textos
    assert "G:/Juego" in textos
    assert "E:/Steam/Skyrim" in textos

    await botones["Volver a abrir"].clic()
    assert botones["Volver a abrir"].text == "Volver a abrir"
    solicitar.assert_not_awaited()


async def test_la_tarjeta_se_actualiza_sola_mientras_hay_algo_en_marcha(ui_cofre):
    ui, etiquetas, botones = ui_cofre
    leer = AsyncMock(
        side_effect=[
            _estado("Copiando Skyrim", (), en_curso=True),
            _estado("Cofre listo para sellar", ("sellar",), aviso="Paso completado."),
        ]
    )
    cofre.crear_tarjeta_cofre(leer, AsyncMock())
    seguir = ui.timer.call_args_list[0].args[1]
    await seguir()
    leer.assert_not_awaited()

    await ui.timer.call_args.args[1]()
    await seguir()
    textos = [etiqueta.text for etiqueta in etiquetas]
    assert "Cofre listo para sellar" in textos
    assert "Paso completado." in textos
    botones["Sellar"].set_visibility.assert_called_with(True)

    await seguir()
    assert leer.await_count == 2, "sin nada en marcha no se consulta el disco"
