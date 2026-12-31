"""Carpeta de trabajo del asistente de WB315, su avance y los programas que corre.

Cada intento usa una carpeta nueva. Si se corta, se borra sólo esa. Lo que haya quedado de un corte de luz no
estorba, porque nada se reutiliza sin pasar su comprobación completa.
"""

from __future__ import annotations

import contextlib
import logging
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from sky_claw.app.security.links import rmtree_link_aware
from sky_claw.local.mo2.wb315_candidate_lab import external_dll_search
from sky_claw.local.mo2.wrye_bash_contract import _path
from sky_claw.local.tools._dir_rollback import _fs_op_with_retry_sync
from sky_claw.local.tools._process import assign_kill_on_close_job, close_job
from sky_claw.sin_consola import creationflags_sin_consola

logger = logging.getLogger(__name__)

T = TypeVar("T")

_WINDOWS = sys.platform == "win32"
#: ``CREATE_SUSPENDED``. El programa arranca recién cuando ya está dentro de su Job.
_SUSPENDIDO = 0x00000004
#: La compilación agrega unos 140 caracteres y Windows corta las rutas en 260.
_LARGO_MAXIMO = 80


class CanceladoError(Exception):
    """La persona pidió detener el trabajo."""


class PasoError(ValueError):
    """Motivo escrito para mostrárselo a la persona."""


class Avance:
    """La escribe el hilo del trabajo y la lee la pantalla. Cada aviso es también un punto de cancelación."""

    def __init__(self) -> None:
        self._cancelado = threading.Event()
        self.texto = ""
        self.hecho = 0
        self.total = 0

    @property
    def cancelado(self) -> bool:
        return self._cancelado.is_set()

    def cancelar(self) -> None:
        self._cancelado.set()

    def esperar(self, segundos: float) -> None:
        if self._cancelado.wait(segundos):
            raise CanceladoError

    def __call__(self, texto: str, hecho: int = 0, total: int = 0) -> None:
        self.esperar(0)
        self.texto, self.hecho, self.total = texto, hecho, total


def ruta_escrita(texto: str) -> Path:
    """Admite lo que copia el Explorador de Windows, que pone la ruta entre comillas."""
    limpio = texto.strip().strip('"').strip()
    try:
        return _path(limpio)
    except ValueError as exc:
        raise PasoError(
            "Escribí la ruta completa de una carpeta de esta PC, por ejemplo D:\\WB\\Copia. "
            "No sirven las carpetas de red ni los enlaces."
        ) from exc


@dataclass(frozen=True, slots=True)
class Taller:
    raiz: Path

    @classmethod
    def ubicar(cls, texto: str, *, fuera_de: Path) -> Taller:
        """Comprueba la ubicación sin crear nada."""
        raiz = ruta_escrita(texto)
        if raiz.is_relative_to(fuera_de) or fuera_de.is_relative_to(raiz):
            raise PasoError("La carpeta de trabajo tiene que estar fuera de la copia.")
        if len(str(raiz)) > _LARGO_MAXIMO:
            raise PasoError(f"La ruta de la carpeta de trabajo es muy larga. Usá hasta {_LARGO_MAXIMO} caracteres.")
        return cls(raiz)

    @classmethod
    def abrir(cls, texto: str, *, fuera_de: Path) -> Taller:
        taller = cls.ubicar(texto, fuera_de=fuera_de)
        try:
            taller.raiz.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise PasoError("No se pudo crear la carpeta de trabajo. Elegí otra ubicación.") from exc
        return taller

    def vigente(self, prefijo: str, admitir: Callable[[Path], T]) -> T | None:
        """El primer resultado anterior que pasa su comprobación completa."""
        for carpeta in sorted(self.raiz.glob(f"{prefijo}-*")):
            with contextlib.suppress(OSError, ValueError):
                return admitir(carpeta)
        return None

    @contextlib.contextmanager
    def intento(self, prefijo: str) -> Iterator[Path]:
        carpeta = self.raiz / f"{prefijo}-{uuid.uuid4().hex[:8]}"
        try:
            yield carpeta
        except BaseException:
            try:
                # Los programas que termina el Job tardan un instante en soltar sus archivos.
                _fs_op_with_retry_sync(lambda: rmtree_link_aware(carpeta, limpiar_readonly=True))
            except OSError as exc:
                logger.warning("Quedó un intento de WB315 sin borrar (%s)", type(exc).__name__)
            raise

    def registro(self, nombre: str) -> Path:
        carpeta = self.raiz / "registros"
        carpeta.mkdir(exist_ok=True)
        return carpeta / f"{nombre}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.log"

    def correr(
        self,
        comando: Sequence[str],
        *,
        directorio: Path,
        entorno: Mapping[str, str],
        registro: Path,
        plazo: float,
        latido: Callable[[], None],
    ) -> int:
        """Espera al programa llamando a ``latido``, que marca el ritmo y puede cortar con una excepción.

        En Windows todo el árbol vive en un Job. Cancelar, vencer el plazo o cerrar Sky-Claw lo termina entero.
        """
        proceso: subprocess.Popen[bytes] | None = None
        job: int | None = None
        try:
            with registro.open("xb") as salida, external_dll_search():
                proceso = subprocess.Popen(
                    list(comando),
                    cwd=directorio,
                    env=dict(entorno),
                    stdin=subprocess.DEVNULL,
                    stdout=salida,
                    stderr=subprocess.STDOUT,
                    creationflags=creationflags_sin_consola(_SUSPENDIDO),
                )
            job = assign_kill_on_close_job(proceso.pid, reanudar=True)
            if _WINDOWS and job is None:
                raise PasoError("Windows no permitió iniciar el programa de forma controlada. Volvé a intentar.")
            limite = time.monotonic() + plazo
            while (codigo := proceso.poll()) is None:
                if time.monotonic() > limite:
                    raise PasoError("El programa tardó demasiado y se detuvo.")
                latido()
            return codigo
        finally:
            if proceso is not None:
                if proceso.poll() is None:
                    proceso.kill()
                close_job(job)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proceso.wait(timeout=30)
