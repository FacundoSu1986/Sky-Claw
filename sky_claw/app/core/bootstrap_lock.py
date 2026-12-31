"""Coordinación interproceso/intraproceso para bootstrap de recursos.

API pública única: :func:`async_bootstrap_lock`. El módulo NO conoce SQLite y NO
depende de ``runtime_vault``. Las funciones con prefijo ``_`` son seams privadas
para pruebas y diagnóstico, no contrato público.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import math
import os
import pathlib
import stat
import sys
import threading
import time
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager

__all__ = ["async_bootstrap_lock", "BootstrapLockError", "BootstrapLockResolutionError"]


class BootstrapLockError(RuntimeError):
    """No se pudo adquirir la exclusión dentro del presupuesto."""


class BootstrapLockResolutionError(BootstrapLockError):
    """No se pudo canónizar el recurso: fail-closed, sin fallback."""


def _directorio_estado() -> pathlib.Path:
    from sky_claw.config import SystemPaths

    return SystemPaths.runtime_state_dir()


#: Errores de ``lstat`` que SÍ expresan ausencia dentro del contrato admitido.
#: ``ENOENT``: el componente no existe. ``ENOTDIR``: un componente previo no es
#: directorio, así que este tampoco puede existir. Ambos son el caso NORMAL del
#: walk de canonización ("todavía no se creó").
_AUSENCIA_LEGITIMA: frozenset[int] = frozenset({errno.ENOENT, errno.ENOTDIR})


def _es_reparse_point(ruta: pathlib.Path) -> bool:
    """Indica si ``ruta`` es un punto de reanálisis (symlink o junction).

    Se consulta con ``os.lstat`` (que NO sigue el enlace) y el atributo
    ``FILE_ATTRIBUTE_REPARSE_POINT`` de Windows.

    R2/F03: sólo la INEXISTENCIA se trata como "no es un reparse point".
    Cualquier otro fallo de ``lstat`` —acceso denegado, I/O, recursos agotados—
    significa "no pude mirar", NO "no existe", y se propaga para que la
    canonización falle CERRADA. Traducirlo a ``False`` emitía una identidad
    VÁLIDA para un destino que nunca se examinó (fail-open).
    """
    try:
        info = os.lstat(str(ruta))
    except OSError as exc:
        if exc.errno in _AUSENCIA_LEGITIMA:
            return False
        raise
    atributos = getattr(info, "st_file_attributes", 0)
    return bool(atributos & stat.FILE_ATTRIBUTE_REPARSE_POINT) or stat.S_ISLNK(info.st_mode)


def _canonizar(destino: pathlib.Path | str) -> pathlib.Path:
    """Canoniza ``destino`` a una ruta real, o falla CERRADO.

    R1-03: un punto de reanálisis cuyo destino no existe NO es un "componente
    que todavía no se creó". Tratarlo como nombre simple producía una identidad
    distinta de la de su destino, que luego CONVERGÍA al crearse el destino: dos
    llamadores podían excluirse por claves diferentes para el mismo recurso
    real. Un enlace pendiente no admite resolución inequívoca ⇒ se rechaza.
    """
    ruta = pathlib.Path(destino)
    try:
        if ruta.exists():
            return ruta.resolve(strict=True)
        actual = ruta
        componentes: list[str] = []
        while not actual.exists():
            # El componente no existe. Si ES un punto de reanálisis, es un
            # enlace pendiente: ambigüedad ⇒ fail-closed, no fallback.
            if _es_reparse_point(actual):
                raise BootstrapLockResolutionError(
                    f"enlace pendiente (destino inexistente) en {actual}: no se puede resolver {destino} de forma estable"
                )
            if actual.parent == actual:
                raise BootstrapLockResolutionError(f"raíz no resoluble: {destino}")
            componentes.insert(0, actual.name)
            actual = actual.parent
        base = actual.resolve(strict=True)
        for parte in componentes:
            base = base / parte
        return base
    except BootstrapLockResolutionError:
        raise
    except OSError as exc:
        raise BootstrapLockResolutionError(
            f"no se pudo canónizar {destino}: errno={exc.errno}, winerror={getattr(exc, 'winerror', None)}"
        ) from exc


def _identidad(destino: pathlib.Path | str) -> tuple[str, str]:
    canonica = _canonizar(destino)
    norma = os.path.normcase(os.path.abspath(str(canonica)))
    return norma, hashlib.sha256(norma.encode("utf-8", errors="replace")).hexdigest()[:16]


def _ruta_lock(destino: pathlib.Path | str, *, identidad: tuple[str, str] | None = None) -> pathlib.Path:
    """Ruta del lockfile para ``destino``.

    ``identidad`` permite reutilizar una identidad YA calculada: sin esto, quien
    necesite la norma y la ruta resuelve el destino DOS veces y ambas
    resoluciones pueden discrepar (defecto de identidad R1-03).
    """
    _, clave = identidad if identidad is not None else _identidad(destino)
    return _directorio_estado() / "bootstrap_locks" / f"{clave}.lock"


_CERROJOS: dict[tuple[str, str], threading.Lock] = {}
_GUARDA_CERROJOS = threading.Lock()
_observador: Callable[[str, dict[str, object]], None] | None = None

#: Fallos de observabilidad absorbidos (``(evento, excepción)``). Rastro
#: diagnóstico: el observador no gobierna el mecanismo, pero su fallo no
#: desaparece sin dejar constancia.
_FALLOS_OBSERVADOR: list[tuple[str, BaseException]] = []


def _notificar(nombre: str, meta: Mapping[str, object]) -> None:
    """Avisa al observador SIN permitir que su fallo gobierne el mecanismo.

    R2/F01: la observabilidad es DIAGNÓSTICO, no control. Un observador que
    lanza (``RuntimeError``, ``BaseException`` de un logger roto, etc.) no puede
    interrumpir la limpieza: si lo hiciera, ``os.close`` y ``cerrojo.release()``
    se saltarían y el cerrojo intraproceso quedaría TOMADO, condenando la
    siguiente adquisición a un timeout.

    Se captura ``BaseException`` —no sólo ``Exception``— a propósito: un
    observador que lance ``KeyboardInterrupt`` o ``SystemExit`` tampoco debe
    dejar el descriptor abierto ni el cerrojo tomado. El fallo del observador se
    contabiliza en :data:`_FALLOS_OBSERVADOR` para que quede rastro sin
    propagarse.
    """
    observador = _observador
    if observador is None:
        return
    try:
        observador(nombre, dict(meta))
    except BaseException as exc:  # noqa: BLE001 - la observabilidad nunca gobierna
        _FALLOS_OBSERVADOR.append((nombre, exc))


def _validar_timeout(timeout: float) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout < 0 or not math.isfinite(timeout):
        raise TypeError("timeout debe ser numérico finito no negativo")
    return float(timeout)


def _es_contencion(exc: OSError, *, operacion: str) -> bool:
    """Indica si ``exc`` significa "el byte está ocupado por otro".

    R1-04: la clasificación depende de la OPERACIÓN que lo produjo, no sólo del
    código de error. Aceptarlo sin mirar el origen convertía un fallo de
    posicionamiento (``os.lseek``) o un permiso denegado fuera del bloqueo en
    "contención", reintentándolo hasta agotar el presupuesto.

    Sólo ``operacion == "locking"`` puede ser contención: es la única operación
    cuyo fallo significa que otro tiene el byte.

    Justificación por backend (Windows, ``msvcrt.locking`` con ``LK_NBLCK``):
      * ``winerror 33`` = ERROR_LOCK_VIOLATION: la violación de bloqueo que
        documenta ``msvcrt.locking``; es la señal canónica de contención.
      * ``winerror 32`` = ERROR_SHARING_VIOLATION: aparece cuando otro proceso
        mantiene el archivo abierto sin compartir; mismo efecto práctico.
      * ``errno 13`` (EACCES): ``msvcrt.locking`` lo produce en algunas
        versiones para el byte ocupado. Se conserva con evidencia de campo, pero
        SÓLO para la operación de bloqueo, nunca para posicionamiento ni apertura.

    En POSIX (``fcntl.flock`` con ``LOCK_NB``) la contención es ``EAGAIN``/
    ``EWOULDBLOCK`` (errno 11); ``EACCES`` también se admite porque algunas
    implementaciones de ``flock`` lo usan en el mismo caso.
    """
    if operacion != "locking":
        return False
    if sys.platform == "win32":
        return getattr(exc, "winerror", None) in (32, 33) or exc.errno == 13
    return exc.errno in (11, 13)


def _error_timeout(
    norma: str,
    limite: float,
    primer_intento: float | None,
    ultima: OSError | None,
) -> BootstrapLockError:
    """Construye el error de timeout con el diagnóstico de la contención."""
    if primer_intento is None or ultima is None:
        return BootstrapLockError(f"timeout de adquisición para {norma} tras {limite}s")
    transcurrido = time.monotonic() - primer_intento
    return BootstrapLockError(
        f"timeout de adquisición para {norma} tras {transcurrido:.3f}s; "
        f"errno={ultima.errno}, winerror={getattr(ultima, 'winerror', None)}"
    )


class _PosicionamientoError(OSError):
    """Marca de origen: ``os.lseek`` falló antes del bloqueo efectivo.

    NUNCA es contención. Hereda de ``OSError`` para que quien capture ``OSError``
    siga funcionando; el bucle de adquisición re-lanza la causa ORIGINAL
    (``__cause__``) sin sustituirla, de modo que el llamador recibe exactamente
    el error del SO, con su ``errno`` y su ``winerror`` intactos.
    """

    def __init__(self, original: OSError) -> None:
        super().__init__(original.errno, original.strerror)
        self.original = original


def _posicionar(fd: int) -> None:
    """Posiciona el descriptor al inicio del archivo (requisito de ``locking``).

    Operación SEPARADA de la de bloqueo a propósito: un fallo de
    posicionamiento (``EBADF`` por descriptor inválido, ``ESPIPE``, ``EINVAL``,
    o incluso ``EACCES`` en un descriptor no posicionable) no expresa contención
    y no debe reintentarse como si lo fuera. El origen queda marcado en el TIPO.
    """
    try:
        os.lseek(fd, 0, os.SEEK_SET)
    except OSError as exc:
        raise _PosicionamientoError(exc) from exc


def _bloquear_efectivo(fd: int) -> None:
    """Operación de bloqueo efectiva. SÓLO su fallo puede ser contención."""
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:  # pragma: no cover - la campaña es Windows
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _desbloquear_efectivo(fd: int) -> None:
    """Operación de liberación efectiva. Nunca se clasifica como contención."""
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:  # pragma: no cover
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


def _bloquear(fd: int) -> None:
    """Toma el byte-lock de forma NO bloqueante (posicionar + bloquear).

    Costura única de la operación completa: las pruebas instrumentan aquí sin
    conocer la descomposición interna. El POSICIONAMIENTO va primero y su fallo
    se propaga tal cual — jamás se confunde con contención.
    """
    _posicionar(fd)
    _bloquear_efectivo(fd)


def _desbloquear(fd: int) -> None:
    """Libera el byte-lock (posicionar + liberar)."""
    _posicionar(fd)
    _desbloquear_efectivo(fd)


@asynccontextmanager
async def async_bootstrap_lock(
    destination: pathlib.Path | str,
    *,
    timeout: float,
) -> AsyncGenerator[dict[str, str], None]:
    """Única interfaz pública: exclusión asíncrona por recurso canónico.

    El ``timeout`` es un presupuesto ÚNICO que gobierna la adquisición
    COMPLETA: resolución de identidad, preparación del directorio, sonda de
    creación, cerrojo intraproceso, apertura y byte-lock. ``timeout=0`` es un
    intento inmediato sin espera: el presupuesto puede impedir ESPERAR y
    REINTENTAR, nunca el primer intento. Si la adquisición concluye fuera del
    presupuesto no se entrega el contexto: se libera y se falla.

    La preparación (resolución, ``mkdir``, sonda) NO se puede interrumpir a
    mitad —son operaciones síncronas del SO sin cancelación admitida—, así que
    su coste se contabiliza y sólo se cobra al decidir si se ENTREGA o se
    ESPERA. Prometer interrumpirlas sería mentir sobre lo que el mecanismo
    puede garantizar.
    """
    limite = _validar_timeout(timeout)
    # R1-01: un único reloj monótono para toda la adquisición. ``deadline`` es
    # absoluto (no un delta) para que cada comprobación sea una comparación.
    # ``presupuesto_vencido()`` es el único predicado de vencimiento.
    inicio = time.monotonic()
    deadline = inicio + limite

    def presupuesto_vencido() -> bool:
        return time.monotonic() > deadline

    # --- Preparación: su coste SÍ se contabiliza --------------------------
    norma, clave = _identidad(destination)
    ruta = _ruta_lock(destination, identidad=(norma, clave))
    directorio = ruta.parent
    directorio.mkdir(parents=True, exist_ok=True)
    meta = {"recurso": norma, "clave": clave, "lockfile": str(ruta)}
    _notificar("intento", meta)
    try:
        fd_creacion = os.open(str(ruta), os.O_RDONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd_creacion)
        _notificar("creacion_autonoma", meta)
    except FileExistsError:
        _notificar("lockfile_existente", meta)

    llave_proceso = (norma, str(directorio.resolve()))
    with _GUARDA_CERROJOS:
        cerrojo = _CERROJOS.setdefault(llave_proceso, threading.Lock())
    if not cerrojo.acquire(blocking=False):
        _notificar("contencion_intraproceso", meta)
        # Esperar SÍ consume presupuesto; el vencimiento se verifica antes y
        # después de cada espera.
        while True:
            if presupuesto_vencido():
                raise BootstrapLockError(f"timeout intraproceso para {norma} tras {limite}s")
            espera = deadline - time.monotonic()
            await asyncio.sleep(min(0.002, max(espera, 0.0005)))
            if presupuesto_vencido():
                raise BootstrapLockError(f"timeout intraproceso para {norma} tras {limite}s")
            if cerrojo.acquire(blocking=False):
                break

    fd: int | None = None
    posee = False
    #: R2/F02: la excepción PRIMARIA **de este contexto**, capturada
    #: EXPLÍCITAMENTE por ``except`` en el punto donde se produce. ``sys.exc_info()``
    #: en el ``finally`` NO sirve como fuente única: si el llamador ya está
    #: atravesando un ``except ValueError``, devuelve esa excepción AMBIENTAL, que
    #: no pertenece a este contexto, y el fallo de limpieza acabaría como nota de
    #: una excepción ajena mientras el contexto retornaba éxito.
    primaria: BaseException | None = None
    try:
        # La existencia del archivo NO implica posesión: siempre se toma el byte-lock.
        fd = os.open(str(ruta), os.O_RDWR)
        #: Primer instante de contención real observada (para el diagnóstico del
        #: timeout): informar el tiempo esperado es más honesto que informar el
        #: presupuesto pedido.
        primer_intento: float | None = None
        ultima: OSError | None = None
        intentos = 0
        while True:
            # R1-01: el presupuesto gobierna REINTENTOS, no el primer intento.
            # Con ``timeout=0`` el primer intento se hace igual: cero significa
            # "un intento sin espera", no "no lo intentes".
            if intentos > 0 and presupuesto_vencido():
                raise _error_timeout(norma, limite, primer_intento, ultima)
            intentos += 1
            # R1-04: ``_bloquear`` = posicionar + bloquear efectivo. El fallo de
            # posicionamiento se distingue DENTRO de ``_bloquear`` (propaga sin
            # clasificarse); sólo el error del bloqueo efectivo puede llegar
            # aquí como contención. ``_es_contencion`` exige ``operacion``
            # explícita para que no pueda aceptarse un error de otro origen.
            try:
                _bloquear(fd)
            except _PosicionamientoError as exc:
                # R1-04: fallo de posicionamiento ⇒ se re-lanza el error ORIGINAL
                # del SO (errno/winerror intactos) al primer intento. No es
                # contención y no consume presupuesto reintentando.
                raise exc.original from exc
            except OSError as exc:
                if not _es_contencion(exc, operacion="locking"):
                    raise
                _notificar("contencion", meta)
                if primer_intento is None:
                    primer_intento = time.monotonic()
                ultima = exc
                if presupuesto_vencido():
                    raise _error_timeout(norma, limite, primer_intento, ultima) from exc
                espera = deadline - time.monotonic()
                await asyncio.sleep(min(0.002, max(espera, 0.0005)))
                # R1-01: se re-verifica el vencimiento ANTES de reintentar.
                if presupuesto_vencido():
                    raise _error_timeout(norma, limite, primer_intento, ultima) from exc
                continue
            # La operación efectiva concluyó. Se entrega el contexto sólo si el
            # TOTAL consumido cupo en el presupuesto. ``timeout=0`` se exceptúa
            # por definición: cero es "un intento inmediato sin espera", y ese
            # intento siempre tiene algún coste > 0; rechazarlo sería convertir
            # cero en "no lo intentes", que el contrato prohíbe.
            transcurrido = time.monotonic() - inicio
            if limite > 0 and transcurrido > limite:
                # Se adquirió FUERA del presupuesto ⇒ no se entrega el contexto:
                # se libera y se falla. La liberación de este camino también
                # obedece a R1-02: si falla, NO puede sustituir al error de
                # presupuesto (que es la causa), sólo añadirse como nota.
                exceso = BootstrapLockError(
                    f"adquisición de {norma} concluida fuera del presupuesto: transcurridos "
                    f"{transcurrido:.3f}s con un timeout de {limite}s"
                )
                try:
                    _desbloquear(fd)
                except OSError as exc_liberacion:
                    _notificar("error_liberacion", {**meta, "errno": exc_liberacion.errno})
                    exceso.add_note(f"error secundario durante la limpieza: {exc_liberacion!r}")
                else:
                    _notificar("liberado", meta)
                raise exceso
            posee = True
            _notificar("adquirido", meta)
            break
        yield meta
    except BaseException as exc:
        # R2/F02: la primaria se captura AQUÍ, en el punto donde nace, y no se
        # relee con ``sys.exc_info()`` dentro del ``finally``. Un ``CancelledError``
        # también pasa por este ``except``: se re-lanza intacto, y el
        # ``finally`` conserva la precedencia (R1 ya lo hacía bien; esto no lo
        # degrada).
        primaria = exc
        raise
    finally:
        # R1-02: precedencia de errores. Se distinguen tres cosas:
        #   1. la excepción PRIMARIA del contexto (cuerpo o cancelación) — manda;
        #   2. errores SECUNDARIOS de limpieza — se registran, no sustituyen;
        #   3. error de limpieza SIN primaria — debe ser observable.
        # Cada etapa corre aunque otra falle: un fallo de OBSERVABILIDAD no puede
        # impedir las etapas restantes (R2/F01: ``_notificar`` ya no propaga).
        secundarios: list[BaseException] = []
        if posee and fd is not None:
            try:
                _desbloquear(fd)
            except OSError as exc:
                secundarios.append(exc)
                _notificar("error_liberacion", {**meta, "errno": exc.errno})
            else:
                _notificar("liberado", meta)
        if fd is not None:
            # No se silencia indiscriminadamente: el fallo deja rastro. Tampoco
            # se reintenta el cierre a ciegas (un fd ya cerrado podría haberse
            # reutilizado y cerraríamos el descriptor de otro).
            try:
                os.close(fd)
            except OSError as exc:
                secundarios.append(exc)
                _notificar("error_cierre", {**meta, "errno": exc.errno})
        cerrojo.release()
        if primaria is not None:
            # La primaria se propaga intacta; los secundarios ya quedaron
            # registrados. Se encadenan como notas de ESA primaria —y de ninguna
            # otra— sin reemplazar la causa real.
            for secundario in secundarios:
                primaria.add_note(f"error secundario durante la limpieza: {secundario!r}")
        elif secundarios:
            # Sin primaria, el fallo de limpieza se propaga: no puede quedar
            # invisible que la exclusión quizá no se liberó.
            raise BootstrapLockError(f"error al liberar la exclusión de {norma}") from secundarios[0]
