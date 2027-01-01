"""Rollback O(1) para un directorio regenerado por completo (move-aside).

Para herramientas que regeneran un directorio entero (DynDOLOD/TexGen Output,
potencialmente varios GB), copiar el árbol antes de cada run es caro y choca con
el límite del snapshot store copy-based. Este context manager preserva el estado
previo renombrando el directorio a un sibling adyacente (mismo padre = misma
unidad = O(1)) y lo restaura si el bloque falla — rollback real byte-a-byte sin
copiar datos.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import pathlib
import stat
import time
from collections.abc import Callable, Coroutine, Iterable
from typing import Any, TypeVar

from sky_claw.app.db.rollback_veto import exception_forbids_rollback
from sky_claw.app.security.links import (
    link_kind_and_identity_or_raise,
    link_kind_and_identity_or_raise_with_retry,
    link_kind_or_raise,
    path_present,
    rmtree_link_aware,
)

logger = logging.getLogger("SkyClaw.DirectoryRollback")


def descartar_si_es_carpeta_vacia(ruta: pathlib.Path) -> bool:
    """Borra *ruta* sólo si es una carpeta PROPIA y VACÍA; devuelve si la borró.

    Es la única forma de descartar un mod de salida que el servicio de la etapa 9
    recreó vacío tras su move-aside (R0 brokered 1): la carpeta no protege nada,
    así que apartarla otra vez —o preservarla como "salida nueva" en la
    recuperación— sólo duplicaría backups. ``os.rmdir`` es la garantía: falla si
    la carpeta tiene cualquier entrada, sin ventana entre "está vacía" y "la
    borro". Un enlace nunca se toca (``rmdir`` sobre un junction lo borraría y el
    vacío sería el del destino, no el propio). Un path ausente o con contenido
    devuelve ``False`` sin mutar nada.
    """
    try:
        if link_kind_or_raise(ruta) is not None:
            return False
    except OSError:
        # Sin poder afirmar que no es un enlace, no se toca (fail-closed): el
        # caller sigue por su camino normal, que vuelve a inspeccionar.
        return False
    try:
        ruta.rmdir()
    except FileNotFoundError:
        return False
    except OSError:
        # ENOTEMPTY / WinError 145 (no vacía) o un no-directorio: no es el caso.
        return False
    return True


#: Reintentos ante fallos transitorios de FS en Windows (WinError 5/32): renombrar
#: o borrar un directorio recién tocado puede fallar por handles del AV/indexer que
#: se liberan en milisegundos. Se reintenta con backoff corto antes de rendirse.
_FS_RETRIES = 5
_FS_BACKOFF_SECONDS = 0.1


async def _borrar_arbol_o_enlace(ruta: pathlib.Path, *, limpiar_readonly: bool = False) -> None:
    """Descarta *ruta*, sea un árbol real o un enlace, sin tocar ningún destino ajeno.

    Delega en :func:`~sky_claw.app.security.links.rmtree_link_aware`, que aplica
    la misma decisión (enlace → borrar sólo el enlace; real → recursar) en la
    raíz Y en cada nivel anidado. El recorrido nació acá y se promovió a
    ``app.security.links`` cuando el censo mostró que otros 8 módulos borraban
    árboles con ``shutil.rmtree`` crudo: era la única copia correcta del paquete
    y estaba privada dentro de un módulo privado.

    Sin retry por entrada a propósito: el recorrido entero corre dentro de UN
    ``_fs_op_with_retry``, así que un ``OSError`` transitorio reintenta todo —
    idempotente, porque lo ya borrado no vuelve a aparecer en el ``scandir``.

    ``limpiar_readonly`` queda apagado por defecto: los artefactos de rollback
    los produce este módulo con un ``rename``, así que heredan los permisos del
    árbol que la herramienta generó. Si alguno viniera de solo-lectura, el
    ``OSError`` tiene que verse en vez de que se muten permisos en silencio.
    El caller que SÍ conoce ese caso lo pide explícito (ver
    ``DirectoryRollback(limpiar_readonly_al_borrar=...)``): una herramienta
    externa de Windows —DynDOLOD/TexGen— deja su salida con
    ``FILE_ATTRIBUTE_READONLY``, y ahí el ``OSError`` no es información sino un
    backup que queda huérfano en el camino de ÉXITO.
    """
    await _fs_op_with_retry(rmtree_link_aware, ruta, limpiar_readonly=limpiar_readonly)


async def _fs_op_with_retry(op: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Ejecuta una op de FS off-loop, reintentando ante ``OSError`` transitorio.

    En Windows, ``rename``/``rmtree`` sobre un directorio recién creado puede
    devolver ``WinError 5``/``32`` porque el AV/indexer aún tiene un handle; suele
    resolverse en milisegundos. Se reintenta ``_FS_RETRIES`` veces con backoff
    lineal; si persiste, propaga el último ``OSError`` (fail-closed en el caller).
    """
    last_exc: OSError | None = None
    for attempt in range(_FS_RETRIES):
        try:
            return await asyncio.to_thread(op, *args, **kwargs)
        except OSError as exc:
            last_exc = exc
            if attempt < _FS_RETRIES - 1:
                await asyncio.sleep(_FS_BACKOFF_SECONDS * (attempt + 1))
    assert last_exc is not None  # el loop siempre corre al menos una vez
    raise last_exc


def _fs_op_with_retry_sync(op: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Twin síncrono de :func:`_fs_op_with_retry` — mismo reintento, sin ``await``.

    Existe por UNA razón: fusionar un chequeo de autoridad con la mutación que
    autoriza. En el hermano async, un ``await`` entre "consulté el veto" y "borré"
    devuelve el control al event loop, y en esa ventana el lease puede perderse —
    el mismo TOCTOU que ``_restaurar_target_vacio_sync`` ya cierra para el restore
    (review CodeRabbit #404). Con esta variante el chequeo y el borrado corren
    enteros dentro del mismo hilo, así que "no hay ventana" es cierto de verdad y
    no sólo "la ventana es chica".

    Sólo se usa desde un hilo que ya está off-loop (``asyncio.to_thread``): acá
    ``time.sleep`` no bloquea el event loop, y por eso el backoff es el mismo.
    """
    last_exc: OSError | None = None
    for attempt in range(_FS_RETRIES):
        try:
            return op(*args, **kwargs)
        except OSError as exc:
            last_exc = exc
            if attempt < _FS_RETRIES - 1:
                time.sleep(_FS_BACKOFF_SECONDS * (attempt + 1))
    assert last_exc is not None  # el loop siempre corre al menos una vez
    raise last_exc


_T = TypeVar("_T")

#: Referencias fuertes a las tasks en vuelo tras una cancelación: el loop solo
#: guarda referencias DÉBILES, así que sin esto el GC podría recolectar la task
#: del rename —o la de su deshacer— antes de que termine (mismo motivo que
#: ``sandbox_run._background_tasks``).
_background_tasks: set[asyncio.Task[Any]] = set()


def _track(task: asyncio.Task[Any]) -> asyncio.Task[Any]:
    """Ancla ``task`` contra GC hasta que termine (ver ``_background_tasks``)."""
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


async def _esperar_hasta_terminal(task: asyncio.Future[Any]) -> bool:
    """Espera ``task`` hasta terminal pese a cancelaciones repetidas del caller.

    Devuelve ``True`` si llegó alguna cancelación mientras esperaba. ``shield``
    evita transferirla a la task de filesystem; el loop evita que el caller siga
    y libere su lock exterior mientras un hilo continúa mutando.
    """
    cancelado = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # Si la task hija se canceló a sí misma, ``result()`` lo propaga al
            # caller. Sólo se registra aparte la cancelación del waiter exterior.
            if not task.cancelled():
                cancelado = True
        except Exception:  # noqa: BLE001 — el caller obtiene la excepción exacta con task.result()
            pass
    return cancelado


async def mutar_hasta_terminal(funcion: Callable[..., Any], /, *args: Any) -> Any:
    """Corre ``funcion(*args)`` en un hilo y retiene al caller hasta que el hilo es terminal.

    Cancelar un ``await asyncio.to_thread(...)`` suelta al caller pero NO detiene
    el hilo. Si ese hilo muta disco cubierto por una lease, el caller podría
    terminar su rollback y soltar la lease mientras la mutación todavía corre, y
    el dueño siguiente vería el disco cambiar bajo sus pies (review Codex P1,
    PR #993: un ``rmdir`` tardío borraba la carpeta vacía que la corrida siguiente
    acababa de recrear). Al cerrar, ``asyncio.run`` cancela directamente todas las
    tareas, incluso una que envuelva ``to_thread`` bajo ``shield``. El Future del
    executor no es una tarea: sólo se completa cuando termina el trabajo.
    Se preserva el contexto de ``to_thread`` y se propaga la cancelación del
    llamador después de drenar el hilo.
    """
    contexto = contextvars.copy_context()
    tarea = asyncio.get_running_loop().run_in_executor(None, contexto.run, funcion, *args)
    cancelado = await _esperar_hasta_terminal(tarea)
    if cancelado:
        if not tarea.cancelled() and (falla := tarea.exception()) is not None:
            logger.error(
                "La mutación en hilo terminó con error mientras el caller estaba cancelado: %s",
                falla,
                exc_info=falla,
            )
        raise asyncio.CancelledError
    return tarea.result()


async def completar_hasta_terminal(corrutina: Coroutine[Any, Any, _T]) -> _T:
    """Corre ``corrutina`` y retiene al caller hasta que termina, aunque lo cancelen.

    Hermana de :func:`mutar_hasta_terminal` para una secuencia de varios pasos: el router corta una tool por
    tiempo CANCELÁNDOLA, y cortarla entre dos escrituras soltaría el candado con el trabajo por la mitad.
    """
    tarea = _track(asyncio.ensure_future(corrutina))
    if await _esperar_hasta_terminal(tarea):
        if not tarea.cancelled() and (falla := tarea.exception()) is not None:
            logger.error("La operación terminó con error mientras el caller estaba cancelado", exc_info=falla)
        raise asyncio.CancelledError
    resultado: _T = tarea.result()
    return resultado


async def _deshacer_rename_cancelado(
    rename_task: asyncio.Task[Any],
    backup: pathlib.Path,
    target: pathlib.Path,
) -> bool:
    """Observa el desenlace REAL de un move-aside cancelado y lo revierte.

    No infiere el estado desde el desenlace de la task: un rename de filesystem
    puede mutar antes de reportar un error. Inspecciona ``target`` y ``backup``
    con semántica link-aware, devuelve el backup si quedó desplazado y retorna
    ``True`` sólo cuando el estado previo queda confirmado en ``target``.
    """
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await asyncio.shield(rename_task)
        # Un ``rename`` puede mutar y aun así terminar en error en ciertos FS. No
        # se infiere el estado desde la excepción: se confirma mirando ambos paths.

    backup_presente = await asyncio.to_thread(path_present, backup)
    target_presente = await asyncio.to_thread(path_present, target)
    if target_presente and not backup_presente:
        # El rename no se realizó, o el estado previo ya volvió a su lugar.
        return True
    if backup_presente and not target_presente:
        try:
            await _fs_op_with_retry(backup.rename, target)
        except OSError:
            logger.critical(
                "Move-aside cancelado: NO se pudo devolver '%s' desde '%s'; "
                "el backup queda desplazado para recuperación manual.",
                target,
                backup,
                exc_info=True,
            )
            return False
        backup_presente = await asyncio.to_thread(path_present, backup)
        target_presente = await asyncio.to_thread(path_present, target)
        if target_presente and not backup_presente:
            logger.warning("Move-aside cancelado: '%s' devuelto a su lugar desde '%s'", target, backup)
            return True

    logger.critical(
        "Move-aside cancelado en estado INCIERTO para '%s' (target_presente=%s, backup_presente=%s). "
        "No se confirma el rollback; revisar '%s' manualmente.",
        target,
        target_presente,
        backup_presente,
        backup,
    )
    return False


def _dispositivo(ruta: pathlib.Path) -> int:
    """``st_dev`` de *ruta* sin seguir enlaces: un rename sólo es atómico dentro del mismo volumen."""
    return ruta.lstat().st_dev


def _admitir_backup_externo(
    backup_dir: pathlib.Path, backup: pathlib.Path, target: pathlib.Path, dispositivo_target: int
) -> None:
    """Preflight del move-aside a ``backup_dir``: falla cerrado ANTES de mover el target.

    Propiedad: *el move-aside externo sólo se intenta si puede ser un rename atómico y no pisa
    nada*. Un ``backup_dir`` enlazado mandaría el árbol previo a otro lugar del que el journal
    registró; uno en otro volumen convierte el rename en copia+borrado (o lo hace fallar a mitad);
    y en POSIX ``rename`` de un directorio sobre uno VACÍO existente lo reemplaza en silencio.

    El volumen de origen es el del propio target (``dispositivo_target``, de su ``lstat`` ya
    verificado como carpeta real), no el de su padre: si el padre fuera un enlace, su ``lstat``
    mediría el volumen del enlace y no el del rename (review #1057).

    Límite declarado: entre este chequeo y el rename queda una ventana TOCTOU; ``backup_dir`` es
    un directorio por corrida que sólo escribe el dueño de la corrida.

    Raises:
        OSError: ``backup_dir`` no es un directorio real, está en otro volumen que el padre del
            target o la ruta del backup ya existe.
    """
    tipo, identidad = link_kind_and_identity_or_raise_with_retry(backup_dir)
    if tipo is not None:
        raise OSError(f"'{backup_dir}' es un enlace ({tipo}): el backup externo exige una carpeta real.")
    if identidad is None or not stat.S_ISDIR(identidad.st_mode):
        raise OSError(f"'{backup_dir}' no existe o no es un directorio: el caller la crea antes del move-aside.")
    if _dispositivo(backup_dir) != dispositivo_target:
        raise OSError(f"'{backup_dir}' está en otro volumen que '{target}': el move-aside no sería un rename atómico.")
    if link_kind_and_identity_or_raise_with_retry(backup)[1] is not None:
        raise OSError(f"'{backup}' ya existe: el move-aside no pisa un backup previo.")


class DirectoryRollback:
    """Move-aside rollback para un directorio regenerado por completo.

    Al entrar renombra ``target_dir`` a ``<name>.rollback-<nonce>`` (si existe).
    Al salir:

    - en **excepción** → borra el parcial nuevo y restaura el backup;
    - en **éxito** → descarta el backup (solo libera espacio).

    El ``nonce`` (``time.time_ns()``) evita colisión con backups previos. Todas
    las operaciones de filesystem se delegan a ``asyncio.to_thread`` (con retry
    ante fallos transitorios de Windows) para no bloquear el event loop. La
    restauración es best-effort con logging: nunca lanza desde ``__aexit__``, así
    no enmascara la excepción original del body.

    Con ``backup_dir`` el backup va a ``backup_dir/<nombre del target>`` en vez de quedar como
    hermano del target: la ruta es determinista (``backup_previsto``) para que un journal la
    registre ANTES del rename, y no deja un ``.rollback-*`` donde otra herramienta lo vería (MO2
    agrega al modlist toda carpeta de ``mods/``). Ver ``_admitir_backup_externo``.
    """

    def __init__(
        self,
        target_dir: pathlib.Path,
        *,
        enabled: bool = True,
        should_rollback: Callable[[], bool] | None = None,
        validate_final_target: Callable[[], bool] | None = None,
        limpiar_readonly_al_borrar: bool = False,
        backup_dir: pathlib.Path | None = None,
    ) -> None:
        self._target = target_dir
        self._backup_dir = backup_dir
        self._enabled = enabled
        #: Veto consultado JUSTO ANTES de restaurar (review Codex #399). Existe
        #: porque el move-aside vive anidado DENTRO de un
        #: ``SnapshotTransactionLock`` y sale ANTES que él: si el heartbeat perdió
        #: el lease durante el run, el lock saltea su propio rollback —"never
        #: clobber a concurrent owner's mutations", ``locks.py``— pero este context
        #: ya restauró, borrando la salida del nuevo dueño y devolviendo un backup
        #: viejo. El caller cablea ``lambda: not lock.lease_lost`` para que las dos
        #: capas apliquen el MISMO criterio.
        self._should_rollback = should_rollback
        self._validate_final_target = validate_final_target
        #: ``True`` cuando el árbol protegido lo generó una herramienta externa de
        #: Windows que puede dejarlo con ``FILE_ATTRIBUTE_READONLY``. Sin esto, la
        #: única operación que borra la generación anterior —el descarte del
        #: backup, que corre en el camino de ÉXITO— falla con ``PermissionError``,
        #: ``__aexit__`` traga el ``OSError`` por diseño y el residuo queda
        #: huérfano donde nadie lo mira. Apagado por defecto: mutar permisos en
        #: silencio no es algo que un caller pueda recibir sin pedirlo.
        self._limpiar_readonly_al_borrar = limpiar_readonly_al_borrar
        self._backup: pathlib.Path | None = None
        #: M-7: outcome exclusivo del ROLLBACK. Empieza True porque el preflight
        #: todavía no mutó; cambia a False al habilitar un primer run o move-aside
        #: y sólo vuelve a True tras restaurar/confirmar el estado previo. En una
        #: salida limpia queda False por diseño: el desenlace de su cleanup se
        #: consulta mediante ``finalization_completed``.
        self.rollback_completed: bool = True
        self.finalization_completed: bool = True
        #: Diagnóstico ADITIVO (review F4 del PR #709): ``__aexit__`` traga el
        #: ``OSError`` del cleanup **por diseño** —no puede enmascarar la
        #: excepción del body ni romper un cierre limpio—, así que sin esto la
        #: causa real del descarte fallido se perdía y el caller sólo veía
        #: ``finalization_completed=False``, sin poder decir POR QUÉ. Guardarla
        #: NO cambia el contrato de ``__aexit__``: sigue sin lanzar y sigue
        #: logueando con ``exc_info``; sólo lo hace inspeccionable.
        self.cleanup_error: BaseException | None = None

    @property
    def target(self) -> pathlib.Path:
        """Directorio protegido — para que el caller lo nombre en sus logs sin
        tener que alcanzar el atributo privado."""
        return self._target

    @property
    def backup_previsto(self) -> pathlib.Path | None:
        """Dónde quedará el backup externo si hay move-aside, o ``None`` sin ``backup_dir``.

        Se conoce antes de ``__aenter__`` para que el caller lo journalee antes del rename.
        """
        return None if self._backup_dir is None else self._backup_dir / self._target.name

    @property
    def backup(self) -> pathlib.Path | None:
        """Residuo move-aside actual, o ``None``: ``<name>.rollback-<nonce>`` junto al target, o
        ``backup_dir/<name>`` si se pasó ``backup_dir``.

        Mismo motivo que ``target``: el caller tiene que poder NOMBRAR el residuo
        recuperable en su contrato de fallo —"el backup quedó acá"— sin alcanzar
        ``self._backup``. ``None`` significa que no hubo move-aside (primer run).
        """
        return self._backup

    async def __aenter__(self) -> DirectoryRollback:
        if not self._enabled:
            return self
        # Fail-closed ante un target ENLAZADO, antes de mover o borrar nada. El
        # move-aside renombraría el enlace y no el árbol al que apunta, así que el
        # backup quedaría siendo un enlace y las dos operaciones destructivas de
        # ``__aexit__`` dejarían de significar lo que dicen: ``rmtree`` lanza sobre
        # un symlink (y ``__aexit__`` traga ese OSError por diseño, dejando el
        # backup huérfano y el run "exitoso") y ATRAVIESA un junction de Windows,
        # borrando el contenido del destino — datos de otro, en el camino de éxito.
        # El rollback prometido es inejecutable sobre un enlace, así que no se
        # corre: mismo criterio que el rename fallido de más abajo y que
        # ``grass_profile`` ante un mod que ya existe como symlink.
        #
        # Se pregunta por el enlace ANTES que por la existencia a propósito
        # (``file_permissions.restrict_to_owner`` documenta el mismo orden): para un
        # enlace ROTO ``exists()`` da False, así que el orden inverso tomaba el
        # camino "primer run, nada que preservar" y la ruta seguía ocupada — el
        # ``mkdir()`` posterior de la herramienta moría con un ``FileExistsError``
        # que no menciona enlaces y manda a depurar el lugar equivocado.
        #
        # ``link_kind_and_identity_or_raise`` con retry, no ``link_kind`` pelado (review
        # CodeRabbit #404): un bloqueo TRANSITORIO de AV/indexer acá se leía
        # como "no es un enlace" y dejaba pasar el move-aside — el mismo modo
        # de falla que ``_borrar_arbol_o_enlace`` ya cerró, sin cerrar en este
        # preflight.
        tipo_de_enlace, identidad_target = await _fs_op_with_retry(link_kind_and_identity_or_raise, self._target)
        if tipo_de_enlace is not None:
            raise OSError(
                f"'{self._target}' es un enlace ({tipo_de_enlace}) y no un directorio real: "
                "el rollback move-aside renombraría el enlace y no su contenido, así que "
                "no puede garantizar la restauración prometida. Reemplazá el enlace por "
                "una carpeta real para correr este ritual con rollback."
            )
        if identidad_target is None:
            # Primer run: no hay estado previo que preservar.
            # Desde este punto el body puede crear un parcial; queda pendiente
            # hasta que __aexit__ confirme su eliminación ante una excepción.
            self.rollback_completed = False
            self.finalization_completed = False
            return self
        if not stat.S_ISDIR(identidad_target.st_mode):
            raise OSError(
                f"'{self._target}' existe pero no es un directorio físico real; "
                "el rollback move-aside sólo protege directorios administrados."
            )
        backup_externo = self.backup_previsto
        if backup_externo is not None:
            assert self._backup_dir is not None  # invariante de ``backup_previsto``
            # Sin ``_fs_op_with_retry``: los rechazos son deterministas y reintentarlos sólo
            # demora el fallo; las inspecciones ya reintentan lo transitorio por su cuenta.
            await asyncio.to_thread(
                _admitir_backup_externo, self._backup_dir, backup_externo, self._target, identidad_target.st_dev
            )
            backup = backup_externo
        else:
            backup = self._target.with_name(f"{self._target.name}.rollback-{time.time_ns()}")
        # Se publica ANTES del rename: si la corrutina se cancela mientras el hilo
        # mueve el árbol, el caller puede inspeccionar el destino del backup aunque
        # ``__aenter__`` nunca llegue a devolver.
        self._backup = backup
        self.rollback_completed = False
        self.finalization_completed = False
        # El rename corre en un hilo (``asyncio.to_thread``): cancelar la corrutina
        # que lo espera NO lo interrumpe. Sin shield, una cancelación acá dejaba el
        # rename completándose en background mientras el caller nunca llegaba a
        # registrar este context — el dir previo quedaba varado bajo un nombre
        # ``.rollback-*`` y ningún ``__aexit__`` podía restaurarlo (review Codex
        # #399). Se espera el desenlace REAL antes de decidir, mismo patrón F2 que
        # ``sandbox_run.run_ritual_in_sandbox`` usa para ``clone()``.
        rename_task = _track(asyncio.ensure_future(_fs_op_with_retry(self._target.rename, backup)))
        try:
            await asyncio.shield(rename_task)
        except asyncio.CancelledError:
            deshacer = _track(asyncio.ensure_future(_deshacer_rename_cancelado(rename_task, backup, self._target)))
            # Una cancelación adicional no puede liberar al caller ni, por ende,
            # el lock exterior mientras el undo siga mutando el filesystem. Se
            # consumen las señales adicionales sólo para esperar esta task HASTA
            # terminal; la CancelledError original se repropaga abajo.
            await _esperar_hasta_terminal(deshacer)
            self.rollback_completed = deshacer.result()
            self.finalization_completed = self.rollback_completed
            raise
        except OSError as exc:
            # No todo OSError garantiza "no mutó": confirmar el estado real y, si
            # el backup quedó desplazado, intentar devolverlo antes de abortar.
            self.rollback_completed = await _deshacer_rename_cancelado(rename_task, backup, self._target)
            self.finalization_completed = self.rollback_completed
            # Fail-closed: sin move-aside no podemos garantizar el rollback que el
            # caller pidió; abortar antes de correr la operación destructiva.
            raise OSError(f"No se pudo mover '{self._target}' aparte para rollback: {exc}") from exc
        logger.debug("Directorio movido aparte para rollback: %s -> %s", self._target, backup)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        if not self._enabled:
            return
        cleanup_task = _track(asyncio.ensure_future(self._cleanup_on_exit(exc_type, exc_val)))
        cancelado_durante_cleanup = await _esperar_hasta_terminal(cleanup_task)
        try:
            cleanup_task.result()
        except OSError as exc:
            # Se registra ANTES de tragar: el contrato sigue siendo "no lanzar
            # desde acá", pero la causa deja de evaporarse (review F4 #709).
            self.cleanup_error = exc
            # Nunca enmascarar la excepción del body ni romper un cierre limpio.
            logger.critical(
                "Fallo limpiando/restaurando el rollback de '%s' (exc_body=%s)",
                self._target,
                exc_type.__name__ if exc_type else None,
                exc_info=True,
            )
        if cancelado_durante_cleanup and exc_type is None:
            # En salida limpia la cancelación se propaga, pero sólo DESPUÉS de
            # terminar el cleanup. Si ya había una excepción del body, retornar
            # preserva esa excepción original en vez de reemplazarla.
            raise asyncio.CancelledError

    async def _cleanup_on_exit(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None = None,
    ) -> None:
        """Ejecuta restore/discard completo dentro de una task rastreada."""
        if exc_type is not None:
            if not self._veto_permite_restaurar(exc_val):
                # Perdimos la exclusividad o la terminalidad es desconocida: otro
                # dueño pudo haber mutado ya, así que restaurar pisaría SU salida
                # con nuestro backup viejo. El backup queda para recovery manual.
                logger.critical(
                    "Rollback de '%s' OMITIDO: se perdió la exclusividad del recurso o "
                    "la terminalidad es desconocida. El backup queda en '%s' para recuperación manual.",
                    self._target,
                    self._backup,
                )
                return
            await self._restore_backup()
            self.rollback_completed = True
            self.finalization_completed = True
        else:
            if not await asyncio.to_thread(self._final_target_is_valid):
                logger.critical(
                    "Finalización de '%s' OMITIDA: la identidad final no pudo confirmarse. "
                    "El target y el backup quedan sin tocar para recovery manual.",
                    self._target,
                )
                return
            self.finalization_completed = await self._discard_backup(permitir_restore=True)

    def _final_target_is_valid(self) -> bool:
        """Evalúa el validador final opcional sin dejar escapar fallos del caller."""
        if self._validate_final_target is None:
            return True
        try:
            return bool(self._validate_final_target())
        except Exception:  # noqa: BLE001 — boundary: callback provisto por el caller
            logger.critical(
                "El validador final de '%s' falló; se omite toda mutación de cleanup.",
                self._target,
                exc_info=True,
            )
            return False

    async def commit(self) -> None:
        """Confirma el estado nuevo tras un punto de no-retorno (review Codex #312).

        Una vez que la mutación es final (p. ej. el commit del journal ya ocurrió),
        el output NO debe revertirse aunque el bloque salga por excepción — en
        particular una ``CancelledError`` durante trabajo best-effort post-commit
        (informe de vuelo, shutdown). ``commit()`` descarta el backup y DESACTIVA el
        restore, así el ``__aexit__`` posterior es un no-op. Idempotente; el discard
        es best-effort (un backup huérfano solo ocupa espacio, no corrompe).
        """
        await _commit_directory_rollbacks((self,))

    def _seal_for_commit(self) -> bool:
        """Desactiva el restore sin ceder control al event loop."""
        if not self._enabled:
            return False
        self._enabled = False
        self.finalization_completed = False
        return True

    def _veto_permite_restaurar(self, exc_val: BaseException | None = None) -> bool:
        """Evalúa el veto de ``should_rollback`` **fail-closed** (review CodeRabbit #399).

        Si la excepción acarrea terminalidad desconocida, se veta incondicionalmente.
        El callback lo provee el caller y puede lanzar (p. ej. un ``AttributeError``
        si el lock cambia de superficie). Dejarlo escapar rompería la garantía que
        la docstring de la clase promete —*nunca lanza desde ``__aexit__``*— y
        además enmascararía la excepción original del body. Si el veto no se puede
        evaluar, se asume lo conservador: **no restaurar**, y el backup queda en
        disco. Restaurar a ciegas es lo único irreversible de las dos opciones.
        """
        if exception_forbids_rollback(exc_val):
            return False
        if self._should_rollback is None:
            return True
        try:
            return bool(self._should_rollback())
        except Exception:  # noqa: BLE001 — boundary: el callback es del caller
            logger.critical(
                "El veto de rollback de '%s' falló al evaluarse; se OMITE el restore (fail-closed).",
                self._target,
                exc_info=True,
            )
            return False

    async def _restore_backup(self) -> None:
        """Descarta el parcial nuevo y restaura el directorio original."""
        # ``path_present``/``_borrar_arbol_o_enlace`` en vez de ``exists``/``rmtree``:
        # el fail-closed de ``__aenter__`` filtra el target enlazado en el caso
        # normal, pero no cubre un enlace que aparezca DURANTE el run (la
        # herramienta, u otro proceso, puede dejar uno donde había un directorio).
        # Sobre un enlace, ``rmtree`` lanzaría —quedando el parcial en disco y el
        # restore sin hacer— o atravesaría un junction borrando un árbol ajeno.
        if await asyncio.to_thread(path_present, self._target):
            await _borrar_arbol_o_enlace(self._target, limpiar_readonly=self._limpiar_readonly_al_borrar)
        if self._backup is not None and await asyncio.to_thread(path_present, self._backup):
            await _fs_op_with_retry(self._backup.rename, self._target)
            logger.warning("Rollback: '%s' restaurado desde backup tras fallo del pipeline", self._target)

    async def _discard_backup(self, *, permitir_restore: bool) -> bool:
        """Descarta el backup tras un run exitoso — **salvo que nada lo haya reemplazado**.

        Enunciado como propiedad del mecanismo (review Codex #399): descartar el
        backup sólo es seguro si la herramienta **efectivamente regeneró** el
        directorio. Si el target no existe al salir, la herramienta no escribió
        ahí, y el backup es el ÚNICO ejemplar del estado previo: borrarlo sería
        pérdida de datos disfrazada de limpieza — silenciosa, porque ocurre en el
        camino de ÉXITO, sin excepción que la delate.

        El caso que lo destapó fue un target administrado que la herramienta no
        regeneró. Vive acá y no en un servicio concreto porque la propiedad no es
        de Pandora: cualquier caller cuyo target pueda no producir salida tiene el
        mismo agujero.

        ``permitir_restore=False`` lo pide ``commit()`` (review Codex #401): un
        target vacío en el instante del commit es el estado FINAL elegido por el
        caller, no algo que revertir. Con la bandera en False esta función SÓLO
        descarta —nunca restaura— así que el commit nunca se deshace a sí mismo.
        """
        # ``path_present`` y no ``exists``: un backup que quedó siendo un enlace
        # —de una versión anterior a este fail-closed, o encontrado en disco por el
        # reconciliador de arranque— tiene que entrar acá para que lo descarte
        # ``_borrar_arbol_o_enlace``. Con ``exists()`` un enlace ROTO se saltaba
        # entero y quedaba huérfano para siempre.
        if self._backup is None or not await asyncio.to_thread(path_present, self._backup):
            return True

        # Inspección del target con retry, separada de ``_sin_regenerar`` (review
        # CodeRabbit #404): ``link_kind`` pelado tragaba un bloqueo TRANSITORIO
        # de AV/indexer y lo leía como "no es un enlace", dejando que un target
        # enlazado con contenido AJENO se contara como "regenerado" — el mismo
        # modo de falla que ``_borrar_arbol_o_enlace`` ya cerró. No hace falta
        # que corra DENTRO de ``_sin_regenerar``: la decisión de ruteo acá no
        # necesita estar fusionada con la mutación, porque
        # ``_restaurar_target_vacio_sync`` vuelve a chequear el enlace, fusionado
        # con SU mutación, justo antes de tocar algo.
        tipo_de_enlace_target = await _fs_op_with_retry(link_kind_or_raise, self._target)

        def _sin_regenerar() -> bool:
            """ "Existe" no es "lo regeneró" (review CodeRabbit #399): una herramienta
            que crea su target y no escribe nada dentro no regeneró el contenido.
            Descartar el backup en ese estado perdería silenciosamente el único
            ejemplar previo, aunque el body haya terminado sin excepción.

            También cuenta como "no regenerado" un target que se volvió un enlace
            (review CodeRabbit #404): un symlink/junction a un directorio AJENO
            NO VACÍO hacía que ``exists()``/``iterdir()`` vieran "hay contenido" y
            esta función devolviera ``False`` — control caía derecho al
            ``_borrar_arbol_o_enlace(self._backup)`` incondicional de más abajo,
            descartando la ÚNICA copia del estado previo mientras el enlace ajeno
            seguía ocupando ``self._target`` sin que nadie lo mirara. Empujar la
            decisión a la rama de ``_restaurar_target_vacio_sync`` es lo que la
            deja pasar por SU chequeo de ``link_kind_or_raise`` fail-closed, en vez de
            saltearlo entero.
            """
            return tipo_de_enlace_target is not None or not self._target.exists() or not any(self._target.iterdir())

        if permitir_restore and await asyncio.to_thread(_sin_regenerar):
            # El chequeo de enlace y el veto viven DENTRO de
            # ``_restaurar_target_vacio_sync``, en el mismo hilo que el
            # rmdir/rename — no como ``await``s separados acá (review CodeRabbit
            # #404): un ``asyncio.to_thread`` por chequeo devuelve el control al
            # loop entre medio, así que el target podía volverse un enlace EN esa
            # ventana y el fail-closed no lo vería — exactamente el escenario que
            # existe para prevenir. Fusionarlo con la mutación es la misma razón
            # por la que rmdir+rename ya iban juntos (ver el docstring del método).
            restaurado: bool = await _fs_op_with_retry(self._restaurar_target_vacio_sync)
            if restaurado:
                logger.info(
                    "'%s' no fue regenerado por la herramienta; se conserva el contenido previo.",
                    self._target,
                )
            return restaurado
        # El sitio que motivó todo: sobre un backup enlazado, ``rmtree`` lanza
        # ``OSError`` (symlink) o borra el contenido del destino ajeno (junction de
        # Windows), y esto corre en el camino de ÉXITO — donde ``__aexit__`` traga el
        # OSError y nadie se entera.
        #
        # Review CodeRabbit #709 (P1) — el descarte es una MUTACIÓN y necesita
        # autoridad VIGENTE, no sólo la que había cuando el runner fenceó.
        #
        # El fence del packaging corre justo antes de ``__aexit__``, pero entre ese
        # fence y este borrado quedan varios ``await``: ``_final_target_is_valid``,
        # ``path_present``, ``link_kind_or_raise`` (con hasta ``_FS_RETRIES``
        # reintentos y backoff, ~1,5 s) y ``_sin_regenerar``. Si el lease se pierde
        # en esa ventana, otro dueño puede estar mutando el mismo target y este
        # proceso —ya sin exclusividad— borraría la ÚLTIMA copia del mod previo.
        # El veto se consultaba en la rama de excepción y en el restore de target
        # vacío, pero NO acá: el hermano que faltaba.
        #
        # El chequeo va FUSIONADO con el borrado (``_descartar_backup_sync``), no
        # como un ``await`` más antes: un chequeo separado deja la misma ventana,
        # sólo más chica, y esta clase ya aprendió esa lección en el restore.
        if permitir_restore:
            return await asyncio.to_thread(self._descartar_backup_sync)

        # ``commit()``: punto de no-retorno EXPLÍCITO del caller (``permitir_restore
        # =False``). Ahí el descarte es intencional y no se consulta veto — el
        # comportamiento queda igual que antes de este fix.
        await _borrar_arbol_o_enlace(self._backup, limpiar_readonly=self._limpiar_readonly_al_borrar)
        return True

    def _descartar_backup_sync(self) -> bool:
        """Veto de autoridad **y** borrado del backup, en UNA unidad síncrona.

        Corre dentro de un solo ``asyncio.to_thread``: entre la lectura del veto y
        el ``rmtree`` no hay ningún ``await``, así que el lease no puede perderse
        "en el medio" — la propiedad es *no hay ventana*, no *la ventana es chica*.

        Devuelve ``True`` sólo si el backup se descartó. Un veto que no autoriza
        devuelve ``False`` **sin tocar nada**: el backup queda en disco, con nombre
        determinista, para recuperación manual — misma dirección segura que el
        restore vetado. El llamador lo propaga a ``finalization_completed``, así
        que ningún consumidor puede leer ese cleanup como completado.
        """
        if not self._veto_permite_restaurar():
            logger.critical(
                "Descarte del backup de '%s' OMITIDO: se perdió la exclusividad del recurso o "
                "la terminalidad es desconocida. El backup queda en '%s' para recuperación manual.",
                self._target,
                self._backup,
            )
            return False
        assert self._backup is not None  # invariante: el caller ya lo verificó
        # ``rmtree_link_aware`` llega por REFERENCIA, igual que en el hermano
        # async: no agrega una invocación directa que el censo de
        # ``tests/test_borrado_recursivo.py`` tenga que declarar aparte, y el
        # parcheo de ``_dir_rollback.rmtree_link_aware`` (test_dir_rollback.py)
        # sigue funcionando porque el global se resuelve al llamar.
        _fs_op_with_retry_sync(rmtree_link_aware, self._backup, limpiar_readonly=self._limpiar_readonly_al_borrar)
        return True

    def _restaurar_target_vacio_sync(self) -> bool:
        """Chequeos fail-closed + rmdir del target vacío + rename del backup.

        Todo en una sola unidad síncrona — no sólo el rmdir+rename. El chequeo de
        enlace y el veto de lease corren ACÁ, no como ``await``s separados en el
        caller (review CodeRabbit #404): un hop por ``asyncio.to_thread`` devuelve
        el control al event loop, así que el target podía volverse un enlace en
        esa ventana entre "lo chequeé" y "lo mutaría" — la misma clase de TOCTOU
        que el rmdir+rename fusionado ya evita para la cancelación. Fusionar
        TODO (chequeo + mutación) es la única forma de que "no hay ventana" sea
        cierto también para el fail-closed.

        Devuelve ``True`` si restauró, ``False`` si se omitió (enlace o veto).
        Idempotente ante reintentos de ``_fs_op_with_retry``: si el rename falla
        tras un rmdir ya exitoso, el segundo intento ve ``target`` inexistente y
        salta directo al rename.

        ``link_kind_or_raise`` y no ``link_kind`` (review CodeRabbit #404): esta
        función entera corre dentro de UN ``_fs_op_with_retry`` en el caller, así
        que un ``OSError`` de inspección transitorio se retryea ahí — con
        ``link_kind`` (que traga el ``OSError``) ese retry nunca se activaba y el
        bloqueo se leía como "no es un enlace".
        """
        tipo_de_enlace = link_kind_or_raise(self._target)
        if tipo_de_enlace is not None:
            logger.critical(
                "Restauración de target vacío en '%s' OMITIDA: el target es un enlace (%s), no un "
                "directorio real; rmdir/rename no pueden garantizar no tocar un árbol ajeno. "
                "El backup queda en '%s' para recuperación manual.",
                self._target,
                tipo_de_enlace,
                self._backup,
            )
            return False
        # El veto de lease también cubre ESTE restore (review Codex #401): es el
        # mismo defecto #1 del repo cometido dentro de la propia clase — se
        # cableó en la rama de excepción de __aexit__ y se olvidó acá, que es
        # justo donde vive la restauración de target vacío que este PR agregó.
        # Si el heartbeat perdió la lease durante un run que igual "termina
        # bien", restaurar sin consultar el veto pisaría lo que un dueño
        # concurrente empezó a escribir en el target vacío.
        if not self._veto_permite_restaurar():
            logger.critical(
                "Restauración de target vacío en '%s' OMITIDA: se perdió la exclusividad del recurso. "
                "El backup queda en '%s' para recuperación manual.",
                self._target,
                self._backup,
            )
            return False
        if self._target.exists():
            self._target.rmdir()
        assert self._backup is not None  # invariante: el caller ya lo verificó
        self._backup.rename(self._target)
        return True


async def _commit_directory_rollbacks(rollbacks: Iterable[DirectoryRollback]) -> None:
    """Confirma un lote como una sola unidad terminal y cancel-safe.

    Todos los protectores se sellan antes del primer ``await``: desde ese punto
    ninguno puede restaurar un output ya final aunque el caller sea cancelado.
    Los descartes corren best-effort dentro de una única task rastreada y el
    waiter no libera el lock exterior hasta que esa task termina.
    """
    sealed = [rollback for rollback in rollbacks if rollback._seal_for_commit()]
    if not sealed:
        return

    async def _discard_all() -> None:
        for rollback in sealed:
            try:
                # Tras el commit, un target vacío es estado final; la limpieza
                # sólo descarta el backup y nunca restaura el estado anterior.
                finalizado = await rollback._discard_backup(permitir_restore=False)
                rollback.finalization_completed = finalizado
                if finalizado:
                    rollback._backup = None
            except OSError:
                rollback.finalization_completed = False
                logger.warning(
                    "commit(): no se pudo descartar el backup de '%s' (queda huérfano)",
                    rollback.target,
                    exc_info=True,
                )
            finally:
                # Sólo se suelta la referencia tras un descarte confirmado; si
                # falla, el backup sigue localizable para recovery manual.
                if rollback.finalization_completed:
                    rollback._backup = None

    discard_task = _track(asyncio.create_task(_discard_all()))
    cancelado = await _esperar_hasta_terminal(discard_task)
    discard_task.result()
    if cancelado:
        raise asyncio.CancelledError
