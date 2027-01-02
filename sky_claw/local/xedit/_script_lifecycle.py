"""Ciclo de vida de SSEEdit 4.1.5f lanzado headless con ``-script:`` en modo LECTURA (PR-I, PR 2).

Por qué existe
--------------
Medido por caja negra en el rig (14/12/2026, ``G:\\Tests_Agentes\\pr-i-diag-*``):

1. ``-SSE -autoload -autoexit -script:...`` abre SIEMPRE el modal ``TfrmModuleSelect``
   ("Module Selection", ``TButton`` ``OK``), con o sin plugins posicionales y también con un
   ``.esp`` real activo en ``plugins.txt``. Nadie lo cierra en headless: el subproceso queda
   bloqueado hasta el timeout. Un ``BM_CLICK`` al ``OK``, filtrado por PID, lo cierra en ~0,3 s.
2. ``-autoexit`` NO cierra el modo ``SSEScript 4.1.5f``. Al terminar el script el título del
   ``TfrmMain`` vuelve a ``SSEScript 4.1.5f``, el botón ``Cancel`` queda oculto y el log dice
   ``You can close this application now.``. Un ``WM_CLOSE`` al ``TfrmMain`` lo cierra en ~1 s con
   exit 0 y el ``-R:`` completo. Durante la CARGA inicial (antes del script) el título TAMBIÉN es
   ``SSEScript 4.1.5f`` y ``Cancel`` todavía no existe: por eso nunca se cierra solo por el título.

Diseño
------
- **Máquina de estados pura** (:class:`MaquinaDeCicloDeScript`): recibe instantáneas inmutables de
  las ventanas del PID y devuelve acciones. Sin ``ctypes``: se prueba en cualquier SO.
  * ``click_ok``: una vez por hwnd de ``TfrmModuleSelect`` visible con ``TButton`` ``OK``
    (comparado sin ``&``); si el modal no cerró, reintento acotado tras un cooldown.
  * ``close_main``: una sola vez por hwnd de ``TfrmMain``, tras ``settle_s`` estable, y SOLO si
    (a) se vio el script activo (``Applying script`` en el título o ``Cancel`` visible) y después
    el título ya no dice ``Applying script`` y ``Cancel`` está oculto, o (b) las últimas líneas del
    log traen ``You can close this application now.`` o ``Done: Applying script`` (script tan
    corto que el sondeo nunca lo vio activo) con la UI en reposo.
  * Fail-closed: si el PID muestra cualquier ventana VISIBLE que no sea ``TfrmMain``,
    ``TApplication`` o ``TfrmModuleSelect`` (error de Pascal, diálogo de guardado) no se hace NADA;
    se registra su clase y título para el diagnóstico. Solo protege si la instantánea con la que se
    decide es COMPLETA (un tope de enumeración alcanzado es :class:`InstantaneaIncompletaError` y ese
    ciclo no decide) y POSTERIOR a toda E/S con plazo (tras leer el log se toma otra).
- **Adaptador Win32** (:class:`AdaptadorWin32`): solo ``user32`` por ``ctypes`` (instancia propia de
  ``WinDLL``, para no mutar los ``argtypes`` compartidos de ``ctypes.windll``). Enumera con
  ``EnumWindows`` + ``GetWindowThreadProcessId`` filtrando por el PID lanzado; nunca toca una
  ventana de otro PID (MO2). Las acciones van por ``PostMessageW`` (nunca un envío bloqueante) y
  re-validan hwnd, PID, clase, visibilidad y texto en el mismo paso. Del log lee solo las últimas
  líneas con ``EM_GETLINECOUNT`` + ``EM_GETLINE`` por ``SendMessageTimeoutW(SMTO_ABORTIFHUNG)``,
  nunca el texto entero del memo. Sin UI Automation, sin input sintético, sin foco.
- **Monitor** (:class:`MonitorDeScriptXEdit`): hilo ``daemon`` con ``stop_event`` y ``join`` acotado;
  no-op limpio fuera de Windows o con un PID inválido. Se engancha con el hook
  ``on_process_started`` de :func:`sky_claw.local.tools._process.run_capture`.

Qué control tiene el log
------------------------
En los volcados de clases hijas del ``TfrmMain`` en modo script hay UN solo control de mensajes
visible: un ``TMemo`` (el otro ``TMemo`` cuelga de la pestaña oculta "Information"; no hay pestaña
"Messages" ni ``TRichEdit``). ``TMemo`` es el envoltorio VCL del control ``EDIT``, así que atiende
``EM_GETLINE``. Se lee solo si hay exactamente uno visible. Lo que NO está verificado: que el
marshaling de ``EM_GETLINE`` entre procesos funcione contra ese ``TMemo`` real — si no funciona,
la señal (b) simplemente nunca aparece y la (a) sigue cerrando. Lo confirma el smoke del rig.

Alcance
-------
Solo los lanzamientos de LECTURA (``_xedit_grass_handler`` y ``XEditRunner.run_script``). La
escritura (``execute_patch``) queda fuera a propósito y sigue fallando cerrado por timeout. El
censo de ``tests/test_xedit_script_lifecycle_cableado.py`` enumera todo argv con ``-script``.
"""

from __future__ import annotations

import asyncio
import ctypes
import enum
import logging
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Protocol, Self

logger = logging.getLogger(__name__)

# En modo script xEdit puede dejar .refcache en Data o en el overwrite compartido
# de MO2. Incluso al generar un parche, la caché es una escritura ajena al encargo.
# Permitimos leer referencias existentes (https://tes5edit.github.io/whatsnew).
SIN_GUARDAR_REFERENCIAS = "-DontCacheSave"

# ---------------------------------------------------------------------------
# Vocabulario medido en el rig (SSEEdit 4.1.5f)
# ---------------------------------------------------------------------------

CLASE_PRINCIPAL = "TfrmMain"
CLASE_APLICACION = "TApplication"
CLASE_SELECCION_DE_MODULOS = "TfrmModuleSelect"
#: Únicas clases VISIBLES admitidas. Cualquier otra visible del PID congela el monitor.
CLASES_CONOCIDAS: frozenset[str] = frozenset({CLASE_PRINCIPAL, CLASE_APLICACION, CLASE_SELECCION_DE_MODULOS})
CLASE_BOTON = "TButton"
#: Controles de edición compatibles con ``EM_GETLINE`` (envoltorios VCL de EDIT / RichEdit).
CLASES_DE_LOG: frozenset[str] = frozenset({"TMemo", "TRichEdit"})
_CLASES_DE_HIJOS_OBSERVADAS: frozenset[str] = frozenset({CLASE_BOTON, *CLASES_DE_LOG})

_TEXTO_OK = "ok"
_TEXTO_CANCEL = "cancel"
_MARCA_SCRIPT_ACTIVO = "applying script"
#: Marcas de fin en el log de mensajes (ver ``phase4_summary.json``).
MARCAS_DE_FIN_EN_LOG: tuple[str, ...] = ("You can close this application now.", "Done: Applying script")

# ---------------------------------------------------------------------------
# Parámetros (los tiempos del rig: modal ~3 s, script desde ~8 s, fin ~57 s)
# ---------------------------------------------------------------------------

INTERVALO_S = 0.25
SETTLE_S = 0.75
COOLDOWN_OK_S = 2.0
MAX_CLICS_OK = 3
LINEAS_DE_LOG = 8
JOIN_S = 2.0
TIMEOUT_MENSAJE_MS = 200
LARGO_MAXIMO_DEL_RESUMEN = 900

_LARGO_MAXIMO_DE_TITULO = 80
_MAX_DESCONOCIDAS_REGISTRADAS = 5
_MAX_ACCIONES_REGISTRADAS = 12
_MAX_VENTANAS_EN_RESUMEN = 6
_MAX_VENTANAS_POR_PID = 64
_MAX_HIJOS_POR_VENTANA = 512
#: Tope de seguridad de ``EnumWindows``: un escritorio real tiene cientos de top-levels (ocultas incluidas).
_MAX_TOP_LEVEL = 20_000
_MAX_CARACTERES_POR_LINEA = 1024

#: Errores esperables de un adaptador de ventanas. Lo que no sea esto es un bug y se propaga.
_ERRORES_DEL_ADAPTADOR: tuple[type[BaseException], ...] = (OSError, ValueError, TypeError, ctypes.ArgumentError)


class InstantaneaIncompletaError(OSError):
    """Una enumeración de ventanas alcanzó su tope: la instantánea no vio todas las ventanas del PID.

    El fail-closed («ventana visible desconocida ⇒ no se hace nada») solo protege si la instantánea
    es completa: una truncada puede omitir justo el diálogo que tenía que frenar la acción. Es un
    ``OSError`` a propósito: entra en ``_ERRORES_DEL_ADAPTADOR``, así que el monitor la cuenta en el
    resumen y ese ciclo no decide nada.
    """


# ---------------------------------------------------------------------------
# Instantáneas inmutables y acciones
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ControlHijo:
    """Control hijo relevante de una ventana top-level (botones y memos de log)."""

    hwnd: int
    clase: str
    texto: str
    visible: bool


@dataclass(frozen=True, slots=True)
class VentanaDelProceso:
    """Ventana top-level con el PID dueño tal como lo reportó ``GetWindowThreadProcessId``."""

    hwnd: int
    pid: int
    clase: str
    titulo: str
    visible: bool
    hijos: tuple[ControlHijo, ...] = ()


@dataclass(frozen=True, slots=True)
class Instantanea:
    """Lo observado en un instante (``t`` monotónico). ``lineas_de_log``: últimas líneas, si se leyeron."""

    t: float
    ventanas: tuple[VentanaDelProceso, ...]
    lineas_de_log: tuple[str, ...] = ()


class TipoDeAccion(enum.StrEnum):
    CLICK_OK = "click_ok"
    CLOSE_MAIN = "close_main"


@dataclass(frozen=True, slots=True)
class Accion:
    """``hwnd``: destino del mensaje (botón ``OK`` o ``TfrmMain``); ``ventana``: top-level dueña."""

    tipo: TipoDeAccion
    hwnd: int
    ventana: int


def _normalizar(texto: str) -> str:
    return texto.replace("&", "").strip().casefold()


def _titulo_seguro(texto: str) -> str:
    """Título imprimible y acotado para el diagnóstico (nunca contenido del log)."""
    limpio = " ".join("".join(c if c.isprintable() else " " for c in texto).split())
    if len(limpio) > _LARGO_MAXIMO_DE_TITULO:
        return limpio[: _LARGO_MAXIMO_DE_TITULO - 1] + "…"
    return limpio


def _boton_visible(ventana: VentanaDelProceso, texto: str) -> ControlHijo | None:
    for hijo in ventana.hijos:
        if hijo.clase == CLASE_BOTON and hijo.visible and _normalizar(hijo.texto) == texto:
            return hijo
    return None


def _script_activo(principal: VentanaDelProceso) -> bool:
    return _MARCA_SCRIPT_ACTIVO in principal.titulo.casefold() or _boton_visible(principal, _TEXTO_CANCEL) is not None


def _pid_valido(pid: object) -> bool:
    return isinstance(pid, int) and not isinstance(pid, bool) and pid > 0


# ---------------------------------------------------------------------------
# Capa pura
# ---------------------------------------------------------------------------


class MaquinaDeCicloDeScript:
    """Decide clics y cierres a partir de instantáneas. No toca el SO ni conoce ``ctypes``."""

    def __init__(
        self,
        pid: int,
        *,
        settle_s: float = SETTLE_S,
        cooldown_ok_s: float = COOLDOWN_OK_S,
        max_clics_ok: int = MAX_CLICS_OK,
    ) -> None:
        self._pid = pid
        self._settle_s = settle_s
        self._cooldown_ok_s = cooldown_ok_s
        self._max_clics_ok = max_clics_ok
        self._clics_ok: dict[int, list[float]] = {}
        self._cierres: set[int] = set()
        self._vio_script_activo = False
        self._fin_por_log = False
        self._fin_desde: float | None = None
        self._t0: float | None = None
        self._t_ultima: float | None = None
        self._instantaneas = 0
        self._ultima_con_ventanas: Instantanea | None = None
        self._desconocidas: list[str] = []
        self._acciones: list[str] = []
        self._errores_del_adaptador = 0
        self._ultimo_error: str | None = None

    # -- consultas ----------------------------------------------------------

    def _propias_visibles(self, ventanas: Sequence[VentanaDelProceso]) -> list[VentanaDelProceso]:
        return [v for v in ventanas if v.pid == self._pid and v.visible]

    def memo_a_leer(self, ventanas: Sequence[VentanaDelProceso]) -> int | None:
        """hwnd del único memo de log visible, solo con el ``TfrmMain`` en reposo y sin modales.

        Durante el script la UI está ocupada: no se le manda nada. Tampoco con un modal o una
        ventana desconocida en pantalla, ni después de haber pedido el cierre.
        """
        propias = self._propias_visibles(ventanas)
        if any(v.clase not in CLASES_CONOCIDAS or v.clase == CLASE_SELECCION_DE_MODULOS for v in propias):
            return None
        principales = [v for v in propias if v.clase == CLASE_PRINCIPAL]
        if len(principales) != 1:
            return None
        principal = principales[0]
        if principal.hwnd in self._cierres or _script_activo(principal):
            return None
        memos = [h for h in principal.hijos if h.clase in CLASES_DE_LOG and h.visible]
        return memos[0].hwnd if len(memos) == 1 else None

    # -- decisión -----------------------------------------------------------

    def decidir(self, instantanea: Instantanea) -> tuple[Accion, ...]:
        self._instantaneas += 1
        if self._t0 is None:
            self._t0 = instantanea.t
        self._t_ultima = instantanea.t

        del_pid = tuple(v for v in instantanea.ventanas if v.pid == self._pid)
        if del_pid:
            # Sin las líneas del log: el diagnóstico nunca las copia.
            self._ultima_con_ventanas = Instantanea(t=instantanea.t, ventanas=del_pid)
        propias = [v for v in del_pid if v.visible]

        desconocidas = [v for v in propias if v.clase not in CLASES_CONOCIDAS]
        if desconocidas:
            for ventana in desconocidas:
                self._registrar_desconocida(ventana)
            self._fin_desde = None
            return ()

        modales = [v for v in propias if v.clase == CLASE_SELECCION_DE_MODULOS]
        if modales:
            self._fin_desde = None
            acciones = [accion for modal in modales if (accion := self._clic_para(modal, instantanea.t)) is not None]
            return tuple(acciones)

        principales = [v for v in propias if v.clase == CLASE_PRINCIPAL]
        if len(principales) != 1:
            self._fin_desde = None
            return ()
        principal = principales[0]

        if _script_activo(principal):
            self._vio_script_activo = True
            self._fin_desde = None
            return ()
        if any(marca in linea for linea in instantanea.lineas_de_log for marca in MARCAS_DE_FIN_EN_LOG):
            self._fin_por_log = True
        if principal.hwnd in self._cierres:
            return ()
        if not (self._vio_script_activo or self._fin_por_log):
            # Carga inicial: el título base NO prueba que el script terminó.
            self._fin_desde = None
            return ()
        if self._fin_desde is None:
            self._fin_desde = instantanea.t
        if instantanea.t - self._fin_desde < self._settle_s:
            return ()
        self._cierres.add(principal.hwnd)
        return (Accion(tipo=TipoDeAccion.CLOSE_MAIN, hwnd=principal.hwnd, ventana=principal.hwnd),)

    def _clic_para(self, modal: VentanaDelProceso, t: float) -> Accion | None:
        boton = _boton_visible(modal, _TEXTO_OK)
        if boton is None:
            return None
        intentos = self._clics_ok.setdefault(modal.hwnd, [])
        if len(intentos) >= self._max_clics_ok:
            return None
        if intentos and t - intentos[-1] < self._cooldown_ok_s:
            return None
        intentos.append(t)
        return Accion(tipo=TipoDeAccion.CLICK_OK, hwnd=boton.hwnd, ventana=modal.hwnd)

    def _registrar_desconocida(self, ventana: VentanaDelProceso) -> None:
        descripcion = f"{_titulo_seguro(ventana.clase)} '{_titulo_seguro(ventana.titulo)}'"
        if descripcion in self._desconocidas or len(self._desconocidas) >= _MAX_DESCONOCIDAS_REGISTRADAS:
            return
        self._desconocidas.append(descripcion)
        logger.warning(
            "SSEEdit en modo script (pid %d) muestra una ventana no reconocida %s: el monitor no actúa (fail-closed)",
            self._pid,
            descripcion,
        )

    # -- resultados y diagnóstico -----------------------------------------------

    def registrar_resultado(self, accion: Accion, exito: bool) -> None:
        if len(self._acciones) >= _MAX_ACCIONES_REGISTRADAS:
            return
        t_rel = (self._t_ultima or 0.0) - (self._t0 or 0.0)
        self._acciones.append(f"{accion.tipo.value} t={t_rel:.1f}s {'ok' if exito else 'falló'}")

    def registrar_error_del_adaptador(self, exc: BaseException) -> None:
        self._errores_del_adaptador += 1
        self._ultimo_error = type(exc).__name__

    def resumen(self) -> str:
        """Resumen acotado para el mensaje de timeout. Sin líneas del log (traen rutas del usuario)."""
        partes = [f"monitor xEdit (pid {self._pid})"]
        if self._instantaneas == 0:
            partes.append("sin instantáneas")
        else:
            duracion = (self._t_ultima or 0.0) - (self._t0 or 0.0)
            partes.append(f"{self._instantaneas} instantáneas en {duracion:.1f}s")
            if self._ultima_con_ventanas is None:
                partes.append("el PID nunca mostró ventanas")
            else:
                ultima = self._ultima_con_ventanas
                visibles = [v for v in ultima.ventanas if v.visible]
                ocultas = len(ultima.ventanas) - len(visibles)
                descripcion = ", ".join(
                    f"{_titulo_seguro(v.clase)} '{_titulo_seguro(v.titulo)}'"
                    for v in visibles[:_MAX_VENTANAS_EN_RESUMEN]
                )
                if len(visibles) > _MAX_VENTANAS_EN_RESUMEN:
                    descripcion += f", +{len(visibles) - _MAX_VENTANAS_EN_RESUMEN} más"
                t_rel = ultima.t - (self._t0 or 0.0)
                partes.append(
                    f"última con ventanas t={t_rel:.1f}s: [{descripcion or 'ninguna visible'}] (+{ocultas} ocultas)"
                )
            partes.append(f"script activo visto: {'sí' if self._vio_script_activo else 'no'}")
            partes.append(f"fin por log: {'sí' if self._fin_por_log else 'no'}")
            partes.append(f"acciones: {', '.join(self._acciones) or 'ninguna'}")
        if self._desconocidas:
            partes.append(f"ventanas desconocidas (fail-closed): {', '.join(self._desconocidas)}")
        if self._errores_del_adaptador:
            partes.append(f"errores del adaptador: {self._errores_del_adaptador} (último: {self._ultimo_error})")
        texto = "; ".join(partes)
        if len(texto) > LARGO_MAXIMO_DEL_RESUMEN:
            return texto[: LARGO_MAXIMO_DEL_RESUMEN - 1] + "…"
        return texto


# ---------------------------------------------------------------------------
# Adaptador
# ---------------------------------------------------------------------------


class AdaptadorDeVentanas(Protocol):
    def ventanas(self) -> tuple[VentanaDelProceso, ...]: ...

    def ultimas_lineas(self, hwnd_memo: int, maximo: int) -> tuple[str, ...]: ...

    def ejecutar(self, accion: Accion) -> bool: ...


WM_CLOSE = 0x0010
BM_CLICK = 0x00F5
EM_GETLINECOUNT = 0x00BA
EM_GETLINE = 0x00C4
SMTO_ABORTIFHUNG = 0x0002
GA_ROOT = 2


@dataclass(frozen=True, slots=True)
class _User32:
    dll: Any
    wndenumproc: Any


def _cargar_user32() -> _User32:
    """``user32`` en una instancia PROPIA de ``WinDLL``: los ``argtypes`` no se comparten con nadie."""
    if sys.platform != "win32":
        raise OSError("user32 solo existe en Windows")
    from ctypes import wintypes

    dll = ctypes.WinDLL("user32", use_last_error=True)
    wndenumproc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    dll.EnumWindows.argtypes = [wndenumproc, wintypes.LPARAM]
    dll.EnumWindows.restype = wintypes.BOOL
    dll.EnumChildWindows.argtypes = [wintypes.HWND, wndenumproc, wintypes.LPARAM]
    dll.EnumChildWindows.restype = wintypes.BOOL
    dll.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    dll.GetWindowThreadProcessId.restype = wintypes.DWORD
    dll.IsWindow.argtypes = [wintypes.HWND]
    dll.IsWindow.restype = wintypes.BOOL
    dll.IsWindowVisible.argtypes = [wintypes.HWND]
    dll.IsWindowVisible.restype = wintypes.BOOL
    dll.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    dll.GetClassNameW.restype = ctypes.c_int
    dll.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    dll.GetWindowTextW.restype = ctypes.c_int
    dll.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    dll.GetAncestor.restype = wintypes.HWND
    dll.SendMessageTimeoutW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    dll.SendMessageTimeoutW.restype = wintypes.LPARAM
    dll.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    dll.PostMessageW.restype = wintypes.BOOL
    return _User32(dll=dll, wndenumproc=wndenumproc)


class AdaptadorWin32:
    """Observa y actúa SOLO sobre las ventanas del PID lanzado. Solo Windows."""

    def __init__(self, pid: int) -> None:
        if not _pid_valido(pid):
            raise ValueError(f"PID inválido: {pid!r}")
        self._pid = pid
        self._u = _cargar_user32()

    # -- lectura ------------------------------------------------------------

    def _enumerar(self, padre: int | None) -> list[int]:
        encontrados: list[int] = []
        tope = _MAX_TOP_LEVEL if padre is None else _MAX_HIJOS_POR_VENTANA

        def _alcanzar(hwnd: int | None, _lparam: int) -> bool:
            # Mínimo a propósito: una excepción acá la tragaría ctypes.
            if hwnd:
                encontrados.append(int(hwnd))
            return len(encontrados) < tope

        callback = self._u.wndenumproc(_alcanzar)
        if padre is None:
            self._u.dll.EnumWindows(callback, 0)
        else:
            self._u.dll.EnumChildWindows(padre, callback, 0)
        if len(encontrados) >= tope:
            # Llegar al tope (aunque sea justo) no prueba que no haya más: fail-closed.
            alcance = "top-level" if padre is None else f"hijas de 0x{padre:x}"
            raise InstantaneaIncompletaError(f"la enumeración de ventanas {alcance} alcanzó su tope de {tope}")
        return encontrados

    def _pid_de(self, hwnd: int) -> int:
        from ctypes import wintypes

        pid = wintypes.DWORD(0)
        self._u.dll.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def _clase(self, hwnd: int) -> str:
        buffer = ctypes.create_unicode_buffer(256)
        self._u.dll.GetClassNameW(hwnd, buffer, len(buffer))
        return buffer.value

    def _texto(self, hwnd: int) -> str:
        # GetWindowTextW sobre una ventana de OTRO proceso lee el caption sin mandarle mensajes.
        buffer = ctypes.create_unicode_buffer(256)
        self._u.dll.GetWindowTextW(hwnd, buffer, len(buffer))
        return buffer.value

    def _visible(self, hwnd: int) -> bool:
        return bool(self._u.dll.IsWindowVisible(hwnd))

    def _hijos(self, hwnd: int) -> tuple[ControlHijo, ...]:
        hijos: list[ControlHijo] = []
        for hijo in self._enumerar(hwnd):
            clase = self._clase(hijo)
            if clase not in _CLASES_DE_HIJOS_OBSERVADAS:
                continue
            # Del memo NO se lee el texto: sería el log entero.
            texto = self._texto(hijo) if clase == CLASE_BOTON else ""
            hijos.append(ControlHijo(hwnd=hijo, clase=clase, texto=texto, visible=self._visible(hijo)))
        return tuple(hijos)

    def ventanas(self) -> tuple[VentanaDelProceso, ...]:
        """Todas las ventanas top-level del PID, o :class:`InstantaneaIncompletaError` si algún tope se alcanzó."""
        propias = [hwnd for hwnd in self._enumerar(None) if self._pid_de(hwnd) == self._pid]
        if len(propias) > _MAX_VENTANAS_POR_PID:
            raise InstantaneaIncompletaError(f"el PID tiene más de {_MAX_VENTANAS_POR_PID} ventanas top-level")
        resultado: list[VentanaDelProceso] = []
        for hwnd in propias:
            visible = self._visible(hwnd)
            resultado.append(
                VentanaDelProceso(
                    hwnd=hwnd,
                    pid=self._pid,
                    clase=self._clase(hwnd),
                    titulo=self._texto(hwnd),
                    visible=visible,
                    hijos=self._hijos(hwnd) if visible else (),
                )
            )
        return tuple(resultado)

    def _enviar_con_plazo(self, hwnd: int, mensaje: int, wparam: int, lparam: int) -> int | None:
        resultado = ctypes.c_size_t(0)
        ok = self._u.dll.SendMessageTimeoutW(
            hwnd, mensaje, wparam, lparam, SMTO_ABORTIFHUNG, TIMEOUT_MENSAJE_MS, ctypes.byref(resultado)
        )
        return int(resultado.value) if ok else None

    def ultimas_lineas(self, hwnd_memo: int, maximo: int) -> tuple[str, ...]:
        """Últimas ``maximo`` líneas no vacías del memo. Nunca el texto entero."""
        if not self._u.dll.IsWindow(hwnd_memo) or self._pid_de(hwnd_memo) != self._pid:
            return ()
        if self._clase(hwnd_memo) not in CLASES_DE_LOG:
            return ()
        total = self._enviar_con_plazo(hwnd_memo, EM_GETLINECOUNT, 0, 0)
        if not total:
            return ()
        lineas: list[str] = []
        for indice in range(max(0, total - maximo), total):
            buffer = ctypes.create_unicode_buffer(_MAX_CARACTERES_POR_LINEA + 1)
            # EM_GETLINE: el primer WORD del buffer declara su capacidad en caracteres.
            ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ushort))[0] = _MAX_CARACTERES_POR_LINEA
            copiados = self._enviar_con_plazo(hwnd_memo, EM_GETLINE, indice, ctypes.addressof(buffer))
            if copiados is None:
                break  # la UI dejó de responder: no insistir en este ciclo
            linea = ctypes.wstring_at(ctypes.addressof(buffer), min(copiados, _MAX_CARACTERES_POR_LINEA)).strip()
            if linea:
                lineas.append(linea)
        return tuple(lineas[-maximo:])

    # -- acciones (re-validadas en el mismo paso) ---------------------------------

    def _es_del_pid(self, hwnd: int) -> bool:
        return bool(self._u.dll.IsWindow(hwnd)) and self._pid_de(hwnd) == self._pid

    def ejecutar(self, accion: Accion) -> bool:
        hwnd = accion.hwnd
        if not self._es_del_pid(hwnd) or not self._visible(hwnd):
            return False
        if accion.tipo is TipoDeAccion.CLICK_OK:
            raiz = self._u.dll.GetAncestor(hwnd, GA_ROOT)
            if (
                self._clase(hwnd) != CLASE_BOTON
                or _normalizar(self._texto(hwnd)) != _TEXTO_OK
                or not raiz
                or int(raiz) != accion.ventana
                or self._clase(int(raiz)) != CLASE_SELECCION_DE_MODULOS
            ):
                return False
            return bool(self._u.dll.PostMessageW(hwnd, BM_CLICK, 0, 0))
        if self._clase(hwnd) != CLASE_PRINCIPAL or hwnd != accion.ventana:
            return False
        return bool(self._u.dll.PostMessageW(hwnd, WM_CLOSE, 0, 0))


# ---------------------------------------------------------------------------
# Monitor con hilo
# ---------------------------------------------------------------------------


class MonitorDeScriptXEdit:
    """Supervisa un SSEEdit en modo script de lectura desde que ``run_capture`` informa su PID.

    Uso::

        async with _script_lifecycle.MonitorDeScriptXEdit() as monitor:
            await run_capture(argv, timeout=..., on_process_started=monitor.iniciar)

    No-op fuera de Windows o con un PID inválido. El hilo es ``daemon`` y ``__aexit__`` lo
    detiene (``stop_event`` + ``join`` acotado, fuera del event loop) en toda salida.
    """

    def __init__(
        self,
        *,
        intervalo_s: float = INTERVALO_S,
        settle_s: float = SETTLE_S,
        cooldown_ok_s: float = COOLDOWN_OK_S,
        max_clics_ok: int = MAX_CLICS_OK,
        lineas_de_log: int = LINEAS_DE_LOG,
        join_s: float = JOIN_S,
        plataforma: str | None = None,
        fabrica_de_adaptador: Callable[[int], AdaptadorDeVentanas] | None = None,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self._intervalo_s = intervalo_s
        self._settle_s = settle_s
        self._cooldown_ok_s = cooldown_ok_s
        self._max_clics_ok = max_clics_ok
        self._lineas_de_log = lineas_de_log
        self._join_s = join_s
        self._plataforma = plataforma
        self._fabrica: Callable[[int], AdaptadorDeVentanas] = fabrica_de_adaptador or AdaptadorWin32
        self._reloj = reloj
        self._lock = threading.Lock()
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None
        self._maquina: MaquinaDeCicloDeScript | None = None
        self._motivo_inactivo: str | None = None
        self._iniciado = False

    @property
    def activo(self) -> bool:
        hilo = self._hilo
        return hilo is not None and hilo.is_alive()

    def iniciar(self, pid: object) -> None:
        """Hook de ``run_capture``: arranca el hilo para *pid*. Idempotente; nunca lanza por el SO."""
        with self._lock:
            if self._iniciado:
                return
            self._iniciado = True
        plataforma = self._plataforma if self._plataforma is not None else sys.platform
        if plataforma != "win32":
            self._motivo_inactivo = "fuera de Windows"
            return
        if not isinstance(pid, int) or not _pid_valido(pid):
            self._motivo_inactivo = f"PID inválido ({type(pid).__name__})"
            return
        if self._parar.is_set():
            self._motivo_inactivo = "detenido antes de que el proceso arrancara"
            return
        try:
            adaptador = self._fabrica(pid)
        except _ERRORES_DEL_ADAPTADOR as exc:
            self._motivo_inactivo = f"no se pudo inicializar el adaptador de ventanas: {exc}"
            logger.warning("Monitor de SSEEdit en modo script inactivo para pid %d: %s", pid, exc)
            return
        maquina = MaquinaDeCicloDeScript(
            pid, settle_s=self._settle_s, cooldown_ok_s=self._cooldown_ok_s, max_clics_ok=self._max_clics_ok
        )
        hilo = threading.Thread(
            target=self._bucle, args=(adaptador, maquina), name=f"skyclaw-xedit-script-{pid}", daemon=True
        )
        with self._lock:
            self._maquina = maquina
            self._hilo = hilo
        hilo.start()

    def _bucle(self, adaptador: AdaptadorDeVentanas, maquina: MaquinaDeCicloDeScript) -> None:
        while not self._parar.is_set():
            self._ciclo(adaptador, maquina)
            if self._parar.wait(self._intervalo_s):
                return

    def _ciclo(self, adaptador: AdaptadorDeVentanas, maquina: MaquinaDeCicloDeScript) -> None:
        try:
            ventanas = adaptador.ventanas()
            with self._lock:
                memo = maquina.memo_a_leer(ventanas)
            lineas: tuple[str, ...] = ()
            if memo is not None:
                lineas = adaptador.ultimas_lineas(memo, self._lineas_de_log)
                # Leer el log son hasta LINEAS_DE_LOG + 1 mensajes con plazo: una ventana que aparece
                # en ese lapso no está en la instantánea de arriba. Se decide sobre una POSTERIOR, así
                # el fail-closed la ve. Achica la ventana de carrera (entre esta instantánea y el post
                # solo queda la re-validación del destino en ``ejecutar``); no la elimina.
                ventanas = adaptador.ventanas()
        except _ERRORES_DEL_ADAPTADOR as exc:
            with self._lock:
                maquina.registrar_error_del_adaptador(exc)
            logger.debug("Monitor de SSEEdit: fallo leyendo ventanas (%s)", type(exc).__name__)
            return
        with self._lock:
            acciones = maquina.decidir(Instantanea(t=self._reloj(), ventanas=ventanas, lineas_de_log=lineas))
        for accion in acciones:
            if self._parar.is_set():
                return
            try:
                exito = adaptador.ejecutar(accion)
            except _ERRORES_DEL_ADAPTADOR as exc:
                exito = False
                with self._lock:
                    maquina.registrar_error_del_adaptador(exc)
            with self._lock:
                maquina.registrar_resultado(accion, exito)
            logger.info(
                "Monitor de SSEEdit en modo script: %s sobre hwnd 0x%x -> %s",
                accion.tipo.value,
                accion.hwnd,
                "posteado" if exito else "no posteado",
            )

    def detener(self) -> None:
        """Pide el fin del sondeo y espera al hilo, acotado. Idempotente."""
        self._parar.set()
        hilo = self._hilo
        if hilo is not None and hilo is not threading.current_thread():
            hilo.join(self._join_s)
            if hilo.is_alive():
                logger.debug("Monitor de SSEEdit: el hilo no terminó en %.1fs (es daemon)", self._join_s)

    def last_snapshot_summary(self) -> str:
        with self._lock:
            if self._maquina is not None:
                return self._maquina.resumen()
            if self._motivo_inactivo is not None:
                return f"monitor xEdit: no activo ({self._motivo_inactivo})"
            return "monitor xEdit: no activo (sin proceso lanzado)"

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        # Primero la señal (síncrona: sobrevive a una cancelación del await de abajo);
        # el join va a un hilo para no bloquear el event loop.
        self._parar.set()
        await asyncio.to_thread(self.detener)
