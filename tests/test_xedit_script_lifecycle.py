"""Monitor del ciclo de vida de SSEEdit 4.1.5f en modo script de LECTURA (PR-I, PR 2).

Evidencia de caja negra (rig, 14/12/2026; ``G:\\Tests_Agentes\\pr-i-diag-*``):

1. ``-SSE -autoload -autoexit -script:...`` abre SIEMPRE ``TfrmModuleSelect`` ("Module
   Selection", ``TButton`` ``OK``) — también con un ``.esp`` real activo y con o sin plugins
   posicionales. Un ``BM_CLICK`` al ``OK`` filtrado por PID lo cierra en ~0,3 s.
2. ``-autoexit`` no cierra el modo ``SSEScript``: al terminar, el título vuelve a
   ``SSEScript 4.1.5f``, ``Cancel`` queda oculto y el log dice ``You can close this
   application now.``. Durante la CARGA inicial el título TAMBIÉN es ``SSEScript 4.1.5f`` y
   ``Cancel`` todavía no existe: por eso no se cierra por el título solo.

Estos tests cubren las dos capas del módulo: la máquina de estados pura (sin ``ctypes``,
corre en cualquier SO) y el monitor con hilo, con un adaptador falso. El adaptador Win32
real tiene un smoke propio (solo Windows) que NO ejercita SSEEdit: el smoke del rig
(``scripts/qa/grass_pr_i_rig_smoke.py``) es lo único que sostiene afirmaciones sobre el binario.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from collections.abc import Callable, Sequence
from unittest.mock import MagicMock

import pytest

from sky_claw.local.xedit import _script_lifecycle as lc
from sky_claw.local.xedit._script_lifecycle import (
    Accion,
    ControlHijo,
    Instantanea,
    MaquinaDeCicloDeScript,
    MonitorDeScriptXEdit,
    TipoDeAccion,
    VentanaDelProceso,
)

PID = 4242
OTRO_PID = 9999

HWND_MAIN = 0x5078E
HWND_MODAL = 0x2095C
HWND_OK = 0x20964
HWND_CANCEL = 0x20A70
HWND_MEMO = 0x20954
HWND_APP = 0xC06B0

TITULO_BASE = "SSEScript 4.1.5f"
TITULO_APLICANDO = '[Applying script "list_grass_worldspaces"] Processed Records: 84149, Elapsed Time: 00:02'


# ---------------------------------------------------------------------------
# Constructores de instantáneas (forma medida en el rig)
# ---------------------------------------------------------------------------


def _boton(hwnd: int, texto: str, *, visible: bool = True) -> ControlHijo:
    return ControlHijo(hwnd=hwnd, clase="TButton", texto=texto, visible=visible)


def _memo(hwnd: int = HWND_MEMO, *, visible: bool = True, clase: str = "TMemo") -> ControlHijo:
    return ControlHijo(hwnd=hwnd, clase=clase, texto="", visible=visible)


def _main(
    titulo: str = TITULO_BASE,
    *,
    cancel: bool | None = None,
    pid: int = PID,
    hwnd: int = HWND_MAIN,
    memos: Sequence[ControlHijo] | None = None,
) -> VentanaDelProceso:
    hijos: list[ControlHijo] = list(memos) if memos is not None else [_memo()]
    if cancel is not None:
        hijos.append(_boton(HWND_CANCEL, "Cancel", visible=cancel))
    return VentanaDelProceso(hwnd=hwnd, pid=pid, clase="TfrmMain", titulo=titulo, visible=True, hijos=tuple(hijos))


def _modal(
    *, texto_ok: str = "OK", pid: int = PID, hwnd: int = HWND_MODAL, hwnd_ok: int = HWND_OK
) -> VentanaDelProceso:
    return VentanaDelProceso(
        hwnd=hwnd,
        pid=pid,
        clase="TfrmModuleSelect",
        titulo="Module Selection",
        visible=True,
        hijos=(
            _boton(hwnd_ok + 6, "&Load"),
            _boton(hwnd_ok + 4, "&Save"),
            _boton(hwnd_ok + 2, "&Delete"),
            _boton(hwnd_ok, texto_ok),
        ),
    )


def _app(pid: int = PID) -> VentanaDelProceso:
    return VentanaDelProceso(hwnd=HWND_APP, pid=pid, clase="TApplication", titulo="", visible=True)


def _ocultas(pid: int = PID) -> tuple[VentanaDelProceso, ...]:
    """Ventanas ocultas reales del volcado: no cuentan para el fail-closed."""
    return (
        VentanaDelProceso(hwnd=0x1507E6, pid=pid, clase="TPUtilWindow", titulo="", visible=False),
        VentanaDelProceso(
            hwnd=0x2095A, pid=pid, clase="TfrmFileSelect", titulo="Master/Plugin Selection", visible=False
        ),
        VentanaDelProceso(hwnd=0x507CA, pid=pid, clase="GDI+ Hook Window Class", titulo="GDI+ Window", visible=False),
        VentanaDelProceso(hwnd=0x20958, pid=pid, clase="MSCTFIME UI", titulo="MSCTFIME UI", visible=False),
    )


def _inst(t: float, *ventanas: VentanaDelProceso, log: Sequence[str] = ()) -> Instantanea:
    return Instantanea(t=t, ventanas=(*ventanas, _app(), *_ocultas()), lineas_de_log=tuple(log))


def _cierres(acciones: Sequence[Accion]) -> list[Accion]:
    return [a for a in acciones if a.tipo is TipoDeAccion.CLOSE_MAIN]


def _clics(acciones: Sequence[Accion]) -> list[Accion]:
    return [a for a in acciones if a.tipo is TipoDeAccion.CLICK_OK]


def _correr(maquina: MaquinaDeCicloDeScript, instantaneas: Sequence[Instantanea]) -> list[Accion]:
    """Pasa la secuencia completa y registra cada acción como exitosa."""
    todas: list[Accion] = []
    for inst in instantaneas:
        for accion in maquina.decidir(inst):
            maquina.registrar_resultado(accion, True)
            todas.append(accion)
    return todas


# ---------------------------------------------------------------------------
# Capa pura: clic en OK de Module Selection
# ---------------------------------------------------------------------------


def test_click_ok_una_sola_vez_por_hwnd_dentro_del_cooldown() -> None:
    maquina = MaquinaDeCicloDeScript(PID, cooldown_ok_s=2.0)
    acciones = _correr(maquina, [_inst(t, _modal(), _main()) for t in (3.0, 3.25, 3.5, 3.75, 4.0)])

    assert acciones == [Accion(tipo=TipoDeAccion.CLICK_OK, hwnd=HWND_OK, ventana=HWND_MODAL)]


def test_click_ok_compara_el_texto_sin_ampersand() -> None:
    maquina = MaquinaDeCicloDeScript(PID)
    acciones = _correr(maquina, [_inst(3.0, _modal(texto_ok="&OK"), _main())])

    assert _clics(acciones) == [Accion(tipo=TipoDeAccion.CLICK_OK, hwnd=HWND_OK, ventana=HWND_MODAL)]


def test_click_ok_reintenta_tras_cooldown_y_se_detiene_en_el_tope() -> None:
    """Si el modal no cerró (clic llegado antes de que acepte input) se reintenta, acotado."""
    maquina = MaquinaDeCicloDeScript(PID, cooldown_ok_s=2.0, max_clics_ok=3)
    tiempos = [3.0 + 0.25 * i for i in range(60)]  # 15 s con el modal pegado
    acciones = _correr(maquina, [_inst(t, _modal(), _main()) for t in tiempos])

    clics = _clics(acciones)
    assert len(clics) == 3, "tope de reintentos: sin spam aunque el modal no cierre"
    assert "click_ok" in maquina.resumen()


def test_un_modal_nuevo_con_otro_hwnd_recibe_su_propio_clic() -> None:
    maquina = MaquinaDeCicloDeScript(PID)
    primero = _modal()
    segundo = _modal(hwnd=0x30000, hwnd_ok=0x30010)
    acciones = _correr(maquina, [_inst(3.0, primero, _main()), _inst(3.25, _main()), _inst(3.5, segundo, _main())])

    assert [a.ventana for a in _clics(acciones)] == [HWND_MODAL, 0x30000]


def test_modal_sin_boton_ok_no_recibe_clic() -> None:
    maquina = MaquinaDeCicloDeScript(PID)
    sin_ok = VentanaDelProceso(
        hwnd=HWND_MODAL,
        pid=PID,
        clase="TfrmModuleSelect",
        titulo="Module Selection",
        visible=True,
        hijos=(_boton(HWND_OK, "Aceptar"), _boton(HWND_OK + 2, "OK", visible=False)),
    )
    assert _correr(maquina, [_inst(3.0, sin_ok, _main())]) == []


# ---------------------------------------------------------------------------
# Capa pura: filtro por PID
# ---------------------------------------------------------------------------


def test_ignora_ventanas_de_otros_pids() -> None:
    """MO2 u otra instancia de SSEEdit nunca reciben un clic ni un WM_CLOSE."""
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5)
    ajenas = [
        Instantanea(t=t, ventanas=(_modal(pid=OTRO_PID), _main(titulo, pid=OTRO_PID, cancel=cancel)))
        for t, titulo, cancel in [
            (3.0, TITULO_BASE, None),
            (8.0, TITULO_APLICANDO, True),
            (57.0, TITULO_BASE, False),
            (58.0, TITULO_BASE, False),
            (59.0, TITULO_BASE, False),
        ]
    ]
    assert _correr(maquina, ajenas) == []


# ---------------------------------------------------------------------------
# Capa pura: cierre del TfrmMain
# ---------------------------------------------------------------------------


def test_no_cierra_durante_la_carga_inicial_con_el_titulo_base() -> None:
    """Fase 3 del rig: t=5 s el título ya es ``SSEScript 4.1.5f`` y el script ni empezó."""
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5)
    carga = [_inst(3.5 + 0.25 * i, _main(TITULO_BASE)) for i in range(40)]  # 10 s de carga

    assert _cierres(_correr(maquina, carga)) == []


def test_cierra_una_vez_tras_la_transicion_respetando_settle() -> None:
    maquina = MaquinaDeCicloDeScript(PID, settle_s=1.0)
    secuencia = [
        _inst(3.0, _modal(), _main()),
        _inst(5.0, _main(TITULO_BASE)),  # carga
        _inst(8.0, _main(TITULO_APLICANDO, cancel=True)),  # script activo
        _inst(30.0, _main(TITULO_APLICANDO, cancel=True)),
        _inst(56.7, _main(TITULO_BASE, cancel=False)),  # terminó: arranca el settle
        _inst(57.2, _main(TITULO_BASE, cancel=False)),  # 0,5 s < settle
    ]
    acciones = _correr(maquina, secuencia)
    assert _cierres(acciones) == [], "no cierra antes de cumplir settle_s"

    siguiente = maquina.decidir(_inst(57.7, _main(TITULO_BASE, cancel=False)))
    assert _cierres(siguiente) == [Accion(tipo=TipoDeAccion.CLOSE_MAIN, hwnd=HWND_MAIN, ventana=HWND_MAIN)]
    for accion in siguiente:
        maquina.registrar_resultado(accion, True)

    despues = _correr(maquina, [_inst(t, _main(TITULO_BASE, cancel=False)) for t in (58.0, 60.0, 90.0)])
    assert _cierres(despues) == [], "un solo WM_CLOSE por hwnd"


def test_cancel_visible_cuenta_como_script_activo_aunque_el_titulo_no_cambie() -> None:
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5)
    secuencia = [
        _inst(8.0, _main(TITULO_BASE, cancel=True)),
        _inst(50.0, _main(TITULO_BASE, cancel=False)),
        _inst(50.6, _main(TITULO_BASE, cancel=False)),
    ]
    assert len(_cierres(_correr(maquina, secuencia))) == 1


def test_el_settle_se_reinicia_si_vuelve_a_verse_actividad() -> None:
    maquina = MaquinaDeCicloDeScript(PID, settle_s=1.0)
    secuencia = [
        _inst(8.0, _main(TITULO_APLICANDO, cancel=True)),
        _inst(20.0, _main(TITULO_BASE, cancel=False)),  # parpadeo de UI
        _inst(20.5, _main(TITULO_APLICANDO, cancel=True)),  # sigue activo: reinicia
        _inst(21.1, _main(TITULO_BASE, cancel=False)),
        _inst(21.6, _main(TITULO_BASE, cancel=False)),  # 0,5 s desde el reinicio
    ]
    assert _cierres(_correr(maquina, secuencia)) == []


def test_cierra_script_instantaneo_por_las_ultimas_lineas_del_log() -> None:
    """El monitor nunca vio ``Applying script``: lo salva la marca final del log."""
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5)
    log_final = (
        "[00:03] Background Loader: finished",
        '[00:00] Done: Applying script "list_grass_worldspaces", Processed Records: 12, Elapsed Time: 00:00',
        "You can close this application now.",
    )
    secuencia = [
        _inst(5.0, _main(TITULO_BASE), log=("[00:00] Background Loader: starting...",)),
        _inst(6.0, _main(TITULO_BASE, cancel=False), log=log_final),
        _inst(6.6, _main(TITULO_BASE, cancel=False), log=log_final),
    ]
    assert len(_cierres(_correr(maquina, secuencia))) == 1


@pytest.mark.parametrize(
    "linea",
    [
        "You can close this application now.",
        '[00:48] Done: Applying script "list_grass_worldspaces", Processed Records: 1178572, Elapsed Time: 00:48',
    ],
)
def test_cada_marca_final_del_log_alcanza_por_si_sola(linea: str) -> None:
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5)
    secuencia = [_inst(t, _main(TITULO_BASE), log=(linea,)) for t in (6.0, 6.6)]
    assert len(_cierres(_correr(maquina, secuencia))) == 1


def test_la_marca_del_log_no_cierra_mientras_el_script_sigue_activo() -> None:
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5)
    log = ("You can close this application now.",)
    secuencia = [_inst(t, _main(TITULO_APLICANDO, cancel=True), log=log) for t in (6.0, 6.6, 7.2)]
    assert _cierres(_correr(maquina, secuencia)) == []


def test_no_cierra_con_module_select_visible() -> None:
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5, max_clics_ok=1)
    log = ("You can close this application now.",)
    secuencia = [_inst(t, _modal(), _main(TITULO_BASE), log=log) for t in (6.0, 6.6, 7.2, 9.0)]
    assert _cierres(_correr(maquina, secuencia)) == []


def test_dos_tfrmmain_visibles_es_ambiguo_y_no_cierra() -> None:
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5)
    otro_main = _main(TITULO_BASE, hwnd=0x60000, cancel=False)
    secuencia = [
        _inst(8.0, _main(TITULO_APLICANDO, cancel=True)),
        _inst(50.0, _main(TITULO_BASE, cancel=False), otro_main),
        _inst(51.0, _main(TITULO_BASE, cancel=False), otro_main),
    ]
    assert _cierres(_correr(maquina, secuencia)) == []


# ---------------------------------------------------------------------------
# Capa pura: fail-closed ante una ventana desconocida
# ---------------------------------------------------------------------------


def _error_pascal(pid: int = PID) -> VentanaDelProceso:
    return VentanaDelProceso(
        hwnd=0x70000,
        pid=pid,
        clase="TMessageForm",
        titulo="Error",
        visible=True,
        hijos=(_boton(0x70010, "OK"),),
    )


def test_fail_closed_ante_modal_desconocido_no_cierra_y_diagnostica() -> None:
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5)
    secuencia = [
        _inst(8.0, _main(TITULO_APLICANDO, cancel=True)),
        _inst(20.0, _main(TITULO_BASE, cancel=False), _error_pascal()),
        _inst(25.0, _main(TITULO_BASE, cancel=False), _error_pascal()),
        _inst(30.0, _main(TITULO_BASE, cancel=False), _error_pascal()),
    ]
    acciones = _correr(maquina, secuencia)

    assert acciones == [], "ni clic (aunque el diálogo tenga OK) ni WM_CLOSE"
    resumen = maquina.resumen()
    assert "TMessageForm" in resumen
    assert "'Error'" in resumen


def test_fail_closed_tampoco_clickea_module_select_con_un_desconocido_al_lado() -> None:
    maquina = MaquinaDeCicloDeScript(PID)
    acciones = _correr(maquina, [_inst(3.0, _modal(), _main(), _error_pascal())])
    assert acciones == []


def test_fail_closed_no_es_pegajoso_si_el_desconocido_desaparece() -> None:
    """Un diálogo transitorio solo pausa: el settle arranca de nuevo cuando se va."""
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5)
    secuencia = [
        _inst(8.0, _main(TITULO_APLICANDO, cancel=True)),
        _inst(20.0, _main(TITULO_BASE, cancel=False), _error_pascal()),
        _inst(21.0, _main(TITULO_BASE, cancel=False)),
        _inst(21.6, _main(TITULO_BASE, cancel=False)),
    ]
    assert len(_cierres(_correr(maquina, secuencia))) == 1


def test_una_ventana_desconocida_de_otro_pid_no_bloquea() -> None:
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5)
    secuencia = [
        _inst(8.0, _main(TITULO_APLICANDO, cancel=True)),
        _inst(50.0, _main(TITULO_BASE, cancel=False), _error_pascal(pid=OTRO_PID)),
        _inst(50.6, _main(TITULO_BASE, cancel=False), _error_pascal(pid=OTRO_PID)),
    ]
    assert len(_cierres(_correr(maquina, secuencia))) == 1


def test_las_ventanas_ocultas_desconocidas_no_bloquean() -> None:
    """``TfrmFileSelect`` oculto, ``TPUtilWindow``, IME: presentes en TODO volcado real."""
    maquina = MaquinaDeCicloDeScript(PID)
    acciones = _correr(maquina, [_inst(3.0, _modal(), _main())])
    assert len(_clics(acciones)) == 1


# ---------------------------------------------------------------------------
# Capa pura: qué memo se lee y el resumen
# ---------------------------------------------------------------------------


def test_memo_a_leer_solo_con_el_main_en_reposo() -> None:
    maquina = MaquinaDeCicloDeScript(PID)
    en_reposo = (_main(TITULO_BASE), _app(), *_ocultas())
    activo = (_main(TITULO_APLICANDO, cancel=True), _app())
    con_modal = (_modal(), _main(TITULO_BASE), _app())
    con_desconocido = (_main(TITULO_BASE), _error_pascal(), _app())

    assert maquina.memo_a_leer(en_reposo) == HWND_MEMO
    assert maquina.memo_a_leer(activo) is None, "durante el script la UI está ocupada: no se le habla"
    assert maquina.memo_a_leer(con_modal) is None
    assert maquina.memo_a_leer(con_desconocido) is None


def test_memo_a_leer_exige_un_unico_memo_visible_compatible() -> None:
    maquina = MaquinaDeCicloDeScript(PID)
    dos_memos = (_main(TITULO_BASE, memos=[_memo(), _memo(0x30000)]),)
    oculto = (_main(TITULO_BASE, memos=[_memo(visible=False)]),)
    rich = (_main(TITULO_BASE, memos=[_memo(clase="TRichEdit")]),)
    incompatible = (_main(TITULO_BASE, memos=[_memo(clase="TVirtualEditTree")]),)
    con_memo_oculto_de_informacion = (_main(TITULO_BASE, memos=[_memo(), _memo(0x140948, visible=False)]),)

    assert maquina.memo_a_leer(dos_memos) is None
    assert maquina.memo_a_leer(oculto) is None
    assert maquina.memo_a_leer(rich) == HWND_MEMO
    assert maquina.memo_a_leer(incompatible) is None
    assert maquina.memo_a_leer(con_memo_oculto_de_informacion) == HWND_MEMO


def test_resumen_acotado_y_sin_contenido_del_log() -> None:
    """El log trae rutas con el usuario de Windows: el resumen nunca lo copia."""
    maquina = MaquinaDeCicloDeScript(PID, settle_s=0.5)
    secreto = r"Using ini: C:\Users\Operador\OneDrive\Documentos\My Games\Skyrim Special Edition\Skyrim.ini"
    largo = "X" * 5000
    ruidosas = tuple(
        VentanaDelProceso(hwnd=0x80000 + i, pid=PID, clase=f"TClaseRara{i}", titulo=largo, visible=True)
        for i in range(30)
    )
    _correr(maquina, [Instantanea(t=10.0, ventanas=(_main(TITULO_BASE), *ruidosas), lineas_de_log=(secreto,))])

    resumen = maquina.resumen()
    assert secreto not in resumen
    assert "Operador" not in resumen
    assert len(resumen) <= lc.LARGO_MAXIMO_DEL_RESUMEN


def test_resumen_conserva_la_ultima_instantanea_con_ventanas() -> None:
    """Tras el kill por timeout el PID ya no tiene ventanas: se reporta la última que sí tenía."""
    maquina = MaquinaDeCicloDeScript(PID)
    _correr(maquina, [_inst(299.0, _main(TITULO_APLICANDO, cancel=True)), Instantanea(t=300.5, ventanas=())])

    resumen = maquina.resumen()
    assert "TfrmMain" in resumen
    assert "Applying script" in resumen


def test_resumen_sin_instantaneas_lo_dice() -> None:
    assert "sin instantáneas" in MaquinaDeCicloDeScript(PID).resumen()


def test_registrar_resultado_fallido_queda_en_el_resumen() -> None:
    maquina = MaquinaDeCicloDeScript(PID)
    for accion in maquina.decidir(_inst(3.0, _modal(), _main())):
        maquina.registrar_resultado(accion, False)
    assert "click_ok" in maquina.resumen()
    assert "falló" in maquina.resumen()


# ---------------------------------------------------------------------------
# Monitor con hilo (adaptador falso)
# ---------------------------------------------------------------------------


class _AdaptadorGuionado:
    """Devuelve una secuencia de ventanas por llamada; repite la última al agotarse."""

    def __init__(
        self,
        guion: Sequence[tuple[VentanaDelProceso, ...]],
        *,
        lineas: Sequence[str] = (),
        error: type[BaseException] | None = None,
    ) -> None:
        self._guion = list(guion)
        self._lineas = tuple(lineas)
        self._error = error
        self.indice = 0
        self.ejecutadas: list[Accion] = []
        self.lecturas_de_log: list[int] = []
        self.hilos: set[str] = set()
        self._lock = threading.Lock()

    def ventanas(self) -> tuple[VentanaDelProceso, ...]:
        with self._lock:
            self.hilos.add(threading.current_thread().name)
            if self._error is not None:
                raise self._error("fallo sintético del adaptador")
            actual = self._guion[min(self.indice, len(self._guion) - 1)]
            self.indice += 1
            return actual

    def ultimas_lineas(self, hwnd_memo: int, maximo: int) -> tuple[str, ...]:
        with self._lock:
            self.lecturas_de_log.append(hwnd_memo)
        return self._lineas[-maximo:]

    def ejecutar(self, accion: Accion) -> bool:
        with self._lock:
            self.ejecutadas.append(accion)
        return True


def _esperar(condicion: Callable[[], bool], plazo: float = 5.0) -> None:
    limite = time.monotonic() + plazo
    while not condicion():
        if time.monotonic() > limite:
            raise AssertionError("la condición no se cumplió a tiempo")
        time.sleep(0.01)


def _monitor(adaptador: _AdaptadorGuionado) -> MonitorDeScriptXEdit:
    return MonitorDeScriptXEdit(
        intervalo_s=0.01,
        settle_s=0.0,
        plataforma="win32",
        fabrica_de_adaptador=lambda _pid: adaptador,
    )


def test_monitor_es_noop_fuera_de_windows() -> None:
    fabrica = MagicMock()
    monitor = MonitorDeScriptXEdit(plataforma="linux", fabrica_de_adaptador=fabrica)

    monitor.iniciar(PID)
    monitor.detener()

    fabrica.assert_not_called()
    assert monitor.activo is False
    assert "fuera de Windows" in monitor.last_snapshot_summary()


@pytest.mark.parametrize("pid", [0, -1, True, None, "4242", MagicMock()])
def test_monitor_es_noop_con_pid_invalido(pid: object) -> None:
    """Los tests que mockean ``create_subprocess_exec`` entregan un ``pid`` MagicMock."""
    fabrica = MagicMock()
    monitor = MonitorDeScriptXEdit(plataforma="win32", fabrica_de_adaptador=fabrica)

    monitor.iniciar(pid)
    monitor.detener()

    fabrica.assert_not_called()
    assert monitor.activo is False
    assert "PID inválido" in monitor.last_snapshot_summary()


def test_monitor_sin_lanzamiento_lo_dice() -> None:
    monitor = MonitorDeScriptXEdit(plataforma="win32", fabrica_de_adaptador=MagicMock())
    assert "sin proceso lanzado" in monitor.last_snapshot_summary()


def test_monitor_clickea_cierra_y_se_detiene_en_su_propio_hilo_daemon() -> None:
    guion = [
        (_modal(), _main(TITULO_BASE), _app()),
        (_main(TITULO_BASE), _app()),
        (_main(TITULO_APLICANDO, cancel=True), _app()),
        (_main(TITULO_BASE, cancel=False), _app()),
    ]
    adaptador = _AdaptadorGuionado(guion)
    monitor = _monitor(adaptador)

    monitor.iniciar(PID)
    try:
        assert monitor.activo is True
        _esperar(lambda: any(a.tipo is TipoDeAccion.CLOSE_MAIN for a in adaptador.ejecutadas))
    finally:
        monitor.detener()

    assert monitor.activo is False
    assert [a.tipo for a in adaptador.ejecutadas] == [TipoDeAccion.CLICK_OK, TipoDeAccion.CLOSE_MAIN]
    assert threading.current_thread().name not in adaptador.hilos, "el sondeo nunca corre en el hilo del llamador"
    resumen = monitor.last_snapshot_summary()
    assert "click_ok" in resumen and "close_main" in resumen


def test_monitor_lee_el_log_solo_cuando_el_main_esta_en_reposo() -> None:
    guion = [(_main(TITULO_APLICANDO, cancel=True), _app())] * 5 + [(_main(TITULO_BASE, cancel=False), _app())]
    adaptador = _AdaptadorGuionado(guion, lineas=("You can close this application now.",))
    monitor = _monitor(adaptador)

    monitor.iniciar(PID)
    try:
        _esperar(lambda: bool(adaptador.ejecutadas))
    finally:
        monitor.detener()

    assert set(adaptador.lecturas_de_log) == {HWND_MEMO}
    assert len(adaptador.lecturas_de_log) < adaptador.indice, "durante el script activo no se lee el memo"


def test_monitor_iniciar_dos_veces_no_lanza_un_segundo_hilo() -> None:
    adaptador = _AdaptadorGuionado([(_main(TITULO_BASE), _app())])
    fabricados: list[int] = []

    def _fabrica(pid: int) -> _AdaptadorGuionado:
        fabricados.append(pid)
        return adaptador

    monitor = MonitorDeScriptXEdit(intervalo_s=0.01, plataforma="win32", fabrica_de_adaptador=_fabrica)
    monitor.iniciar(PID)
    monitor.iniciar(PID + 1)
    monitor.detener()

    assert fabricados == [PID]


def test_monitor_tolera_errores_del_adaptador_y_los_cuenta() -> None:
    adaptador = _AdaptadorGuionado([()], error=OSError)
    monitor = _monitor(adaptador)

    monitor.iniciar(PID)
    try:
        _esperar(lambda: adaptador.indice == 0 and "errores del adaptador" in monitor.last_snapshot_summary())
        _esperar(lambda: monitor.activo)
    finally:
        monitor.detener()

    assert monitor.activo is False
    assert adaptador.ejecutadas == []


def test_monitor_si_la_fabrica_falla_queda_inactivo_con_motivo() -> None:
    def _fabrica(_pid: int) -> _AdaptadorGuionado:
        raise OSError("user32 no disponible")

    monitor = MonitorDeScriptXEdit(plataforma="win32", fabrica_de_adaptador=_fabrica)
    monitor.iniciar(PID)
    monitor.detener()

    assert monitor.activo is False
    assert "user32 no disponible" in monitor.last_snapshot_summary()


def test_monitor_no_actua_despues_de_detener() -> None:
    adaptador = _AdaptadorGuionado([(_modal(), _main(), _app())])
    monitor = _monitor(adaptador)
    monitor.iniciar(PID)
    monitor.detener()
    ejecutadas = len(adaptador.ejecutadas)

    time.sleep(0.05)
    assert len(adaptador.ejecutadas) == ejecutadas


async def test_monitor_como_contexto_async_se_detiene_tambien_ante_excepcion() -> None:
    adaptador = _AdaptadorGuionado([(_main(TITULO_BASE), _app())])
    monitor = _monitor(adaptador)

    with pytest.raises(RuntimeError, match="boom"):
        async with monitor:
            monitor.iniciar(PID)
            _esperar(lambda: adaptador.indice > 0)
            raise RuntimeError("boom")

    assert monitor.activo is False


async def test_monitor_como_contexto_async_se_detiene_ante_cancelacion() -> None:
    adaptador = _AdaptadorGuionado([(_main(TITULO_BASE), _app())])
    monitor = _monitor(adaptador)

    async def _corrida() -> None:
        async with monitor:
            monitor.iniciar(PID)
            await asyncio.sleep(3600)

    tarea = asyncio.create_task(_corrida())
    await asyncio.sleep(0.05)
    tarea.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarea

    _esperar(lambda: not monitor.activo)


# ---------------------------------------------------------------------------
# Fail-closed: solo se decide sobre una instantánea COMPLETA y POSTERIOR a toda E/S con plazo
# ---------------------------------------------------------------------------
#
# Propiedad: «si el PID muestra una ventana visible desconocida, no se hace nada» solo protege si la
# instantánea con la que se decide vio TODAS las ventanas del PID y es posterior a la lectura del
# log (hasta LINEAS_DE_LOG + 1 mensajes con plazo de TIMEOUT_MENSAJE_MS cada uno). Una instantánea
# truncada por un tope o tomada antes de esa lectura podría autorizar un BM_CLICK o un WM_CLOSE
# con un diálogo de error en pantalla.


class _AdaptadorQueAbreUnErrorAlLeerElLog(_AdaptadorGuionado):
    """Un diálogo de error aparece MIENTRAS se lee el log del ``TfrmMain`` en reposo."""

    def __init__(self) -> None:
        super().__init__([(_main(TITULO_BASE, cancel=False), _app())], lineas=("You can close this application now.",))
        self.error_visible = False

    def ventanas(self) -> tuple[VentanaDelProceso, ...]:
        base = super().ventanas()
        if not self.error_visible:
            return base
        error = VentanaDelProceso(hwnd=0x30001, pid=PID, clase="TMessageForm", titulo="SSEEdit", visible=True)
        return (*base, error)

    def ultimas_lineas(self, hwnd_memo: int, maximo: int) -> tuple[str, ...]:
        lineas = super().ultimas_lineas(hwnd_memo, maximo)
        self.error_visible = True
        return lineas


def test_monitor_decide_con_una_instantanea_posterior_a_la_lectura_del_log() -> None:
    adaptador = _AdaptadorQueAbreUnErrorAlLeerElLog()
    monitor = _monitor(adaptador)

    monitor.iniciar(PID)
    try:
        _esperar(lambda: adaptador.indice >= 6)
    finally:
        monitor.detener()

    assert adaptador.lecturas_de_log, "el escenario exige que el log se haya leído"
    assert adaptador.ejecutadas == [], "con un diálogo desconocido visible al decidir no se postea nada"
    assert "TMessageForm" in monitor.last_snapshot_summary()


def test_monitor_no_actua_con_una_instantanea_incompleta() -> None:
    adaptador = _AdaptadorGuionado([(_main(TITULO_BASE), _app())], error=lc.InstantaneaIncompletaError)
    monitor = _monitor(adaptador)

    monitor.iniciar(PID)
    try:
        _esperar(lambda: "InstantaneaIncompletaError" in monitor.last_snapshot_summary())
    finally:
        monitor.detener()

    assert adaptador.ejecutadas == []
    assert issubclass(lc.InstantaneaIncompletaError, lc._ERRORES_DEL_ADAPTADOR), "el monitor la cuenta y no actúa"


class _User32Falso:
    """``user32`` falso: las enumeraciones recorren hwnds hasta que el callback corta."""

    def __init__(self, top_level: Sequence[int], hijos: Sequence[int]) -> None:
        self._top_level = list(top_level)
        self._hijos = list(hijos)

    @staticmethod
    def _recorrer(hwnds: Sequence[int], callback: Callable[[int, int], bool], lparam: int) -> bool:
        # ``all`` corta en el primer False, igual que la enumeración real cuando el callback corta.
        return all(callback(hwnd, lparam) for hwnd in hwnds)

    def EnumWindows(self, callback: Callable[[int, int], bool], lparam: int) -> bool:  # noqa: N802 (API Win32)
        return self._recorrer(self._top_level, callback, lparam)

    def EnumChildWindows(self, _padre: int, callback: Callable[[int, int], bool], lparam: int) -> bool:  # noqa: N802
        return self._recorrer(self._hijos, callback, lparam)


def _adaptador_sin_win32(
    *,
    top_level: Sequence[int],
    hijos: Sequence[int] = (),
    del_pid: Callable[[int], bool] = lambda _hwnd: True,
    visibles: frozenset[int] = frozenset(),
) -> lc.AdaptadorWin32:
    """``AdaptadorWin32`` real con ``user32`` falso: corre en cualquier SO."""
    adaptador = object.__new__(lc.AdaptadorWin32)
    adaptador._pid = PID
    adaptador._u = lc._User32(dll=_User32Falso(top_level, hijos), wndenumproc=lambda funcion: funcion)
    adaptador._pid_de = lambda hwnd: PID if del_pid(hwnd) else OTRO_PID  # type: ignore[method-assign]
    adaptador._clase = lambda hwnd: "TfrmMain" if hwnd in visibles else "TButton"  # type: ignore[method-assign]
    adaptador._texto = lambda _hwnd: "OK"  # type: ignore[method-assign]
    adaptador._visible = lambda hwnd: hwnd in visibles  # type: ignore[method-assign]
    return adaptador


#: Topes de las enumeraciones que arman una instantánea. Alcanzar cualquiera ⇒ instantánea incompleta.
TOPES_DE_INSTANTANEA = ("_MAX_TOP_LEVEL", "_MAX_HIJOS_POR_VENTANA", "_MAX_VENTANAS_POR_PID")
#: Topes del adaptador que NO arman una instantánea, con el motivo de la exención.
TOPES_EXENTOS = {
    "_MAX_CARACTERES_POR_LINEA": (
        "acota una línea del log: truncarla solo puede ocultar una marca de fin (no se cierra), "
        "nunca autorizar una acción"
    ),
}


@pytest.mark.parametrize("tope", TOPES_DE_INSTANTANEA)
def test_un_tope_de_enumeracion_alcanzado_falla_cerrado(tope: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lc, tope, 3)
    hwnds = [0x10 + i for i in range(5)]
    if tope == "_MAX_TOP_LEVEL":
        # Truncar la enumeración global oculta ventanas aunque ninguna de las vistas sea del PID.
        adaptador = _adaptador_sin_win32(top_level=hwnds, del_pid=lambda _hwnd: False)
    elif tope == "_MAX_VENTANAS_POR_PID":
        adaptador = _adaptador_sin_win32(top_level=hwnds)
    else:
        adaptador = _adaptador_sin_win32(
            top_level=[0x10], hijos=[0x100 + i for i in range(5)], visibles=frozenset({0x10})
        )

    with pytest.raises(lc.InstantaneaIncompletaError):
        adaptador.ventanas()


def test_una_enumeracion_completa_bajo_los_topes_no_cambia() -> None:
    adaptador = _adaptador_sin_win32(top_level=[0x10, 0x11], hijos=[0x100, 0x101], visibles=frozenset({0x10}))

    ventanas = adaptador.ventanas()

    assert [v.hwnd for v in ventanas] == [0x10, 0x11]
    assert [h.hwnd for h in ventanas[0].hijos] == [0x100, 0x101]
    assert ventanas[1].hijos == (), "de una ventana oculta no se enumeran hijos"


def test_todo_tope_del_adaptador_esta_clasificado() -> None:
    """Un tope nuevo en el adaptador rompe el ancla hasta que se decide si arma una instantánea."""
    import ast
    import inspect

    arbol = ast.parse(inspect.getsource(lc.AdaptadorWin32))
    usados = {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name) and n.id.startswith("_MAX_")}
    assert usados == set(TOPES_DE_INSTANTANEA) | set(TOPES_EXENTOS)


# ---------------------------------------------------------------------------
# Adaptador Win32 real (solo Windows; NO ejercita SSEEdit)
# ---------------------------------------------------------------------------

solo_windows = pytest.mark.skipif(sys.platform != "win32", reason="adaptador Win32 real")


@solo_windows
def test_adaptador_win32_enumera_solo_ventanas_del_pid_pedido() -> None:
    adaptador = lc.AdaptadorWin32(os.getpid())
    ventanas = adaptador.ventanas()

    assert isinstance(ventanas, tuple)
    assert all(v.pid == os.getpid() for v in ventanas)


@solo_windows
@pytest.mark.parametrize("tipo", list(TipoDeAccion))
def test_adaptador_win32_no_postea_a_un_hwnd_inexistente(tipo: TipoDeAccion) -> None:
    adaptador = lc.AdaptadorWin32(os.getpid())
    assert adaptador.ejecutar(Accion(tipo=tipo, hwnd=0x7FFFFFF0, ventana=0x7FFFFFF0)) is False


@solo_windows
def test_adaptador_win32_lee_las_ultimas_lineas_de_un_tmemo_real() -> None:
    """Valida el buffer de ``EM_GETLINE`` contra un ``TMemo`` real del propio proceso.

    El ``TMemo`` se registra como SUPERCLASE de ``EDIT`` (lo mismo que hace la VCL de Delphi), así
    que tiene la clase que el adaptador re-valida y el comportamiento real del control. Mismo hilo
    ⇒ sin marshaling entre procesos: eso, contra el ``TMemo`` de SSEEdit, queda para el rig.
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", ctypes.c_void_p),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    user32.GetClassInfoExW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, ctypes.POINTER(_WNDCLASSEXW)]
    user32.GetClassInfoExW.restype = wintypes.BOOL
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL

    modulo = kernel32.GetModuleHandleW(None)
    clase = _WNDCLASSEXW()
    clase.cbSize = ctypes.sizeof(_WNDCLASSEXW)
    if not user32.GetClassInfoExW(None, "EDIT", ctypes.byref(clase)):
        pytest.skip(f"sin clase EDIT (err={ctypes.get_last_error()})")
    clase.cbSize = ctypes.sizeof(_WNDCLASSEXW)
    clase.hInstance = modulo
    clase.lpszClassName = "TMemo"
    if not user32.RegisterClassExW(ctypes.byref(clase)):
        pytest.skip(f"no se pudo registrar la superclase TMemo (err={ctypes.get_last_error()})")
    ws_popup = 0x80000000
    es_multiline = 0x0004
    texto = "\r\n".join(f"linea {i}" for i in range(1, 21)) + "\r\nYou can close this application now.\r\n"
    hwnd = user32.CreateWindowExW(0, "TMemo", texto, ws_popup | es_multiline, 0, 0, 400, 300, None, None, modulo, None)
    try:
        if not hwnd:
            pytest.skip(f"no se pudo crear el TMemo de prueba (err={ctypes.get_last_error()})")
        adaptador = lc.AdaptadorWin32(os.getpid())
        lineas = adaptador.ultimas_lineas(int(hwnd), 3)
        ajeno = lc.AdaptadorWin32(os.getpid() + 1_000_000).ultimas_lineas(int(hwnd), 3)
    finally:
        if hwnd:
            user32.DestroyWindow(hwnd)
        user32.UnregisterClassW("TMemo", modulo)

    assert lineas[-1] == "You can close this application now."
    assert lineas[-2] == "linea 20"
    assert len(lineas) <= 3
    assert ajeno == (), "un memo que no es del PID pedido no se lee"
