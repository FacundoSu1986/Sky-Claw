"""PR 2c-2a: ``run_bodyslide`` corre como trabajo en segundo plano (R-8).

El router LLM corta cada round de tools a ``DEFAULT_TOOL_ROUND_TIMEOUT`` (120 s)
**cancelando** la llamada. Desde 2c-1, cancelar con el proceso lanzado deja el
journal de la config en ``LANZADO`` (HOLD sin restaurar). Un build largo
corriendo dentro del round terminaba entonces SIEMPRE en HOLD.

Propiedad: *el round del router nunca contiene la corrida*. La tool responde
con un ``trabajo_id`` antes de que la corrida termine, la corrida vive en una
task del gestor (una a la vez) y el aviso de fin viaja por ``notify_operator``.
El apagado (``cerrar``) cancela la task viva: eso sigue la regla de 2c-1 (HOLD
si el proceso estaba lanzado), nunca una restauración a ciegas.
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.agent.tools.bodyslide_tools import (
    GestorDeTrabajosDeBodySlide,
    TrabajoDeBodySlide,
    bodyslide_status,
    iniciar_run_bodyslide,
)
from sky_claw.local.tools.bodyslide_runner import BodySlideConfig, BodySlideRunner
from tests._aprobacion_agente import GuardQueAprueba

_RAIZ = pathlib.Path(__file__).resolve().parents[1]


class _Avisos:
    """Doble de ``HITLGuard.notify_operator``: registra cada aviso."""

    def __init__(self) -> None:
        self.mensajes: list[str] = []

    async def __call__(self, mensaje: str) -> None:
        self.mensajes.append(mensaje)


def _ejecutar_bloqueado() -> tuple[Callable[[], Awaitable[str]], asyncio.Event, asyncio.Event, list[str]]:
    """Una corrida que no termina hasta que el test la suelta."""
    entro = asyncio.Event()
    soltar = asyncio.Event()
    eventos: list[str] = []

    async def _ejecutar() -> str:
        entro.set()
        try:
            await soltar.wait()
        except asyncio.CancelledError:
            eventos.append("cancelada")
            raise
        eventos.append("terminada")
        return json.dumps({"success": True, "message": ""})

    return _ejecutar, entro, soltar, eventos


async def _terminar(gestor: GestorDeTrabajosDeBodySlide) -> None:
    trabajo = gestor.actual
    assert trabajo is not None and trabajo.tarea is not None
    await asyncio.wait_for(trabajo.tarea, timeout=5)


# ---------------------------------------------------------------------------
# El gestor
# ---------------------------------------------------------------------------


async def test_iniciar_responde_con_trabajo_id_antes_de_que_termine_la_corrida() -> None:
    # Arrange
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    ejecutar, entro, soltar, eventos = _ejecutar_bloqueado()

    # Act
    respuesta = gestor.iniciar(ejecutar, parametros={"group": "CBBE"})
    await asyncio.wait_for(entro.wait(), timeout=5)

    # Assert: la corrida está viva y la respuesta ya volvió.
    assert respuesta["success"] is True
    assert respuesta["message"] == ""
    assert respuesta["trabajo_id"].startswith("bodyslide-")
    assert respuesta["estado"] == "en_curso"
    assert eventos == []
    soltar.set()
    await _terminar(gestor)


async def test_una_segunda_corrida_con_la_primera_viva_se_rechaza_sin_lanzar() -> None:
    # Arrange
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    ejecutar, entro, soltar, _ = _ejecutar_bloqueado()
    primera = gestor.iniciar(ejecutar, parametros={"group": "CBBE"})
    await asyncio.wait_for(entro.wait(), timeout=5)
    segunda_ejecutar = AsyncMock(return_value=json.dumps({"success": True, "message": ""}))

    # Act
    segunda = gestor.iniciar(segunda_ejecutar, parametros={"group": "3BA"})

    # Assert
    assert segunda["success"] is False
    assert segunda["trabajo_id"] == primera["trabajo_id"]
    assert "en curso" in segunda["message"]
    segunda_ejecutar.assert_not_called()
    soltar.set()
    await _terminar(gestor)


@pytest.mark.parametrize(
    ("resultado", "estado", "marca"),
    [
        ({"success": True, "message": ""}, "exitoso", "✅"),
        ({"success": False, "message": "CAPABILITY_UNKNOWN: -q sin verificar"}, "fallido", "❌"),
        ({"error": "BodySlide requiere protección; faltan: lock_manager"}, "fallido", "❌"),
    ],
)
async def test_al_terminar_registra_el_resultado_y_avisa_una_vez(
    resultado: dict[str, Any], estado: str, marca: str
) -> None:
    # Arrange
    avisos = _Avisos()
    gestor = GestorDeTrabajosDeBodySlide(notificar=avisos)

    # Act
    gestor.iniciar(AsyncMock(return_value=json.dumps(resultado)), parametros={"group": "CBBE"})
    await _terminar(gestor)

    # Assert
    trabajo = gestor.actual
    assert trabajo is not None
    assert trabajo.estado == estado
    assert trabajo.resultado == resultado
    assert len(avisos.mensajes) == 1
    assert avisos.mensajes[0].startswith(marca)
    assert "CBBE" in avisos.mensajes[0]
    if estado == "fallido":
        detalle = resultado.get("message") or resultado.get("error")
        assert str(detalle) in avisos.mensajes[0]


async def test_un_resultado_que_no_es_json_es_fallido_no_exitoso() -> None:
    avisos = _Avisos()
    gestor = GestorDeTrabajosDeBodySlide(notificar=avisos)

    gestor.iniciar(AsyncMock(return_value="no es json"), parametros={"group": "CBBE"})
    await _terminar(gestor)

    assert gestor.actual is not None and gestor.actual.estado == "fallido"
    assert avisos.mensajes[0].startswith("❌")


async def test_una_excepcion_de_la_corrida_es_fallida_y_se_avisa() -> None:
    avisos = _Avisos()
    gestor = GestorDeTrabajosDeBodySlide(notificar=avisos)

    gestor.iniciar(AsyncMock(side_effect=RuntimeError("boom")), parametros={"group": "CBBE"})
    await _terminar(gestor)

    assert gestor.actual is not None and gestor.actual.estado == "fallido"
    assert "boom" in avisos.mensajes[0]


async def test_un_aviso_que_falla_no_cambia_el_resultado() -> None:
    gestor = GestorDeTrabajosDeBodySlide(notificar=AsyncMock(side_effect=ConnectionError("telegram caído")))

    gestor.iniciar(AsyncMock(return_value=json.dumps({"success": True, "message": ""})), parametros={})
    await _terminar(gestor)

    assert gestor.actual is not None and gestor.actual.estado == "exitoso"


async def test_terminada_una_corrida_se_puede_lanzar_otra() -> None:
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    gestor.iniciar(AsyncMock(return_value=json.dumps({"success": True, "message": ""})), parametros={})
    await _terminar(gestor)

    segunda = gestor.iniciar(AsyncMock(return_value=json.dumps({"success": True, "message": ""})), parametros={})

    assert segunda["success"] is True
    await _terminar(gestor)


async def test_cerrar_cancela_la_corrida_viva_y_avisa_la_cancelacion() -> None:
    # Arrange
    avisos = _Avisos()
    gestor = GestorDeTrabajosDeBodySlide(notificar=avisos)
    ejecutar, entro, _soltar, eventos = _ejecutar_bloqueado()
    gestor.iniciar(ejecutar, parametros={"group": "CBBE"})
    await asyncio.wait_for(entro.wait(), timeout=5)

    # Act
    await asyncio.wait_for(gestor.cerrar(), timeout=5)

    # Assert: la cancelación llegó a la corrida (el runner decide HOLD o restaurar).
    assert eventos == ["cancelada"]
    assert gestor.actual is not None and gestor.actual.estado == "cancelado"
    assert len(avisos.mensajes) == 1
    assert avisos.mensajes[0].startswith("⏹️")
    assert gestor.en_curso() is None


async def test_cerrar_sin_trabajos_no_hace_nada() -> None:
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())

    await asyncio.wait_for(gestor.cerrar(), timeout=5)

    assert gestor.actual is None


async def test_cerrar_cancela_una_tarea_que_no_llego_a_arrancar() -> None:
    """Una task cancelada antes de su primer paso no corre su handler: ``cerrar`` la cierra igual."""
    avisos = _Avisos()
    gestor = GestorDeTrabajosDeBodySlide(notificar=avisos)
    ejecutar, _entro, _soltar, eventos = _ejecutar_bloqueado()
    gestor.iniciar(ejecutar, parametros={"group": "CBBE"})

    # Sin ``wait_for``: envolver ``cerrar`` en otra task le daría a la corrida su primer paso.
    await gestor.cerrar()

    assert eventos == []
    assert gestor.actual is not None and gestor.actual.estado == "cancelado"
    assert len(avisos.mensajes) == 1


# ---------------------------------------------------------------------------
# La tool
# ---------------------------------------------------------------------------


async def test_sin_gestor_la_tool_falla_cerrada_sin_correr() -> None:
    runner = MagicMock(spec=BodySlideRunner)
    runner.run_batch = AsyncMock()

    salida = json.loads(
        await iniciar_run_bodyslide(
            None,
            runner,
            group="CBBE",
            output_path="meshes",
            preset=None,
            build_morphs=True,
            lock_manager=MagicMock(),
            snapshot_manager=MagicMock(),
        )
    )

    assert salida["success"] is False
    assert "segundo plano" in salida["message"]
    runner.run_batch.assert_not_called()


async def test_sin_runner_responde_no_configurado_sin_lanzar_trabajo() -> None:
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())

    salida = json.loads(
        await iniciar_run_bodyslide(
            gestor,
            None,
            group="CBBE",
            output_path="meshes",
            preset=None,
            build_morphs=True,
            lock_manager=MagicMock(),
            snapshot_manager=MagicMock(),
        )
    )

    assert "not configured" in salida["error"]
    assert gestor.actual is None


def _registry(tmp_path: pathlib.Path, runner: Any, gestor: GestorDeTrabajosDeBodySlide | None) -> AsyncToolRegistry:
    mo2 = MagicMock()
    mo2.root = tmp_path
    return AsyncToolRegistry(
        registry=MagicMock(),
        mo2=mo2,
        sync_engine=MagicMock(),
        loot_exe=None,
        bodyslide_runner=runner,
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        bodyslide_jobs=gestor,
        # La corrida pide aprobación dentro del trabajo (aprobacion_corridas): acá se prueba el trabajo.
        hitl=GuardQueAprueba(),
    )


async def test_el_registry_lanza_la_corrida_en_segundo_plano_con_los_parametros_validados(
    tmp_path: pathlib.Path,
) -> None:
    from sky_claw.local.tools.output_targets import bodyslide_output_target

    # Arrange: el runner no termina hasta que el test lo suelta.
    game = tmp_path / "game"
    entro = asyncio.Event()
    soltar = asyncio.Event()

    async def _run_batch(*_args: Any, **_kwargs: Any) -> MagicMock:
        entro.set()
        await soltar.wait()
        return MagicMock(success=True, message="", return_code=0, stdout="", stderr="", duration_seconds=1.0)

    runner = MagicMock(spec=BodySlideRunner)
    runner.config = BodySlideConfig(bodyslide_exe=tmp_path / "BodySlide.exe", game_path=game)
    runner.run_batch = AsyncMock(side_effect=_run_batch)
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    reg = _registry(tmp_path, runner, gestor)
    transaction = MagicMock()
    transaction.lease_lost = False
    transaction.__aenter__ = AsyncMock(return_value=transaction)
    transaction.__aexit__ = AsyncMock(return_value=None)

    # El gate que pregunta el preset (test_bodyslide_agente_pide_preset) se deja pasar: acá se prueba la
    # mecánica del trabajo en segundo plano, no la elección.
    with (
        patch("sky_claw.app.db.locks.SnapshotTransactionLock", return_value=transaction),
        patch("sky_claw.app.agent.tools.respuesta_sin_construir_bodyslide", new=AsyncMock(return_value=None)),
    ):
        # Act
        respuesta = json.loads(
            await reg.execute("run_bodyslide", {"group": "3BA", "preset": "Zeroed Sliders", "build_morphs": False})
        )
        await asyncio.wait_for(entro.wait(), timeout=5)

        # Assert: la tool ya respondió y la corrida sigue viva.
        assert respuesta["success"] is True
        assert respuesta["trabajo_id"].startswith("bodyslide-")
        assert gestor.en_curso() is not None
        soltar.set()
        await _terminar(gestor)

    esperado = bodyslide_output_target(game=game, group="3BA")
    runner.run_batch.assert_awaited_once_with("3BA", str(esperado), preset="Zeroed Sliders", build_morphs=False)
    assert gestor.actual is not None and gestor.actual.parametros == {
        "group": "3BA",
        "preset": "Zeroed Sliders",
        "build_morphs": False,
    }


def test_el_descriptor_anuncia_el_segundo_plano(tmp_path: pathlib.Path) -> None:
    reg = _registry(tmp_path, None, GestorDeTrabajosDeBodySlide(notificar=_Avisos()))

    assert "background" in reg.tools["run_bodyslide"].description


# ---------------------------------------------------------------------------
# Cableado del AppContext (único constructor productivo del registry)
# ---------------------------------------------------------------------------


def _llamadas(arbol: ast.AST, nombre: str) -> list[ast.Call]:
    return [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call)
        and (
            (isinstance(n.func, ast.Name) and n.func.id == nombre)
            or (isinstance(n.func, ast.Attribute) and n.func.attr == nombre)
        )
    ]


def test_todo_registry_productivo_recibe_el_gestor_y_su_cierre_esta_registrado() -> None:
    """Enumera los constructores productivos de ``AsyncToolRegistry``: todos reciben ``bodyslide_jobs``.

    Sin el gestor la tool falla cerrada; sin el cierre registrado, el apagado dejaría la corrida
    huérfana en vez de cancelarla (y llevar el journal a HOLD).
    """
    constructores: dict[str, list[ast.Call]] = {}
    for ruta in sorted((_RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        llamadas = _llamadas(arbol, "AsyncToolRegistry")
        if llamadas:
            constructores[ruta.relative_to(_RAIZ).as_posix()] = llamadas

    assert set(constructores) == {"sky_claw/app_context.py"}
    for llamadas in constructores.values():
        for llamada in llamadas:
            assert "bodyslide_jobs" in {k.arg for k in llamada.keywords}

    arbol = ast.parse((_RAIZ / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))
    assert _llamadas(arbol, "GestorDeTrabajosDeBodySlide"), "el AppContext no construye el gestor"
    cierres = [
        llamada
        for llamada in _llamadas(arbol, "_push_startup_cleanup")
        if llamada.args
        and isinstance(llamada.args[0], ast.Attribute)
        and llamada.args[0].attr == "cerrar"
        and isinstance(llamada.args[0].value, ast.Name)
        and llamada.args[0].value.id == "bodyslide_jobs"
    ]
    assert len(cierres) == 1, "el cierre del gestor de BodySlide no está registrado en el cleanup"


# ---------------------------------------------------------------------------
# Review Codex #1024 (P2): el resultado es consultable, no solo un aviso
# ---------------------------------------------------------------------------
#
# ``notify_operator`` solo entrega por Telegram: desde ``/api/chat`` sin ese canal,
# el aviso de fin se descartaba y el resultado de la corrida —incluido el de una
# config que quedó en HOLD— no le llegaba a nadie. Mismo cierre que la etapa 9
# (``lods_status``): una tool de solo lectura con el trabajo en curso o el último.


async def test_estado_sin_trabajos_lo_dice_sin_fallar() -> None:
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())

    estado = json.loads(await bodyslide_status(gestor))

    assert estado["success"] is True
    assert estado["trabajo"] is None


async def test_estado_sin_gestor_falla_cerrada() -> None:
    estado = json.loads(await bodyslide_status(None))

    assert estado["success"] is False
    assert estado["message"]


async def test_estado_muestra_la_corrida_viva() -> None:
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    ejecutar, entro, soltar, _ = _ejecutar_bloqueado()
    respuesta = gestor.iniciar(ejecutar, parametros={"group": "CBBE"})
    await asyncio.wait_for(entro.wait(), timeout=5)

    estado = json.loads(await bodyslide_status(gestor))

    assert estado["trabajo"]["trabajo_id"] == respuesta["trabajo_id"]
    assert estado["trabajo"]["estado"] == "en_curso"
    assert "resultado" not in estado["trabajo"]
    soltar.set()
    await _terminar(gestor)


async def test_estado_devuelve_el_resultado_de_un_fallo_sin_canal_de_avisos() -> None:
    """Sin ``notificar`` (sin Telegram) el resultado sigue siendo recuperable."""
    gestor = GestorDeTrabajosDeBodySlide(notificar=None)
    resultado = {"success": False, "message": "CAPABILITY_UNKNOWN: -q sin verificar", "return_code": -1}
    gestor.iniciar(AsyncMock(return_value=json.dumps(resultado)), parametros={"group": "CBBE"})
    await _terminar(gestor)

    estado = json.loads(await bodyslide_status(gestor))

    assert estado["trabajo"]["estado"] == "fallido"
    assert estado["trabajo"]["resultado"] == resultado
    assert estado["trabajo"]["parametros"] == {"group": "CBBE"}


def test_el_registry_expone_el_estado_y_run_bodyslide_lo_menciona(tmp_path: pathlib.Path) -> None:
    reg = _registry(tmp_path, None, GestorDeTrabajosDeBodySlide(notificar=_Avisos()))

    assert "bodyslide_status" in reg.tools
    assert reg.tools["bodyslide_status"].params_model is None
    assert "bodyslide_status" in reg.tools["run_bodyslide"].description


# ---------------------------------------------------------------------------
# Review CodeRabbit #1024: el apagado cierra la admisión y no se traga cancelaciones
# ---------------------------------------------------------------------------


async def test_durante_el_apagado_no_se_admite_una_corrida_nueva() -> None:
    """Una tool despachada mientras ``cerrar`` espera no puede lanzar una corrida que escape a la cancelación.

    Esa corrida no estaría en la foto de pendientes y sobreviviría al cierre del lock manager y del journal.
    """
    # Arrange: una corrida viva que tarda en morir, para que ``cerrar`` quede esperando.
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    entro = asyncio.Event()
    liberar_cancelacion = asyncio.Event()

    async def _lenta_al_cancelar() -> str:
        entro.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await liberar_cancelacion.wait()
            raise
        return "{}"

    gestor.iniciar(_lenta_al_cancelar, parametros={"group": "CBBE"})
    await asyncio.wait_for(entro.wait(), timeout=5)
    cierre = asyncio.create_task(gestor.cerrar())
    await asyncio.sleep(0)
    segunda = AsyncMock(return_value=json.dumps({"success": True, "message": ""}))

    # Act: la admisión llega con el apagado en curso.
    respuesta = gestor.iniciar(segunda, parametros={"group": "3BA"})
    liberar_cancelacion.set()
    await asyncio.wait_for(cierre, timeout=5)

    # Assert
    assert respuesta["success"] is False
    assert "cerrando" in respuesta["message"]
    segunda.assert_not_called()
    assert gestor.actual is not None and gestor.actual.parametros == {"group": "CBBE"}


async def test_despues_del_apagado_tampoco_se_admite() -> None:
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    await gestor.cerrar()
    ejecutar = AsyncMock(return_value=json.dumps({"success": True, "message": ""}))

    respuesta = gestor.iniciar(ejecutar, parametros={})

    assert respuesta["success"] is False
    ejecutar.assert_not_called()
    assert gestor.actual is None


async def test_cancelar_a_quien_registra_la_cancelacion_durante_el_aviso_se_propaga() -> None:
    """El aviso de cancelación es acotado, pero no puede tragarse la cancelación de quien lo espera.

    Es el camino de ``cerrar`` con una task que no llegó a arrancar: ``cerrar`` registra la cancelación
    y espera el aviso. Se ejercita la pieza directamente porque, como task, ``cerrar`` deja que la corrida
    dé su primer paso y el aviso salga por el handler de la corrida.
    """
    # Arrange
    aviso_en_curso = asyncio.Event()

    async def _aviso_colgado(_mensaje: str) -> None:
        aviso_en_curso.set()
        await asyncio.Event().wait()

    gestor = GestorDeTrabajosDeBodySlide(notificar=_aviso_colgado)
    trabajo = TrabajoDeBodySlide(id="bodyslide-x", parametros={"group": "CBBE"}, iniciado_en=0.0)
    registro = asyncio.create_task(gestor._registrar_cancelacion(trabajo))
    await asyncio.wait_for(aviso_en_curso.wait(), timeout=5)

    # Act
    registro.cancel()

    # Assert: la cancelación llega al caller y el trabajo igual quedó cancelado.
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(registro, timeout=5)
    assert trabajo.estado == "cancelado"


async def test_un_aviso_de_cancelacion_colgado_esta_acotado() -> None:
    """Sin cancelar a quien cierra, un aviso colgado no retiene el apagado más allá del plazo."""

    async def _aviso_colgado(_mensaje: str) -> None:
        await asyncio.Event().wait()

    gestor = GestorDeTrabajosDeBodySlide(notificar=_aviso_colgado)
    ejecutar, _entro, _soltar, _ = _ejecutar_bloqueado()
    gestor.iniciar(ejecutar, parametros={"group": "CBBE"})

    with patch("sky_claw.app.agent.tools.bodyslide_tools.PLAZO_DEL_AVISO_DE_CANCELACION_S", 0.05):
        await asyncio.wait_for(gestor.cerrar(), timeout=5)

    assert gestor.actual is not None and gestor.actual.estado == "cancelado"


# ---------------------------------------------------------------------------
# 2d-2c-2c: el destino de la publicación sale de la instancia MO2 del registry
# ---------------------------------------------------------------------------


async def test_el_registry_construye_el_destino_desde_la_instancia_mo2(tmp_path: pathlib.Path) -> None:
    """La tool del agente le pasa al servicio el destino de SU instancia MO2 (nunca del LLM)."""
    from sky_claw.local.tools import bodyslide_service
    from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal

    # Arrange
    recibido: dict[str, Any] = {}

    class _Servicio:
        def __init__(self, **kwargs: Any) -> None:
            recibido.update(kwargs)

        async def ejecutar(self, **_kwargs: Any) -> Any:
            return MagicMock(payload={"success": True, "message": ""})

    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    runner = MagicMock(spec=BodySlideRunner)
    reg = _registry(tmp_path, runner, gestor)
    reg._mo2.mods_dir = tmp_path / "mo2" / "mods"
    reg._mo2.data_root = tmp_path / "mo2"
    # El gate que pregunta el preset (test_bodyslide_agente_pide_preset) se deja pasar: acá se prueba la
    # mecánica del trabajo en segundo plano, no la elección.
    with (
        patch.object(bodyslide_service, "BodySlidePipelineService", _Servicio),
        patch.object(bodyslide_service, "identidad_de_maquina", return_value="maquina-1"),
        patch("sky_claw.app.agent.tools.respuesta_sin_construir_bodyslide", new=AsyncMock(return_value=None)),
    ):
        # Act
        await reg.execute("run_bodyslide", {"group": "CBBE"})
        await _terminar(gestor)

    # Assert
    destino = recibido["publicacion"]
    assert isinstance(destino, bodyslide_service.DestinoDePublicacion)
    assert destino.mods_dir == tmp_path / "mo2" / "mods"
    assert destino.data_root == tmp_path / "mo2"
    assert destino.modlist == tmp_path / "mo2" / "profiles" / "Default" / "modlist.txt"
    assert destino.maquina == "maquina-1"
    assert isinstance(destino.almacen, AlmacenDeJournal)


def test_sin_instancia_mo2_no_hay_destino_y_el_servicio_decide(tmp_path: pathlib.Path) -> None:
    """Sin ``mo2`` el resolvedor devuelve ``None``: no rompe el camino legacy (barrera baja) y con la
    barrera alta el servicio falla cerrado con PROTECTION_MISSING."""
    reg = _registry(tmp_path, None, GestorDeTrabajosDeBodySlide(notificar=_Avisos()))
    reg._mo2 = None
    assert reg._resolve_bodyslide_destino() is None


def test_todo_constructor_productivo_del_servicio_recibe_el_destino_y_los_presets() -> None:
    """Enumera los ``BodySlidePipelineService(...)`` de producción: todos pasan ``publicacion=`` y
    ``presets=``.

    Sin el destino, la barrera alta falla cerrado con PROTECTION_MISSING; sin el lector de presets
    guardados, con PRECONDITION_FAILED (PR 4a, D-I). Un constructor nuevo (la GUI de PR 4b) rompe el
    censo hasta que decide de dónde salen los dos.
    """
    raiz = pathlib.Path(__file__).resolve().parents[1]
    sitios: dict[str, tuple[bool, bool]] = {}
    for archivo in sorted((raiz / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for llamada in _llamadas(arbol, "BodySlidePipelineService"):
            clave = archivo.relative_to(raiz).as_posix()
            nombres = {k.arg for k in llamada.keywords}
            sitios[clave] = ("publicacion" in nombres, "presets" in nombres)
    assert sitios == {
        "sky_claw/app/agent/tools/system_tools.py": (True, True),
        # PR 4b2a (D-L): la GUI los saca del MISMO cableado que el agente
        # (``tests/test_bodyslide_superficie_gui.py`` congela el juego completo de argumentos).
        "sky_claw/app/orchestrator/tool_strategies/bodyslide.py": (True, True),
    }


def test_toda_llamada_productiva_con_runner_reenvia_los_presets() -> None:
    """PR 4a: ``run_bodyslide_batch`` con un runner real reenvía ``presets=``; sin él la barrera alta
    no tiene de dónde resolver el preset. La llamada con ``None`` (runner no configurado) no corre nada.
    """
    raiz = pathlib.Path(__file__).resolve().parents[1]
    sitios: list[tuple[str, bool]] = []
    for archivo in sorted((raiz / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for llamada in _llamadas(arbol, "run_bodyslide_batch"):
            primero = llamada.args[0] if llamada.args else None
            if isinstance(primero, ast.Constant) and primero.value is None:
                continue
            nombres = {k.arg for k in llamada.keywords}
            sitios.append((archivo.relative_to(raiz).as_posix(), "presets" in nombres and "ganadores" in nombres))
    # 4c-1c: también los ganadores guardados; sin ellos un choque nunca se destraba desde el agente.
    assert sitios == [("sky_claw/app/agent/tools/bodyslide_tools.py", True)]


# ---------------------------------------------------------------------------
# PR 3c (D-F): el veredicto del contrato viaja en ``estado_contrato``, separado del ciclo de vida
# ---------------------------------------------------------------------------
#
# Propiedad: *todo resultado terminado lleva ``estado_contrato``*, también los que el gestor arma
# por su cuenta (respuesta ilegible, respuesta que no es un objeto, excepción). ``estado`` sigue
# siendo el ciclo de vida del trabajo y no cambia.


@pytest.mark.parametrize(
    ("respuesta", "esperado"),
    [
        (json.dumps({"success": True, "message": "", "estado_contrato": "PUBLISHED"}), "PUBLISHED"),
        ("no es json", "RESULT_WITHOUT_STATE"),
        (json.dumps(["no", "es", "un", "objeto"]), "RESULT_WITHOUT_STATE"),
        (RuntimeError("boom"), "EXECUTION_ERROR"),
    ],
    ids=["del-servicio", "ilegible", "no-objeto", "excepcion"],
)
async def test_todo_resultado_terminado_lleva_estado_contrato(respuesta: object, esperado: str) -> None:
    from sky_claw.local.tools.bodyslide_service import EstadoBodySlide

    # Arrange
    async def _ejecutar() -> str:
        if isinstance(respuesta, Exception):
            raise respuesta
        assert isinstance(respuesta, str)
        return respuesta

    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    # Act
    gestor.iniciar(_ejecutar, parametros={"group": "CBBE"})
    await _terminar(gestor)
    resumen = json.loads(await bodyslide_status(gestor))["trabajo"]
    # Assert: el veredicto es del vocabulario del servicio y no reemplaza al ciclo de vida.
    assert resumen["resultado"]["estado_contrato"] == esperado
    assert esperado in {e.value for e in EstadoBodySlide}
    assert resumen["estado"] in {"exitoso", "fallido"}


@pytest.mark.parametrize(
    "relleno",
    ['"', "\\", "\x01", "ñ", "😀", "\ufdfa", "\u01d5<|\u031b"],
    ids=["comilla", "barra", "control", "no-ascii", "astral", "nfkc-expande", "no-idempotente"],
)
async def test_bodyslide_status_con_conflicto_cabe_en_el_router_con_estado_contrato(relleno: str) -> None:
    """Review CodeRabbit #1101: el presupuesto se mide sobre el JSON FINAL, con escapes y las dos copias.

    Propiedad: *un ``CONFLICT_BETWEEN_GROUPS`` con outfits de nombre hostil llega entero al agente*: el
    ``bodyslide_status`` completo cabe en ``MAX_TOOL_RESULT_CHARS``, es JSON válido y trae el veredicto.
    """
    from types import SimpleNamespace

    from sky_claw.app.agent.router import MAX_TOOL_RESULT_CHARS
    from sky_claw.app.agent.tools.system_tools import run_bodyslide_batch
    from sky_claw.local.tools import bodyslide_service
    from sky_claw.local.tools.bodyslide_service import EstadoBodySlide

    # Arrange: diez choques, cada outfit con un nombre de 1400 caracteres que el JSON tiene que escapar.
    rutas = [f"meshes/a{i}.nif" for i in range(10)]
    autores = {r.lower(): (relleno * 1400,) for r in rutas}
    catalogo = SimpleNamespace(salidas_de_grupo=lambda _g: SimpleNamespace(autores=autores))
    base = "el grupo 'CBBE' produce archivos de otro grupo: " + "; ".join(f"'{r}' ya es del grupo 'UNP'" for r in rutas)
    # El texto que el servicio entrega a _fallo tal cual: ya saneado y acotado (ver el test de integración).
    detalle = bodyslide_service._detalle_del_conflicto(base, tuple((r, "UNP") for r in rutas), catalogo, "CBBE")
    resultado = bodyslide_service._fallo(EstadoBodySlide.CONFLICT_BETWEEN_GROUPS, detalle)

    async def _ejecutar() -> str:
        with patch.object(bodyslide_service.BodySlidePipelineService, "ejecutar", AsyncMock(return_value=resultado)):
            return await run_bodyslide_batch(MagicMock())

    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    parametros = {"group": "CBBE", "output_path": "C:/Juegos/Skyrim/Data", "preset": "p" * 128}
    # Act
    gestor.iniciar(_ejecutar, parametros=parametros)
    await _terminar(gestor)
    respuesta = await bodyslide_status(gestor)
    # Assert
    assert len(respuesta) <= MAX_TOOL_RESULT_CHARS
    trabajo = json.loads(respuesta)["trabajo"]
    assert trabajo["resultado"]["estado_contrato"] == "CONFLICT_BETWEEN_GROUPS"
    assert trabajo["resultado"]["success"] is False


@pytest.mark.parametrize("crudo", [None, "no es json", json.dumps([1])], ids=["excepcion", "ilegible", "no-objeto"])
async def test_el_veredicto_va_primero_en_todo_resultado_que_arma_el_gestor(crudo: str | None) -> None:
    """Un corte del router por el final nunca se lleva ``estado_contrato``: es la primera clave."""

    # Arrange
    async def _ejecutar() -> str:
        if crudo is None:
            raise RuntimeError("x" * 10_000)
        return crudo

    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    # Act
    gestor.iniciar(_ejecutar, parametros={"group": "CBBE"})
    await _terminar(gestor)
    resultado = json.loads(await bodyslide_status(gestor))["trabajo"]["resultado"]
    # Assert
    assert next(iter(resultado)) == "estado_contrato"
