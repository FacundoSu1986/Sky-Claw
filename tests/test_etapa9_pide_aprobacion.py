"""La etapa 9 desde el agente pide la aprobación del operador antes de tocar el perfil (SEC-01).

**El defecto que ancla.** ``generate_lods`` lanzaba el trabajo llamando
``servicio.execute`` directo (``lod_tools.py``), sin pasar por el
``OrchestrationToolDispatcher`` y por lo tanto sin el ``HitlGateMiddleware`` que la GUI sí
atraviesa. En modo ``asistido`` no había ninguna autorización humana entre el pedido del
modelo —que puede venir de un texto que leyó— y una corrida que snapshotea el perfil,
aparta los mods de salida y publica. Auditoría: ``docs/audits/2026-12-25_auditoria_capacidades_agente_llm.md``.

**Las propiedades, cada una con su caso.**

* Sin canal de aprobación no corre: falla cerrado, igual que LOOT/Pandora/BodySlide.
* Un rechazo, un plazo vencido o un canal caído no lanzan nada.
* El pedido es legible: dice qué hace la corrida con el perfil, incluida la reversibilidad.
* En ``desatendido`` esta capa **no** pregunta: ese modo pide la configuración exacta en el
  pipeline (``dyndolod_desatendido``) y no se le pregunta dos veces lo mismo al operador.
* La compuerta corre antes de ``create_task``, no después: el orden es la propiedad.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import logging
import pathlib
import textwrap
from typing import Any
from unittest.mock import MagicMock

import pytest

from sky_claw.app.agent.plazo_de_aprobacion import PLAZO_APROBACION_EN_ROUND_S
from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.agent.tools.aprobacion_corridas import crear_aprobador
from sky_claw.app.agent.tools.lod_tools import (
    MOTIVO_APP_CERRANDOSE,
    MOTIVO_DE_APROBACION_DE_LA_CORRIDA,
    MOTIVO_SIN_APROBACION,
    GestorDeTrabajosDeLods,
    detalle_de_la_corrida,
)
from sky_claw.app.orchestrator.dyndolod_desatendido_hitl import texto_de_configuracion
from sky_claw.app.security.hitl import Decision
from sky_claw.app.security.modo_local_del_pedido import modo_local_del_pedido
from sky_claw.local.tools.dyndolod_guia import efecto_sobre_los_mods_de_lod
from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend
from sky_claw.local.tools.dyndolod_uia_driver import SolicitudAprobacionDesatendida
from sky_claw.local.validators.etapas_previas_lods import EvidenciaDeEtapasPrevias

RAIZ = pathlib.Path(__file__).resolve().parents[1]


class _Guard:
    """Doble del ``HITLGuard``: anota los pedidos y contesta con la decisión fija."""

    def __init__(self, decision: Decision) -> None:
        self.decision = decision
        self.pedidos: list[dict[str, Any]] = []

    async def request_approval(self, **kwargs: Any) -> Decision:
        self.pedidos.append(kwargs)
        return self.decision


class _Servicio:
    """Servicio de etapa 9 mínimo: la verificación de etapas, el preflight del backend y ``execute``."""

    def __init__(
        self,
        *,
        faltantes: tuple[str, ...] = (),
        backend: PreflightDeBackend | None = None,
        preflight_lanza: bool = False,
    ) -> None:
        self.llamadas: list[dict[str, Any]] = []
        self.preflights = 0
        self._faltantes = faltantes
        self._backend = backend if backend is not None else PreflightDeBackend.ok()
        self._preflight_lanza = preflight_lanza

    def verificar_etapas_previas(self) -> EvidenciaDeEtapasPrevias:
        return EvidenciaDeEtapasPrevias(faltantes=self._faltantes)

    async def verificar_backend_listo(self) -> PreflightDeBackend:
        self.preflights += 1
        if self._preflight_lanza:
            raise OSError("el backend no contesta")
        return self._backend

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        self.llamadas.append(kwargs)
        return {"success": True, "message": ""}


async def _no_preguntar() -> None:
    raise AssertionError("esta capa no tenía que preguntar en modo desatendido")


def _gestor(servicio: _Servicio) -> GestorDeTrabajosDeLods:
    return GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio)


async def _correr(
    gestor: GestorDeTrabajosDeLods, aprobar: Any, *, modo: str = "asistido", preset: str = "Medium"
) -> dict[str, Any]:
    """Lanza la corrida con el MISMO preset que el pedido de aprobación: si difirieran, el test mentiría."""
    respuesta = await gestor.iniciar(
        preset=preset,
        run_texgen=True,
        create_snapshot=True,
        interaction_mode=modo,
        aprobar=aprobar,
    )
    if gestor.actual is not None and gestor.actual.tarea is not None:
        await asyncio.wait_for(gestor.actual.tarea, timeout=5)
    return respuesta


# =============================================================================
# Comportamiento: la compuerta de la corrida asistida
# =============================================================================


async def test_sin_aprobador_la_corrida_asistida_no_lanza_nada(caplog: pytest.LogCaptureFixture) -> None:
    """Fail-closed: sin canal humano la etapa 9 no muta el perfil, y el rechazo se registra UNA vez."""
    servicio = _Servicio()
    gestor = _gestor(servicio)

    with caplog.at_level(logging.WARNING, logger="sky_claw.app.agent.tools.lod_tools"):
        respuesta = await _correr(gestor, None)

    assert [r.getMessage() for r in caplog.records] == [f"la etapa 9 remota no se lanza: {MOTIVO_SIN_APROBACION}"]

    assert respuesta["success"] is False
    assert respuesta["status"] == "denied"
    assert respuesta["message"] == MOTIVO_SIN_APROBACION
    assert gestor.actual is None
    assert servicio.llamadas == []


@pytest.mark.parametrize("decision", [Decision.DENIED, Decision.TIMEOUT], ids=["rechazada", "vencida"])
async def test_sin_aprobacion_no_se_lanza_el_trabajo(decision: Decision) -> None:
    servicio = _Servicio()
    gestor = _gestor(servicio)
    guard = _Guard(decision)
    aprobar = crear_aprobador(
        guard,
        herramienta="generate_lods",
        motivo=MOTIVO_DE_APROBACION_DE_LA_CORRIDA,
        detalle=detalle_de_la_corrida(preset="Medium", run_texgen=True, create_snapshot=True),
        plazo=PLAZO_APROBACION_EN_ROUND_S,
    )

    respuesta = await _correr(gestor, aprobar)

    assert respuesta["success"] is False
    assert respuesta["status"] == "denied"
    assert gestor.actual is None
    assert servicio.llamadas == []
    assert len(guard.pedidos) == 1


async def test_con_aprobacion_la_corrida_lanza_y_el_pedido_se_entiende() -> None:
    servicio = _Servicio()
    gestor = _gestor(servicio)
    guard = _Guard(Decision.APPROVED)
    # Preset NO default a propósito: el detalle que se aprueba y el que se ejecuta tienen que ser el mismo.
    aprobar = crear_aprobador(
        guard,
        herramienta="generate_lods",
        motivo=MOTIVO_DE_APROBACION_DE_LA_CORRIDA,
        detalle=detalle_de_la_corrida(preset="High", run_texgen=True, create_snapshot=True),
        plazo=PLAZO_APROBACION_EN_ROUND_S,
    )

    respuesta = await _correr(gestor, aprobar, preset="High")

    assert respuesta["success"] is True
    assert servicio.llamadas == [
        {"preset": "High", "run_texgen": True, "create_snapshot": True, "interaction_mode": "asistido"}
    ]
    [pedido] = guard.pedidos
    assert pedido["category"] == "tool_execution"
    assert pedido["request_id"].startswith("agente-corrida-")
    assert pedido["timeout"] == PLAZO_APROBACION_EN_ROUND_S
    assert "lods" in pedido["reason"].lower()
    # El detalle dice qué pasa con el perfil: es lo que el operador usa para decidir.
    assert "High" in pedido["detail"] and "snapshot" in pedido["detail"].lower()


async def test_un_canal_que_falla_no_deja_correr() -> None:
    servicio = _Servicio()
    gestor = _gestor(servicio)

    class _Roto:
        async def request_approval(self, **_kwargs: Any) -> Decision:
            raise OSError("el canal se cayó")

    aprobar = crear_aprobador(
        _Roto(),
        herramienta="generate_lods",
        motivo=MOTIVO_DE_APROBACION_DE_LA_CORRIDA,
        detalle=detalle_de_la_corrida(preset="Medium", run_texgen=True, create_snapshot=True),
        plazo=PLAZO_APROBACION_EN_ROUND_S,
    )

    respuesta = await _correr(gestor, aprobar)

    assert respuesta["success"] is False
    assert respuesta["status"] == "denied"
    assert servicio.llamadas == []


async def test_desde_telegram_el_atajo_de_modo_local_no_libera_la_corrida() -> None:
    """«Modo local» solo lo arma el chat de la GUI: sin él, la corrida asistida sigue preguntando."""
    servicio = _Servicio()
    gestor = _gestor(servicio)
    guard = _Guard(Decision.DENIED)
    aprobar = crear_aprobador(
        guard,
        herramienta="generate_lods",
        motivo=MOTIVO_DE_APROBACION_DE_LA_CORRIDA,
        detalle=detalle_de_la_corrida(preset="Medium", run_texgen=True, create_snapshot=True),
        plazo=PLAZO_APROBACION_EN_ROUND_S,
    )

    respuesta = await _correr(gestor, aprobar)

    assert respuesta["status"] == "denied"
    assert len(guard.pedidos) == 1
    assert servicio.llamadas == []


async def test_con_modo_local_del_turno_de_la_gui_corre_sin_preguntar() -> None:
    servicio = _Servicio()
    gestor = _gestor(servicio)
    guard = _Guard(Decision.DENIED)
    aprobar = crear_aprobador(
        guard,
        herramienta="generate_lods",
        motivo=MOTIVO_DE_APROBACION_DE_LA_CORRIDA,
        detalle=detalle_de_la_corrida(preset="Medium", run_texgen=True, create_snapshot=True),
        plazo=PLAZO_APROBACION_EN_ROUND_S,
    )

    with modo_local_del_pedido(True):
        respuesta = await _correr(gestor, aprobar)

    assert respuesta["success"] is True
    assert guard.pedidos == []
    assert servicio.llamadas != []


async def test_el_modo_desatendido_no_se_pregunta_dos_veces() -> None:
    """La configuración exacta la pide el pipeline; esta capa no repite la pregunta."""
    servicio = _Servicio()
    gestor = _gestor(servicio)

    respuesta = await _correr(gestor, _no_preguntar, modo="desatendido")

    assert respuesta["success"] is True
    assert servicio.llamadas == [
        {"preset": "Medium", "run_texgen": True, "create_snapshot": True, "interaction_mode": "desatendido"}
    ]


async def test_sin_snapshot_la_aprobacion_lo_dice_y_sigue_siendo_obligatoria() -> None:
    """`create_snapshot=False` lo elige el modelo: el operador tiene que ver qué pierde si la corrida falla."""
    servicio = _Servicio()
    gestor = _gestor(servicio)
    guard = _Guard(Decision.APPROVED)
    aprobar = crear_aprobador(
        guard,
        herramienta="generate_lods",
        motivo=MOTIVO_DE_APROBACION_DE_LA_CORRIDA,
        detalle=detalle_de_la_corrida(preset="Medium", run_texgen=False, create_snapshot=False),
        plazo=PLAZO_APROBACION_EN_ROUND_S,
    )

    respuesta = await gestor.iniciar(
        preset="Medium",
        run_texgen=False,
        create_snapshot=False,
        interaction_mode="asistido",
        aprobar=aprobar,
    )
    if gestor.actual is not None and gestor.actual.tarea is not None:
        await asyncio.wait_for(gestor.actual.tarea, timeout=5)

    assert respuesta["success"] is True
    [pedido] = guard.pedidos
    assert efecto_sobre_los_mods_de_lod(create_snapshot=False) in pedido["detail"]
    assert "TexGen: no" in pedido["detail"]


@pytest.mark.parametrize("create_snapshot", [True, False], ids=["con_snapshot", "sin_snapshot"])
def test_los_dos_pedidos_dicen_lo_mismo_y_no_prometen_deshacer_una_corrida_exitosa(create_snapshot: bool) -> None:
    """El asistido y el desatendido describen el MISMO efecto, y es el que el servicio cumple.

    Tras un éxito ``_commit_directory_rollbacks`` descarta los backups, con o sin snapshot: prometer que «se
    puede revertir» le sacaba al operador un sí sobre algo falso. Lo que cambia es qué pasa si la corrida FALLA.
    """
    efecto = efecto_sobre_los_mods_de_lod(create_snapshot=create_snapshot)
    _, desatendido = texto_de_configuracion(
        SolicitudAprobacionDesatendida(
            herramientas=(),
            preset_pedido="Medium",
            run_texgen=True,
            timeout_seconds=60.0,
            create_snapshot=create_snapshot,
        )
    )
    asistido = detalle_de_la_corrida(preset="Medium", run_texgen=True, create_snapshot=create_snapshot)

    for pedido in (asistido, desatendido):
        assert efecto in pedido
        assert "revertir" not in pedido
    assert "no queda copia para volver atrás" in efecto
    assert ("SIN snapshot" in efecto) is (not create_snapshot)


async def test_sin_servicio_no_se_le_pregunta_al_operador() -> None:
    """La precondición va antes del pedido: no se aprueba algo que iba a cortar igual."""
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: None)

    respuesta = await gestor.iniciar(
        preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="asistido", aprobar=_no_preguntar
    )

    assert respuesta["success"] is False
    assert gestor.actual is None


async def test_sin_backend_no_se_le_pregunta_al_operador() -> None:
    """H-6/B-3: no se pide autorizar una corrida que el backend no puede servir (revisión del PR)."""
    servicio = _Servicio(backend=PreflightDeBackend.bloqueado("bridge caído"))
    gestor = _gestor(servicio)

    respuesta = await _correr(gestor, _no_preguntar)

    assert respuesta["success"] is False
    assert respuesta["backend_no_listo"] == "bridge caído"
    assert "BACKEND_NOT_READY" in respuesta["message"]
    assert gestor.actual is None
    assert servicio.llamadas == []
    assert servicio.preflights == 1


async def test_un_preflight_que_no_contesta_falla_cerrado() -> None:
    """No poder verificar el backend es «no listo»: nunca autoriza ni deja preguntar."""
    servicio = _Servicio(preflight_lanza=True)
    gestor = _gestor(servicio)

    respuesta = await _correr(gestor, _no_preguntar)

    assert respuesta["success"] is False
    assert respuesta["backend_no_listo"]
    assert gestor.actual is None
    assert servicio.llamadas == []


async def test_el_preflight_corre_antes_de_preguntar_y_despues_no_se_repite() -> None:
    """Un solo preflight por lanzamiento, y antes de la pregunta: la corrida no se aprueba dos veces."""
    servicio = _Servicio()
    gestor = _gestor(servicio)
    guard = _Guard(Decision.APPROVED)
    aprobar = crear_aprobador(
        guard,
        herramienta="generate_lods",
        motivo=MOTIVO_DE_APROBACION_DE_LA_CORRIDA,
        detalle=detalle_de_la_corrida(preset="Medium", run_texgen=True, create_snapshot=True),
        plazo=PLAZO_APROBACION_EN_ROUND_S,
    )

    respuesta = await _correr(gestor, aprobar)

    assert respuesta["success"] is True
    assert servicio.preflights == 1
    assert len(guard.pedidos) == 1


async def test_cerrar_mientras_se_espera_la_aprobacion_no_lanza_la_corrida() -> None:
    """El cierre manda sobre la aprobación: aprobar durante el apagado no arranca nada (revisión del PR).

    ``iniciar`` espera la decisión humana con el lugar del trabajo todavía libre; si el apagado empieza
    en esa espera, la corrida no puede lanzarse contra recursos que se están cerrando ni quedar fuera
    del alcance de ``cerrar``.
    """
    servicio = _Servicio()
    gestor = _gestor(servicio)
    esperando = asyncio.Event()
    aprobado = asyncio.Event()

    async def _aprueba_tarde() -> None:
        esperando.set()  # el lanzamiento ya está ADENTRO de la espera humana
        await aprobado.wait()
        return None

    lanzamiento = asyncio.create_task(_correr(gestor, _aprueba_tarde))
    await asyncio.wait_for(esperando.wait(), timeout=5)

    await gestor.cerrar()
    aprobado.set()
    respuesta = await asyncio.wait_for(lanzamiento, timeout=5)

    assert respuesta["success"] is False
    assert respuesta["status"] == "app_cerrandose"
    assert respuesta["message"] == MOTIVO_APP_CERRANDOSE
    assert gestor.actual is None
    assert servicio.llamadas == []


async def test_despues_de_cerrar_no_se_lanza_ni_se_pregunta() -> None:
    servicio = _Servicio()
    gestor = _gestor(servicio)
    await gestor.cerrar()

    respuesta = await _correr(gestor, _no_preguntar)

    assert respuesta["success"] is False
    assert respuesta["message"] == MOTIVO_APP_CERRANDOSE
    assert servicio.preflights == 0
    assert servicio.llamadas == []


async def test_el_cierre_se_marca_antes_de_leer_el_trabajo_vivo() -> None:
    """El orden en ``cerrar`` es la propiedad: la bandera se escribe antes de leer ``_actual``."""
    arbol = ast.parse(textwrap.dedent(inspect.getsource(GestorDeTrabajosDeLods.cerrar)))
    escrituras_cerrado = [
        nodo.lineno
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Assign)
        and any(ast.unparse(objetivo) == "self._cerrado" for objetivo in nodo.targets)
        and isinstance(nodo.value, ast.Constant)
        and nodo.value.value is True
    ]
    lecturas_actual = [
        nodo.lineno
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Attribute)
        and isinstance(nodo.ctx, ast.Load)
        and nodo.attr == "_actual"
        and isinstance(nodo.value, ast.Name)
        and nodo.value.id == "self"
    ]
    assert escrituras_cerrado, "cerrar tiene que marcar self._cerrado = True"
    assert lecturas_actual, "cerrar tiene que leer self._actual"
    assert min(escrituras_cerrado) < min(lecturas_actual)


async def test_dos_lanzamientos_concurrentes_durante_la_aprobacion_no_se_bloquean_ni_repreguntan() -> None:
    """Un segundo ``iniciar`` falla rápido mientras el primero espera aprobación, y ``lods_status`` lo refleja."""
    servicio = _Servicio()
    gestor = _gestor(servicio)
    esperando = asyncio.Event()
    soltar = asyncio.Event()
    llamadas_aprobacion: list[str] = []

    async def _primero_rechaza() -> str:
        llamadas_aprobacion.append("primero")
        esperando.set()
        await soltar.wait()
        return json.dumps({"success": False, "status": "denied", "message": "no"})

    async def _segundo_no_debe_correr() -> None:
        llamadas_aprobacion.append("segundo")
        raise AssertionError("el segundo iniciar no tenía que preguntar")

    primero = asyncio.create_task(_correr(gestor, _primero_rechaza))
    await asyncio.wait_for(esperando.wait(), timeout=5)

    assert gestor.en_curso() is True
    assert gestor.estado()["estado"] == "esperando_aprobacion"

    respuesta_segundo = await asyncio.wait_for(_correr(gestor, _segundo_no_debe_correr), timeout=2)
    assert respuesta_segundo["success"] is False
    assert "esperando aprobación" in respuesta_segundo["message"]
    assert llamadas_aprobacion == ["primero"]

    soltar.set()
    respuesta_primero = await asyncio.wait_for(primero, timeout=5)
    assert respuesta_primero["status"] == "denied"
    assert gestor.actual is None
    assert gestor.en_curso() is False
    assert servicio.llamadas == []


async def test_si_la_gui_ocupa_la_etapa9_durante_la_espera_de_aprobacion_no_se_lanza() -> None:
    """Si la GUI inicia etapa 9 durante la espera de aprobación, el agente no lanza una segunda corrida."""

    class _ServicioConTurno(_Servicio):
        def __init__(self) -> None:
            super().__init__()
            self.corrida_en_curso = False

        def rechazo_si_hay_corrida_en_curso(self, *, interaction_mode: str) -> dict[str, Any] | None:
            if not self.corrida_en_curso:
                return None
            return {
                "success": False,
                "message": f"ya hay una etapa 9 en curso ({interaction_mode})",
                "reason": "CorridaEnCurso",
            }

    servicio = _ServicioConTurno()
    gestor = _gestor(servicio)

    async def _gui_arranca_y_aprueba() -> None:
        servicio.corrida_en_curso = True
        return None

    respuesta = await _correr(gestor, _gui_arranca_y_aprueba)

    assert respuesta["success"] is False
    assert "ya hay una etapa 9 en curso" in respuesta["message"]
    assert gestor.actual is None
    assert servicio.llamadas == []


async def test_registro_e2e_propaga_parametros_no_default_al_detalle_y_al_servicio(
    tmp_path: pathlib.Path,
) -> None:
    """E2E por ``AsyncToolRegistry.execute``: lo que se aprueba coincide con lo que se ejecuta."""
    servicio = _Servicio()
    gestor = _gestor(servicio)
    guard = _Guard(Decision.APPROVED)
    reg = AsyncToolRegistry(
        registry=MagicMock(),
        mo2=MagicMock(root=tmp_path, data_root=tmp_path),
        sync_engine=MagicMock(),
        hitl=guard,
        lod_jobs=gestor,
    )

    respuesta = json.loads(
        await reg.execute(
            "generate_lods",
            {
                "interaction_mode": "asistido",
                "preset": "High",
                "run_texgen": False,
                "create_snapshot": False,
            },
        )
    )
    assert gestor.actual is not None and gestor.actual.tarea is not None
    await asyncio.wait_for(gestor.actual.tarea, timeout=5)

    assert respuesta["success"] is True
    assert servicio.llamadas == [
        {"preset": "High", "run_texgen": False, "create_snapshot": False, "interaction_mode": "asistido"}
    ]
    [pedido] = guard.pedidos
    assert "High" in pedido["detail"]
    assert "TexGen: no" in pedido["detail"]
    assert efecto_sobre_los_mods_de_lod(create_snapshot=False) in pedido["detail"]


# =============================================================================
# Anclas estructurales: el orden y el cableado son la propiedad
# =============================================================================


def _lineas_de_llamada(arbol: ast.AST, nombre: str) -> list[int]:
    return [
        nodo.lineno
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        and (
            (isinstance(nodo.func, ast.Attribute) and nodo.func.attr == nombre)
            or (isinstance(nodo.func, ast.Name) and nodo.func.id == nombre)
        )
    ]


def test_la_compuerta_corre_antes_de_lanzar_el_trabajo() -> None:
    """Por AST (``ast.Call`` + ``lineno``) en ``iniciar``: la compuerta va antes de ``create_task``."""
    arbol = ast.parse(textwrap.dedent(inspect.getsource(GestorDeTrabajosDeLods.iniciar)))
    compuerta = _lineas_de_llamada(arbol, "_rechazo_antes_de_lanzar")
    lanzar = _lineas_de_llamada(arbol, "create_task")
    assert compuerta, "iniciar tiene que llamar a _rechazo_antes_de_lanzar"
    assert lanzar, "iniciar tiene que llamar a create_task"
    assert min(compuerta) < min(lanzar)


def test_el_preflight_corre_antes_de_aprobar_en_la_compuerta() -> None:
    """Por AST en ``_rechazo_antes_de_lanzar``: el preflight del backend va antes de llamar a ``aprobar``."""
    arbol = ast.parse(textwrap.dedent(inspect.getsource(GestorDeTrabajosDeLods._rechazo_antes_de_lanzar)))
    preflight = _lineas_de_llamada(arbol, "verificar_backend_listo")
    pregunta = _lineas_de_llamada(arbol, "aprobar")
    assert preflight, "_rechazo_antes_de_lanzar tiene que llamar a verificar_backend_listo"
    assert pregunta, "_rechazo_antes_de_lanzar tiene que llamar a aprobar"
    assert min(preflight) < min(pregunta)


def test_la_compuerta_es_la_ultima_palabra_antes_de_mutar() -> None:
    """El rechazo se devuelve tal cual y no se sigue: no hay camino que lo ignore.

    La propiedad no es «existe una llamada», es «el valor que devuelve la llamada es el que se
    retorna». Un ``await self._rechazo_antes_de_lanzar(...)`` cuyo resultado se descarte compilaría
    y pasaría un test ingenuo; este no.
    """
    arbol = ast.parse(textwrap.dedent(inspect.getsource(GestorDeTrabajosDeLods.iniciar)))
    asignaciones = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Assign) and "_rechazo_antes_de_lanzar" in ast.unparse(nodo.value)
    ]
    assert len(asignaciones) == 1
    variable = ast.unparse(asignaciones[0].targets[0])
    guardas = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.If) and ast.unparse(nodo.test) == f"{variable} is not None"
    ]
    assert len(guardas) == 1
    devueltos = [ast.unparse(nodo.value) for nodo in ast.walk(guardas[0]) if isinstance(nodo, ast.Return)]
    assert devueltos == [variable]


def test_el_registro_le_pasa_el_aprobador_a_la_tool() -> None:
    """Cableado: la tool recibe una llamada a ``self._aprobador_de_corrida``, nunca ``None``."""
    arbol = ast.parse((RAIZ / "sky_claw/app/agent/tools/__init__.py").read_text(encoding="utf-8"))
    llamadas = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call) and getattr(nodo.func, "id", None) == "generate_lods"
    ]
    assert llamadas, "el detector tiene que ver la lambda de generate_lods"
    for llamada in llamadas:
        keywords = {kw.arg: kw.value for kw in llamada.keywords}
        assert "aprobar" in keywords
        valor = keywords["aprobar"]
        assert isinstance(valor, ast.Call), "aprobar tiene que ser una llamada, no None ni un literal"
        assert ast.unparse(valor.func) == "self._aprobador_de_corrida"


def test_el_motivo_del_pedido_nombra_la_herramienta() -> None:
    """El ancla de ``test_aprobacion_corridas_agente`` busca el nombre de la tool en el motivo."""
    assert "lods" in MOTIVO_DE_APROBACION_DE_LA_CORRIDA.lower()


def test_la_etapa_9_quedo_en_las_dos_familias_congeladas() -> None:
    """Una familia enumera el plazo y otra el conjunto: las dos tienen que tenerla."""
    from sky_claw.app.agent.plazo_de_aprobacion import HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND
    from sky_claw.app.agent.tools.aprobacion_corridas import HERRAMIENTAS_CON_APROBACION_DE_CORRIDA

    assert "generate_lods" in HERRAMIENTAS_CON_APROBACION_DE_CORRIDA
    assert "generate_lods" in HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND


async def test_el_rechazo_del_aprobador_no_puede_romper_el_contrato_de_la_tool() -> None:
    """Un aprobador hecho a mano que devuelva basura se degrada a rechazo, nunca a excepción."""
    servicio = _Servicio()
    gestor = _gestor(servicio)

    async def _basura() -> str:
        return "no soy json"

    respuesta = await _correr(gestor, _basura)

    assert respuesta["success"] is False
    assert respuesta["status"] == "denied"
    assert servicio.llamadas == []
    assert json.dumps(respuesta)  # serializable: es lo que ve el modelo
