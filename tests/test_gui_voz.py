"""El dictado no envía órdenes. La lectura de respuestas se habilita por ventana."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.gui import sky_claw_gui as gui
from sky_claw.app.gui.controllers import voz
from sky_claw.app.gui.gui_event_adapter import EventType, SkyClawEvent
from sky_claw.app.gui.views.sections import voz as vista

RAIZ = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("valor,esperado", [(True, True), (False, False), ("1", False), (1, False), (None, False)])
def test_la_lectura_se_activa_con_un_si_explicito_y_por_conexion(valor, esperado):
    cliente = SimpleNamespace(storage={})
    vista.cambiar_lectura(SimpleNamespace(client=cliente, args=valor))
    assert cliente.storage == {vista.LEER: esperado}


@pytest.mark.parametrize("campo", ["response", "text"])
def test_solo_las_ventanas_conectadas_que_pidieron_voz_reciben_la_lectura(monkeypatch, campo):
    def ventana(encendida, conectada=True):
        return SimpleNamespace(
            has_socket_connection=conectada, storage={vista.LEER: encendida}, run_javascript=MagicMock()
        )

    rota, activa, silenciada, ausente = ventana(True), ventana(True), ventana(False), ventana(True, False)
    rota.run_javascript.side_effect = RuntimeError("ventana cerrada")
    monkeypatch.setattr(gui.Client, "instances", dict(enumerate([rota, activa, silenciada, ausente])))
    texto = "Texto con ' y \" y un salto\n</script> \\ ${ejemplo}."
    estado = gui.ReactiveState(MagicMock(), MagicMock(), MagicMock())
    evento = SkyClawEvent(type=EventType.LLM_RESPONSE, data={campo: texto}, source="daemon")
    estado._handle_llm_notification(evento)
    activa.run_javascript.assert_called_once()
    codigo = activa.run_javascript.call_args.args[0]
    assert codigo.startswith("window.skyClawVoz?.leer(")
    assert json.loads(codigo.partition("(")[2][:-1]) == texto
    silenciada.run_javascript.assert_not_called()
    ausente.run_javascript.assert_not_called()


def test_al_confirmarse_una_charla_nueva_se_descartan_los_borradores_y_la_captura(monkeypatch):
    ventanas = [
        SimpleNamespace(
            storage={"borrador_del_chat": "texto privado", vista.LEER: leer},
            has_socket_connection=conectada,
            run_javascript=MagicMock(),
        )
        for leer, conectada in ((True, True), (False, True), (True, False))
    ]
    monkeypatch.setattr(gui.Client, "instances", dict(enumerate(ventanas)))
    monkeypatch.setattr(gui, "event_bus", MagicMock())
    gui._handle_daemon_message({"type": "chat_reset"})
    for cliente in ventanas:
        assert "borrador_del_chat" not in cliente.storage
        if cliente.has_socket_connection:
            cliente.run_javascript.assert_called_once_with("window.skyClawVoz?.cancelar()")
        else:
            cliente.run_javascript.assert_not_called()
    assert ventanas[0].storage[vista.LEER] is True


@pytest.mark.parametrize("entrada", [None, {}, True, 0, -1, "'; alert(1); //", 10**50])
async def test_un_identificador_invalido_no_dispara_la_captura(entrada):
    cliente = MagicMock()
    await vista.dictar(SimpleNamespace(client=cliente, args=entrada))
    cliente.run_javascript.assert_not_called()


@pytest.mark.parametrize("caso", ["ok", "sin_motor", "cancelado", "tiempo", "sin_voz"])
async def test_el_boton_solo_devuelve_el_resultado_a_la_ventana_que_dicto(monkeypatch, caso):
    llamadas = []

    def ejecutar(codigo, **opciones):
        llamadas.append(codigo)
        if ".grabar(" in codigo:
            assert opciones["timeout"] > voz.SEGUNDOS
            if caso == "tiempo":
                raise TimeoutError
            return asyncio.sleep(0, result=None if caso == "cancelado" else "muestra")
        return None

    cliente = SimpleNamespace(run_javascript=ejecutar)
    transcribir = AsyncMock(return_value='Revisá "mi lista"')
    if caso == "sin_voz":
        transcribir.side_effect = voz.VozError("No se oyó voz.")
    monkeypatch.setattr(voz, "preparado", AsyncMock(return_value=caso != "sin_motor"))
    monkeypatch.setattr(voz, "transcribir", transcribir)
    await vista.dictar(SimpleNamespace(client=cliente, args=8))
    if caso == "sin_motor":
        assert len(llamadas) == 1 and "PrepararVoz" in llamadas[0]
    else:
        assert llamadas[0] == f"window.skyClawVoz?.grabar(8, {voz.SEGUNDOS})"
    if caso in {"ok", "sin_voz"}:
        transcribir.assert_awaited_once_with("muestra")
    else:
        transcribir.assert_not_awaited()
    if caso != "cancelado":
        final = llamadas[-1]
        assert final.startswith("window.skyClawVoz?.finalizar(")
        numero, texto, aviso, mostrar_preparacion = json.loads("[" + final.partition("(")[2][:-1] + "]")
        assert numero == 8
        assert mostrar_preparacion is (caso == "sin_motor")
        if caso == "ok":
            assert texto == 'Revisá "mi lista"' and not aviso
        else:
            assert not texto and aviso


@pytest.mark.skipif(not shutil.which("node"), reason="Requiere Node.js para el cliente de voz")
def test_cliente_de_voz():
    subprocess.run(["node", "tests/voz_cliente.mjs"], cwd=RAIZ, check=True, timeout=30)
