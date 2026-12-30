"""Asistente para preparar y abrir una copia de WB315 desde el Panel habitual.

Hay uno por proceso y la pantalla sólo lo consulta. Por eso se puede cerrar el cuadro, recargar la página o abrir otra
pestaña sin perder el trabajo en curso. Construir y activar el parche se aprueba después, en el Panel de la copia.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from sky_claw.aislamiento import perfil_aislado
from sky_claw.app.gui.controllers.ritual_runner import (
    STORE_KEY_RITUAL_FEEDBACK,
    soltar_single_flight_de_rituales,
    tomar_single_flight_de_rituales,
)
from sky_claw.local.mo2 import wb315_apertura as apertura
from sky_claw.local.mo2 import wb315_asistente as dominio
from sky_claw.local.mo2.wb315_carpetas import Carpeta, listar
from sky_claw.local.mo2.wb315_taller import Avance, CanceladoError, PasoError
from sky_claw.local.mo2.wb315_transaction import fenced_io, fenced_task

if TYPE_CHECKING:
    import subprocess

    from sky_claw.app.gui.state.reactive_store import ReactiveStore
    from sky_claw.local.mo2.wb315_inicio import Revision

logger = logging.getLogger(__name__)

T = TypeVar("T")
Paso = Literal["", "revisar", "preparar", "abrir", "completar"]
Tipo = Literal["info", "ok", "error"]

#: Con qué nombre ocupa el turno que comparte con los rituales.
CLAVE = "asistente_wb315"
_AL_EMPEZAR = {
    "": "",
    "revisar": "Revisando la copia y el equipo. Puede tardar unos minutos",
    "preparar": "Preparando la copia",
    "abrir": "Abriendo la copia",
    "completar": "Completando la activación",
}
#: Revisar no cambia nada y completar una activación no admite un corte.
_SE_DETIENEN = ("preparar", "abrir")
_FEEDBACK = {"info": "info", "ok": "positive", "error": "negative"}


@dataclass(frozen=True, slots=True)
class Estado:
    """Todo lo que dibuja la pantalla. Si es igual al anterior no hay nada que cambiar."""

    operacion: Paso
    texto: str
    hecho: int
    total: int
    se_detiene: bool
    deteniendo: bool
    revisado: dominio.Revisado | None
    siguiente: Paso
    aviso: str
    tipo: Tipo


def _resumen(hecho: dominio.Preparacion) -> str:
    partes = ["La copia quedó lista. Ya podés abrir su Panel.", *hecho.avisos]
    if hecho.apartado is not None:
        partes.append(
            f"Lo que había de un intento anterior quedó en {hecho.apartado}. Podés borrarlo cuando la copia abra bien."
        )
    return " ".join(partes)


class Asistente:
    def __init__(
        self,
        store: ReactiveStore,
        *,
        instaladas: Callable[[], dominio.Instaladas],
        ocupado: Callable[[], str | None],
        cerrar: Callable[[], bool],
    ) -> None:
        self._store = store
        self._instaladas = instaladas
        self._ocupado = ocupado
        self._cerrar = cerrar
        self.copia, self.trabajo = dominio.recordado()
        self._avance = Avance()
        self._operacion: Paso = ""
        self._revisado: dominio.Revisado | None = None
        self._reconciliable = False
        self._cerrando = False
        self._aviso = ""
        self._tipo: Tipo = "info"

    # ── Lo que lee la pantalla ────────────────────────────────────────────────

    @property
    def instaladas(self) -> dominio.Instaladas:
        return self._instaladas()

    def _siguiente(self) -> Paso:
        if self._operacion or self._cerrando:
            return ""
        if self._revisado is None or self._revisado.copia is None or not self._revisado.lista:
            return "revisar"
        if self._revisado.copia.situacion != "preparada":
            return "preparar"
        return "completar" if self._reconciliable else "abrir"

    def estado(self) -> Estado:
        en_curso = self._operacion != ""
        avance = self._avance
        return Estado(
            operacion=self._operacion,
            texto=(avance.texto if en_curso else "") or _AL_EMPEZAR[self._operacion],
            hecho=avance.hecho if en_curso else 0,
            total=avance.total if en_curso else 0,
            se_detiene=self._operacion in _SE_DETIENEN,
            deteniendo=en_curso and avance.cancelado,
            revisado=self._revisado,
            siguiente=self._siguiente(),
            aviso=self._aviso,
            tipo=self._tipo,
        )

    # ── Lo que pide la persona ────────────────────────────────────────────────

    async def carpetas(self, ruta: str) -> tuple[Carpeta | None, str]:
        """Lo que hay en una carpeta o el motivo por el que no se puede abrir."""
        try:
            return await asyncio.to_thread(listar, ruta), ""
        except Exception as exc:
            return None, dominio.explicar(exc)

    def editar(self, copia: str, trabajo: str) -> None:
        """Lo revisado vale sólo para las carpetas con las que se revisó."""
        if self._operacion or (copia, trabajo) == (self.copia, self.trabajo):
            return
        if copia != self.copia and trabajo in ("", dominio.sugerir_trabajo(self.copia)):
            trabajo = dominio.sugerir_trabajo(copia)
        self.copia, self.trabajo = copia, trabajo
        self._revisado, self._reconciliable = None, False
        self._decir("")

    def detener(self) -> None:
        if self.estado().se_detiene:
            self._avance.cancelar()

    async def revisar(self, copia: str, trabajo: str) -> None:
        if self._operacion:
            return
        self.editar(copia, trabajo)
        self._decir("")
        await self._mirar()

    async def preparar(self, visto: dominio.Revisado | None, *, autorizado: bool) -> None:
        if (revision := self._admitir("preparar", visto)) is None:
            return
        if not autorizado:
            self._decir("Marcá la casilla que autoriza a instalar el puente en la copia.", "error")
            return

        async def paso(_soltar: Callable[[], None]) -> str:
            return _resumen(await self._en_hilo(dominio.preparar, revision, self.trabajo, self._avance))

        if await self._correr("preparar", paso):
            # También después de una falla, para poder repetir sin otro paso.
            await self._mirar()

    async def abrir(self, visto: dominio.Revisado | None) -> None:
        if (revision := self._admitir("abrir", visto)) is None:
            return

        async def paso(soltar: Callable[[], None]) -> str:
            if motivo := self._ocupado():
                raise PasoError(f"Hay {motivo} en curso. Esperá a que termine para abrir la copia.")
            lanzados: list[subprocess.Popen[bytes]] = []
            cerrado = False
            try:
                await self._en_hilo(
                    lambda: lanzados.append(apertura.abrir_panel(str(revision.raiz), self.trabajo, self._avance))
                )
                self._avance.esperar(0)  # el pedido de detenerlo puede llegar justo al final
                # Sin ``await`` entre soltar y cerrar. El cierre toma el mismo turno y nadie puede adelantarse.
                soltar()
                cerrado = self._cerrar()
            finally:
                if lanzados and not cerrado:
                    await fenced_io(apertura.terminar, lanzados[0])
            if not cerrado:
                raise PasoError("Este Sky-Claw no se pudo cerrar porque empezó otra operación. Volvé a intentar.")
            self._cerrando = True
            return "El Panel de la copia se abre en tu navegador. Esta ventana ya se puede cerrar."

        await self._correr("abrir", paso)

    async def completar(self, visto: dominio.Revisado | None) -> None:
        if (revision := self._admitir("completar", visto)) is None:
            return

        async def paso(_soltar: Callable[[], None]) -> str:
            await self._en_hilo(apertura.completar, str(revision.raiz), self.trabajo, self._avance)
            return "La activación quedó completa. Ya podés abrir la copia."

        await self._correr("completar", paso)

    # ── Cómo corre ────────────────────────────────────────────────────────────

    def _decir(self, texto: str, tipo: Tipo = "info") -> None:
        self._aviso, self._tipo = texto, tipo

    def _admitir(self, paso: Paso, visto: dominio.Revisado | None) -> Revision | None:
        """La persona autoriza lo que tiene delante. Si otra pestaña lo cambió, tiene que volver a verlo."""
        if self._operacion:
            return None
        if visto is None or visto != self._revisado or self._siguiente() != paso:
            self._decir("La copia cambió desde que la viste. Volvé a revisarla.", "error")
            return None
        return visto.copia

    async def _mirar(self) -> None:
        async def paso(_soltar: Callable[[], None]) -> str:
            self._revisado = await self._en_hilo(dominio.revisar, self.copia, self.trabajo, self.instaladas)
            return ""

        await self._correr("revisar", paso, turno=False)

    async def _correr(
        self, operacion: Paso, paso: Callable[[Callable[[], None]], Awaitable[str]], *, turno: bool = True
    ) -> bool:
        """Devuelve ``False`` si no empezó o si la detuvieron. Una falla se explica y también cuenta como terminada."""
        if self._operacion:
            return False
        if turno and not tomar_single_flight_de_rituales(self._store, CLAVE):
            self._decir("Hay otra operación en curso en Sky-Claw. Esperá a que termine y volvé a intentar.", "error")
            return False
        tomado = turno

        def soltar() -> None:
            nonlocal tomado
            if tomado:
                tomado = False
                soltar_single_flight_de_rituales(self._store)

        self._operacion, self._avance, self._reconciliable = operacion, Avance(), False
        if turno:
            self._decir("")
        tipo: Tipo = "ok"
        try:
            mensaje = await paso(soltar)
        except CanceladoError:
            self._revisado = None
            self._decir("Se detuvo. Lo que ya estaba completo se aprovecha la próxima vez.")
            return False
        except asyncio.CancelledError:
            self._revisado = None
            raise
        except Exception as exc:
            logger.warning("El asistente de WB315 no pudo %s (%s)", operacion, type(exc).__name__, exc_info=True)
            self._reconciliable = getattr(exc, "reconciliable", False) is True
            mensaje, tipo = dominio.explicar(exc), "error"
        finally:
            self._operacion = ""
            soltar()
        if mensaje:
            self._decir(mensaje, tipo)
        if turno:
            # Un trabajo largo puede terminar con el cuadro cerrado.
            self._store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": mensaje, "type": _FEEDBACK[tipo]})
        return True

    async def _en_hilo(self, funcion: Callable[..., T], *args: Any) -> T:
        """Si se cierra Sky-Claw, detiene el trabajo y espera a que termine.

        Sólo sigue por su cuenta el Sky-Claw de la copia que completa una activación, porque no admite un corte.
        """
        tarea = asyncio.ensure_future(asyncio.to_thread(funcion, *args))
        try:
            return await asyncio.shield(tarea)
        except asyncio.CancelledError:
            self._avance.cancelar()
            with contextlib.suppress(Exception):
                await fenced_task(tarea)
            raise


def habitual(app_context: Any) -> dominio.Instaladas:
    """Las carpetas que Sky-Claw ya usa, para proponerlas. Puede faltar alguna."""
    mo2 = getattr(app_context, "mo2", None)
    return dominio.Instaladas(
        mo2=getattr(app_context, "mo2_install_dir", None),
        skyrim=getattr(app_context, "skyrim_install_dir", None),
        datos=getattr(mo2, "data_root", None),
        mods=getattr(mo2, "mods_dir", None),
    )


def disponible() -> bool:
    """La copia se liga al ejecutable de Windows. Desde su propio Panel no se prepara otra."""
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False)) and not perfil_aislado()


def obtener(store: ReactiveStore, crear: Callable[[], Asistente]) -> Asistente:
    actual = store.get(CLAVE)
    if not isinstance(actual, Asistente):
        actual = crear()
        store.set(CLAVE, actual)
    return actual
