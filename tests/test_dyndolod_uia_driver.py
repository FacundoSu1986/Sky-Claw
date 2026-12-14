"""Driver UIA desatendido (#661 P3–P7): clasificación, pasos del helper y conductor.

Los criterios de aceptación CI de #661 están enumerados en los nombres de los
tests (``test_ci_NN_...``) para que falte uno se note leyendo el archivo. La GUI
es la simulada de ``tests/_dyndolod_gui_simulada.py``, construida con la
estructura medida en rig; el ejecutor es el EN PROCESO (el productivo por
helper tiene sus propios tests).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time

import pytest

from sky_claw.local.tools.dyndolod_uia_contrato import CodigoDesatendido, MecanismoDeEscritura
from sky_claw.local.tools.dyndolod_uia_driver import (
    MAXIMO_DE_LECTURAS_POR_PASO,
    BackendDeConduccion,
    CapacidadDesatendidaUIA,
    ConductorDesatendido,
    ContextoDeConduccion,
    ContratoDePasoError,
    DesatendidoError,
    EjecutorDePasoUIA,
    ElementoUI,
    EstadoDePaso,
    FaseDeObservacion,
    InstantaneaUI,
    LedgerDeAcciones,
    MotivoDePrecondicion,
    PedidoDePaso,
    ResultadoDePaso,
    TipoDePantalla,
    TipoDePaso,
    VentanaUI,
    clasificar_pantalla,
    consultar_aprobador,
    ejecutar_paso_sincrono,
    output_coincide,
    pedido_de_paso_a_json,
    pedido_de_paso_desde_json,
    resultado_de_paso_a_json,
    resultado_de_paso_desde_json,
)
from sky_claw.local.tools.dyndolod_uia_driver_ejecutor import EjecutorDePasoEnProceso
from sky_claw.local.tools.dyndolod_uia_gate import ResultadoConfirmacion
from sky_claw.local.tools.dyndolod_uia_preflight import (
    ObservacionUIAError,
    ProcesoObservado,
    UIANoDisponibleError,
)
from tests._dyndolod_gui_simulada import (
    CONTRATO_DYNDOLOD,
    CONTRATO_TEXGEN,
    OUTPUT_ADMINISTRADO,
    OUTPUT_RANCIO,
    GuiSimulada,
    LecturaIlegible,
    boton,
    elemento,
    elementos_de_dialogo,
    output_edit,
    ventana_principal,
)

# =============================================================================
# Utilidades
# =============================================================================


def _inst(*ventanas: VentanaUI, pid: int = 4242, valor: str | None = None) -> InstantaneaUI:
    return InstantaneaUI(pid=pid, ventanas=ventanas, valor_output=valor)


def _pedido(gui: GuiSimulada, tipo: TipoDePaso, **campos: object) -> PedidoDePaso:
    base: dict[str, object] = {
        "tipo": tipo,
        "tool": gui.contrato.tool,
        "exe_sha256": gui.contrato.exe_sha256,
        "modo_de_juego": "SSE",
        "pid": gui.pid,
        "ejecutable": gui.exe,
        "timeout_segundos": 0.2,
        "intervalo_segundos": 0.001,
    }
    base.update(campos)
    return PedidoDePaso(**base)  # type: ignore[arg-type]


class _TiempoSimulado:
    """Reloj de test que sólo avanza cuando el paso DUERME.

    Los plazos de esta suite son de décimas de segundo; contra ``time.monotonic``
    un runner de CI cargado los agota en la lectura previa a la primitiva y el
    paso corta con ``PLAZO_AGOTADO`` sin haber actuado. Con este reloj el
    presupuesto se gasta sólo en las esperas que el paso decide hacer, que es
    exactamente lo que cada test quiere fijar; los tests que verifican el corte
    por una lectura LENTA usan ``_RelojManual`` y mueven el reloj a propósito.
    """

    def __init__(self) -> None:
        self.t = 0.0

    def reloj(self) -> float:
        return self.t

    def dormir(self, segundos: float) -> None:
        self.t += segundos


def _paso(gui: GuiSimulada, pedido: PedidoDePaso) -> ResultadoDePaso:
    tiempo = _TiempoSimulado()
    return ejecutar_paso_sincrono(
        pedido, fabrica_backend=lambda: gui, localizador=gui, reloj=tiempo.reloj, dormir=tiempo.dormir
    )


class AprobadorFalso:
    def __init__(
        self,
        *,
        modal: ResultadoConfirmacion = ResultadoConfirmacion.APROBADA,
        al_aprobar_modal: object = None,
        espera_modal_segundos: float = 0.0,
    ) -> None:
        self._modal = modal
        self._al_aprobar_modal = al_aprobar_modal
        self._espera_modal = espera_modal_segundos
        self.modales: list[object] = []
        self.configuraciones: list[object] = []
        self.avisos: list[tuple[str, str]] = []

    async def aprobar_configuracion(self, solicitud: object) -> ResultadoConfirmacion:
        self.configuraciones.append(solicitud)
        return ResultadoConfirmacion.APROBADA

    async def aprobar_modal(self, solicitud: object) -> ResultadoConfirmacion:
        self.modales.append(solicitud)
        if self._espera_modal:
            await asyncio.sleep(self._espera_modal)  # el operador tarda en contestar por Telegram
        if callable(self._al_aprobar_modal):
            self._al_aprobar_modal()
        return self._modal

    async def informar(self, *, tool: str, mensaje: str) -> None:
        self.avisos.append((tool, mensaje))


def _capacidad(
    gui: GuiSimulada,
    aprobador: AprobadorFalso | None = None,
    *,
    localizador: object = None,
    **plazos: float,
) -> CapacidadDesatendidaUIA:
    ejecutor = EjecutorDePasoEnProceso(
        fabrica_backend=lambda: gui,
        localizador=localizador if localizador is not None else gui,
        dormir=lambda s: time.sleep(min(s, 0.002)),
        gracia_externa_segundos=2.0,
    )
    valores: dict[str, float] = {
        "arranque_timeout_segundos": 1.0,
        "observacion_intervalo_segundos": 0.005,
        "ventana_de_generacion_segundos": 0.5,
        "generacion_intervalo_segundos": 0.005,
        "confirmacion_de_inicio_segundos": 0.3,
        "confirmacion_intervalo_segundos": 0.01,
        "cierre_timeout_segundos": 0.3,
        "aprobacion_timeout_segundos": 1.0,
        "gracia_externa_segundos": 1.0,
    }
    valores.update(plazos)
    return CapacidadDesatendidaUIA(ejecutor=ejecutor, aprobador=aprobador or AprobadorFalso(), **valores)  # type: ignore[arg-type]


async def _sin_dormir(_segundos: float) -> None:
    await asyncio.sleep(0)


def _contexto(gui: GuiSimulada, tmp_path) -> ContextoDeConduccion:
    raiz = tmp_path / "root"
    raiz.mkdir(exist_ok=True)
    gui.raiz_output = raiz
    return ContextoDeConduccion(
        contrato=gui.contrato,
        pid=gui.pid,
        ejecutable=gui.exe,
        output_esperado=OUTPUT_ADMINISTRADO,
        raiz_output=raiz,
        ruta_log=None,
    )


async def _correr(gui: GuiSimulada, tmp_path, aprobador: AprobadorFalso | None = None, **plazos: float):
    capacidad = _capacidad(gui, aprobador, **plazos)
    conductor = ConductorDesatendido(capacidad, dormir=_sin_dormir)
    ctx = _contexto(gui, tmp_path)
    ledger = LedgerDeAcciones()
    await conductor.conducir_hasta_inicio(ctx, ledger, proceso_vivo=gui.proceso_vivo)
    await conductor.esperar_fin_y_cerrar(ctx, ledger, proceso_vivo=gui.proceso_vivo)
    return ledger


# =============================================================================
# Clasificación de pantalla
# =============================================================================


def test_el_modal_medido_de_texgen_se_reconoce_aunque_comparta_exit_con_el_terminal():
    modal = CONTRATO_TEXGEN.modales_conocidos[0]
    pantalla = clasificar_pantalla(
        CONTRATO_TEXGEN,
        _inst(ventana_principal(elementos_de_dialogo(modal.firma.instruccion, sorted(modal.firma.botones), "TexGen"))),
    )
    assert pantalla.tipo is TipoDePantalla.MODAL_CONOCIDO
    assert pantalla.modal == modal
    assert "texgen_modal_ignore" in pantalla.acciones_habilitadas


def test_el_dialogo_terminal_medido_se_reconoce():
    firma = CONTRATO_DYNDOLOD.dialogo_terminal
    pantalla = clasificar_pantalla(
        CONTRATO_DYNDOLOD, _inst(ventana_principal(elementos_de_dialogo(firma.instruccion, sorted(firma.botones), "D")))
    )
    assert pantalla.tipo is TipoDePantalla.DIALOGO_TERMINAL
    assert "dyndolod_save_exit" in pantalla.acciones_habilitadas


def test_un_dialogo_sin_firma_es_desconocido_y_lleva_su_fingerprint():
    pantalla = clasificar_pantalla(
        CONTRATO_TEXGEN,
        _inst(
            ventana_principal(elementos_de_dialogo("LOD billboard(s) not found.", [("Ignore", "CommandButton_5")], "T"))
        ),
    )
    assert pantalla.tipo is TipoDePantalla.DIALOGO_DESCONOCIDO
    assert "LOD billboard(s) not found." in pantalla.describir_dialogo()


def test_un_dialogo_sin_instruccion_legible_no_coincide_con_ninguna_firma():
    modal = CONTRATO_TEXGEN.modales_conocidos[0]
    elementos = [e for e in elementos_de_dialogo(modal.firma.instruccion, sorted(modal.firma.botones), "T")]
    elementos = [e for e in elementos if e.automation_id != "MainInstruction"]
    pantalla = clasificar_pantalla(CONTRATO_TEXGEN, _inst(ventana_principal(elementos)))
    assert pantalla.tipo is TipoDePantalla.DIALOGO_DESCONOCIDO


def test_dos_dialogos_simultaneos_son_ambiguos():
    modal = CONTRATO_TEXGEN.modales_conocidos[0]
    dialogo = elementos_de_dialogo(modal.firma.instruccion, sorted(modal.firma.botones), "T")
    pantalla = clasificar_pantalla(CONTRATO_TEXGEN, _inst(ventana_principal([*dialogo, *dialogo])))
    assert pantalla.tipo is TipoDePantalla.AMBIGUA


def test_el_dialogo_tapa_al_asistente():
    # Un Begin "visible" detrás de un modal es exactamente el clic que no se
    # puede probar: el diálogo manda.
    modal = CONTRATO_TEXGEN.modales_conocidos[0]
    elementos = [
        output_edit(),
        boton("Start"),
        *elementos_de_dialogo(modal.firma.instruccion, sorted(modal.firma.botones), "T"),
    ]
    assert (
        clasificar_pantalla(CONTRATO_TEXGEN, _inst(ventana_principal(elementos))).tipo is TipoDePantalla.MODAL_CONOCIDO
    )


def test_asistente_con_start_habilitado():
    pantalla = clasificar_pantalla(CONTRATO_TEXGEN, _inst(ventana_principal([output_edit(), boton("Start")])))
    assert pantalla.tipo is TipoDePantalla.ASISTENTE
    assert pantalla.acciones_habilitadas == frozenset({"texgen_start"})


def test_asistente_con_start_deshabilitado_lo_ve_pero_no_lo_habilita():
    pantalla = clasificar_pantalla(CONTRATO_TEXGEN, _inst(ventana_principal([output_edit(), boton("Start", False)])))
    assert pantalla.acciones_visibles == frozenset({"texgen_start"})
    assert pantalla.acciones_habilitadas == frozenset()


@pytest.mark.parametrize(
    ("elementos", "esperado"),
    [
        ([output_edit(), output_edit(), boton("Start")], TipoDePantalla.AMBIGUA),
        ([output_edit(), boton("Start"), boton("Start")], TipoDePantalla.AMBIGUA),
        ([boton("Start")], TipoDePantalla.CARGANDO),
    ],
)
def test_el_mapa_de_controles_fuera_de_contrato_falla_cerrado(elementos, esperado):
    assert clasificar_pantalla(CONTRATO_TEXGEN, _inst(ventana_principal(elementos))).tipo is esperado


def test_sin_ventanas_y_con_dos_ventanas_contractuales():
    assert clasificar_pantalla(CONTRATO_TEXGEN, _inst()).tipo is TipoDePantalla.SIN_VENTANA
    v = ventana_principal([output_edit(), boton("Start")])
    assert clasificar_pantalla(CONTRATO_TEXGEN, _inst(v, v)).tipo is TipoDePantalla.AMBIGUA


def test_el_ok_de_un_dialogo_no_es_el_begin_de_dyndolod():
    # Un "OK" con clase CCPushButton dentro de un #32770 NO es el TButton OK.
    elementos = elementos_de_dialogo("Algo raro", [("OK", "CommandButton_1")], "D")
    pantalla = clasificar_pantalla(CONTRATO_DYNDOLOD, _inst(ventana_principal([output_edit(), *elementos])))
    assert pantalla.tipo is TipoDePantalla.DIALOGO_DESCONOCIDO
    assert "dyndolod_begin_ok" not in pantalla.acciones_visibles


@pytest.mark.parametrize(
    ("observado", "esperado", "coincide"),
    [
        (r"E:\SkyClawWork\DynDOLOD\TexGen\\", r"E:\SkyClawWork\DynDOLOD\TexGen", True),
        (r"e:/skyclawwork/dyndolod/texgen", r"E:\SkyClawWork\DynDOLOD\TexGen", True),
        (r"E:\Otro", r"E:\SkyClawWork\DynDOLOD\TexGen", False),
        (None, r"E:\SkyClawWork\DynDOLOD\TexGen", False),
        (r"..\relativo", r"E:\SkyClawWork\DynDOLOD\TexGen", False),
    ],
)
def test_output_coincide_usa_la_canonicalizacion_del_gate(observado, esperado, coincide):
    assert output_coincide(observado, esperado) is coincide


# =============================================================================
# Pasos del helper (ejecutar_paso_sincrono)
# =============================================================================


def test_ci_01_sha_sin_contrato_no_muta_nada():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    pedido = _pedido(gui, TipoDePaso.INVOCAR, exe_sha256="0" * 64, accion_id="texgen_start")
    resultado = _paso(gui, pedido)
    assert resultado.estado is EstadoDePaso.PRECONDICION_FALLIDA
    assert resultado.motivo is MotivoDePrecondicion.CONTRATO_DESCONOCIDO
    assert gui.invocaciones == [] and gui.escrituras == []


@pytest.mark.parametrize("tipo", [TipoDePaso.INVOCAR, TipoDePaso.ESCRIBIR_OUTPUT])
def test_ci_02_pid_o_exe_que_no_coinciden_no_mutan(tipo):
    campos = {"accion_id": "texgen_start"} if tipo is TipoDePaso.INVOCAR else {"valor": OUTPUT_ADMINISTRADO}
    otra_instalacion = GuiSimulada(CONTRATO_TEXGEN, ruta_observada=r"D:\Otra\TexGenx64.exe")
    assert (
        _paso(otra_instalacion, _pedido(otra_instalacion, tipo, **campos)).estado is EstadoDePaso.IDENTIDAD_NO_COINCIDE
    )
    otro_pid = GuiSimulada(CONTRATO_TEXGEN)
    assert _paso(otro_pid, _pedido(otro_pid, tipo, pid=999, **campos)).estado is EstadoDePaso.PROCESO_AUSENTE
    for gui in (otra_instalacion, otro_pid):
        assert gui.invocaciones == [] and gui.escrituras == []


class _BackendFijo:
    """Backend con una instantánea fija y registro de primitivas."""

    def __init__(self, instantanea: InstantaneaUI, valor: str | None = OUTPUT_RANCIO) -> None:
        self._instantanea = instantanea
        self._valor = valor
        self.mutaciones: list[str] = []
        self.lecturas = 0

    def instantanea(self, pid: int) -> InstantaneaUI:
        self.lecturas += 1
        return self._instantanea

    def leer_output(self, elemento_ui: ElementoUI) -> str | None:
        return self._valor

    def escribir_output(self, elemento_ui: ElementoUI, mecanismo: MecanismoDeEscritura, valor: str) -> str:
        self.mutaciones.append(f"escribir:{valor}")
        return "S_OK"

    def invocar(self, elemento_ui: ElementoUI) -> str:
        self.mutaciones.append(f"invocar:{elemento_ui.nombre}")
        return "S_OK"

    def liberar(self) -> None:
        return None


@pytest.mark.parametrize(
    "elementos",
    [
        [output_edit(), output_edit(), boton("Start")],
        [output_edit(), boton("Start"), boton("Start")],
    ],
    ids=["dos_outputs", "dos_starts"],
)
@pytest.mark.parametrize("tipo", [TipoDePaso.INVOCAR, TipoDePaso.ESCRIBIR_OUTPUT])
def test_ci_03_mapa_de_controles_distinto_no_muta(elementos, tipo):
    gui = GuiSimulada(CONTRATO_TEXGEN)
    backend = _BackendFijo(_inst(ventana_principal(elementos)))
    campos = {"accion_id": "texgen_start"} if tipo is TipoDePaso.INVOCAR else {"valor": OUTPUT_ADMINISTRADO}
    resultado = ejecutar_paso_sincrono(
        _pedido(gui, tipo, **campos), fabrica_backend=lambda: backend, localizador=gui, reloj=lambda: 0.0
    )
    assert resultado.estado is EstadoDePaso.PRECONDICION_FALLIDA
    assert not resultado.invocado
    assert backend.mutaciones == []


def test_ci_05_el_mecanismo_que_falla_no_se_sustituye_por_otro():
    gui = GuiSimulada(CONTRATO_TEXGEN, hresult_escritura="COMError -0x7feceaf7")
    resultado = _paso(gui, _pedido(gui, TipoDePaso.ESCRIBIR_OUTPUT, valor=OUTPUT_ADMINISTRADO))
    assert resultado.estado is EstadoDePaso.MECANISMO_FALLO
    assert resultado.invocado
    # UNA escritura y por el mecanismo del contrato: nada de ValuePattern después.
    assert gui.escrituras == [(MecanismoDeEscritura.LEGACY_IACCESSIBLE, OUTPUT_ADMINISTRADO)]


def test_ci_08_begin_deshabilitado_no_se_invoca():
    gui = GuiSimulada(CONTRATO_TEXGEN, inicio_habilitado=False)
    resultado = _paso(gui, _pedido(gui, TipoDePaso.INVOCAR, accion_id="texgen_start"))
    assert resultado.motivo is MotivoDePrecondicion.CONTROL_DESHABILITADO
    assert gui.invocaciones == []


def test_ci_09_drift_del_output_antes_del_invoke_no_invoca():
    gui = GuiSimulada(CONTRATO_TEXGEN, output_inicial=OUTPUT_RANCIO)
    resultado = _paso(
        gui,
        _pedido(gui, TipoDePaso.INVOCAR, accion_id="texgen_start", precondicion_output=OUTPUT_ADMINISTRADO),
    )
    assert resultado.motivo is MotivoDePrecondicion.OUTPUT_DIFIERE
    assert gui.invocaciones == []


def test_ci_09_drift_de_pantalla_antes_del_invoke_no_invoca():
    # Entre la observación y el invoke apareció un modal: el helper re-clasifica
    # en el MISMO paso y no toca el Begin.
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    resultado = _paso(gui, _pedido(gui, TipoDePaso.INVOCAR, accion_id="texgen_start"))
    assert resultado.motivo is MotivoDePrecondicion.PANTALLA_INCORRECTA
    assert gui.invocaciones == []


def test_una_accion_fuera_del_contrato_no_se_invoca():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    resultado = _paso(gui, _pedido(gui, TipoDePaso.INVOCAR, accion_id="dyndolod_begin_ok"))
    assert resultado.motivo is MotivoDePrecondicion.ACCION_FUERA_DE_CONTRATO
    assert gui.invocaciones == []


def test_el_ignore_exige_el_modal_pedido():
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    resultado = _paso(gui, _pedido(gui, TipoDePaso.INVOCAR, accion_id="texgen_modal_ignore", modal_id="otro"))
    assert resultado.motivo is MotivoDePrecondicion.PANTALLA_INCORRECTA
    assert gui.invocaciones == []


def test_sin_backend_uia_el_paso_responde_no_disponible_sin_actuar():
    gui = GuiSimulada(CONTRATO_TEXGEN)

    def _fabrica():
        raise UIANoDisponibleError("Linux")

    resultado = ejecutar_paso_sincrono(
        _pedido(gui, TipoDePaso.INVOCAR, accion_id="texgen_start"),
        fabrica_backend=_fabrica,
        localizador=gui,
        reloj=lambda: 0.0,
    )
    assert resultado.estado is EstadoDePaso.UIA_NO_DISPONIBLE
    assert not resultado.invocado


def test_observar_arranque_espera_el_asistente_con_la_accion_habilitada():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    resultado = _paso(
        gui,
        _pedido(gui, TipoDePaso.OBSERVAR, fase=FaseDeObservacion.ARRANQUE, accion_esperada="texgen_start"),
    )
    assert resultado.estado is EstadoDePaso.OK
    assert resultado.instantanea is not None
    assert resultado.instantanea.valor_output == OUTPUT_RANCIO
    assert gui.invocaciones == [] and gui.escrituras == []


def test_observar_arranque_agota_el_plazo_si_el_begin_no_se_habilita():
    gui = GuiSimulada(CONTRATO_TEXGEN, inicio_habilitado=False)
    resultado = _paso(
        gui,
        _pedido(
            gui,
            TipoDePaso.OBSERVAR,
            fase=FaseDeObservacion.ARRANQUE,
            accion_esperada="texgen_start",
            timeout_segundos=0.01,
        ),
    )
    assert resultado.estado is EstadoDePaso.PLAZO_AGOTADO
    assert resultado.instantanea is not None


def test_la_instantanea_que_cruza_la_frontera_no_lleva_referencias_com():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    resultado = _paso(
        gui, _pedido(gui, TipoDePaso.OBSERVAR, fase=FaseDeObservacion.ARRANQUE, accion_esperada="texgen_start")
    )
    assert resultado.instantanea is not None
    assert all(e.referencia is None for v in resultado.instantanea.ventanas for e in v.elementos)


def test_readback_ilegible_tras_escribir_reporta_que_si_se_escribio():
    class _Backend(_BackendFijo):
        def leer_output(self, elemento_ui: ElementoUI) -> str | None:
            if self.mutaciones:
                from sky_claw.local.tools.dyndolod_uia_preflight import ObservacionUIAError

                raise ObservacionUIAError("stale")
            return OUTPUT_RANCIO

    gui = GuiSimulada(CONTRATO_TEXGEN)
    backend = _Backend(_inst(ventana_principal([output_edit(), boton("Start")])))
    resultado = ejecutar_paso_sincrono(
        _pedido(gui, TipoDePaso.ESCRIBIR_OUTPUT, valor=OUTPUT_ADMINISTRADO),
        fabrica_backend=lambda: backend,
        localizador=gui,
        reloj=lambda: 0.0,
    )
    assert resultado.invocado
    assert resultado.valor_leido is None


# =============================================================================
# Protocolo serializable
# =============================================================================


def test_pedido_y_resultado_hacen_round_trip():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    pedido = _pedido(gui, TipoDePaso.INVOCAR, accion_id="texgen_start", precondicion_output=OUTPUT_ADMINISTRADO)
    assert pedido_de_paso_desde_json(pedido_de_paso_a_json(pedido)) == pedido
    resultado = _paso(
        gui, _pedido(gui, TipoDePaso.OBSERVAR, fase=FaseDeObservacion.ARRANQUE, accion_esperada="texgen_start")
    )
    assert resultado_de_paso_desde_json(resultado_de_paso_a_json(resultado)) == resultado


def _resultado_crudo(**cambios: object) -> str:
    base = json.loads(resultado_de_paso_a_json(ResultadoDePaso(estado=EstadoDePaso.OK)))
    base.update(cambios)
    return json.dumps(base)


@pytest.mark.parametrize(
    "texto",
    [
        "no es json",
        "[]",
        _resultado_crudo(extra=1),
        _resultado_crudo(estado="SIN_RESPUESTA"),
        _resultado_crudo(estado="INVENTADO"),
        _resultado_crudo(estado="PRECONDICION_FALLIDA"),
        _resultado_crudo(motivo="OUTPUT_DIFIERE"),
        _resultado_crudo(estado="PRECONDICION_FALLIDA", motivo="OUTPUT_DIFIERE", invocado=True),
        _resultado_crudo(invocado="si"),
    ],
    ids=[
        "no_json",
        "lista",
        "campo_extra",
        "sin_respuesta_del_helper",
        "estado_inventado",
        "sin_motivo",
        "motivo_huerfano",
        "motivo_invocado",
        "bool_texto",
    ],
)
def test_el_resultado_fuera_de_contrato_se_rechaza(texto):
    with pytest.raises(ContratoDePasoError):
        resultado_de_paso_desde_json(texto)


@pytest.mark.parametrize(
    "cambios",
    [{"pid": True}, {"pid": 0}, {"tipo": "BORRAR"}, {"timeout_segundos": -1}, {"extra": "x"}, {"fase": None}],
    ids=["pid_bool", "pid_cero", "tipo_inventado", "timeout_negativo", "campo_extra", "observar_sin_fase"],
)
def test_el_pedido_fuera_de_contrato_se_rechaza(cambios):
    gui = GuiSimulada(CONTRATO_TEXGEN)
    base = json.loads(
        pedido_de_paso_a_json(_pedido(gui, TipoDePaso.OBSERVAR, fase=FaseDeObservacion.ARRANQUE, accion_esperada="x"))
    )
    base.update(cambios)
    with pytest.raises(ContratoDePasoError):
        pedido_de_paso_desde_json(json.dumps(base))


# =============================================================================
# Conductor end-to-end (criterios CI de #661)
# =============================================================================


async def test_ci_04_output_rancio_se_corrige_con_readback_exacto_y_la_cadena_texgen_completa(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, output_inicial=OUTPUT_RANCIO)
    ledger = await _correr(gui, tmp_path)
    assert gui.escrituras == [(MecanismoDeEscritura.LEGACY_IACCESSIBLE, OUTPUT_ADMINISTRADO)]
    assert ledger.intentadas() == ("texgen_start", "texgen_exit")
    assert not gui.vivo


async def test_output_ya_correcto_no_se_escribe(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, output_inicial=OUTPUT_ADMINISTRADO + "\\")
    await _correr(gui, tmp_path)
    assert gui.escrituras == []


async def test_ci_10_y_16_begin_y_terminal_exactamente_una_vez(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, polls_de_generacion=4)
    await _correr(gui, tmp_path)
    assert gui.invocaciones.count("Start") == 1
    assert gui.invocaciones.count("Exit TexGen") == 1
    assert "Zip and Exit" not in gui.invocaciones


async def test_dyndolod_advanced_recarga_el_preset_y_se_reconverge_antes_del_ok(tmp_path):
    gui = GuiSimulada(
        CONTRATO_DYNDOLOD,
        output_inicial=OUTPUT_ADMINISTRADO,
        output_tras_advanced=r"E:\Sky-Claw T5 Rig\PR2 Work\DynDOLOD\DynDOLOD",
    )
    ledger = await _correr(gui, tmp_path)
    # El primer Output ya coincidía; la ÚNICA escritura es la reconvergencia.
    assert gui.escrituras == [(MecanismoDeEscritura.LEGACY_IACCESSIBLE, OUTPUT_ADMINISTRADO)]
    assert gui.invocaciones == ["Advanced >>>", "OK", "Save and Exit"]
    assert ledger.intentadas() == ("dyndolod_advanced", "dyndolod_begin_ok", "dyndolod_save_exit")


async def test_modal_conocido_se_continua_solo_con_aprobacion_remota(tmp_path):
    aprobador = AprobadorFalso()
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    await _correr(gui, tmp_path, aprobador)
    assert len(aprobador.modales) == 1
    assert aprobador.modales[0].modal_id == "texgen_stitched_lod_previo"
    assert gui.invocaciones[0] == "Ignore"
    assert gui.invocaciones.count("Ignore") == 1


async def test_una_aprobacion_mas_lenta_que_el_plazo_de_arranque_no_corta_la_corrida(tmp_path):
    """La espera humana no consume el plazo de arranque de la GUI (review CodeRabbit, PR #740).

    El plazo de aprobación (default 900 s) es mayor que el de arranque (300 s): si
    el reloj del arranque siguiera corriendo mientras el operador contesta, toda
    aprobación más lenta que el arranque cortaría con UIA_CONTROL_MAP_MISMATCH
    DESPUÉS de haber tocado la GUI, y la ventana real de aprobación sería 300 s.
    """
    aprobador = AprobadorFalso(espera_modal_segundos=0.4)
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    await _correr(gui, tmp_path, aprobador, arranque_timeout_segundos=0.2, aprobacion_timeout_segundos=2.0)
    assert gui.invocaciones.count("Ignore") == 1
    assert gui.invocaciones.count("Start") == 1


async def test_modal_conocido_denegado_no_se_toca(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path, AprobadorFalso(modal=ResultadoConfirmacion.DENEGADA))
    assert error.value.codigo is CodigoDesatendido.KNOWN_MODAL_NOT_APPROVED
    assert gui.invocaciones == []


async def test_modal_que_reaparece_tras_continuarlo_corta(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True, modal_reaparece=True)
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path)
    assert error.value.codigo is CodigoDesatendido.UNEXPECTED_MODAL
    assert gui.invocaciones == ["Ignore"]


async def test_modal_desconocido_en_el_arranque_corta_sin_tocarlo(tmp_path):
    class _Gui(GuiSimulada):
        def _ventanas(self):
            if self.estado == "asistente":
                return (
                    ventana_principal(
                        elementos_de_dialogo("Something else happened", [("Ignore", "CommandButton_5")], "T")
                    ),
                )
            return super()._ventanas()

    gui = _Gui(CONTRATO_TEXGEN)
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path)
    assert error.value.codigo is CodigoDesatendido.UNEXPECTED_MODAL
    assert "Something else happened" in error.value.detalle
    assert gui.invocaciones == [] and gui.escrituras == []


async def test_escritura_rechazada_corta_como_output_write_unsupported(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, hresult_escritura="COMError -0x7feceaf7")
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path)
    assert error.value.codigo is CodigoDesatendido.OUTPUT_WRITE_UNSUPPORTED
    assert gui.invocaciones == []


async def test_readback_distinto_corta_antes_del_begin(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, escritura_no_persiste=True)
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path)
    assert error.value.codigo is CodigoDesatendido.OUTPUT_READBACK_MISMATCH
    assert gui.invocaciones == []


async def test_ci_08_begin_que_nunca_se_habilita_corta_sin_invocar(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, output_inicial=OUTPUT_ADMINISTRADO, inicio_habilitado=False)
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path, arranque_timeout_segundos=0.1)
    assert error.value.codigo is CodigoDesatendido.BEGIN_NOT_ENABLED
    assert gui.invocaciones == []


@pytest.mark.parametrize("falla", ["hresult", "excepcion"])
async def test_ci_11_desenlace_ambiguo_del_begin_no_se_reintenta(tmp_path, falla):
    if falla == "hresult":
        gui = GuiSimulada(CONTRATO_TEXGEN, hresult_invoke={"Start": "COMError 0x80004005"})
    else:
        gui = GuiSimulada(CONTRATO_TEXGEN, excepcion_en_invoke={"Start"})
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path)
    assert error.value.codigo is CodigoDesatendido.BEGIN_OUTCOME_UNKNOWN
    assert gui.invocaciones.count("Start") == 1


async def test_ci_12_muerte_del_proceso_antes_del_begin_corta(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)

    def _matar():
        gui.vivo = False

    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path, AprobadorFalso(al_aprobar_modal=_matar))
    assert error.value.codigo is CodigoDesatendido.PROCESS_DIED_PRE_BEGIN
    assert gui.invocaciones == []


async def test_ci_13_cero_mutaciones_durante_la_generacion(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, polls_de_generacion=6)
    await _correr(gui, tmp_path)
    indice_begin = gui.invocaciones.index("Start")
    # Entre el Begin y el terminal no hubo NINGUNA otra primitiva: la única
    # invocación posterior es la acción terminal, y las escrituras son previas.
    assert gui.invocaciones[indice_begin + 1 :] == ["Exit TexGen"]
    assert len(gui.escrituras) == 1


async def test_ci_15_dialogo_inesperado_durante_la_generacion_corta_sin_terminal(tmp_path):
    gui = GuiSimulada(
        CONTRATO_TEXGEN,
        dialogo_en_generacion=("Error: out of memory", (("OK", "CommandButton_1"),)),
    )
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path)
    assert error.value.codigo is CodigoDesatendido.UNEXPECTED_DIALOG_DURING_GENERATION
    assert "Exit TexGen" not in gui.invocaciones
    assert "OK" not in gui.invocaciones


async def test_dialogo_terminal_ambiguo_corta_sin_terminal(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, terminal_ambiguo=True)
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path)
    assert error.value.codigo is CodigoDesatendido.UIA_CONTROL_MAP_MISMATCH
    assert "Exit TexGen" not in gui.invocaciones


@pytest.mark.parametrize("falla", ["hresult", "no_sale"])
async def test_ci_17_desenlace_ambiguo_del_terminal_no_se_reintenta(tmp_path, falla):
    if falla == "hresult":
        gui = GuiSimulada(CONTRATO_DYNDOLOD, hresult_invoke={"Save and Exit": "COMError 0x80004005"})
    else:
        gui = GuiSimulada(CONTRATO_DYNDOLOD, no_sale_tras_terminal=True)
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path)
    assert error.value.codigo is CodigoDesatendido.TERMINAL_OUTCOME_UNKNOWN
    assert gui.invocaciones.count("Save and Exit") == 1


async def test_proceso_que_sale_solo_durante_la_generacion_deja_decidir_al_post_check(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, sale_sin_dialogo=True)
    ledger = await _correr(gui, tmp_path)
    assert ledger.intentadas() == ("texgen_start",)


async def test_begin_sin_progreso_observable_corta(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, inicio_sin_progreso=True)
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path, confirmacion_de_inicio_segundos=0.05)
    assert error.value.codigo is CodigoDesatendido.BEGIN_NOT_CONFIRMED


async def test_sin_respuesta_del_ejecutor_en_el_begin_es_desenlace_desconocido(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, output_inicial=OUTPUT_ADMINISTRADO)
    capacidad = _capacidad(gui)
    real = capacidad.ejecutor

    class _EjecutorQueSeCuelgaEnElBegin:
        async def ejecutar(self, pedido: PedidoDePaso) -> ResultadoDePaso:
            if pedido.tipo is TipoDePaso.INVOCAR:
                return ResultadoDePaso(estado=EstadoDePaso.SIN_RESPUESTA, detalle="helper colgado")
            return await real.ejecutar(pedido)

    conductor = ConductorDesatendido(
        dataclasses.replace(capacidad, ejecutor=_EjecutorQueSeCuelgaEnElBegin()), dormir=_sin_dormir
    )
    with pytest.raises(DesatendidoError) as error:
        await conductor.conducir_hasta_inicio(
            _contexto(gui, tmp_path), LedgerDeAcciones(), proceso_vivo=gui.proceso_vivo
        )
    assert error.value.codigo is CodigoDesatendido.BEGIN_OUTCOME_UNKNOWN


async def test_observaciones_fallidas_durante_la_generacion_se_toleran_hasta_la_cota(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, output_inicial=OUTPUT_ADMINISTRADO)
    capacidad = _capacidad(gui)
    real = capacidad.ejecutor
    conteo = {"generacion": 0}

    class _EjecutorConObservacionCaida:
        async def ejecutar(self, pedido: PedidoDePaso) -> ResultadoDePaso:
            if pedido.fase is FaseDeObservacion.GENERACION:
                conteo["generacion"] += 1
                return ResultadoDePaso(estado=EstadoDePaso.SIN_RESPUESTA, detalle="COM colgado")
            return await real.ejecutar(pedido)

    conductor = ConductorDesatendido(
        dataclasses.replace(capacidad, ejecutor=_EjecutorConObservacionCaida(), fallos_de_observacion_tolerados=3),
        dormir=_sin_dormir,
    )
    ctx = _contexto(gui, tmp_path)
    ledger = LedgerDeAcciones()
    await conductor.conducir_hasta_inicio(ctx, ledger, proceso_vivo=gui.proceso_vivo)
    with pytest.raises(DesatendidoError) as error:
        await conductor.esperar_fin_y_cerrar(ctx, ledger, proceso_vivo=gui.proceso_vivo)
    assert error.value.codigo is CodigoDesatendido.UIA_UNAVAILABLE
    assert conteo["generacion"] == 3
    assert "Exit TexGen" not in gui.invocaciones


def test_el_ledger_no_reserva_dos_veces_la_misma_accion():
    ledger = LedgerDeAcciones()
    ledger.reservar("texgen_start", tool="TexGen")
    with pytest.raises(DesatendidoError) as error:
        ledger.reservar("texgen_start", tool="TexGen")
    assert error.value.codigo is CodigoDesatendido.UNATTENDED_CONTRACT_VIOLATION


async def test_una_instantanea_de_otro_pid_es_violacion_de_contrato(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN)

    class _EjecutorMentiroso:
        async def ejecutar(self, pedido: PedidoDePaso) -> ResultadoDePaso:
            return ResultadoDePaso(
                estado=EstadoDePaso.OK,
                instantanea=InstantaneaUI(
                    pid=1, ventanas=(ventana_principal([output_edit(), boton("Start")]),), valor_output="x"
                ),
            )

    conductor = ConductorDesatendido(
        dataclasses.replace(_capacidad(gui), ejecutor=_EjecutorMentiroso()), dormir=_sin_dormir
    )
    with pytest.raises(DesatendidoError) as error:
        await conductor.conducir_hasta_inicio(
            _contexto(gui, tmp_path), LedgerDeAcciones(), proceso_vivo=gui.proceso_vivo
        )
    assert error.value.codigo is CodigoDesatendido.UNATTENDED_CONTRACT_VIOLATION


@pytest.mark.parametrize(
    ("comportamiento", "esperado"),
    [
        ("aprobada", ResultadoConfirmacion.APROBADA),
        ("excepcion", ResultadoConfirmacion.CANAL_NO_DISPONIBLE),
        ("fuera_de_contrato", ResultadoConfirmacion.CANAL_NO_DISPONIBLE),
        ("colgado", ResultadoConfirmacion.TIMEOUT),
    ],
)
async def test_consultar_aprobador_es_fail_closed(comportamiento, esperado):
    async def _consulta():
        if comportamiento == "excepcion":
            raise RuntimeError("Telegram caído")
        if comportamiento == "fuera_de_contrato":
            return True
        if comportamiento == "colgado":
            await asyncio.sleep(10)
        return ResultadoConfirmacion.APROBADA

    assert await consultar_aprobador(_consulta, timeout_segundos=0.01, gracia_segundos=0.01) is esperado


def test_la_capacidad_rechaza_plazos_invalidos():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    with pytest.raises(ValueError):
        _capacidad(gui, arranque_timeout_segundos=0.0)
    with pytest.raises(ValueError):
        _capacidad(gui, cierre_timeout_segundos=float("nan"))
    with pytest.raises(ValueError):
        _capacidad(gui, reobservacion_timeout_segundos=0.0)
    with pytest.raises(ValueError):
        _capacidad(gui, reobservacion_timeout_segundos=float("inf"))
    with pytest.raises(ValueError):
        dataclasses.replace(_capacidad(gui), fallos_de_observacion_tolerados=0)


def test_elemento_ui_compara_sin_referencia():
    assert elemento("Button", "TButton", "Start") == dataclasses.replace(
        elemento("Button", "TButton", "Start"), referencia=object()
    )


# =============================================================================
# F2 (#773): hueco de observación UIA antes del Invoke
# =============================================================================
#
# La corrida D1 del rig Alpha-209 aprobó el modal conocido y abortó con
# UIA_CONTROL_MAP_MISMATCH: la ÚNICA lectura que hacía el paso INVOCAR cayó
# mientras la ventana se repintaba (`pantalla=CARGANDO`, `invocado=False`). D2,
# con el mismo código, pasó. Lo que estos tests fijan es la reparación acotada:
# volver a LEER sólo cuando la instantánea no muestra ninguna pantalla
# contractual, revalidando identidad y modal en cada lectura, e invocando como
# máximo una vez.

MODAL_TEXGEN = "texgen_stitched_lod_previo"


def _hueco_de_repintado() -> tuple[VentanaUI, ...]:
    """Instantánea de un repintado: la ventana contractual todavía no expone Output.

    Es la lectura que ``clasificar_pantalla`` devuelve como ``CARGANDO`` y la que
    abortó D1. No muestra el ``#32770`` del modal ni el campo Output.
    """
    return (ventana_principal([]),)


def _otro_modal() -> tuple[VentanaUI, ...]:
    return (
        ventana_principal(elementos_de_dialogo("Something else happened", [("Ignore", "CommandButton_5")], "TexGen")),
    )


def _pedido_de_modal(gui: GuiSimulada, **campos: object) -> PedidoDePaso:
    return _pedido(gui, TipoDePaso.INVOCAR, accion_id="texgen_modal_ignore", modal_id=MODAL_TEXGEN, **campos)


class _LocalizadorQueDriftea:
    """El pid autorizado hasta cierta llamada; después, otra instalación del exe."""

    def __init__(self, gui: GuiSimulada, *, ruta_ajena: str, desde_la_llamada: int | None = None) -> None:
        self._gui = gui
        self._ruta_ajena = ruta_ajena
        self._desde = desde_la_llamada
        self.llamadas = 0

    def procesos(self):
        self.llamadas += 1
        ruta = self._ruta_ajena if self._desde is not None and self.llamadas >= self._desde else self._gui.exe
        return (ProcesoObservado(pid=self._gui.pid, nombre_ejecutable="TexGenx64.exe", ruta_ejecutable=ruta),)

    def driftar_desde_la_proxima(self) -> None:
        """Deja pasar la próxima lectura y cambia el ejecutable en la siguiente."""
        self._desde = self.llamadas + 2


class _ContadorDePasos:
    """Envuelve al ejecutor y registra cada pedido del padre."""

    def __init__(self, real: EjecutorDePasoUIA, registro: list[tuple[TipoDePaso, str | None]]) -> None:
        self._real = real
        self._registro = registro

    async def ejecutar(self, pedido: PedidoDePaso) -> ResultadoDePaso:
        self._registro.append((pedido.tipo, pedido.accion_id))
        return await self._real.ejecutar(pedido)


async def _correr_con_contador(gui: GuiSimulada, tmp_path, aprobador: AprobadorFalso, **plazos: float):
    capacidad = _capacidad(gui, aprobador, **plazos)
    registro: list[tuple[TipoDePaso, str | None]] = []
    conductor = ConductorDesatendido(
        dataclasses.replace(capacidad, ejecutor=_ContadorDePasos(capacidad.ejecutor, registro)), dormir=_sin_dormir
    )
    ctx = _contexto(gui, tmp_path)
    ledger = LedgerDeAcciones()
    await conductor.conducir_hasta_inicio(ctx, ledger, proceso_vivo=gui.proceso_vivo)
    await conductor.esperar_fin_y_cerrar(ctx, ledger, proceso_vivo=gui.proceso_vivo)
    return ledger, registro


# -- Caso A: el hueco se recupera y se invoca una sola vez --------------------


def test_f2_el_hueco_de_repintado_no_aborta_el_invoke_del_modal_aprobado():
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    gui.armar_guion([_hueco_de_repintado()])
    resultado = _paso(gui, _pedido_de_modal(gui, timeout_segundos=0.5))
    assert resultado.estado is EstadoDePaso.OK
    assert resultado.invocado is True
    assert gui.invocaciones == ["Ignore"]
    assert gui.lecturas == 2, "un hueco cuesta UNA lectura extra, no un bucle"


async def test_f2_el_padre_reserva_una_vez_y_pide_un_solo_invoke_tras_el_hueco(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    aprobador = AprobadorFalso(al_aprobar_modal=lambda: gui.armar_guion([_hueco_de_repintado()]))
    ledger, registro = await _correr_con_contador(gui, tmp_path, aprobador)

    invocaciones_del_modal = [p for p in registro if p == (TipoDePaso.INVOCAR, "texgen_modal_ignore")]
    assert invocaciones_del_modal == [(TipoDePaso.INVOCAR, "texgen_modal_ignore")]
    assert gui.invocaciones.count("Ignore") == 1
    assert len(aprobador.modales) == 1, "la reobservación no pide una aprobación nueva"

    entradas = [entrada for entrada in ledger.entradas if entrada.accion_id == "texgen_modal_ignore"]
    assert len(entradas) == 1
    assert entradas[0].estado is EstadoDePaso.OK and entradas[0].invocado
    assert ledger.intentadas() == ("texgen_modal_ignore", "texgen_start", "texgen_exit")

    with pytest.raises(DesatendidoError) as error:
        ledger.reservar("texgen_modal_ignore", tool="TexGen")
    assert error.value.codigo is CodigoDesatendido.UNATTENDED_CONTRACT_VIOLATION


# -- Caso B: el hueco no autoriza otro modal ----------------------------------


async def test_f2_tras_el_hueco_un_modal_distinto_corta_sin_invocar(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    aprobador = AprobadorFalso(al_aprobar_modal=lambda: gui.armar_guion([_hueco_de_repintado(), _otro_modal()]))
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path, aprobador)
    assert error.value.codigo is CodigoDesatendido.UIA_CONTROL_MAP_MISMATCH
    assert gui.invocaciones == []


def test_f2_una_pantalla_decisiva_distinta_no_se_relee():
    # El asistente a la vista donde se esperaba el modal: el mundo cambió, y una
    # segunda lectura no aporta nada. Se corta con UNA lectura.
    gui = GuiSimulada(CONTRATO_TEXGEN)
    resultado = _paso(gui, _pedido_de_modal(gui, timeout_segundos=0.5))
    assert resultado.motivo is MotivoDePrecondicion.PANTALLA_INCORRECTA
    assert gui.lecturas == 1
    assert gui.invocaciones == []


# -- Caso D: presupuesto finito ----------------------------------------------


async def test_f2_un_hueco_que_nunca_cierra_agota_el_presupuesto_sin_invocar(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    aprobador = AprobadorFalso(al_aprobar_modal=lambda: gui.armar_guion([_hueco_de_repintado()], repetir_ultima=True))
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path, aprobador, reobservacion_timeout_segundos=0.05)
    assert error.value.codigo is CodigoDesatendido.UIA_CONTROL_MAP_MISMATCH
    assert gui.invocaciones == []


@pytest.mark.timeout(30)
def test_f2_el_presupuesto_de_lecturas_es_finito_aunque_el_reloj_no_avance():
    """Sin tope de lecturas, un reloj que no avanza convierte "presupuesto finito" en bucle."""
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    gui.armar_guion([_hueco_de_repintado()], repetir_ultima=True)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_modal(gui, timeout_segundos=1.0),
        fabrica_backend=lambda: gui,
        localizador=gui,
        reloj=lambda: 0.0,
        dormir=lambda _s: None,
    )
    assert resultado.estado is EstadoDePaso.PRECONDICION_FALLIDA
    assert resultado.motivo is MotivoDePrecondicion.PANTALLA_INCORRECTA
    assert 1 < gui.lecturas <= 32, f"lecturas={gui.lecturas}: ni una sola ni sin tope"
    assert gui.invocaciones == []


# -- Caso J: el presupuesto acota la ACCIÓN, no sólo la espera ---------------


class _RelojManual:
    """Reloj de test: sólo avanza cuando una lectura lo mueve."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class _BackendQueCobraLaLectura:
    """Backend que delega y, si la lectura PROSPERA, mueve el reloj.

    Modela el P1 del Tech Lead: un ``instantanea()`` que tarda más que el
    presupuesto y devuelve una instantánea perfectamente válida. La lectura
    ilegible NO cobra: no llegó a leer, así que no gastó el plazo.
    """

    def __init__(self, real: BackendDeConduccion, reloj: _RelojManual, *, costo: float) -> None:
        self._real = real
        self._reloj = reloj
        self._costo = costo

    def instantanea(self, pid: int) -> InstantaneaUI:
        instantanea = self._real.instantanea(pid)
        self._reloj.t += self._costo
        return instantanea

    def leer_output(self, elemento: ElementoUI) -> str | None:
        return self._real.leer_output(elemento)

    def escribir_output(self, elemento: ElementoUI, mecanismo: MecanismoDeEscritura, valor: str) -> str:
        return self._real.escribir_output(elemento, mecanismo, valor)

    def invocar(self, elemento: ElementoUI) -> str:
        return self._real.invocar(elemento)

    def liberar(self) -> None:
        self._real.liberar()


def test_f2_el_presupuesto_vencido_impide_la_mutacion_aunque_el_modal_este():
    """P1: la lectura LLEGA TARDE, con el modal contractual a la vista.

    El modal está y la instantánea es válida, pero se obtuvo después de vencer
    ``timeout_segundos``. Invocar ahí sería mutar fuera del presupuesto que el
    operador aprobó: el paso corta con ``PLAZO_AGOTADO`` y CERO invocaciones.
    """
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    reloj = _RelojManual()
    backend = _BackendQueCobraLaLectura(gui, reloj, costo=10.0)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_modal(gui, timeout_segundos=1.0),
        fabrica_backend=lambda: backend,
        localizador=gui,
        reloj=reloj,
        dormir=lambda _s: None,
    )
    assert gui.lecturas == 1, "el corte no es por falta de lectura: se leyó una vez"
    assert resultado.estado is EstadoDePaso.PLAZO_AGOTADO
    assert resultado.invocado is False
    assert gui.invocaciones == [], "no se muta con el presupuesto vencido"


def test_f2_la_lectura_ilegible_lenta_tampoco_muta_fuera_del_presupuesto():
    """Hermano del anterior por la puerta de la excepción: ilegible y después lenta."""
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    gui.armar_guion([LecturaIlegible(ObservacionUIAError("elemento stale a mitad de repaint"))])
    reloj = _RelojManual()
    backend = _BackendQueCobraLaLectura(gui, reloj, costo=10.0)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_modal(gui, timeout_segundos=1.0),
        fabrica_backend=lambda: backend,
        localizador=gui,
        reloj=reloj,
        dormir=lambda _s: None,
    )
    assert gui.lecturas == 2, "una ilegible y una válida: el modal estaba"
    assert resultado.estado is EstadoDePaso.PLAZO_AGOTADO
    assert resultado.invocado is False
    assert gui.invocaciones == []


def test_f2_en_el_instante_exacto_de_vencimiento_no_invoca():
    """El borde del presupuesto: ``reloj() == limite`` YA está vencido.

    Es la convención que el archivo usa en los otros cinco sitios que comparan
    contra un límite —``restante <= 0`` en la observación y en la espera del
    helper, ``>=`` en la confirmación del cierre—: el presupuesto se agota EN el
    límite, no después. Con un ``>`` el paso invocaría en el único instante en
    que el resto del archivo ya cortó.
    """
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    reloj = _RelojManual()
    backend = _BackendQueCobraLaLectura(gui, reloj, costo=1.0)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_modal(gui, timeout_segundos=1.0),
        fabrica_backend=lambda: backend,
        localizador=gui,
        reloj=reloj,
        dormir=lambda _s: None,
    )
    assert reloj.t == 1.0, "la lectura dejó el reloj EXACTAMENTE en el límite"
    assert resultado.estado is EstadoDePaso.PLAZO_AGOTADO
    assert resultado.invocado is False
    assert gui.invocaciones == [], "en el instante de vencimiento no se muta"


def test_f2_un_instante_antes_del_vencimiento_todavia_invoca():
    """El otro lado del borde: con presupuesto restante se invoca UNA vez."""
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    reloj = _RelojManual()
    backend = _BackendQueCobraLaLectura(gui, reloj, costo=0.999)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_modal(gui, timeout_segundos=1.0),
        fabrica_backend=lambda: backend,
        localizador=gui,
        reloj=reloj,
        dormir=lambda _s: None,
    )
    assert reloj.t < 1.0
    assert resultado.estado is EstadoDePaso.OK
    assert resultado.invocado is True
    assert gui.invocaciones == ["Ignore"]


# -- Caso E: la identidad se revalida en cada lectura ------------------------


def test_f2_la_identidad_del_proceso_se_revalida_en_cada_lectura():
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    gui.armar_guion([_hueco_de_repintado()])
    localizador = _LocalizadorQueDriftea(gui, ruta_ajena=r"D:\Otra\TexGenx64.exe", desde_la_llamada=2)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_modal(gui, timeout_segundos=0.5),
        fabrica_backend=lambda: gui,
        localizador=localizador,
        reloj=lambda: 0.0,
        dormir=lambda _s: None,
    )
    assert resultado.estado is EstadoDePaso.IDENTIDAD_NO_COINCIDE
    assert resultado.invocado is False
    assert gui.invocaciones == []


async def test_f2_el_drift_de_identidad_durante_la_reobservacion_corta_cerrado(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    localizador = _LocalizadorQueDriftea(gui, ruta_ajena=r"D:\Otra\TexGenx64.exe")

    def _armar():
        gui.armar_guion([_hueco_de_repintado()])
        localizador.driftar_desde_la_proxima()

    aprobador = AprobadorFalso(al_aprobar_modal=_armar)
    capacidad = _capacidad(gui, aprobador, localizador=localizador)
    conductor = ConductorDesatendido(capacidad, dormir=_sin_dormir)
    with pytest.raises(DesatendidoError) as error:
        await conductor.conducir_hasta_inicio(
            _contexto(gui, tmp_path), LedgerDeAcciones(), proceso_vivo=gui.proceso_vivo
        )
    assert error.value.codigo is CodigoDesatendido.UNATTENDED_CONTRACT_VIOLATION
    assert gui.invocaciones == []


# -- Caso I: el hueco en forma de excepción (elemento stale a mitad de repaint) --


def test_f2_una_lectura_ilegible_se_reintenta_y_el_invoke_sigue_siendo_uno():
    """El hermano-excepción de ``CARGANDO``: la lectura falla y el modal está.

    ``_paso_observar`` ya distingue ``UIANoDisponibleError`` (el sensor) de
    ``ObservacionUIAError`` (un elemento stale a mitad de repaint). Si el paso
    ``INVOCAR`` no hace la misma distinción, F2 se reproduce por la puerta de la
    excepción: la primera lectura muere y la corrida desatendida se corta con el
    modal aprobado en pantalla.
    """
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    gui.armar_guion([LecturaIlegible(ObservacionUIAError("elemento stale a mitad de repaint"))])
    resultado = _paso(gui, _pedido_de_modal(gui, timeout_segundos=0.5))
    assert resultado.estado is EstadoDePaso.OK
    assert resultado.invocado is True
    assert gui.invocaciones == ["Ignore"]
    assert gui.lecturas == 2, "una lectura ilegible cuesta UNA relectura, no un bucle"


def test_f2_el_sensor_caido_no_se_reintenta():
    """``UIANoDisponibleError`` no es un repintado: corta en la PRIMERA lectura."""
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    gui.armar_guion([LecturaIlegible(UIANoDisponibleError("sin UIA")), _hueco_de_repintado()])
    resultado = _paso(gui, _pedido_de_modal(gui, timeout_segundos=0.5))
    assert resultado.estado is EstadoDePaso.UIA_NO_DISPONIBLE
    assert resultado.invocado is False
    assert gui.lecturas == 1
    assert gui.invocaciones == []


def test_f2_lecturas_ilegibles_agotan_el_presupuesto_sin_invocar():
    """Sin una sola lectura legible el veredicto es el sensor, no la pantalla."""
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    gui.armar_guion([LecturaIlegible(ObservacionUIAError("stale"))], repetir_ultima=True)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_modal(gui, timeout_segundos=1.0),
        fabrica_backend=lambda: gui,
        localizador=gui,
        reloj=lambda: 0.0,
        dormir=lambda _s: None,
    )
    assert resultado.estado is EstadoDePaso.UIA_NO_DISPONIBLE
    assert resultado.invocado is False
    assert 1 < gui.lecturas <= MAXIMO_DE_LECTURAS_POR_PASO
    assert gui.invocaciones == []


# -- Caso F: un control no inequívoco no se invoca ni se relee ----------------


def test_f2_un_control_deshabilitado_no_se_invoca_ni_se_relee():
    modal = CONTRATO_TEXGEN.modales_conocidos[0]
    elementos = [
        dataclasses.replace(elemento_ui, habilitado=False) if elemento_ui.nombre == "Ignore" else elemento_ui
        for elemento_ui in elementos_de_dialogo(modal.firma.instruccion, sorted(modal.firma.botones), "TexGen")
    ]
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    backend = _BackendFijo(_inst(ventana_principal(elementos)))
    resultado = ejecutar_paso_sincrono(
        _pedido_de_modal(gui, timeout_segundos=0.5),
        fabrica_backend=lambda: backend,
        localizador=gui,
        reloj=lambda: 0.0,
    )
    assert resultado.motivo is MotivoDePrecondicion.CONTROL_DESHABILITADO
    assert backend.mutaciones == []
    assert backend.lecturas == 1


# -- Caso G: el ledger, y el pedido que el padre hace UNA sola vez --------------


async def test_f2_el_padre_no_repite_el_pedido_de_un_invoke_que_no_llego_a_invocar(tmp_path):
    """El paso mutante se PIDE una vez, aun cuando corta sin invocar.

    El ledger ya impide la segunda llamada a ``_invocar``; lo que este test fija
    es que nadie re-emita el pedido por la puerta de atrás (copiar el bloque
    ``ejecutor.ejecutar(...)`` en vez de llamar a ``_invocar``). Un reintento en
    el padre fue la primera idea para F2 y es la que el exactly-once prohíbe:
    liberar la reserva ante una respuesta "no invocada" es abrir esa puerta.
    """
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    aprobador = AprobadorFalso(al_aprobar_modal=lambda: gui.armar_guion([_hueco_de_repintado()], repetir_ultima=True))
    capacidad = _capacidad(gui, aprobador, reobservacion_timeout_segundos=0.05)
    registro: list[tuple[TipoDePaso, str | None]] = []
    conductor = ConductorDesatendido(
        dataclasses.replace(capacidad, ejecutor=_ContadorDePasos(capacidad.ejecutor, registro)), dormir=_sin_dormir
    )
    with pytest.raises(DesatendidoError):
        await conductor.conducir_hasta_inicio(
            _contexto(gui, tmp_path), LedgerDeAcciones(), proceso_vivo=gui.proceso_vivo
        )
    assert registro.count((TipoDePaso.INVOCAR, "texgen_modal_ignore")) == 1
    assert gui.invocaciones == []


# -- Caso C: el desenlace ambiguo sigue siendo no-retry ----------------------


async def test_f2_un_desenlace_ambiguo_del_modal_no_se_reintenta(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, modal_inicial=True)
    capacidad = _capacidad(gui)
    real = capacidad.ejecutor
    registro: list[tuple[TipoDePaso, str | None]] = []

    class _Ambiguo:
        async def ejecutar(self, pedido: PedidoDePaso) -> ResultadoDePaso:
            registro.append((pedido.tipo, pedido.accion_id))
            if pedido.tipo is TipoDePaso.INVOCAR and pedido.accion_id == "texgen_modal_ignore":
                return ResultadoDePaso(estado=EstadoDePaso.SIN_RESPUESTA, detalle="helper colgado")
            return await real.ejecutar(pedido)

    conductor = ConductorDesatendido(dataclasses.replace(capacidad, ejecutor=_Ambiguo()), dormir=_sin_dormir)
    with pytest.raises(DesatendidoError) as error:
        await conductor.conducir_hasta_inicio(
            _contexto(gui, tmp_path), LedgerDeAcciones(), proceso_vivo=gui.proceso_vivo
        )
    assert error.value.codigo is CodigoDesatendido.UNATTENDED_CONTRACT_VIOLATION
    assert registro.count((TipoDePaso.INVOCAR, "texgen_modal_ignore")) == 1
    assert gui.invocaciones == []


# -- El corte por identidad tiene UN código en todo el conductor -------------


class _IdentidadPerdidaEn:
    """El paso indicado responde IDENTIDAD_NO_COINCIDE; los demás corren de verdad."""

    def __init__(self, real: EjecutorDePasoUIA, accion_id: str) -> None:
        self._real = real
        self._accion_id = accion_id

    async def ejecutar(self, pedido: PedidoDePaso) -> ResultadoDePaso:
        if pedido.tipo is TipoDePaso.INVOCAR and pedido.accion_id == self._accion_id:
            return ResultadoDePaso(
                estado=EstadoDePaso.IDENTIDAD_NO_COINCIDE, detalle="el pid ya no es el ejecutable autorizado"
            )
        return await self._real.ejecutar(pedido)


@pytest.mark.parametrize(
    ("contrato", "accion_id", "boton", "modal_inicial"),
    [
        (CONTRATO_TEXGEN, "texgen_modal_ignore", "Ignore", True),
        (CONTRATO_TEXGEN, "texgen_start", "Start", False),
        (CONTRATO_TEXGEN, "texgen_exit", "Exit TexGen", False),
        (CONTRATO_DYNDOLOD, "dyndolod_advanced", "Advanced >>>", False),
    ],
    ids=["modal", "begin", "terminal", "accion_previa"],
)
async def test_el_corte_por_identidad_tiene_el_mismo_codigo_en_todo_el_conductor(
    tmp_path, contrato, accion_id, boton, modal_inicial
):
    """El código del corte no puede depender de por dónde llegó el paso.

    Siete sitios interpretan un ``ResultadoDePaso``; tres mapeaban
    ``IDENTIDAD_NO_COINCIDE`` a ``UNATTENDED_CONTRACT_VIOLATION`` y cuatro no.
    Un drift de identidad no es "el mapa de controles cambió": es que el proceso
    que se está tocando ya no es el autorizado.
    """
    gui = GuiSimulada(contrato, modal_inicial=modal_inicial)
    capacidad = _capacidad(gui)
    conductor = ConductorDesatendido(
        dataclasses.replace(capacidad, ejecutor=_IdentidadPerdidaEn(capacidad.ejecutor, accion_id)),
        dormir=_sin_dormir,
    )
    ctx = _contexto(gui, tmp_path)
    ledger = LedgerDeAcciones()
    with pytest.raises(DesatendidoError) as error:
        await conductor.conducir_hasta_inicio(ctx, ledger, proceso_vivo=gui.proceso_vivo)
        await conductor.esperar_fin_y_cerrar(ctx, ledger, proceso_vivo=gui.proceso_vivo)
    assert error.value.codigo is CodigoDesatendido.UNATTENDED_CONTRACT_VIOLATION
    assert boton not in gui.invocaciones


# =============================================================================
# F2b (#781): recuperación acotada de la observación ANTES de escribir Output
# =============================================================================
#
# El paso ``ESCRIBIR_OUTPUT`` hacía UNA sola lectura. Si TexGen/DynDOLOD estaban
# repintando, esa lectura devolvía ``CARGANDO``/``SIN_VENTANA`` o moría con
# ``ObservacionUIAError`` y el paso abortaba sin escribir, aunque la pantalla
# contractual volviera un instante después. La reparación es la de F2 —releer
# con presupuesto finito— pero el contrato NO es el mismo: acá el paso MUTA el
# campo del usuario, así que además el plazo tiene que acotar la escritura y
# ``backend.escribir_output`` no puede ejecutarse dos veces por ninguna vía.
#
# Los casos A–O del brief de #781 están enumerados en los nombres para que
# falte uno se note leyendo el archivo.


def _pedido_de_output(gui: GuiSimulada, **campos: object) -> PedidoDePaso:
    return _pedido(gui, TipoDePaso.ESCRIBIR_OUTPUT, valor=OUTPUT_ADMINISTRADO, **campos)


def _una_escritura(gui: GuiSimulada) -> list[tuple[MecanismoDeEscritura, str]]:
    return [(MecanismoDeEscritura.LEGACY_IACCESSIBLE, OUTPUT_ADMINISTRADO)]


# -- Caso A: el hueco se recupera y se escribe UNA sola vez -------------------


def test_f2b_a_un_hueco_de_repintado_no_aborta_la_escritura_del_output():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    gui.armar_guion([_hueco_de_repintado()])
    resultado = _paso(gui, _pedido_de_output(gui, timeout_segundos=0.5))
    assert resultado.estado is EstadoDePaso.OK
    assert resultado.invocado is True
    assert resultado.valor_leido == OUTPUT_ADMINISTRADO
    assert gui.escrituras == _una_escritura(gui)
    assert gui.lecturas == 2, "un hueco cuesta UNA lectura extra, no un bucle"


# -- Caso B: el hueco en forma de excepción ----------------------------------


def test_f2b_b_una_lectura_ilegible_se_reintenta_y_la_escritura_sigue_siendo_una():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    gui.armar_guion([LecturaIlegible(ObservacionUIAError("elemento stale a mitad de repaint"))])
    resultado = _paso(gui, _pedido_de_output(gui, timeout_segundos=0.5))
    assert resultado.estado is EstadoDePaso.OK
    assert resultado.invocado is True
    assert gui.escrituras == _una_escritura(gui)
    assert gui.lecturas == 2


# -- Caso C: el sensor caído no es un repintado ------------------------------


def test_f2b_c_el_sensor_caido_no_se_reintenta_ni_escribe():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    gui.armar_guion([LecturaIlegible(UIANoDisponibleError("sin UIA")), _hueco_de_repintado()])
    resultado = _paso(gui, _pedido_de_output(gui, timeout_segundos=0.5))
    assert resultado.estado is EstadoDePaso.UIA_NO_DISPONIBLE
    assert resultado.invocado is False
    assert gui.lecturas == 1, "UIANoDisponibleError corta en la PRIMERA lectura"
    assert gui.escrituras == []


# -- Caso D: una pantalla decisiva distinta no se relee ----------------------


def test_f2b_d_un_modal_desconocido_no_se_relee_ni_se_escribe():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    gui.armar_guion([_otro_modal()])
    resultado = _paso(gui, _pedido_de_output(gui, timeout_segundos=0.5))
    assert resultado.estado is EstadoDePaso.PRECONDICION_FALLIDA
    assert resultado.motivo is MotivoDePrecondicion.PANTALLA_INCORRECTA
    assert resultado.invocado is False
    assert gui.lecturas == 1
    assert gui.escrituras == []


# -- Caso E: la identidad se revalida en cada lectura ------------------------


def test_f2b_e_la_identidad_se_revalida_en_cada_lectura_antes_de_escribir():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    gui.armar_guion([_hueco_de_repintado()])
    localizador = _LocalizadorQueDriftea(gui, ruta_ajena=r"D:\Otra\TexGenx64.exe", desde_la_llamada=2)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_output(gui, timeout_segundos=0.5),
        fabrica_backend=lambda: gui,
        localizador=localizador,
        reloj=lambda: 0.0,
        dormir=lambda _s: None,
    )
    assert resultado.estado is EstadoDePaso.IDENTIDAD_NO_COINCIDE
    assert resultado.invocado is False
    assert gui.escrituras == []


# -- Casos F y G: control no inequívoco / deshabilitado ----------------------


def test_f2b_f_un_output_duplicado_no_se_relee_ni_se_escribe():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    backend = _BackendFijo(_inst(ventana_principal([output_edit(), output_edit(), boton("Start")])))
    resultado = ejecutar_paso_sincrono(
        _pedido_de_output(gui), fabrica_backend=lambda: backend, localizador=gui, reloj=lambda: 0.0
    )
    assert resultado.estado is EstadoDePaso.PRECONDICION_FALLIDA
    assert resultado.motivo is MotivoDePrecondicion.PANTALLA_INCORRECTA
    assert backend.lecturas == 1, "una pantalla AMBIGUA es decisiva: no se relee"
    assert backend.mutaciones == []


def test_f2b_g_un_output_deshabilitado_no_se_relee_ni_se_escribe():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    backend = _BackendFijo(_inst(ventana_principal([output_edit(habilitado=False), boton("Start")])))
    resultado = ejecutar_paso_sincrono(
        _pedido_de_output(gui), fabrica_backend=lambda: backend, localizador=gui, reloj=lambda: 0.0
    )
    assert resultado.motivo is MotivoDePrecondicion.CONTROL_DESHABILITADO
    assert backend.lecturas == 1
    assert backend.mutaciones == []


# -- Casos H e I: los dos presupuestos son finitos ---------------------------


def test_f2b_h_un_hueco_que_no_cierra_agota_el_plazo_sin_escribir():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    gui.armar_guion([_hueco_de_repintado()], repetir_ultima=True)
    reloj = _RelojManual()
    backend = _BackendQueCobraLaLectura(gui, reloj, costo=0.6)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_output(gui, timeout_segundos=1.0),
        fabrica_backend=lambda: backend,
        localizador=gui,
        reloj=reloj,
        dormir=lambda _s: None,
    )
    assert resultado.estado is EstadoDePaso.PRECONDICION_FALLIDA
    assert resultado.motivo is MotivoDePrecondicion.PANTALLA_INCORRECTA
    assert resultado.invocado is False
    assert gui.escrituras == []


@pytest.mark.timeout(30)
def test_f2b_i_el_presupuesto_de_lecturas_es_finito_aunque_el_reloj_no_avance():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    gui.armar_guion([_hueco_de_repintado()], repetir_ultima=True)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_output(gui, timeout_segundos=1.0),
        fabrica_backend=lambda: gui,
        localizador=gui,
        reloj=lambda: 0.0,
        dormir=lambda _s: None,
    )
    assert resultado.estado is EstadoDePaso.PRECONDICION_FALLIDA
    assert 1 < gui.lecturas <= MAXIMO_DE_LECTURAS_POR_PASO
    assert gui.escrituras == []


# -- Casos J y K: el borde exacto del deadline -------------------------------


def test_f2b_j_en_el_instante_exacto_de_vencimiento_no_escribe():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    reloj = _RelojManual()
    backend = _BackendQueCobraLaLectura(gui, reloj, costo=1.0)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_output(gui, timeout_segundos=1.0),
        fabrica_backend=lambda: backend,
        localizador=gui,
        reloj=reloj,
        dormir=lambda _s: None,
    )
    assert reloj.t == 1.0, "la lectura dejó el reloj EXACTAMENTE en el límite"
    assert resultado.estado is EstadoDePaso.PLAZO_AGOTADO
    assert resultado.invocado is False
    assert gui.escrituras == [], "en el instante de vencimiento no se escribe"


def test_f2b_k_un_instante_antes_del_vencimiento_todavia_escribe():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    reloj = _RelojManual()
    backend = _BackendQueCobraLaLectura(gui, reloj, costo=0.999)
    resultado = ejecutar_paso_sincrono(
        _pedido_de_output(gui, timeout_segundos=1.0),
        fabrica_backend=lambda: backend,
        localizador=gui,
        reloj=reloj,
        dormir=lambda _s: None,
    )
    assert reloj.t < 1.0
    assert resultado.estado is EstadoDePaso.OK
    assert resultado.invocado is True
    assert gui.escrituras == _una_escritura(gui)


# -- Casos L y M: ni el HRESULT ambiguo ni el readback autorizan reintento ----


def test_f2b_l_un_hresult_fallido_no_produce_una_segunda_escritura():
    gui = GuiSimulada(CONTRATO_TEXGEN, hresult_escritura="COMError -0x7feceaf7")
    resultado = _paso(gui, _pedido_de_output(gui, timeout_segundos=0.5))
    assert resultado.estado is EstadoDePaso.MECANISMO_FALLO
    assert resultado.invocado is True
    assert len(gui.escrituras) == 1, "un HRESULT fallido no autoriza otro mecanismo ni otra escritura"
    assert gui.lecturas == 1, "tampoco se relee para 'ver si quedó'"


def test_f2b_m_un_readback_que_no_persiste_no_reintenta_la_escritura():
    gui = GuiSimulada(CONTRATO_TEXGEN, escritura_no_persiste=True)
    resultado = _paso(gui, _pedido_de_output(gui, timeout_segundos=0.5))
    assert resultado.estado is EstadoDePaso.OK
    assert resultado.invocado is True
    assert resultado.valor_leido == OUTPUT_RANCIO, "la escritura ya ocurrió y el readback lo dice"
    assert len(gui.escrituras) == 1
    assert gui.lecturas == 1


def test_f2b_m_un_readback_ilegible_no_autoriza_una_segunda_escritura():
    """El readback corre con la mutación YA hecha: ilegible no es "no pasó nada".

    Es el hermano del anterior por la puerta de la excepción, y el que ataja el
    reintento del paso completo: si el readback falla y el paso vuelve a
    observar, la segunda vuelta escribe OTRA VEZ el campo del usuario.
    """

    class _Backend(_BackendFijo):
        def leer_output(self, elemento_ui: ElementoUI) -> str | None:
            if self.mutaciones:
                raise ObservacionUIAError("elemento stale justo después de escribir")
            return OUTPUT_RANCIO

    gui = GuiSimulada(CONTRATO_TEXGEN)
    backend = _Backend(_inst(ventana_principal([output_edit(), boton("Start")])))
    resultado = ejecutar_paso_sincrono(
        _pedido_de_output(gui, timeout_segundos=0.5),
        fabrica_backend=lambda: backend,
        localizador=gui,
        reloj=lambda: 0.0,
        dormir=lambda _s: None,
    )
    assert resultado.estado is EstadoDePaso.OK
    assert resultado.invocado is True
    assert resultado.valor_leido is None
    assert backend.mutaciones == [f"escribir:{OUTPUT_ADMINISTRADO}"], "UNA escritura, ni dos ni tres"
    assert backend.lecturas == 1, "tampoco se vuelve a observar la pantalla"


async def test_f2b_m_el_padre_corta_por_readback_sin_segundo_intento(tmp_path):
    gui = GuiSimulada(CONTRATO_TEXGEN, escritura_no_persiste=True)
    with pytest.raises(DesatendidoError) as error:
        await _correr(gui, tmp_path)
    assert error.value.codigo is CodigoDesatendido.OUTPUT_READBACK_MISMATCH
    assert len(gui.escrituras) == 1
    assert gui.invocaciones == []


# -- Caso N: un desenlace desconocido tras una posible escritura no se reintenta


async def test_f2b_n_un_desenlace_ambiguo_de_la_escritura_no_se_reintenta(tmp_path):
    """Si el helper deja de responder, la escritura PUDO haber ocurrido.

    El padre ya no re-emite el pedido (no hay ledger que libere), pero el código
    del corte tiene que decirlo: ``UIA_UNAVAILABLE`` afirmaba "no pude mirar"
    sobre un paso que quizá ya había mutado el campo del usuario.
    """
    gui = GuiSimulada(CONTRATO_TEXGEN)
    capacidad = _capacidad(gui)
    real = capacidad.ejecutor
    pedidos: list[TipoDePaso] = []

    class _Ambiguo:
        async def ejecutar(self, pedido: PedidoDePaso) -> ResultadoDePaso:
            pedidos.append(pedido.tipo)
            if pedido.tipo is TipoDePaso.ESCRIBIR_OUTPUT:
                return ResultadoDePaso(estado=EstadoDePaso.SIN_RESPUESTA, detalle="helper colgado tras escribir")
            return await real.ejecutar(pedido)

    conductor = ConductorDesatendido(dataclasses.replace(capacidad, ejecutor=_Ambiguo()), dormir=_sin_dormir)
    with pytest.raises(DesatendidoError) as error:
        await conductor.conducir_hasta_inicio(
            _contexto(gui, tmp_path), LedgerDeAcciones(), proceso_vivo=gui.proceso_vivo
        )
    assert pedidos.count(TipoDePaso.ESCRIBIR_OUTPUT) == 1, "el pedido mutante se emite UNA vez"
    assert error.value.codigo is CodigoDesatendido.UNATTENDED_CONTRACT_VIOLATION
    assert "no se reintenta" in error.value.detalle
    assert gui.invocaciones == []


# -- El mapa de códigos de la escritura, enumerado (no muestreado) ------------


#: Código con el que el conductor reporta CADA desenlace del paso de escritura.
#: Es un dict literal y no una cadena de ``if`` sueltos: agregar un estado nuevo a
#: ``EstadoDePaso`` rompe ``test_f2b_el_mapa_de_codigos_..._enumera_...`` hasta
#: que se le asigne un código, en vez de caer en el fallback genérico sin que
#: nadie lo note.
CODIGOS_DE_LA_ESCRITURA: dict[EstadoDePaso, CodigoDesatendido] = {
    EstadoDePaso.PROCESO_AUSENTE: CodigoDesatendido.PROCESS_DIED_PRE_BEGIN,
    EstadoDePaso.IDENTIDAD_NO_COINCIDE: CodigoDesatendido.UNATTENDED_CONTRACT_VIOLATION,
    EstadoDePaso.UIA_NO_DISPONIBLE: CodigoDesatendido.UIA_UNAVAILABLE,
    EstadoDePaso.PRECONDICION_FALLIDA: CodigoDesatendido.UIA_CONTROL_MAP_MISMATCH,
    EstadoDePaso.PLAZO_AGOTADO: CodigoDesatendido.UIA_CONTROL_MAP_MISMATCH,
    EstadoDePaso.MECANISMO_FALLO: CodigoDesatendido.OUTPUT_WRITE_UNSUPPORTED,
    EstadoDePaso.SIN_RESPUESTA: CodigoDesatendido.UNATTENDED_CONTRACT_VIOLATION,
}

#: Desenlaces en los que NUNCA se llegó a la primitiva: el corte no puede decir
#: "la escritura pudo haberse ejecutado".
ESTADOS_SIN_MUTACION_POSIBLE = frozenset(
    {
        EstadoDePaso.PROCESO_AUSENTE,
        EstadoDePaso.IDENTIDAD_NO_COINCIDE,
        EstadoDePaso.UIA_NO_DISPONIBLE,
        EstadoDePaso.PRECONDICION_FALLIDA,
        EstadoDePaso.PLAZO_AGOTADO,
    }
)


def test_f2b_el_mapa_de_codigos_de_la_escritura_enumera_todos_los_estados():
    assert set(CODIGOS_DE_LA_ESCRITURA) == set(EstadoDePaso) - {EstadoDePaso.OK}


@pytest.mark.parametrize(
    ("estado", "codigo"),
    sorted(CODIGOS_DE_LA_ESCRITURA.items(), key=lambda par: par[0].value),
    ids=lambda valor: valor.value if isinstance(valor, EstadoDePaso) else str(valor),
)
async def test_f2b_cada_desenlace_de_la_escritura_tiene_su_codigo(tmp_path, estado, codigo):
    """Un estado por caso, y el corte por deadline no se disfraza de ambigüedad.

    ``PLAZO_AGOTADO`` y ``UIA_NO_DISPONIBLE`` son cortes LIMPIOS: el plazo venció
    o el sensor no respondió, pero la primitiva no se alcanzó. Rotularlos como
    ``UNATTENDED_CONTRACT_VIOLATION`` ("la escritura pudo haberse ejecutado")
    sería una afirmación falsa sobre el campo del usuario.
    """
    gui = GuiSimulada(CONTRATO_TEXGEN)
    capacidad = _capacidad(gui)
    real = capacidad.ejecutor

    class _DesenlaceFijo:
        async def ejecutar(self, pedido: PedidoDePaso) -> ResultadoDePaso:
            if pedido.tipo is TipoDePaso.ESCRIBIR_OUTPUT:
                return ResultadoDePaso(
                    estado=estado,
                    detalle=f"{estado.value} simulado",
                    motivo=(
                        MotivoDePrecondicion.PANTALLA_INCORRECTA
                        if estado is EstadoDePaso.PRECONDICION_FALLIDA
                        else None
                    ),
                    invocado=estado is EstadoDePaso.MECANISMO_FALLO,
                    hresult="COMError 0x80004005" if estado is EstadoDePaso.MECANISMO_FALLO else None,
                )
            return await real.ejecutar(pedido)

    conductor = ConductorDesatendido(dataclasses.replace(capacidad, ejecutor=_DesenlaceFijo()), dormir=_sin_dormir)
    with pytest.raises(DesatendidoError) as error:
        await conductor.conducir_hasta_inicio(
            _contexto(gui, tmp_path), LedgerDeAcciones(), proceso_vivo=gui.proceso_vivo
        )
    assert error.value.codigo is codigo
    if estado in ESTADOS_SIN_MUTACION_POSIBLE:
        assert "pudo haberse ejecutado" not in error.value.detalle
    assert gui.invocaciones == []


# -- Caso O: sin hueco no hay lecturas de más --------------------------------


def test_f2b_o_una_observacion_siempre_valida_escribe_una_vez_sin_lecturas_de_mas():
    gui = GuiSimulada(CONTRATO_TEXGEN)
    resultado = _paso(gui, _pedido_de_output(gui, timeout_segundos=0.5))
    assert resultado.estado is EstadoDePaso.OK
    assert gui.lecturas == 1, "el camino feliz no paga ni una lectura extra"
    assert gui.escrituras == _una_escritura(gui)


# -- El hermano: el paso ESCRIBIR_OUTPUT también recibe el presupuesto de F2 --


async def test_f2b_el_padre_le_da_a_la_escritura_el_presupuesto_de_reobservacion(tmp_path):
    """``_converger_output`` pedía el paso con UN intervalo de observación (1 s).

    ``_invocar`` ya recibía ``reobservacion_timeout_segundos`` desde F2 (#773);
    su hermano de escritura quedó con ``observacion_intervalo_segundos``, así
    que aun con la reobservación implementada el presupuesto habría sido un
    solo intervalo: el hueco de repintado no entraba y el fix no servía.
    """
    gui = GuiSimulada(CONTRATO_TEXGEN, output_inicial=OUTPUT_RANCIO)
    capacidad = _capacidad(gui, reobservacion_timeout_segundos=0.75, observacion_intervalo_segundos=0.005)
    real = capacidad.ejecutor
    pedidos: list[PedidoDePaso] = []

    class _Espia:
        async def ejecutar(self, pedido: PedidoDePaso) -> ResultadoDePaso:
            pedidos.append(pedido)
            return await real.ejecutar(pedido)

    conductor = ConductorDesatendido(dataclasses.replace(capacidad, ejecutor=_Espia()), dormir=_sin_dormir)
    await conductor.conducir_hasta_inicio(_contexto(gui, tmp_path), LedgerDeAcciones(), proceso_vivo=gui.proceso_vivo)

    escrituras = [pedido for pedido in pedidos if pedido.tipo is TipoDePaso.ESCRIBIR_OUTPUT]
    assert len(escrituras) == 1
    assert escrituras[0].timeout_segundos == 0.75, "el plazo del paso es el de reobservación, no un intervalo"
    assert escrituras[0].intervalo_segundos == 0.005
    assert gui.escrituras == _una_escritura(gui)


# =============================================================================
# Ancla: ningún paso síncrono de esta suite depende del reloj de pared
# =============================================================================


def test_todo_paso_sincrono_de_la_suite_inyecta_su_reloj():
    """Enumera TODAS las llamadas a ``ejecutar_paso_sincrono`` de este archivo.

    El default del driver es ``time.monotonic``: un test que lo hereda corre con
    plazos de décimas de segundo contra el reloj de pared, y en un runner de CI
    cargado la lectura previa a la primitiva se come el presupuesto y el paso
    corta con ``PLAZO_AGOTADO`` antes de escribir (main en rojo por
    ``test_f2b_m_...``). La propiedad: *un plazo de test sólo es determinista si
    TODA llamada inyecta su reloj*. Una llamada nueva sin ``reloj=`` rompe acá,
    no en un runner lento semanas después.
    """
    import ast
    from pathlib import Path

    arbol = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    llamadas = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "ejecutar_paso_sincrono"
    ]
    assert llamadas, "el censo no encontró llamadas: el ancla quedó ciega"
    sin_reloj = [nodo.lineno for nodo in llamadas if "reloj" not in {kw.arg for kw in nodo.keywords}]
    assert sin_reloj == [], f"llamadas que heredan el reloj de pared (líneas): {sin_reloj}"
